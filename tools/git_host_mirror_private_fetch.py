#!/usr/bin/python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Bootstrap one private mirror fetch from a trusted source-only installation."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import stat
import sys
import types
from pathlib import Path


SOURCES = (
    "git_host_mirror_private_fetch.py",
    "git_host_mirror_fetch.py",
    "git_host_mirror_update.py",
    "git_host_sync_worker.py",
    "git_host_mirror_credential_helper.py",
)


class BootstrapError(Exception):
    """A bounded refusal before any project module or credential is read."""


def _trusted(path: Path, *, regular: bool = False) -> None:
    if not path.is_absolute() or ".." in path.parts:
        raise BootstrapError("source_unavailable")
    for component in reversed((path, *path.parents)):
        try:
            info = component.lstat()
        except OSError as exc:
            raise BootstrapError("source_unavailable") from exc
        needed = stat.S_ISREG(info.st_mode) if component == path and regular else stat.S_ISDIR(info.st_mode)
        if info.st_uid != 0 or info.st_mode & 0o022 or not needed:
            raise BootstrapError("source_unavailable")
        if component == path and regular and info.st_nlink != 1:
            raise BootstrapError("source_unavailable")


def _trusted_python() -> None:
    if sys.flags.isolated != 1 or sys.flags.no_site != 1 or sys.flags.ignore_environment != 1:
        raise BootstrapError("runtime_unavailable")
    interpreter = Path("/usr/bin/python3")
    try:
        actual = interpreter.resolve(strict=True)
        link = interpreter.lstat()
    except (OSError, RuntimeError) as exc:
        raise BootstrapError("runtime_unavailable") from exc
    if (
        Path(sys.executable) != interpreter or actual.parent != interpreter.parent
        or link.st_uid != 0
        or (not stat.S_ISLNK(link.st_mode) and not stat.S_ISREG(link.st_mode))
        or (stat.S_ISREG(link.st_mode) and link.st_mode & 0o022)
    ):
        raise BootstrapError("runtime_unavailable")
    _trusted(actual, regular=True)
    for entry in sys.path:
        path = Path(entry)
        if not entry or not path.is_absolute() or ".." in path.parts:
            raise BootstrapError("runtime_unavailable")
        if path.exists():
            _trusted(path, regular=path.is_file())
        else:
            _trusted(path.parent)


def _source_only(tools: Path) -> None:
    """Refuse cached code before Python imports any project module."""
    def refuse_walk_error(_error: OSError) -> None:
        raise BootstrapError("source_unavailable")

    for base, dirs, files in os.walk(tools, followlinks=False, onerror=refuse_walk_error):
        if "__pycache__" in dirs or any(name.endswith(".pyc") for name in files):
            raise BootstrapError("bytecode_unavailable")
        if any(name == "__init__.py" for name in files) and Path(base) == tools:
            raise BootstrapError("source_unavailable")


def _checked_sources(script: Path) -> tuple[Path, dict[str, Path]]:
    if not script.is_absolute() or ".." in script.parts or script.name != SOURCES[0]:
        raise BootstrapError("source_unavailable")
    tools = script.parent
    _trusted(tools)
    expected = {name: tools / name for name in SOURCES}
    if script != expected[SOURCES[0]]:
        raise BootstrapError("source_unavailable")
    for path in expected.values():
        _trusted(path, regular=True)
    _source_only(tools)
    return tools, expected


def _load_verified_fetch(tools: Path, expected: dict[str, Path]):
    if "tools" in sys.modules or any(name.startswith("tools.") for name in sys.modules):
        raise BootstrapError("module_unavailable")
    package = types.ModuleType("tools")
    package.__path__ = [str(tools)]
    package.__package__ = "tools"
    package.__spec__ = importlib.machinery.ModuleSpec("tools", loader=None, is_package=True)
    package.__spec__.submodule_search_locations = [str(tools)]
    sys.modules["tools"] = package
    name = "tools.git_host_mirror_fetch"
    spec = importlib.util.spec_from_file_location(name, expected["git_host_mirror_fetch.py"])
    if spec is None or spec.loader is None:
        raise BootstrapError("module_unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    if package.__path__ != [str(tools)] or list(package.__spec__.submodule_search_locations) != [str(tools)]:
        raise BootstrapError("module_unavailable")
    for filename in SOURCES[1:]:
        loaded = sys.modules.get("tools." + filename.removesuffix(".py"))
        if (
            loaded is None
            or getattr(loaded, "__file__", None) != str(expected[filename])
            or getattr(getattr(loaded, "__spec__", None), "origin", None) != str(expected[filename])
        ):
            raise BootstrapError("module_unavailable")
    return module


def main() -> int:
    try:
        _trusted_python()
        script = Path(__file__)
        tools, expected = _checked_sources(script)
        sys.dont_write_bytecode = True
        fetch = _load_verified_fetch(tools, expected)
    except Exception as exc:
        code = str(exc) if isinstance(exc, BootstrapError) else "module_unavailable"
        print(f"Private mirror fetch refused: {code}", file=sys.stderr)
        return 2
    return fetch.main(private_bootstrap=True)


if __name__ == "__main__":
    raise SystemExit(main())
