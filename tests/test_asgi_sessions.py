"""Signed ASGI workspace identity and temporary source isolation."""

from contextlib import asynccontextmanager
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.testclient import TestClient
from flask import Flask
from PIL import Image

from backend.api.workspace import get_workspace_id
from backend.config import LifecycleMode
from backend.main import create_app
from backend.session import (
    SESSION_COOKIE_NAME,
    SESSION_MAX_AGE_SECONDS,
    SESSION_STATE_KEY,
    configure_session_middleware,
)
from runtime import RuntimeSettings
from services.preview_source_store import PreviewSourceNotFound, PreviewSourceStore


_SIGNING_KEY = "session-test-key-that-is-not-used-outside-this-fixture"
_TAMPERED_COOKIE_FIXTURE = "synthetic-invalid-session-cookie"


def _settings_for(root: Path) -> RuntimeSettings:
    return RuntimeSettings(
        project_root=root,
        upload_root=root / "artifacts",
        job_store_root=root / "records",
        preview_source_root=root / "sources",
        job_workers=1,
    )


def _tiny_png() -> bytes:
    image = Image.new("RGB", (2, 2), (31, 117, 203))
    stream = BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


@asynccontextmanager
async def _empty_lifespan(_app):
    yield


def _session_app(
    source_root: Path,
    *,
    secret_key: str | None = _SIGNING_KEY,
    mode: LifecycleMode = LifecycleMode.TEST,
    https_only: bool | None = None,
    source_store: PreviewSourceStore | None = None,
):
    router = APIRouter()
    image_bytes = _tiny_png()

    def store_for(request: Request) -> PreviewSourceStore:
        if source_store is not None:
            return source_store
        return request.app.state.runtime.preview_source_store

    @router.get("/workspace")
    def workspace(request: Request, workspace_id: str = Depends(get_workspace_id)):
        return {
            "workspace_id": workspace_id,
            "session_keys": sorted(request.session.keys()),
        }

    @router.get("/workspace/with-extra")
    def workspace_with_extra(request: Request):
        request.session["extra"] = "discard-this-session-value"
        return {"saved": True}

    @router.post("/sources")
    def register_source(request: Request, workspace_id: str = Depends(get_workspace_id)):
        source = store_for(request).register(BytesIO(image_bytes), "synthetic.png", workspace_id)
        return {"source_id": source.source_id}

    @router.get("/sources/{source_id}/display")
    def display_source(source_id: str, request: Request, workspace_id: str = Depends(get_workspace_id)):
        store = store_for(request)
        try:
            with store.lease(source_id, workspace_id) as source:
                display_path = store.create_display_image(source)
                body = display_path.read_bytes()
        except PreviewSourceNotFound:
            raise HTTPException(status_code=404, detail="Preview source not found.") from None
        return Response(
            content=body,
            media_type="image/png",
            headers={"X-Content-Type-Options": "nosniff"},
        )

    @router.post("/sources/{source_id}/export")
    def export_source(source_id: str, request: Request, workspace_id: str = Depends(get_workspace_id)):
        try:
            with store_for(request).lease(source_id, workspace_id):
                return {"accepted": True}
        except PreviewSourceNotFound:
            raise HTTPException(status_code=404, detail="Preview source not found.") from None

    @router.delete("/sources/{source_id}")
    def release_source(source_id: str, request: Request, workspace_id: str = Depends(get_workspace_id)):
        if not store_for(request).release(source_id, workspace_id):
            raise HTTPException(status_code=404, detail="Preview source not found.")
        return Response(status_code=204)

    app = create_app(
        settings=_settings_for(source_root.parent),
        lifespan=_empty_lifespan if source_store is not None else None,
        routers=[router],
        mode=mode,
    )
    configure_session_middleware(
        app,
        secret_key=secret_key,
        https_only=https_only,
    )
    return app


