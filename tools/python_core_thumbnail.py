# SPDX-License-Identifier: GPL-2.0-or-later
"""Generate first-frame PNG previews from verified attachment bytes."""

import io
import subprocess
import sys
from pathlib import Path

MAX_PIXELS = 16_000_000
MAX_SIZE = 800
MAX_PNG = 4 * 1024 * 1024
RASTERS = ("AVIF", "BMP", "GIF", "JPEG", "PNG", "WEBP")


def restrict_image_math():
    """Keep the unused ImageMath API and native backend out of isolated renderers."""
    for name in ("PIL.ImageMath", "PIL._imagingmath"):
        if name in sys.modules and sys.modules[name] is not None:
            raise RuntimeError("Unexpected ImageMath import")
        sys.modules[name] = None


def thumbnail_size(requested, default=100):
    if requested > 0:
        return min(MAX_SIZE, (requested + 49) // 50 * 50)
    return min(MAX_SIZE, default) if default > 0 else 100


def thumbnail_png(data, size, kind):
    """Run only inside a resource-limited renderer. No stored filenames reach a decoder."""
    from PIL import Image, ImageOps

    if not 1 <= size <= MAX_SIZE:
        raise ValueError("Invalid thumbnail size")
    if kind == "pdf":
        if not data.startswith((b"%PDF-", b"\xef\xbb\xbf%PDF-")):
            return None
        result = subprocess.run(
            ["/usr/bin/pdftoppm", "-f", "1", "-l", "1", "-singlefile", "-scale-to", str(size), "-png", "-"],
            input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5, cwd="/", env={"LC_ALL": "C"},
        )
        if result.returncode or len(result.stdout) > MAX_PNG:
            return None
        data = result.stdout
    elif kind != "image":
        return None
    try:
        with Image.open(io.BytesIO(data), formats=RASTERS) as source:
            if source.width * source.height > MAX_PIXELS:
                return None
            image = ImageOps.exif_transpose(source)
            image.thumbnail((size, size), Image.Resampling.LANCZOS)
            # Strip metadata and convert modes that PNG cannot encode, such as CMYK.
            image = image.convert("RGBA")
            image.info.clear()
            out = io.BytesIO()
            image.save(out, "PNG")
            return out.getvalue()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return None


def render_thumbnail(data, size, kind):
    """Keep untrusted image decoding out of the HTTP process."""
    try:
        result = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).resolve()), str(size), kind],
            input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=12,
        )
    except subprocess.SubprocessError as error:
        raise ValueError("Thumbnail conversion unavailable") from error
    if len(result.stdout) > MAX_PNG:
        raise ValueError("Excessive thumbnail output")
    return result.stdout


if __name__ == "__main__":
    import resource

    restrict_image_math()

    resource.setrlimit(resource.RLIMIT_CPU, (8, 8))
    resource.setrlimit(resource.RLIMIT_AS, (1536 << 20, 1536 << 20))
    png = thumbnail_png(sys.stdin.buffer.read(), int(sys.argv[1]), sys.argv[2])
    if png:
        sys.stdout.buffer.write(png)
