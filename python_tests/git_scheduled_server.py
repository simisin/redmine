# SPDX-License-Identifier: GPL-2.0-or-later
"""Run isolated scheduled imports with migrated server rows, a Unix operator and a real bare mirror."""

import io
import json
import os
import socket
import struct
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT)]

from python_tests import test_native_git_applications as fixture
from tools import git_host_mirror_fetch as mirror
from tools import git_host_rails_broker as broker
from tools import git_host_sync_auto as auto
from tools import git_host_sync_worker as sync


def exercise(root, cid, rid, pid, aid, identity, checkpoint, head, archive):
    path = root / "mirrors" / "example.git"
    policy = fixture.policy.parse_policy(fixture.settings(path, cid, rid, pid, "345"))
    remote = policy.binding(cid)["remote"]
    roles = fixture.broker.Policy(1103, 1104, 1201, 2, os.geteuid(), 1105)
    fetch, schedule = root / "fetch.json", root / "schedule.json"
    fetch.write_text(json.dumps(dict(version=1, provider="github", remote_url=remote,
                                     ref=fixture.REF, mirror=str(path))))
    fetch.chmod(0o600)
    fixture.push.git("update-ref", fixture.REF, checkpoint, head, cwd=path)
    operator = os.geteuid() + 10000
    mirrors = Mock(wraps=sync.MirrorRoot(path.parent, worker_uid=operator), owner_uid=operator)
    drivers = Path(os.environ[sync.NATIVE_PREFIX + "DRIVER_DIR"])
    engine = os.environ[sync.NATIVE_PREFIX + "DB_ENGINE"]
    if str(drivers) in sys.path:
        raise AssertionError("The interpreter must start without site packages")
    request = auto.request_fetch

    def local_request(config, target):
        # This test has one UID. Retain the kernel peer check against the real listener.
        return request(replace(config, operator_uid=os.geteuid()), target)

    def advance(config, expected, **options):
        options.pop("credential_config")
        return mirror.fetch_and_advance(config, expected, **options)

    def serve(mode):
        connection, _ = listener.accept()
        with connection:
            result = mirror.handle_auto_connection(connection, service, fetcher=advance)
            if result["status"] != "ready":
                raise AssertionError(result)
            if mode == "lost":
                return result["updated"]
            if mode == "config":
                schedule.write_text(json.dumps(settings | {"ref": "refs/heads/other"}))
            if mode == "changed":
                sync.Bridge().call("application_fail", aid, "preimport_retryable")
            raw = json.dumps(result).encode("ascii")
            connection.sendall(struct.pack("!I", len(raw)) + raw)
            return result["updated"]

    def run(mode, expected):
        out, error = io.StringIO(), io.StringIO()
        reply = pool.submit(serve, mode) if mode != "empty" else None
        with redirect_stdout(out), redirect_stderr(error):
            code = auto.main()
        if code != expected:
            raise AssertionError((mode, code, error.getvalue()))
        if reply:
            updates.append(reply.result(timeout=10))
        return json.loads(out.getvalue()) if out.getvalue() else error.getvalue().strip().split()[-1]

    def socket_identity(config):
        info = config.socket_path.lstat()
        return info.st_dev, info.st_ino

    # Simulate the root-owned policy and driver installation and remote object transfer.
    # Git still checks the approved ancestry and advances the real local reference.
    with (tempfile.TemporaryDirectory(dir="/tmp") as directory,
          socket.socket(socket.AF_UNIX) as listener, ThreadPoolExecutor(max_workers=1) as pool,
          patch.object(fixture.broker, "load_policy", return_value=roles),
          patch.object(fixture.policy, "load_policy", return_value=policy),
          patch.object(fixture.proof, "_archive_bytes", return_value=archive.encode("ascii")),
          patch.object(broker, "_check_driver_tree") as verify, patch.object(sync, "MirrorRoot", return_value=mirrors),
          patch.object(auto, "_socket_identity", socket_identity), patch.object(auto, "request_fetch", local_request),
          patch.object(mirror, "_public_ipv4", return_value="192.0.2.1"),
          patch.object(mirror, "_fetch_objects", return_value=head) as transfer,
          patch.object(sys, "argv", ["git_host_sync_auto.py", "--config", str(schedule)])):
        address = Path(directory) / "operator.sock"
        listener.bind(str(address))
        listener.settimeout(6)
        listener.listen(1)
        service = mirror.AutoServiceConfig(fetch, root / "unused", mirror._mirror_binding(path), address,
                                           os.geteuid(), os.getegid(), cid, rid, "github", fixture.REF,
                                           remote, identity, version=2)
        settings = dict(version=2, connection_id=cid, repository_id=rid, provider="github", ref=fixture.REF,
                        identity=identity, socket_path=str(address), operator_uid=operator, socket_gid=os.getegid())
        schedule.write_text(json.dumps(settings))
        schedule.chmod(0o600)
        updates = []
        lost = run("lost", 2)
        changed_config = run("config", 2)
        schedule.write_text(json.dumps(settings))
        changed_row = run("changed", 1)
        bridge = sync.Bridge()
        with bridge.native._open() as db:
            state = db.execute("""SELECT status,attempt_count FROM git_host_push_head_applications
                WHERE id=?""", (aid,)).fetchone()
            saved = db.execute("SELECT git_host_checkpoint_sha FROM repositories WHERE id=?", (rid,)).fetchone()[0]
        completed = run("complete", 0)
        empty = run("empty", 0)
        verify.assert_called_with(drivers, engine)
        return dict(lost=lost, config=changed_config, changed=changed_row, state=list(state), checkpoint=saved,
                    updates=updates, transfers=transfer.call_count, completed=completed, empty=empty)


if __name__ == "__main__":
    directory, *args = json.load(sys.stdin)
    print(json.dumps(exercise(Path(directory), *args)))