class AsgiSessionTests(unittest.TestCase):
    def test_parallel_first_registrations_receive_independent_signed_sessions(self):
        with tempfile.TemporaryDirectory(prefix="asgi-session-parallel-") as temporary:
            root = Path(temporary)

            def first_registration(index: int):
                app = _session_app(root / f"client-{index}" / "sources")
                with TestClient(app) as client:
                    response = client.post("/sources")
                    workspace = client.get("/workspace?workspace_id=caller-controlled").json()
                    cookie = client.cookies.get(SESSION_COOKIE_NAME)
                    return response.status_code, workspace, cookie

            with ThreadPoolExecutor(max_workers=2) as executor:
                results = list(executor.map(first_registration, (1, 2)))

            identities = [workspace["workspace_id"] for _status, workspace, _cookie in results]
            self.assertTrue(all(status == 200 for status, _workspace, _cookie in results))
            self.assertNotEqual(identities[0], identities[1])
            self.assertTrue(all(len(value) == 43 for value in identities))
            self.assertTrue(
                all(workspace["session_keys"] == [SESSION_STATE_KEY] for _status, workspace, _cookie in results)
            )
            self.assertTrue(all(cookie is not None for _status, _workspace, cookie in results))

    def test_stable_cookie_survives_restart_while_new_temporary_root_requires_restage(self):
        with tempfile.TemporaryDirectory(prefix="asgi-session-restart-") as temporary:
            root = Path(temporary)
            first_app = _session_app(root / "first" / "sources")
            with TestClient(first_app) as first_client:
                first_workspace = first_client.get("/workspace").json()["workspace_id"]
                old_source_id = first_client.post("/sources").json()["source_id"]
                cookie = first_client.cookies.get(SESSION_COOKIE_NAME)
                self.assertIsNotNone(cookie)

            second_app = _session_app(root / "second" / "sources")
            with TestClient(second_app) as restarted_client:
                restarted_client.cookies.set(SESSION_COOKIE_NAME, cookie)
                self.assertEqual(
                    restarted_client.get("/workspace").json()["workspace_id"],
                    first_workspace,
                )
                self.assertEqual(restarted_client.get(f"/sources/{old_source_id}/display").status_code, 404)

                # The browser's retained File can be submitted once to make a fresh handle.
                new_source_id = restarted_client.post("/sources").json()["source_id"]
                self.assertNotEqual(new_source_id, old_source_id)
                self.assertEqual(restarted_client.get(f"/sources/{new_source_id}/display").status_code, 200)

    def test_foreign_client_cannot_display_export_or_release_a_source(self):
        with tempfile.TemporaryDirectory(prefix="asgi-session-private-source-") as temporary:
            root = Path(temporary)
            owner_app = _session_app(root / "owner" / "sources")
            with TestClient(owner_app) as owner:
                source_id = owner.post("/sources").json()["source_id"]
                live_store = owner_app.state.runtime.preview_source_store
                owner_workspace_id = owner.get("/workspace").json()["workspace_id"]
                with live_store.lease(source_id, owner_workspace_id) as source:
                    source_directory = source.directory
                self.assertTrue(source_directory.is_dir())

                foreign_app = _session_app(
                    root / "foreign" / "sources",
                    source_store=live_store,
                )
                with TestClient(foreign_app) as foreign:
                    absent_id = "0" * 32
                    checks = (
                        (foreign.get, f"/sources/{source_id}/display", f"/sources/{absent_id}/display"),
                        (foreign.post, f"/sources/{source_id}/export", f"/sources/{absent_id}/export"),
                        (foreign.delete, f"/sources/{source_id}", f"/sources/{absent_id}"),
                    )
                    for request, foreign_path, absent_path in checks:
                        self.assertEqual(request(foreign_path).status_code, 404)
                        self.assertEqual(
                            request(foreign_path).status_code,
                            request(absent_path).status_code,
                        )

                self.assertEqual(owner.get(f"/sources/{source_id}/display").status_code, 200)
                self.assertEqual(owner.post(f"/sources/{source_id}/export").status_code, 200)
                self.assertEqual(owner.delete(f"/sources/{source_id}").status_code, 204)
                self.assertFalse(source_directory.exists())
                self.assertEqual(owner.delete(f"/sources/{source_id}").status_code, 404)

    def test_tampered_and_rotated_signatures_cannot_reuse_source_ownership(self):
        for new_secret, tamper_cookie in ((None, True), ("rotated-test-key", False)):
            with self.subTest(tampered=tamper_cookie), tempfile.TemporaryDirectory(
                prefix="asgi-session-signature-"
            ) as temporary:
                root = Path(temporary)
                owner_app = _session_app(root / "owner" / "sources")
                with TestClient(owner_app) as owner:
                    old_workspace_id = owner.get("/workspace").json()["workspace_id"]
                    source_id = owner.post("/sources").json()["source_id"]
                    signed_value = owner.cookies.get(SESSION_COOKIE_NAME)
                    live_store = owner_app.state.runtime.preview_source_store

                    if tamper_cookie:
                        untrusted_value = _TAMPERED_COOKIE_FIXTURE
                    else:
                        untrusted_value = signed_value
                    attacker_app = _session_app(
                        root / "attacker" / "sources",
                        secret_key=new_secret or _SIGNING_KEY,
                        source_store=live_store,
                    )
                    with TestClient(attacker_app) as attacker:
                        attacker.cookies.set(SESSION_COOKIE_NAME, untrusted_value)
                        new_workspace_id = attacker.get("/workspace").json()["workspace_id"]
                        self.assertNotEqual(new_workspace_id, old_workspace_id)
                        self.assertEqual(attacker.get(f"/sources/{source_id}/display").status_code, 404)
                        self.assertEqual(
                            attacker.get(f"/sources/{source_id}/display").status_code,
                            attacker.get(f"/sources/{'0' * 32}/display").status_code,
                        )

    def test_flask_cookie_does_not_grant_asgi_workspace_access(self):
        with tempfile.TemporaryDirectory(prefix="asgi-session-flask-transition-") as temporary:
            root = Path(temporary)
            app = _session_app(root / "sources")
            legacy_workspace_id = "legacy-flask-workspace"

            legacy_app = Flask(__name__)
            legacy_app.secret_key = _SIGNING_KEY
            serializer = legacy_app.session_interface.get_signing_serializer(legacy_app)
            self.assertIsNotNone(serializer)
            legacy_cookie = serializer.dumps({"preview_workspace_id": legacy_workspace_id})

            with TestClient(app) as client:
                store = app.state.runtime.preview_source_store
                source = store.register(BytesIO(_tiny_png()), "synthetic.png", legacy_workspace_id)
                client.cookies.set("session", legacy_cookie)
                self.assertEqual(client.get(f"/sources/{source.source_id}/display").status_code, 404)
                self.assertNotEqual(client.get("/workspace").json()["workspace_id"], legacy_workspace_id)
                self.assertIsNotNone(client.cookies.get(SESSION_COOKIE_NAME))

    def test_session_values_are_limited_to_workspace_id(self):
        with tempfile.TemporaryDirectory(prefix="asgi-session-state-") as temporary:
            app = _session_app(Path(temporary) / "sources")
            with TestClient(app) as client:
                initial = client.get("/workspace").json()["workspace_id"]
                self.assertEqual(client.get("/workspace/with-extra").status_code, 200)
                normalized = client.get("/workspace").json()
                self.assertEqual(normalized["workspace_id"], initial)
                self.assertEqual(normalized["session_keys"], [SESSION_STATE_KEY])

    def test_secure_cookie_round_trips_over_https_and_http_loopback_remains_available(self):
        with tempfile.TemporaryDirectory(prefix="asgi-session-cookie-policy-") as temporary:
            root = Path(temporary)
            secure_app = _session_app(
                root / "secure" / "sources",
                mode=LifecycleMode.PRODUCTION,
            )
            with TestClient(secure_app, base_url="https://testserver") as secure_client:
                first = secure_client.get("/workspace")
                second = secure_client.get("/workspace")
                self.assertEqual(first.json()["workspace_id"], second.json()["workspace_id"])
                secure_header = first.headers["set-cookie"].lower()
                self.assertIn(f"{SESSION_COOKIE_NAME}=", secure_header)
                self.assertIn("httponly", secure_header)
                self.assertIn("samesite=lax", secure_header)
                self.assertIn("path=/", secure_header)
                self.assertIn("secure", secure_header)
                self.assertIn(f"max-age={SESSION_MAX_AGE_SECONDS}", secure_header)

            loopback_store = PreviewSourceStore(root / "loopback" / "sources")
            loopback_app = _session_app(
                root / "loopback" / "sources",
                mode=LifecycleMode.PRODUCTION,
                https_only=False,
                source_store=loopback_store,
            )
            with TestClient(loopback_app, base_url="http://127.0.0.1") as loopback_client:
                first = loopback_client.get("/workspace")
                second = loopback_client.get("/workspace")
                self.assertEqual(first.json()["workspace_id"], second.json()["workspace_id"])
                self.assertNotIn("secure", first.headers["set-cookie"].lower())

    def test_development_can_use_http_loopback_without_a_configured_secret(self):
        with tempfile.TemporaryDirectory(prefix="asgi-session-development-loopback-") as temporary:
            root = Path(temporary)
            with patch.dict("os.environ", {"SECRET_KEY": ""}):
                app = _session_app(root / "sources", secret_key=None)
                with TestClient(app, base_url="http://127.0.0.1") as client:
                    first = client.get("/workspace")
                    second = client.get("/workspace")
            self.assertEqual(first.json()["workspace_id"], second.json()["workspace_id"])
            self.assertNotIn("secure", first.headers["set-cookie"].lower())

    def test_production_requires_stable_signing_key_when_mode_is_inferred_from_app(self):
        app = create_app(mode=LifecycleMode.PRODUCTION, lifespan=_empty_lifespan)
        with patch.dict("os.environ", {"SECRET_KEY": "   "}):
            with self.assertRaisesRegex(RuntimeError, "SECRET_KEY"):
                configure_session_middleware(app)


if __name__ == "__main__":
    unittest.main()
