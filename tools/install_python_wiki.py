# SPDX-License-Identifier: GPL-2.0-or-later
"""Install the Linux Wiki renderer with the upstream ImageMath fix on Pillow 13.0.0."""

import hashlib
import subprocess
import sys
import tarfile
import tempfile
from importlib.metadata import version
from pathlib import Path
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

REQUIREMENTS = Path(__file__).resolve().parents[1] / "requirements-python-wiki.txt"
BACKPORT = "13.0.0+redmine.f1d7ae1"
SOURCE = ("https://files.pythonhosted.org/packages/ce/a4/"
          "9cc30690a394a8305e8be4c9036aa16d0dfddadd09079860b582f562496d/pillow-13.0.0.tar.gz")
SOURCE_HASH = "cdcd1ba258178f7356d74170c9a81ba4eab6a5d55748bc402a5a2a6fe6be3510"
FIX = ("https://raw.githubusercontent.com/python-pillow/Pillow/"
       "f1d7ae17507a9131ee5f7599dd045a6ef4d40e08/src/_imagingmath.c")
FIX_HASH = "f0a2b2b6be3127f25d3e03abcbfc6d0fe91832d81a6ca02a19d71e7c19e00d2a"
PATCHED_HASH = "d697d3af7939a965bd9d1d8778b4e5a65d9393cbaa9b74f8146e1f6a3de7d1dc"


def _retry_delay(error, delay):
    if isinstance(error, HTTPError):
        if error.code not in (502, 503, 504):
            return None
        # Do not retry ahead of a server deadline we cannot honor.
        waits = [v for k, v in (error.headers or {}).items() if k.lower() == "retry-after"]
        if len(waits) > 1:
            return None
        if waits:
            value = waits[0].strip()
            if not (1 <= len(value) <= 2 and value.isascii() and value.isdecimal()):
                return None
            delay = max(delay, int(value))
            if delay > 30:
                return None
    elif isinstance(error, URLError) and not isinstance(error.reason, (TimeoutError, ConnectionResetError)):
        return None
    return delay


def verified(url, digest, limit):
    for wait in (1, 2, None):
        try:
            with urlopen(url, timeout=60) as response:
                data = response.read(limit + 1)
            break
        except (URLError, TimeoutError, ConnectionResetError) as error:
            if isinstance(error, HTTPError):
                error.close()
            if wait is None:
                raise
            delay = _retry_delay(error, wait)
            if delay is None:
                raise
            print(f"Temporary download failure for {url}. Retrying in {delay}s.", file=sys.stderr)
            sleep(delay)
    if len(data) > limit or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"Unexpected contents from {url}")
    return data


def backport(directory):
    archive = directory / "pillow.tar.gz"
    archive.write_bytes(verified(SOURCE, SOURCE_HASH, 80 << 20))
    with tarfile.open(archive) as tar:
        tar.extractall(directory, filter="data")
    root = directory / "pillow-13.0.0"
    source = root / "src/_imagingmath.c"
    original = source.read_bytes()
    upstream = verified(FIX, FIX_HASH, 16 << 10)
    # Take only the division and modulo definitions from upstream PR 10641.
    end = b"static int\npowi"
    definitions = upstream[upstream.index(b"/* Handle potential overflow"):upstream.index(end)]
    patched = original[:original.index(b"#define DIV_I")] + definitions + original[original.index(end):]
    if hashlib.sha256(patched).hexdigest() != PATCHED_HASH:
        raise ValueError("Unexpected ImageMath backport")
    source.write_bytes(patched)
    version = root / "src/PIL/_version.py"
    version.write_text(version.read_text().replace('"13.0.0"', f'"{BACKPORT}"'))
    return root


def main():
    if sys.prefix == sys.base_prefix or sys.platform != "linux":
        raise SystemExit("Use a dedicated Linux virtual environment")
    pip = [sys.executable, "-m", "pip", "install"]
    pins = [line.partition("#")[0].replace(" ", "").lower() for line in REQUIREMENTS.read_text().splitlines()]
    needs_patch = "pillow==13.0.0" in pins
    if needs_patch:
        with tempfile.TemporaryDirectory() as tmp:
            source = backport(Path(tmp))
            subprocess.run([*pip, "--no-cache-dir", "--force-reinstall", "--no-deps",
                            "-C", "avif=enable", "-C", "webp=enable", "-C", "freetype=enable",
                            "-C", "raqm=enable", str(source)], check=True)
    subprocess.run([*pip, "-r", str(REQUIREMENTS)], check=True)
    installed = version("Pillow")
    if (needs_patch or installed.partition("+")[0] == "13.0.0") and installed != BACKPORT:
        raise SystemExit("Missing Pillow backport")


if __name__ == "__main__":
    main()
