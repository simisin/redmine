# SPDX-License-Identifier: GPL-2.0-or-later
"""Launch the plugin-free production Rails peer for a Linux Python supervisor."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from typing import BinaryIO

from python_puma_release import ReleasePin

REFERENCE_JSON_ROUTES = ("trackers", "issue_priorities", "time_entry_activities", "document_categories")
REFERENCE_XML_ROUTES = (
    "issue_status_xml", "tracker_xml", "issue_priorities_xml",
    "time_entry_activities_xml", "document_categories_xml",
)

ROLE_ROUTES = ("roles_xml", "role_detail_xml", "roles_json", "role_detail_json")


def _complete_groups(names: set[str]) -> bool:
    remaining = names.copy()
    for group in (REFERENCE_JSON_ROUTES, REFERENCE_XML_ROUTES, ROLE_ROUTES):
        if remaining.issuperset(group):
            remaining.difference_update(group)
    return bool(names) and not remaining


def _path(path: Path, *, directory: bool = False) -> None:
    if (not path.is_absolute() or not re.fullmatch(r"/[a-zA-Z0-9_./+-]+", str(path))
            or path.resolve(strict=True) != path
            or not (path.is_dir() if directory else path.is_file())):
        raise ValueError("Expected a canonical deployment path")


def _check_bundle(root: Path, gemfile_sha256: str, lock_sha256: str) -> None:
    # The Gemfile reads this file and can evaluate ERB in adapter settings.
    config = root / "config/database.yml"
    _path(config)
    if b"<%" in config.read_bytes():
        raise ValueError("Dynamic database configuration is unsupported")
    for name, digest in (("Gemfile", gemfile_sha256), ("Gemfile.lock", lock_sha256)):
        path = root / name
        _path(path)
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("Puma bundle manifest changed")
    for name in ("Gemfile.local", "config/additional_environment.rb"):
        if os.path.lexists(root / name):
            raise ValueError("Local Rails overrides are not supported")
    plugins = root / "plugins"
    _path(plugins, directory=True)
    for entry in plugins.iterdir():
        if entry.name != "README" or not stat.S_ISREG(entry.lstat().st_mode):
            raise ValueError("A dedicated plugin-free Rails tree is required")


def launch_puma(*, root: Path, ruby: Path, database: Path, socket: Path,
                gemfile_sha256: str, lock_sha256: str, secret_key_base: str,
                output: BinaryIO, bundle_path: Path | None = None,
                gem_paths: tuple[Path, ...] = (),
                release_pin: ReleasePin | None = None,
                status_approval: tuple[str, bytes] | None = None,
                reference_tokens: dict[str, bytes] | None = None) -> subprocess.Popen[bytes]:
    """Return an owned child. The supervisor handles readiness, logs and shutdown."""
    if sys.platform != "linux" or os.geteuid() == 0:
        raise ValueError("An unprivileged Linux supervisor is required")
    _path(root, directory=True)
    _path(ruby)
    _path(database)
    _path(socket.parent, directory=True)
    if (not re.fullmatch(r"[a-zA-Z0-9_-]+[.]sock", socket.name)
            or len(os.fsencode(socket)) > 107 or os.path.lexists(socket)):
        raise ValueError("Expected an unused private Puma socket")
    for path in (socket.parent, database):
        info = path.stat()
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("Expected private supervisor-owned paths")
    if not re.fullmatch(r"[a-fA-F0-9]{128}", secret_key_base):
        raise ValueError("Supply a persistent 64-byte Rails secret in hex")
    _check_bundle(root, gemfile_sha256, lock_sha256)

    env = {
        "PATH": f"{ruby.parent}:/usr/bin:/bin",
        "HOME": "/nonexistent", "TMPDIR": str(socket.parent),
        "LANG": "C.UTF-8", "TZ": "UTC",
        "BUNDLE_IGNORE_CONFIG": "1", "BUNDLE_FROZEN": "true",
        "BUNDLE_GEMFILE": str(root / "Gemfile"),
        "RAILS_ENV": "production", "RACK_ENV": "production",
        "RAILS_LOG_TO_STDOUT": "1", "SECRET_KEY_BASE": secret_key_base,
        "DATABASE_URL": f"sqlite3:{database}",
    }
    if bundle_path is not None:
        _path(bundle_path, directory=True)
        env["BUNDLE_PATH"] = str(bundle_path)
    if gem_paths:
        for directory in gem_paths:
            _path(directory, directory=True)
        env["GEM_PATH"] = os.pathsep.join(map(str, gem_paths))

    if status_approval is not None:
        host, token = status_approval
        if (type(release_pin) is not ReleasePin or not release_pin.protected
                or not re.fullmatch(r"[a-z0-9.-]+(?::[0-9]{1,5})?", host)
                or not re.fullmatch(rb"[a-zA-Z0-9_-]{64}", token)):
            raise ValueError("A protected release and private status credentials are required")
        env.update({
            "REDMINE_PYTHON_FRONT_ISSUE_STATUS_OWNER": "1",
            "REDMINE_PYTHON_FRONT_ISSUE_STATUS_OWNER_TOKEN": token.decode("ascii"),
            "REDMINE_PYTHON_FRONT_ISSUE_STATUS_PUBLIC_HOST": host,
        })
    if reference_tokens is not None:
        if (status_approval is None or type(reference_tokens) is not dict
                or not _complete_groups(set(reference_tokens))
                or not all(type(value) is bytes and re.fullmatch(rb"[a-zA-Z0-9_-]{64}", value)
                           for value in reference_tokens.values())
                or len({token, *reference_tokens.values()}) != 1 + len(reference_tokens)):
            raise ValueError("Expected distinct private reference credentials")
        for route in reference_tokens:
            # The Python tracker XML reader uses the singular form.
            setting = "TRACKERS_XML" if route == "tracker_xml" else route.upper()
            prefix = f"REDMINE_PYTHON_FRONT_{setting}"
            env[f"{prefix}_OWNER"] = "1"
            env[f"{prefix}_OWNER_TOKEN"] = reference_tokens[route].decode("ascii")
            env[f"{prefix}_PUBLIC_HOST"] = host
    if release_pin is not None:
        release_pin.verify(root=root, ruby=ruby, bundle_path=bundle_path, gem_paths=gem_paths)

    # Load Puma using this interpreter and its frozen bundle without a PATH
    # search for a separate executable or a user-supplied Puma config file.
    return subprocess.Popen(
        [str(ruby), "-rbundler/setup", "-e", 'load Gem.bin_path("puma", "puma")',
         "--", "--no-config", "-w", "0", "-e", "production",
         # Puma otherwise resets the process umask while binding.
         "-b", f"unix://{socket}?umask=0177"],
        cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=output,
        stderr=subprocess.STDOUT, close_fds=True, start_new_session=True, umask=0o077,
    )
