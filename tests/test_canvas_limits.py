"""Regression coverage for guarded Metadata and Border canvas allocations."""

from __future__ import annotations

import io
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from PIL import Image, ImageOps

from processing_scripts.canvas_limits import (
    CANVAS_LIMIT_ERROR,
    CanvasLimitError,
    CanvasLimits,
    checked_size,
)
from processing_scripts.helpers import create_simple_border
from processing_scripts.image_transformer import process_prepared_image
from processing_scripts.metadata_renderers import MetadataRenderOptions, card_layout
from services.job_errors import SAFE_JOB_ERROR, job_error_message


def png_bytes(size=(10, 10)) -> bytes:
    image = Image.new("RGB", size, (31, 72, 114))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class ProhibitedAllocation(AssertionError):
    pass


def allocation_spy(limits):
    original_new = Image.new
    observed = []

    def guarded_new(mode, size, *args, **kwargs):
        width, height = size
        if (
            width <= 0 or height <= 0 or width > limits.max_edge
            or height > limits.max_edge or width * height > limits.max_pixels
        ):
            raise ProhibitedAllocation(size)
        observed.append(size)
        return original_new(mode, size, *args, **kwargs)

    return guarded_new, observed


class CanvasLimitsTests(unittest.TestCase):
    def test_checked_size_accepts_exact_boundary_and_rejects_edge_or_area_overflow(self):
        limits = CanvasLimits(max_edge=20, max_pixels=400)
        self.assertEqual(checked_size(20, 20, limits), (20, 20))
        self.assertEqual(checked_size(10, 40, CanvasLimits(40, 400)), (10, 40))
        for size in ((21, 10), (20, 21), (21, 20)):
            with self.subTest(size=size), self.assertRaises(CanvasLimitError) as rejected:
                checked_size(*size, limits)
            self.assertEqual(str(rejected.exception), CANVAS_LIMIT_ERROR)
        with self.assertRaises(ValueError):
            checked_size(0, 1, limits)

    def test_environment_limits_are_configurable(self):
        with patch.dict(os.environ, {
            "TOOLKIT_MAX_CANVAS_EDGE": "1000",
            "TOOLKIT_MAX_CANVAS_PIXELS": "654321",
        }):
            self.assertEqual(checked_size(1000, 1), (1000, 1))
            with self.assertRaises(CanvasLimitError):
                checked_size(1001, 1)
            with self.assertRaises(CanvasLimitError):
                checked_size(810, 810)

    def test_large_camera_card_geometry_fits_default_budgets_without_allocating(self):
        limits = CanvasLimits()
        source = (8_000, 7_000)
        frame = card_layout(source)[0]
        self.assertEqual(checked_size(*source, limits), source)
        self.assertEqual(checked_size(*frame, limits), frame)

    def test_border_checks_first_expansion_before_imageops_expand(self):
        source = Image.new("RGB", (16, 12), "red")
        with patch("processing_scripts.canvas_limits.get_canvas_limits", return_value=CanvasLimits(20, 400)), \
             patch.object(ImageOps, "expand", wraps=ImageOps.expand) as expand:
            with self.assertRaises(CanvasLimitError):
                create_simple_border(source, (4, 5), 100)
        expand.assert_not_called()

    def test_border_checks_second_expansion_before_imageops_expand(self):
        source = Image.new("RGB", (16, 12), "red")
        original_expand = ImageOps.expand
        calls = []

        def fail_on_second_expand(image, *args, **kwargs):
            calls.append(image.size)
            if len(calls) > 1:
                raise ProhibitedAllocation(image.size)
            return original_expand(image, *args, **kwargs)

        with patch("processing_scripts.canvas_limits.get_canvas_limits", return_value=CanvasLimits(2048, 4_000_000)), \
             patch.object(ImageOps, "expand", side_effect=fail_on_second_expand):
            with self.assertRaises(CanvasLimitError):
                create_simple_border(source, (1, 100_000), 29)
        self.assertEqual(calls, [])

    def test_border_supported_geometry_stays_unchanged(self):
        source = Image.new("RGB", (41, 33), "red")
        with patch("processing_scripts.canvas_limits.get_canvas_limits", return_value=CanvasLimits(2048, 4_000_000)):
            self.assertEqual(create_simple_border(source, (4, 5), 29).size, (49, 61))


