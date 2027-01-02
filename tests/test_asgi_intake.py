"""Focused tests for bounded ASGI request and multipart ownership."""

import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from backend.api.limits import (
    DEFAULT_AGGREGATE_BYTES,
    DEFAULT_JSON_BYTES,
    DEFAULT_QR_BYTES,
    DEFAULT_STAGING_BYTES,
    BodyLimit,
    BodyLimitMiddleware,
    BodyLimits,
    request_body_limit,
)
from backend.api.payloads import (
    parse_batch_metadata_payload,
    parse_border_payload,
    parse_single_metadata_payload,
)
from backend.api.uploads import UploadFormLimits, parse_upload_form


def multipart_body(boundary, parts):
    chunks = []
    for headers, contents in parts:
        chunks.extend((b"--" + boundary + b"\r\n", headers, b"\r\n\r\n", contents, b"\r\n"))
    chunks.append(b"--" + boundary + b"--\r\n")
    return b"".join(chunks)


def field_part(name, value):
    return (
        b'Content-Disposition: form-data; name="' + name.encode("ascii") + b'"',
        value.encode("utf-8"),
    )


def file_part(name, filename, contents):
    header = (
        b'Content-Disposition: form-data; name="'
        + name.encode("ascii")
        + b'"; filename="'
        + filename.encode("ascii")
        + b'"\r\nContent-Type: application/octet-stream'
    )
    return header, contents


async def invoke_asgi(app, path, body, *, headers=(), chunk_size=1024):
    """Send explicitly chunked ASGI messages without a declared body length."""
    chunks = [body[index:index + chunk_size] for index in range(0, len(body), chunk_size)] or [b""]
    messages = [
        {"type": "http.request", "body": chunk, "more_body": index < len(chunks) - 1}
        for index, chunk in enumerate(chunks)
    ]
    sent = []

    async def receive():
        if messages:
            return messages.pop(0)
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "root_path": "",
        "headers": list(headers),
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
        "state": {},
    }
    await app(scope, receive, send)
    return sent


def response_status(sent):
    return next(message["status"] for message in sent if message["type"] == "http.response.start")


def response_json(sent):
    body = b"".join(
        message.get("body", b"")
        for message in sent
        if message["type"] == "http.response.body"
    )
    return json.loads(body)


