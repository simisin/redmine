# SPDX-License-Identifier: GPL-2.0-or-later
"""Measure the code and explicit gem search paths of one supervised Puma boot."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess

_MAX_ENTRIES = 100_000
_MAX_BYTES = 2 * 1024**3
_MAX_DEPTH = 64
_FILES = ("Gemfile", "Gemfile.lock", "config.ru")
_TREES = ("app", "config", "lib", "plugins", "vendor")


def _protected(info: os.stat_result) -> None:
    if info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError("Puma release requires administrator-owned, protected paths")


def _identity(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


class _Inventory:
    def __init__(self, protected: bool):
        if type(protected) is not bool:
            raise ValueError("Invalid Puma release protection setting")
        self.protected = protected
        self.digest = hashlib.sha256(b"redmine-puma-release-v1\0")
        self.entries = 0
        self.size = 0

    def field(self, value: bytes) -> None:
        self.digest.update(len(value).to_bytes(8, "big"))
        self.digest.update(value)

    def add(self, role: str, path: Path, *, directory: bool) -> None:
        if not path.is_absolute() or path.resolve(strict=True) != path:
            raise ValueError("Expected a canonical release path")
        if self.protected:
            for ancestor in path.parents:
                _protected(ancestor.lstat())
        self._reserve_entry()
        self.field(role.encode("ascii"))
        self._visit(os.fsencode(path), None, directory, 0)

    def _reserve_entry(self) -> None:
        # Include siblings awaiting traversal in every ancestor directory.
        self.entries += 1
        if self.entries > _MAX_ENTRIES:
            raise ValueError("Puma release tree exceeds limits")

    def _visit(self, name: bytes, parent: int | None, directory: bool, depth: int) -> None:
        if depth > _MAX_DEPTH:
            raise ValueError("Puma release tree exceeds limits")
        before = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if self.protected:
            _protected(before)
        if not (stat.S_ISDIR if directory else stat.S_ISREG)(before.st_mode):
            raise ValueError("Unsupported Puma release entry")
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(name, flags | (os.O_DIRECTORY if directory else 0), dir_fd=parent)
        try:
            if _identity(os.fstat(fd)) != _identity(before):
                raise ValueError("Puma release entry changed while opening")
            self.field(name)
            self.field(before.st_mode.to_bytes(4, "big"))
            if directory:
                children = []
                with os.scandir(fd) as entries:
                    for entry in entries:
                        self._reserve_entry()
                        children.append((os.fsencode(entry.name),
                                         entry.is_dir(follow_symlinks=False)))
                self.field(len(children).to_bytes(8, "big"))
                for child, is_dir in sorted(children):
                    self._visit(child, fd, is_dir, depth + 1)
            else:
                self.size += before.st_size
                if self.size > _MAX_BYTES:
                    raise ValueError("Puma release bytes exceed limit")
                self.field(before.st_size.to_bytes(8, "big"))
                remaining = before.st_size
                while remaining:
                    data = os.read(fd, min(remaining, 128 * 1024))
                    if not data:
                        raise ValueError("Puma release file truncated")
                    self.digest.update(data)
                    remaining -= len(data)
            if (_identity(os.fstat(fd)) != _identity(before)
                    or _identity(os.stat(name, dir_fd=parent, follow_symlinks=False))
                    != _identity(before)):
                raise ValueError("Puma release changed during measurement")
        finally:
            os.close(fd)


def release_digest(*, root: Path, ruby: Path, bundle_path: Path | None = None,
                   gem_paths: tuple[Path, ...] = (), protected: bool = True) -> str:
    """Compute the expected digest during a trusted installation at its final paths."""
    if type(gem_paths) is not tuple:
        raise ValueError("Expected fixed gem search paths")
    if bundle_path is None and not gem_paths:
        raise ValueError("Explicit Puma dependencies are required")
    inventory = _Inventory(protected)
    inventory.add("ruby", ruby, directory=False)
    for file in _FILES:
        inventory.add("rails", root / file, directory=False)
    for tree in _TREES:
        inventory.add("rails", root / tree, directory=True)
    if bundle_path is not None:
        inventory.add("bundle", bundle_path, directory=True)
    for path in gem_paths:
        inventory.add("gem", path, directory=True)
    return inventory.digest.hexdigest()


@dataclass(frozen=True)
class ReleasePin:
    """A trusted input for one boot. Writable fixture pins cannot establish ownership."""

    sha256: str
    protected: bool = True

    def __post_init__(self):
        if (type(self.protected) is not bool or not isinstance(self.sha256, str)
                or not re.fullmatch("[0-9a-f]{64}", self.sha256)):
            raise ValueError("Invalid Puma release pin")

    def verify(self, *, root: Path, ruby: Path, bundle_path: Path | None = None,
               gem_paths: tuple[Path, ...] = ()) -> None:
        actual = release_digest(root=root, ruby=ruby, bundle_path=bundle_path,
                                gem_paths=gem_paths, protected=self.protected)
        if actual != self.sha256:
            raise ValueError("Puma release differs from the approved installation")

    def verify_child(self, child: subprocess.Popen, *, root: Path, ruby: Path,
                     bundle_path: Path | None = None, gem_paths: tuple[Path, ...] = ()) -> None:
        """Recheck the installation and bind the live Linux child to its interpreter."""
        self.verify(root=root, ruby=ruby, bundle_path=bundle_path, gem_paths=gem_paths)
        if child.poll() is not None:
            raise ValueError("Puma child exited")
        executable = Path("/proc") / str(child.pid) / "exe"
        if not executable.samefile(ruby) or child.poll() is not None:
            raise ValueError("Puma child is not running the approved interpreter")
