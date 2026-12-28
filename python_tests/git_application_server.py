# SPDX-License-Identifier: GPL-2.0-or-later
"""Use the real v2 approval and import paths on a disposable Rails server database."""

import json
import os
import subprocess
import sys
import sysconfig
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT)]

from python_tests import test_native_git_approval as fixture
from python_tests import test_native_git_applications as apps
from python_tests import test_native_git_push as push
from tools import git_host_rails_broker as broker
from tools import git_host_sync_worker as sync
import python_core_git_approval as approval
import python_core_git_application_proof as proof


def exercise(root, cid, rid, pid, action, ticket):
    registry, locks, mirrors = root / "registry", root / "locks", root / "mirrors"
    path = mirrors / "example.git"
    policy = apps.policy.parse_policy(apps.settings(path, cid, rid, pid, "345"))
    selected = policy.binding(cid)
    if action == "prepare":
        work, mirror, base = push.fixture(root)
        locks.mkdir(mode=0o700)
        registry.write_text(json.dumps({"version": 1, "repositories": {str(rid): str(mirror)}}))
        registry.chmod(0o600)
        return dict(mirror=str(mirror), base=base, head=push.extend(work), deployment=policy.deployment_id,
                    digest=policy.sha256, run=apps.RUN, fresh=fixture.FRESH)

    database, directory = approval.server_paths("--server", "REDMINE_GIT_APPROVAL_")
    prefix = sync.NATIVE_PREFIX
    env = {prefix + "DB_" + key: os.environ["REDMINE_GIT_APPROVAL_DB_" + key]
           for key in ("ENGINE", "SOCKET", "NAME")}
    env.update(REDMINE_GIT_SYNC_REGISTRY=str(registry), REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR=str(locks),
               REDMINE_GIT_SYNC_MIRROR_ROOT=str(mirrors))
    roles = apps.broker.Policy(1103, 1104, 1201, 2, os.geteuid(), 1105)
    now = datetime.now(UTC).replace(microsecond=0)
    head = push.git("rev-parse", "HEAD", cwd=path)
    observed = fixture.observation(selected, head, fixture.utc(now))
    fields, raw = fixture.archive_for(observed, ticket["application_id"] if ticket else 1)
    observations = []

    def read(script, args, *unused, **options):
        if script != "apply_observe":
            return worker.dispatch(script, args)
        if not broker.valid_argv(script, args):
            raise AssertionError("Invalid provider request")
        observations.append(script)
        return (observed, fields) if options["archive_reconciliation"] else observed

    def issue(args):
        return broker.supervised_v2_apply([*args, selected["binding_config_path"],
                                           selected["mirror_config_path"]], roles, None)

    # The test checkout has one UID. Supply operator records, provider observation and root archive in memory.
    mirror_root = sync.MirrorRoot(mirrors, worker_uid=os.geteuid() + 1)
    with (patch.dict(os.environ, env), patch.object(apps.broker, "load_policy", return_value=roles),
          patch.object(apps.policy, "load_policy", return_value=policy),
          patch.object(sync, "MirrorRoot", return_value=mirror_root),
          patch.object(broker, "supervised_v2_read", read),
          patch.object(broker.pwd, "getpwuid", return_value=SimpleNamespace(pw_gid=2002))):
        worker = approval.Approval(database, directory, registry, mirrors)
        bridge = sync.Bridge()
        request = ["apply", apps.RUN, str(cid), str(rid)]
        if action == "queue":
            queued = issue(request)
            replay = issue(request)
            aid = queued["application_id"]
            states = [bridge.call("application_fail", aid, "preimport_retryable")["status"] for _ in range(3)]
            return dict(queued=queued, replay=replay, observations=len(observations), states=states)
        aid = ticket["application_id"]
        ticket.update(version=1, ticket_id=fixture.TICKET, status="blocked", run_id=apps.RUN,
                      last_error_code="preimport_retryable", reason="retry_after_transient", operator_id="ops",
                      attempt_count=3, fresh_audit_run_id=fixture.FRESH, issued_at=fixture.utc(now),
                      expires_at=fixture.utc(now + timedelta(seconds=120)))
        retry = ["reconcile", fixture.TICKET, str(aid)]
        with (patch.object(proof, "root_file", return_value=fixture.canonical(ticket)),
              patch.object(proof, "_archive_bytes", return_value=raw)):
            reopened = issue(retry)
            replay = issue(retry)

            def process():
                job = sync.Worker(sync.read_registry(registry), mirror_root, bridge, sync.LocalGit())
                return job.run_application(aid)

            with patch.object(apps.apps, "_verify_saved", side_effect=ValueError("Interrupted")) as interrupted:
                failed = process()
                interrupted.assert_called_once()
            with worker.snapshot() as db:
                count = db.execute("SELECT count(*) FROM changesets WHERE repository_id=?", (rid,)).fetchone()[0]
            scheduled = None
            if action == "schedule":
                receipt = issue(request)
                with worker.snapshot() as db:
                    audit = proof.checked_audit(db, apps.RUN, cid, rid)
                payload = [str(root), cid, rid, pid, aid, audit["binding_digest"], receipt["checkpoint_sha"],
                           head, raw.decode("ascii")]
                env = {k: v for k, v in os.environ.items() if k.startswith("REDMINE_GIT_SYNC_")}
                env[prefix + "DRIVER_DIR"] = sysconfig.get_path("purelib")
                child = subprocess.run([sys.executable, "-I", "-S", "-B", Path(__file__).with_name("git_scheduled_server.py")],
                                       input=json.dumps(payload), env=env, text=True, stdout=subprocess.PIPE, timeout=45)
                child.check_returncode()
                scheduled = json.loads(child.stdout)
                completed = scheduled["completed"]
            else:
                completed = process()
            return dict(reopened=reopened, replay=replay, observations=len(observations),
                        failed=failed, count=count, completed=completed, receipt=issue(request), scheduled=scheduled)


if __name__ == "__main__":
    directory, *values = json.load(sys.stdin)
    os.environ["REDMINE_GIT_APPROVAL_DRIVER_DIR"] = sysconfig.get_path("purelib")
    os.environ["REDMINE_GIT_APPROVAL_LOCK_DIR"] = str(Path(directory) / "locks")
    print(json.dumps(exercise(Path(directory), *values)))
