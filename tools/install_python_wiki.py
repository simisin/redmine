# SPDX-License-Identifier: GPL-2.0-or-later
"""Install the pinned Wiki renderer and check its image capabilities."""

import re
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

REQUIREMENTS = Path(__file__).resolve().parents[1] / "requirements-python-wiki.txt"


def pillow_pin():
    """Require a single stable release containing the upstream ImageMath fix."""
    lines = [line.partition("#")[0].strip().lower() for line in REQUIREMENTS.read_text().splitlines()]
    pins = [line for line in lines if re.match(r"pillow\b", line)]
    match = re.fullmatch(r"pillow==([0-9]+\.[0-9]+\.[0-9]+)", pins[0]) if len(pins) == 1 else None
    if not match or tuple(map(int, match[1].split("."))) < (13, 1, 0):
        raise ValueError("Pin one stable Pillow release at or above 13.1.0")
    return match[1]


def check_pillow(expected):
    if version("Pillow") != expected:
        raise ValueError("Installed Pillow does not match the renderer pin")
    from PIL import features

    for feature in ("avif", "webp", "freetype2", "raqm"):
        if not features.check(feature):
            raise ValueError(f"Pillow is missing {feature} support")


def main():
    if sys.prefix == sys.base_prefix or sys.platform != "linux":
        raise SystemExit("Use a dedicated Linux virtual environment")
    expected = pillow_pin()
    subprocess.run([sys.executable, "-m", "pip", "install", "-r", str(REQUIREMENTS)], check=True)
    check_pillow(expected)


if __name__ == "__main__":
    main()