class BodyLimitTests(unittest.TestCase):
    def test_default_policy_keeps_aggregate_json_qr_staging_and_preview_budgets(self):
        self.assertEqual(DEFAULT_AGGREGATE_BYTES, 256 * 1024 * 1024)
        self.assertEqual(DEFAULT_JSON_BYTES, 64 * 1024)
        self.assertEqual(DEFAULT_QR_BYTES, 10 * 1024 * 1024 + 128 * 1024)
        self.assertEqual(DEFAULT_STAGING_BYTES, 100 * 1024 * 1024 + 128 * 1024)
        policy = BodyLimits()
        cases = (
            ("/api/qr-code", []),
            ("/api/preview-sources", []),
            ("/api/previews/metadata", []),
            ("/api/previews/metadata", [(b"content-type", b"text/plain")]),
            ("/api/previews/metadata", [(b"content-type", b"application/json")]),
        )
        expected = (DEFAULT_QR_BYTES, DEFAULT_STAGING_BYTES, DEFAULT_JSON_BYTES,
                    DEFAULT_JSON_BYTES, DEFAULT_JSON_BYTES)
        for (path, headers), cap in zip(cases, expected):
            with self.subTest(path=path, headers=headers):
                self.assertEqual(
                    request_body_limit({"method": "POST", "path": path, "headers": headers}, policy).max_bytes,
                    cap,
                )

    def test_declared_oversize_is_rejected_before_receive_or_route(self):
        calls = []

        async def endpoint(request):
            calls.append(True)
            return JSONResponse({"ok": True})

        policy = BodyLimits(
            aggregate=BodyLimit(8, "Request is too large."),
            json=BodyLimit(8, "Request is too large."),
            route_limits={},
        )
        app = BodyLimitMiddleware(Starlette(routes=[Route("/intake", endpoint, methods=["POST"])]), limits=policy)

        async def call():
            received = []
            sent = []

            async def receive():
                received.append(True)
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send(message):
                sent.append(message)

            scope = {
                "type": "http",
                "asgi": {"version": "3.0", "spec_version": "2.4"},
                "http_version": "1.1",
                "method": "POST",
                "scheme": "http",
                "path": "/intake",
                "raw_path": b"/intake",
                "query_string": b"",
                "root_path": "",
                "headers": [(b"content-length", b"9")],
                "client": ("127.0.0.1", 12345),
                "server": ("testserver", 80),
                "state": {},
            }
            await app(scope, receive, send)
            return received, sent

        received, sent = asyncio.run(call())
        self.assertEqual(received, [])
        self.assertEqual(calls, [])
        self.assertEqual(response_status(sent), 413)
        self.assertEqual(response_json(sent), {"error": "Request is too large."})

    def test_chunked_overflow_across_receive_boundaries_stops_before_intake(self):
        intake_ready = []

        async def endpoint(request):
            async with parse_upload_form(request):
                intake_ready.append(True)
            return JSONResponse({"ok": True})

        body = multipart_body(b"chunked-boundary", [file_part("image", "sample.png", b"0123456789")])
        limits = BodyLimits(
            aggregate=BodyLimit(40, "Request is too large."),
            json=BodyLimit(40, "Request is too large."),
            route_limits={},
        )
        app = BodyLimitMiddleware(Starlette(routes=[Route("/intake", endpoint, methods=["POST"])]), limits=limits)
        sent = asyncio.run(invoke_asgi(
            app,
            "/intake",
            body,
            headers=[(b"content-type", b"multipart/form-data; boundary=chunked-boundary")],
            chunk_size=7,
        ))
        self.assertEqual(response_status(sent), 413)
        self.assertEqual(response_json(sent), {"error": "Request is too large."})
        self.assertEqual(intake_ready, [])

    def test_post_start_overflow_does_not_emit_a_second_response(self):
        limits = BodyLimits(
            aggregate=BodyLimit(2, "Request is too large."),
            json=BodyLimit(2, "Request is too large."),
            route_limits={},
        )

        async def app(scope, receive, send):
            await send({"type": "http.response.start", "status": 202, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            await receive()

        sent = asyncio.run(invoke_asgi(BodyLimitMiddleware(app, limits=limits), "/intake", b"too large", chunk_size=8))
        starts = [message for message in sent if message["type"] == "http.response.start"]
        self.assertEqual(len(starts), 1)
        self.assertEqual(starts[0]["status"], 202)

    def test_form_reader_rejects_a_request_body_that_was_already_cached(self):
        async def endpoint(request):
            await request.body()
            with self.assertRaisesRegex(RuntimeError, "exactly once"):
                async with parse_upload_form(request):
                    self.fail("the form reader must not compete with a cached body")
            return JSONResponse({"ok": True})

        app = BodyLimitMiddleware(Starlette(routes=[Route("/intake", endpoint, methods=["POST"])]))
        with TestClient(app) as client:
            response = client.post("/intake", content=b"small bounded body")
        self.assertEqual(response.status_code, 200)


class UploadAdapterTests(unittest.TestCase):
    def test_ordered_spools_transfer_past_request_close_and_release(self):
        boundary = b"adapter-boundary"
        body = multipart_body(boundary, [
            field_part("payload", '{"address":"  Place  ","photoName":"  Title  "}'),
            file_part("images", "first.png", b"first file"),
            file_part("images", "second.png", b"second file"),
        ])
        transferred = []
        spools = []
        import starlette.formparsers as formparsers

        original_factory = formparsers.SpooledTemporaryFile

        def tracking_spool(*args, **kwargs):
            stream = original_factory(*args, **kwargs)
            spools.append(stream)
            return stream

        async def endpoint(request):
            async with parse_upload_form(request) as form:
                uploads = form.uploads("images")
                self.assertEqual([upload.filename for upload in uploads], ["first.png", "second.png"])
                self.assertIs(uploads[0].stream, spools[0])
                self.assertIs(uploads[1].stream, spools[1])
                payload = parse_single_metadata_payload(form)
                self.assertEqual((payload.address, payload.photoName), ("Place", "Title"))
                transferred.extend(form.transfer(uploads))
                with self.assertRaisesRegex(ValueError, "already been transferred"):
                    form.uploads("images")
                await request.close()
                return JSONResponse({"count": len(uploads)})

        app = Starlette(routes=[Route("/intake", endpoint, methods=["POST"])])
        with patch.object(formparsers, "SpooledTemporaryFile", tracking_spool), TestClient(app) as client:
            response = client.post(
                "/intake",
                content=body,
                headers={"content-type": f"multipart/form-data; boundary={boundary.decode()}"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual([upload.stream.read() for upload in transferred], [b"first file", b"second file"])
        self.assertEqual([stream.closed for stream in spools], [False, False])
        for upload in transferred:
            upload.close()
        self.assertEqual([stream.closed for stream in spools], [True, True])

    def test_untransferred_files_close_and_bounded_save_is_atomic_and_handles_short_writes(self):
        boundary = b"save-boundary"
        contents = b"0123456789"
        body = multipart_body(boundary, [file_part("image", "one.png", contents)])
        adapters = []

        async def endpoint(request):
            async with parse_upload_form(request) as form:
                upload = form.uploads("image")[0]
                adapters.append(upload)
                writer = _ShortWriter()
                upload.save(writer, buffer_size=4, max_bytes=10)
                self.assertEqual(bytes(writer.contents), contents)
                self.assertTrue(all(size == 1 for size in writer.write_sizes))
                with tempfile.TemporaryDirectory() as scratch:
                    target = Path(scratch) / "result.bin"
                    with self.assertRaisesRegex(ValueError, "copy limit"):
                        upload.save(target, buffer_size=4, max_bytes=4)
                    self.assertFalse(target.exists())
                    self.assertEqual(list(Path(scratch).iterdir()), [])
                    target.write_bytes(b"previous")
                    with self.assertRaisesRegex(ValueError, "copy limit"):
                        upload.save(target, buffer_size=4, max_bytes=4)
                    self.assertEqual(target.read_bytes(), b"previous")
            return JSONResponse({"ok": True})

        app = Starlette(routes=[Route("/intake", endpoint, methods=["POST"])])
        with TestClient(app) as client:
            response = client.post(
                "/intake",
                content=body,
                headers={"content-type": f"multipart/form-data; boundary={boundary.decode()}"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(adapters[0].closed)

    def test_total_count_exactly_includes_files_and_text_and_rejects_one_over(self):
        boundary = b"parts-boundary"
        policy = UploadFormLimits(max_parts=2, max_files=1, max_fields=1, max_part_size=8)
        spools = []
        import starlette.formparsers as formparsers

        original_factory = formparsers.SpooledTemporaryFile

        def tracking_spool(*args, **kwargs):
            stream = original_factory(*args, **kwargs)
            spools.append(stream)
            return stream

        async def endpoint(request):
            async with parse_upload_form(request, limits=policy) as form:
                return JSONResponse({"files": len(form.uploads()), "fields": len(form.fields.multi_items())})

        app = Starlette(routes=[Route("/intake", endpoint, methods=["POST"])])
        exact = multipart_body(boundary, [field_part("caption", "12345678"), file_part("image", "one.png", b"x")])
        over_count = multipart_body(boundary, [
            file_part("image", "one.png", b"x"),
            field_part("caption", "ok"),
            field_part("extra", "over"),
        ])
        over_text = multipart_body(boundary, [
            file_part("image", "one.png", b"x"),
            field_part("caption", "123456789"),
        ])
        with patch.object(formparsers, "SpooledTemporaryFile", tracking_spool), TestClient(app) as client:
            exact_response = client.post(
                "/intake",
                content=exact,
                headers={"content-type": f"multipart/form-data; boundary={boundary.decode()}"},
            )
            over_responses = [client.post(
                "/intake",
                content=body,
                headers={"content-type": f"multipart/form-data; boundary={boundary.decode()}"},
            ) for body in (over_count, over_text)]
        self.assertEqual(exact_response.status_code, 200)
        self.assertEqual(exact_response.json(), {"files": 1, "fields": 1})
        self.assertEqual([response.status_code for response in over_responses], [413, 413])
        self.assertTrue(spools)
        self.assertTrue(all(stream.closed for stream in spools))

    def test_file_cap_is_413_and_truncated_multipart_is_400_with_cleanup(self):
        boundary = b"failure-boundary"
        bodies = (
            multipart_body(boundary, [
                file_part("image", "one.png", b"one"),
                file_part("image", "two.png", b"two"),
            ]),
            multipart_body(boundary, [file_part("image", "partial.png", b"data")])
            .rsplit(b"--" + boundary + b"--", 1)[0],
        )
        spools = []
        import starlette.formparsers as formparsers

        original_factory = formparsers.SpooledTemporaryFile

        def tracking_spool(*args, **kwargs):
            stream = original_factory(*args, **kwargs)
            spools.append(stream)
            return stream

        async def endpoint(request):
            async with parse_upload_form(request, limits=UploadFormLimits(max_files=1, max_fields=1)):
                self.fail("invalid multipart must not reach intake")

        app = Starlette(routes=[Route("/intake", endpoint, methods=["POST"])])
        with patch.object(formparsers, "SpooledTemporaryFile", tracking_spool), TestClient(app) as client:
            responses = [client.post(
                "/intake",
                content=body,
                headers={"content-type": f"multipart/form-data; boundary={boundary.decode()}"},
            ) for body in bodies]
        self.assertEqual([response.status_code for response in responses], [413, 400])
        self.assertTrue(spools)
        self.assertTrue(all(stream.closed for stream in spools))

    def test_disconnect_during_parse_closes_partial_spool(self):
        boundary = b"disconnect-boundary"
        body = multipart_body(boundary, [file_part("image", "partial.png", b"unfinished payload")])
        partial = body[:body.index(b"\r\n\r\n") + 7]
        spools = []
        import starlette.formparsers as formparsers

        original_factory = formparsers.SpooledTemporaryFile

        def tracking_spool(*args, **kwargs):
            stream = original_factory(*args, **kwargs)
            spools.append(stream)
            return stream

        async def endpoint(request):
            async with parse_upload_form(request):
                self.fail("disconnect should interrupt form parsing")

        app = BodyLimitMiddleware(Starlette(routes=[Route("/intake", endpoint, methods=["POST"])]))

        async def run_request():
            sent = []
            calls = 0

            async def receive():
                nonlocal calls
                calls += 1
                if calls == 1:
                    return {"type": "http.request", "body": partial, "more_body": True}
                raise asyncio.CancelledError()

            async def send(message):
                sent.append(message)

            scope = {
                "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
                "http_version": "1.1", "method": "POST", "scheme": "http",
                "path": "/intake", "raw_path": b"/intake", "query_string": b"", "root_path": "",
                "headers": [(b"content-type", f"multipart/form-data; boundary={boundary.decode()}".encode())],
                "client": ("127.0.0.1", 12345), "server": ("testserver", 80), "state": {},
            }
            await app(scope, receive, send)

        with patch.object(formparsers, "SpooledTemporaryFile", tracking_spool):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(run_request())
        self.assertTrue(spools)
        self.assertTrue(all(stream.closed for stream in spools))

    def test_payload_helpers_keep_legacy_normalization_and_missing_file_semantics(self):
        boundary = b"payload-boundary"
        body = multipart_body(boundary, [
            field_part("address", "  Anywhere  "),
            field_part("latitude", "0"),
            field_part("longitude", "0"),
            field_part("photoName", "  Example title  "),
        ])
        parsed = []

        async def endpoint(request):
            async with parse_upload_form(request) as form:
                self.assertEqual(form.uploads("image"), ())
                parsed.append(parse_single_metadata_payload(form))
                with self.assertRaisesRegex(ValueError, "whole number"):
                    parse_border_payload({"payload": '{"borderSize":true}'}, image_count=0)
            return JSONResponse({"ok": True})

        app = Starlette(routes=[Route("/intake", endpoint, methods=["POST"])])
        with TestClient(app) as client:
            response = client.post(
                "/intake",
                content=body,
                headers={"content-type": f"multipart/form-data; boundary={boundary.decode()}"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            (parsed[0].address, parsed[0].latitude, parsed[0].longitude, parsed[0].photoName),
            ("Anywhere", "0", "0", "Example title"),
        )
        batch = parse_batch_metadata_payload({"payload": json.dumps({"images": [
            {"address": "Staged", "sourceId": "a" * 32},
            {"address": "Direct", "fileIndex": 0},
        ]})}, image_count=1)
        self.assertEqual([(image.sourceId, image.fileIndex) for image in batch.images], [("a" * 32, None), (None, 0)])
        with self.assertRaisesRegex(ValueError, "Invalid payload JSON"):
            parse_single_metadata_payload({"payload": "{"})

    def test_urlencoded_field_count_limit_is_413(self):
        async def endpoint(request):
            async with parse_upload_form(request, limits=UploadFormLimits(max_parts=1, max_fields=1)):
                return JSONResponse({"ok": True})

        app = Starlette(routes=[Route("/intake", endpoint, methods=["POST"])])
        with TestClient(app) as client:
            response = client.post(
                "/intake",
                content=b"address=Anywhere&photoName=Example",
                headers={"content-type": "application/x-www-form-urlencoded"},
            )
        self.assertEqual(response.status_code, 413)

    def test_urlencoded_payload_error_stays_a_safe_domain_validation(self):
        async def endpoint(request):
            async with parse_upload_form(request) as form:
                with self.assertRaisesRegex(ValueError, "Invalid payload JSON"):
                    parse_single_metadata_payload(form)
            return JSONResponse({"ok": True})

        app = Starlette(routes=[Route("/intake", endpoint, methods=["POST"])])
        with TestClient(app) as client:
            response = client.post(
                "/intake",
                content="payload=%7B",
                headers={"content-type": "application/x-www-form-urlencoded"},
            )
        self.assertEqual(response.status_code, 200)


class _ShortWriter:
    def __init__(self):
        self.contents = bytearray()
        self.write_sizes = []

    def write(self, chunk):
        count = min(1, len(chunk))
        self.contents.extend(chunk[:count])
        self.write_sizes.append(count)
        return count


if __name__ == "__main__":
    unittest.main()