class MetadataCanvasTests(unittest.TestCase):
    def test_original_composition_is_rejected_before_header_or_frame_allocation(self):
        photo = Image.new("RGB", (100, 100), "red")
        options = MetadataRenderOptions(style="original", show_color_strip=False)
        limits = CanvasLimits(100, 10_500)
        spy, observed = allocation_spy(limits)
        with patch("processing_scripts.canvas_limits.get_canvas_limits", return_value=limits), \
             patch("PIL.Image.new", side_effect=spy):
            with self.assertRaises(CanvasLimitError):
                process_prepared_image(photo, {}, None, used_for_print=False, render_options=options)
        self.assertEqual(observed, [])

    def test_card_and_film_native_frames_are_rejected_before_allocation(self):
        photo = Image.new("RGB", (10, 10), "red")
        for style in ("card", "film"):
            limits = CanvasLimits(11, 1_000)
            spy, observed = allocation_spy(limits)
            options = MetadataRenderOptions(style=style, show_color_strip=False)
            with self.subTest(style=style), \
                 patch("processing_scripts.canvas_limits.get_canvas_limits", return_value=limits), \
                 patch("PIL.Image.new", side_effect=spy):
                with self.assertRaises(CanvasLimitError):
                    process_prepared_image(photo, {}, None, used_for_print=False, render_options=options)
            self.assertEqual(observed, [])

    def test_each_style_checks_ratio_expansion_before_render_allocation(self):
        photo = Image.new("RGB", (10, 10), "red")
        for style in ("original", "card", "overlay", "film"):
            limits = CanvasLimits(2_000, 1_000)
            spy, observed = allocation_spy(limits)
            options = MetadataRenderOptions(style=style, show_color_strip=False)
            with self.subTest(style=style), \
                 patch("processing_scripts.canvas_limits.get_canvas_limits", return_value=limits), \
                 patch("PIL.Image.new", side_effect=spy):
                with self.assertRaises(CanvasLimitError):
                    process_prepared_image(
                        photo, {}, None, used_for_print=(style == "original"),
                        print_aspect_ratio=(1_000, 1), render_options=options,
                    )
            self.assertEqual(observed, [])

    def test_bounded_previews_do_not_allocate_full_ratio_canvas(self):
        photo = Image.new("RGB", (10, 10), "red")
        limits = CanvasLimits(32, 1_000)
        for style in ("original", "overlay"):
            spy, observed = allocation_spy(limits)
            options = MetadataRenderOptions(style=style, show_color_strip=False)
            with self.subTest(style=style), \
                 patch("processing_scripts.canvas_limits.get_canvas_limits", return_value=limits), \
                 patch("PIL.Image.new", side_effect=spy):
                result = process_prepared_image(
                    photo, {}, None, used_for_print=(style == "original"),
                    print_aspect_ratio=(1_000, 1), render_options=options,
                    max_preview_dimension=32,
                )
            self.assertLessEqual(max(result.size), 32)
            self.assertLessEqual(result.width * result.height, 1_000)
            self.assertTrue(observed)
            self.assertTrue(all(max(size) <= 32 and size[0] * size[1] <= 1_000 for size in observed))

    def test_queued_canvas_rejection_is_safe_on_status_reread(self):
        with tempfile.TemporaryDirectory(prefix="canvas-limit-tests-") as temporary:
            root = Path(temporary)
            from application import create_app

            app = create_app({
                "TESTING": True,
                "TOOLKIT_JOB_STORE": str(root / "jobs"),
                "TOOLKIT_UPLOAD_ROOT": str(root / "uploads" / "jobs"),
                "TOOLKIT_PREVIEW_ROOT": str(root / "previews"),
                "TOOLKIT_JOB_WORKERS": 1,
            }, serves_requests=False)
            runtime = app.extensions["image_transformer"]
            client = app.test_client()
            image_bytes = png_bytes()
            try:
                limits = CanvasLimits(10, 100)
                # Keep Pillow's one-time plugin tables outside the allocation spy.
                Image.init()
                spy, observed = allocation_spy(limits)
                with patch("processing_scripts.canvas_limits.get_canvas_limits", return_value=limits), \
                     patch("PIL.Image.new", side_effect=spy):
                    response = client.post("/process-image", data={
                        "image": (io.BytesIO(image_bytes), "synthetic.png"),
                        "latitude": "0",
                        "longitude": "0",
                        "overlayStyle": "film",
                        "showColorStrip": "false",
                    }, content_type="multipart/form-data")
                    self.assertEqual(response.status_code, 202, response.get_json())
                    job_id = response.get_json()["id"]
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline:
                        saved = runtime.job_store.load_job(job_id)
                        if saved and saved["status"] in {"succeeded", "failed"}:
                            break
                        time.sleep(0.01)
                    self.assertEqual(saved["status"], "failed")
                    self.assertEqual(saved["error"], CANVAS_LIMIT_ERROR)
                    reread = client.get(response.get_json()["status_url"])
                    self.assertEqual(reread.status_code, 200)
                    self.assertEqual(reread.get_json()["error"], CANVAS_LIMIT_ERROR)
                    self.assertEqual(observed, [])
                self.assertEqual(job_error_message(CANVAS_LIMIT_ERROR), CANVAS_LIMIT_ERROR)
                self.assertEqual(job_error_message("unexpected private failure"), SAFE_JOB_ERROR)
            finally:
                runtime.close()

    def test_color_strip_is_checked_before_local_display_allocation(self):
        from processing_scripts.color_palette import Color, Palette

        photo = Image.new("RGB", (100, 1), "red")
        palette = Palette([Color((index * 30, 20, 40), 1 / 7) for index in range(7)])
        options = MetadataRenderOptions(style="original", show_color_strip=True)
        limits = CanvasLimits(100, 500)
        spy, observed = allocation_spy(limits)
        with patch("processing_scripts.canvas_limits.get_canvas_limits", return_value=limits), \
             patch("PIL.Image.new", side_effect=spy):
            with self.assertRaises(CanvasLimitError):
                process_prepared_image(photo, {}, palette, used_for_print=False, render_options=options)
        self.assertEqual(observed, [])

    def test_equivalent_reduced_ratios_keep_the_same_native_output_size(self):
        photo = Image.new("RGB", (24, 18), "red")
        for style in ("original", "card", "overlay", "film"):
            options = MetadataRenderOptions(style=style, show_color_strip=False)
            with self.subTest(style=style):
                first = process_prepared_image(
                    photo, {}, None, print_aspect_ratio=(4, 5), render_options=options
                )
                reduced = process_prepared_image(
                    photo, {}, None, print_aspect_ratio=(8, 10), render_options=options
                )
                self.assertEqual(first.size, reduced.size)


if __name__ == "__main__":
    unittest.main()
