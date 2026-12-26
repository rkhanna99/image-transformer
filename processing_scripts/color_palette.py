"""Deterministic palette extraction shared by processing services and renderers."""

from dataclasses import dataclass
import os

import numpy as np
from PIL import Image, ImageOps
from sklearn.cluster import KMeans
from threadpoolctl import threadpool_limits


# sklearn and NumPy otherwise inherit the host's OpenMP/BLAS defaults, which
# can oversubscribe the preview worker (for example, 14 threads on a 4-core
# allocation). Keep this module's deterministic fits within the app's four
# numerical worker threads.
_NUMERIC_THREAD_LIMITER = threadpool_limits(limits=4)
_SAMPLE_EDGE = 256
_MAX_RESIZE_STRIP_PIXELS = 4 * 1024 * 1024
_MAX_ORIGINAL_RESIZE_WORK_PIXELS = 100_000_000


@dataclass(frozen=True)
class Color:
    """RGB color and normalized sample frequency used by the renderers."""

    rgb: tuple[int, int, int]
    freq: float


@dataclass
class Palette:
    """Ordered application palette shared by extraction and rendering."""

    colors: list[Color]

    @property
    def number_of_colors(self):
        return len(self.colors)


def _original_rgb_sample(image: Image.Image) -> Image.Image:
    """Build the fixed Original sample with the pre-Pillow-13 pass order."""
    intermediate_pixels = _SAMPLE_EDGE * image.height
    if image.width in (1, _SAMPLE_EDGE):
        return image.resize((_SAMPLE_EDGE, _SAMPLE_EDGE), reducing_gap=None)
    if intermediate_pixels <= _MAX_RESIZE_STRIP_PIXELS:
        with image.resize((_SAMPLE_EDGE, image.height), reducing_gap=None) as horizontal:
            return horizontal.resize((_SAMPLE_EDGE, _SAMPLE_EDGE), reducing_gap=None)
    if intermediate_pixels > _MAX_ORIGINAL_RESIZE_WORK_PIXELS:
        # Avoid excessive work for pathological source heights.
        return image.resize((_SAMPLE_EDGE, _SAMPLE_EDGE), reducing_gap=None)

    strip_width = max(1, _MAX_RESIZE_STRIP_PIXELS // image.height)
    result = Image.new("RGB", (_SAMPLE_EDGE, _SAMPLE_EDGE))
    for left in range(0, _SAMPLE_EDGE, strip_width):
        right = min(_SAMPLE_EDGE, left + strip_width)
        box = (
            left * image.width / _SAMPLE_EDGE,
            0,
            right * image.width / _SAMPLE_EDGE,
            image.height,
        )
        with image.resize(
            (right - left, image.height), box=box, reducing_gap=None
        ) as horizontal:
            with horizontal.resize(
                (right - left, _SAMPLE_EDGE), reducing_gap=None
            ) as vertical:
                result.paste(vertical, (left, 0))
    return result


def rgba_analysis_sample(image: Image.Image, max_edge: int = _SAMPLE_EDGE) -> Image.Image:
    """Return a bounded RGBA analysis sample with historical resize ordering.

    Pillow 13 changed separable resize ordering. Landscape samples use the
    legacy bounded thumbnail geometry with pre-reduction disabled. Portrait
    samples use horizontal-then-vertical passes. Both paths keep alpha
    premultiplied until the resize is complete. Already-small images are
    copied without resampling.
    """
    if max_edge < 1:
        raise ValueError("Sample edge must be a positive integer.")
    width, height = image.size
    if max(width, height) <= max_edge:
        return image.convert("RGBA")
    if image.mode == "RGBA":
        premultiplied = image.convert("RGBa")
    elif image.mode == "RGBa":
        premultiplied = image.copy()
    else:
        rgba = image.convert("RGBA")
        try:
            premultiplied = rgba.convert("RGBa")
        finally:
            rgba.close()
    try:
        if width >= height:
            premultiplied.thumbnail(
                (max_edge, max_edge), reducing_gap=None
            )
            reduced = premultiplied.copy()
        else:
            quotient, remainder = divmod(width * max_edge, height)
            target_width = max(1, quotient + (2 * remainder > height))
            target_height = max_edge
            if target_width * height > _MAX_RESIZE_STRIP_PIXELS:
                reduced = premultiplied.resize(
                    (target_width, target_height), reducing_gap=None
                )
            else:
                if premultiplied.width != target_width:
                    horizontal = premultiplied.resize(
                        (target_width, height), reducing_gap=None
                    )
                    premultiplied.close()
                    premultiplied = horizontal
                reduced = premultiplied.resize(
                    (target_width, target_height), reducing_gap=None
                )
    finally:
        premultiplied.close()
    try:
        return reduced.convert("RGBA")
    finally:
        reduced.close()


def extract_colors(image: str | os.PathLike, palette_size: int = 5) -> Palette:
    """Extract Original's palette from a local path using its legacy sample.

    Convert to RGB before stretching to the fixed 256-square sample. This
    intentionally keeps Original's alpha and aspect-ratio behavior separate
    from the dominant palette algorithm.
    """
    if not isinstance(image, (str, os.PathLike)):
        raise TypeError("Original palette extraction requires a local image path.")
    if isinstance(image, str) and "://" in image:
        raise ValueError("Original palette extraction does not accept URLs.")
    if type(palette_size) is not int or palette_size < 1:
        raise ValueError("Palette size must be a positive integer.")

    with Image.open(image) as source:
        with source.convert("RGB") as rgb:
            with _original_rgb_sample(rgb) as sample:
                pixels = np.asarray(sample).copy().reshape((256 * 256, -1))

    model = KMeans(
        n_clusters=palette_size,
        n_init="auto",
        init="k-means++",
        random_state=2024,
    )
    labels = model.fit_predict(pixels)
    centers = np.array(model.cluster_centers_, dtype=int)
    counts = np.bincount(labels)
    frequencies = counts / float(np.sum(counts))
    colors = [
        Color(tuple(int(channel) for channel in rgb), float(frequency))
        for rgb, frequency in zip(centers, frequencies)
    ]
    colors.sort(key=lambda color: color.freq, reverse=True)
    return Palette(colors)


def extract_dominant_palette(image, num_colors=7):
    """Group similar RGB shades and order them by sampled pixel frequency."""
    with ImageOps.exif_transpose(image) as oriented:
        with rgba_analysis_sample(oriented) as sample:
            pixels = np.asarray(sample).copy()
    # Hidden RGB values in transparent backgrounds must not count as colors.
    visible_pixels = pixels[pixels[:, :, 3] > 0, :3]

    if len(visible_pixels) == 0:
        raise ValueError('The image has no visible pixels.')

    palette_size = min(num_colors, len(np.unique(visible_pixels, axis=0)))
    # Keep the best fit across multiple deterministic initializations so a
    # distinct accent color is not merged while similar shades are split.
    model = KMeans(n_clusters=palette_size, n_init=10, random_state=2024)
    labels = model.fit_predict(visible_pixels)
    counts = np.bincount(labels, minlength=palette_size)
    centers = np.rint(model.cluster_centers_).astype(int)
    colors = [
        Color(tuple(int(channel) for channel in rgb), float(count / len(visible_pixels)))
        for rgb, count in zip(centers, counts)
        if count > 0
    ]
    return Palette(
        sorted(colors, key=lambda color: color.freq, reverse=True)
    )


def palette_color_samples(palette):
    """Return RGB/frequency pairs from an application palette."""
    samples = []
    for color in palette.colors:
        rgb = tuple(int(channel) for channel in color.rgb)
        samples.append((rgb, float(getattr(color, 'freq', 0.0))))
    return samples


