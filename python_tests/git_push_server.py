# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the native v1 importer and signed recovery on disposable Rails servers."""

import json
import os
from functools import partial
from pathlib import Path
from unittest.mock import patch

from python_tests.test_git_host_recovery import RecoveryGrantTest
from tools import git_host_rails_broker_client as broker
from tools import git_host_recovery_apply as importer
from tools import git_host_recovery_binding_snapshot as snapshot
from tools import git_host_recovery_common as common
from tools import git_host_sync_worker as worker


def exercise(directory, cid, rid, action, value):
    root = Path(directory).resolve()
    registry, locks, mirrors = root / "registry", root / "locks", root / "mirrors"
    prefix = worker.NATIVE_PREFIX
    env = {prefix + "DB_" + k: os.environ["REDMINE_PYTHON_CORE_DB_" + k] for k in ("ENGINE", "SOCKET", "NAME")}
    env.update(REDMINE_GIT_SYNC_REGISTRY=str(registry), REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR=str(locks),
               REDMINE_GIT_SYNC_MIRROR_ROOT=str(mirrors),
               REDMINE_GIT_SYNC_NATIVE_DB_USER=os.environ["REDMINE_SERVER_TEST_PUSH_READER"],
               REDMINE_GIT_SYNC_NATIVE_DB_WRITER=os.environ["REDMINE_SERVER_TEST_PUSH_WRITER"])
    # The test checkout and mirror share an owner. Simulate the service policy and distinct worker UID.
    policy = broker.Policy(os.geteuid() + 1, os.geteuid(), os.getegid())
    mirror_root = partial(worker.MirrorRoot, worker_uid=os.geteuid() + 1)
    with (patch.dict(os.environ, env), patch.object(broker, "load_policy", return_value=policy),
          patch.object(worker, "MirrorRoot", mirror_root)):
        bridge = worker.Bridge()
        job = worker.Worker(worker.read_registry(registry), bridge.native.mirrors, bridge, worker.LocalGit())
        if action == "interrupt":
            with patch("python_core_git_sync._finish", side_effect=ValueError("Interrupted completion")) as finish:
                result = job.run_target(cid, rid, value)
                finish.assert_called_once()
                return result
        if action == "retry":
            return [bridge.call("retry", value), bridge.call("retry", value), job.run()]
        if action == "recover":
            return _recover(root, cid, rid, value, bridge.native)
        if action == "target":
            return job.run_target(cid, rid, value)
        raise AssertionError("Unknown import fixture action")


def _recover(root, cid, rid, target, sync):
    signer = RecoveryGrantTest()
    signer.setUp()
    signer.config["repository_lock_dir"] = str(sync.locks)
    db = sync.database
    url = (f"postgresql:///{db.database}?host={db.socket}&port=5432" if db.engine == "postgresql"
           else f"mysql2:///{db.database}?socket={db.socket}")
    launch = {"version": 1, "env": {"DATABASE_URL": url + "-wrong"}}

    def admin_file(path):
        return json.dumps({common.VERIFIER_PATH: signer.config, common.LAUNCH_PATH: launch}[path]).encode()

    def apply():
        return importer.apply(cid, rid, root / "grant", sync.registry, sync.mirrors.path)["status"]

    with (patch.object(common, "_admin_identity", return_value=((1, 2), {})),
          patch.object(common, "_admin_file", side_effect=admin_file),
          patch.object(importer, "rails_call", side_effect=AssertionError("Unexpected fallback"))):
        try:
            common.native_recovery()
        except ValueError:
            pass
        else:
            raise AssertionError("Wrong recovery database accepted")
        launch["env"]["DATABASE_URL"] = url
        snapshot.capture(cid, rid, signer.payload["challenge"], root / "state")
        binding = json.loads((root / "state").read_bytes())["binding"]
        data = dict(signer.payload, old_sha=binding["checkpoint_sha"], target_sha=target)
        for key in ("connection_id", "repository_id", "project_id", "binding_sha256",
                    "provider", "provider_instance", "external_repository_id"):
            data[key] = binding[key]
        common.write_private(root / "grant", signer.envelope(data))
        return [apply(), apply()]
