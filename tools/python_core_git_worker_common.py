# SPDX-License-Identifier: GPL-2.0-or-later
"""Shared database checks for the token-inaccessible change request workers."""

from datetime import UTC, datetime
from pathlib import Path

from python_core_auth import _utc
from python_core_git_evidence import Refused, binding, observation

MAX_STORED = 100_000


def require(condition):
    if not condition:
        raise ValueError("Invalid Git host worker state")


def stamp(value=None):
    return (value or datetime.now(UTC)).astimezone(UTC).replace(tzinfo=None).isoformat(sep=" ")


def fresh(value, seconds=300):
    parsed = _utc(value)
    require(-30 <= (datetime.now(UTC) - parsed).total_seconds() <= seconds)
    return parsed


def connection(db, cid):
    row = db.execute("""SELECT id, project_id, repository_id, provider, provider_instance,
        external_repository_id, active, sync_enabled FROM git_host_connections c
        WHERE id=? AND EXISTS (SELECT 1 FROM projects WHERE id=c.project_id AND status=1)
        AND EXISTS (SELECT 1 FROM enabled_modules WHERE project_id=c.project_id AND name='repository')""",
                     (cid,)).fetchone()
    if row:
        digest, bound = binding(db, row)
        if bound and digest:
            return dict(row, identity=digest)
    return None


def metadata(c, fields, *, discovery=False):
    from tools import git_host_change_request_readback as readback

    pid, provider, instance, external, path, azure, *extra = fields
    require((int(pid), provider, instance, external) ==
            (c["project_id"], c["provider"], c["provider_instance"], c["external_repository_id"]))
    # Discovery hashes include the path string. The broker must never open this file.
    token = Path(extra[0]) if discovery else Path("/")
    if discovery:
        require(token.is_absolute() and str(token) == extra[0] and ".." not in token.parts)
    result = readback.Binding(c["id"], int(pid), provider, instance, external, path, token,
                              None if azure == "-" else azure)
    readback._validate_binding(result)
    return result


def observed(db, cid, numbers):
    if not numbers:
        return []
    require(len(set(numbers)) == len(numbers) <= 20)
    marks = ",".join("?" for _ in numbers)
    return [r[0] for r in db.execute(f"""SELECT DISTINCT number FROM git_host_change_request_events
        WHERE git_host_connection_id=? AND number IN ({marks}) ORDER BY number""", (cid, *numbers))]


def latest(db, cid, number):
    try:
        return observation(db, cid, number)[0]
    except Refused as error:
        if error.status != 404:
            raise
        return None


def compare(event, state):
    if event is None:
        return "missing", None, None, "missing_from_journal"
    journal = event.get("state")
    comparison = "indeterminate"
    if event["status"] == "observed":
        comparison = "same" if journal == state else "different"
    return event["status"], journal, stamp(_utc(event["event_at"])), comparison
