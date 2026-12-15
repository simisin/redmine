#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Publish one root-authorized, short-lived application reconciliation ticket."""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path


TICKET_DIRECTORY = Path("/etc/redmine/git-host-push-head-apply/reconciliation-tickets")
UUID4 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
OPERATOR = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,63}\Z")
REASONS = {
    "preimport_retryable": ("retry_after_transient", 3),
    "reconciliation_expired": ("retry_after_expired_window", None),
}
MAX_ID = 2**63 - 1


class TicketError(ValueError):
    """A ticket cannot be trusted or published."""


def _uuid(value: str) -> bool:
    return type(value) is str and UUID4.fullmatch(value) is not None


def _trusted_directory(path: Path) -> int:
    if not path.is_absolute() or ".." in path.parts:
        raise TicketError("directory_untrusted")
    for part in (path, *path.parents):
        info = part.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0
                or info.st_mode & 0o022 or part.is_symlink()):
            raise TicketError("directory_untrusted")
    info = path.stat()
    if stat.S_IMODE(info.st_mode) != 0o755 or info.st_gid != 0:
        raise TicketError("directory_untrusted")
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    held = os.fstat(descriptor)
    if (held.st_dev, held.st_ino, held.st_uid, held.st_gid,
            stat.S_IMODE(held.st_mode)) != (
            info.st_dev, info.st_ino, 0, 0, 0o755):
        os.close(descriptor)
        raise TicketError("directory_untrusted")
    return descriptor


def publish_ticket(
    application_id: int, run_id: str, target_digest: str, last_error_code: str,
    attempt_count: int, fresh_audit_run_id: str, operator_id: str, *,
    directory: Path = TICKET_DIRECTORY, ticket_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    if os.geteuid() != 0:
        raise TicketError("root_required")
    if (type(application_id) is not int or not 0 < application_id <= MAX_ID
            or not _uuid(run_id) or not _uuid(fresh_audit_run_id)
            or run_id == fresh_audit_run_id or type(target_digest) is not str
            or SHA256.fullmatch(target_digest) is None
            or last_error_code not in REASONS
            or type(attempt_count) is not int or not 0 < attempt_count <= 3
            or (REASONS[last_error_code][1] is not None
                and attempt_count != REASONS[last_error_code][1])
            or type(operator_id) is not str or OPERATOR.fullmatch(operator_id) is None):
        raise TicketError("ticket_invalid")
    identifier = ticket_id or str(uuid.uuid4())
    if not _uuid(identifier):
        raise TicketError("ticket_invalid")
    instant = now or datetime.now(timezone.utc)
    if instant.tzinfo is None:
        raise TicketError("ticket_invalid")
    instant = instant.astimezone(timezone.utc).replace(microsecond=0)
    payload: dict[str, object] = {
        "version": 1, "ticket_id": identifier, "application_id": application_id,
        "run_id": run_id, "target_digest": target_digest, "status": "blocked",
        "last_error_code": last_error_code, "attempt_count": attempt_count,
        "fresh_audit_run_id": fresh_audit_run_id,
        "reason": REASONS[last_error_code][0], "operator_id": operator_id,
        "issued_at": instant.isoformat().replace("+00:00", "Z"),
        "expires_at": (instant + timedelta(seconds=120)).isoformat().replace("+00:00", "Z"),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    if len(raw) > 2048:
        raise TicketError("ticket_invalid")
    directory_fd = _trusted_directory(directory)
    temp_name = f".{identifier}.{uuid.uuid4().hex}.tmp"
    final_name = f"{identifier}.json"
    temp_fd = -1
    try:
        temp_fd = os.open(temp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                          os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=directory_fd)
        if os.write(temp_fd, raw) != len(raw):
            raise TicketError("ticket_unavailable")
        os.fsync(temp_fd)
        os.fchown(temp_fd, 0, 0)
        os.fchmod(temp_fd, 0o644)
        os.fsync(temp_fd)
        os.close(temp_fd)
        temp_fd = -1
        os.link(temp_name, final_name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd,
                follow_symlinks=False)
        os.unlink(temp_name, dir_fd=directory_fd)
        os.fsync(directory_fd)
        final = os.stat(final_name, dir_fd=directory_fd, follow_symlinks=False)
        if (not stat.S_ISREG(final.st_mode) or final.st_uid != 0 or final.st_gid != 0
                or final.st_nlink != 1
                or stat.S_IMODE(final.st_mode) != 0o644 or final.st_size != len(raw)):
            raise TicketError("ticket_unavailable")
        return payload
    except (OSError, ValueError) as exc:
        raise TicketError("ticket_unavailable") from exc
    finally:
        if temp_fd >= 0:
            os.close(temp_fd)
        try:
            os.unlink(temp_name, dir_fd=directory_fd)
        except FileNotFoundError:
            pass
        os.close(directory_fd)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--application-id", type=int, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--target-digest", required=True)
    parser.add_argument("--last-error-code", required=True)
    parser.add_argument("--attempt-count", type=int, required=True)
    parser.add_argument("--fresh-audit-run-id", required=True)
    parser.add_argument("--operator-id", required=True)
    args = parser.parse_args()
    try:
        ticket = publish_ticket(args.application_id, args.run_id, args.target_digest,
                                args.last_error_code, args.attempt_count,
                                args.fresh_audit_run_id, args.operator_id)
    except (TicketError, OSError):
        print("Reconciliation ticket refused", file=sys.stderr)
        return 2
    print(json.dumps({"ticket_id": ticket["ticket_id"]}, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
