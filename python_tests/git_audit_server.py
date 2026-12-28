# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the audit coordinator and isolated worker against disposable Rails databases."""

import json
import os
import subprocess
import sysconfig
import tempfile
import uuid
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from python_tests import test_native_git_audit as fixture
from tools import git_host_push_head_audit_once as producer
from tools import git_host_push_head_audit_state as state
from tools import git_host_rails_broker as broker
from tools import git_host_rails_launcher as launcher


def _worker(config, script, args, *, timeout=10, output_limit=None, refuse=False):
    run, digest = args[1:3] if script.startswith("audit_") else (str(uuid.uuid4()), "0" * 64)
    request = launcher.parse_launch_request(dict(
        script=script, argv=args, timeout=timeout, output_limit=output_limit or broker.SCRIPTS[script][1],
        run_id=run, fingerprint=digest, nonce=uuid.uuid4().hex, broker_instance=str(uuid.uuid4())))
    # The test user owns the checkout and installed drivers. Exercise the actual isolated child.
    with patch.object(broker, "_safe_script", return_value=True), patch.object(broker, "_check_driver_tree"):
        command = launcher._audit_command(request, config)
        environment = launcher._worker_environment(config, command)
    child = subprocess.run(command, env=environment, timeout=timeout, capture_output=True)
    if refuse:
        if (child.returncode, child.stdout, child.stderr) != (1, b'{"status":"unavailable"}\n', b""):
            raise AssertionError("Expected a closed audit failure")
        return
    if child.returncode or child.stderr or len(child.stdout) > request.output_limit:
        raise AssertionError(f"Isolated {script} failed")
    return json.loads(child.stdout)


def exercise(cid, rid, run, stale_run):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        locks = root / "locks"
        locks.mkdir(mode=0o700)
        values = {k.lower(): os.environ["REDMINE_PYTHON_CORE_DB_" + k] for k in ("ENGINE", "SOCKET", "NAME")}
        values.update(version=1, user=os.environ["REDMINE_SERVER_TEST_AUDIT_READER"],
                      writer=os.environ["REDMINE_SERVER_TEST_AUDIT_WRITER"],
                      driver_dir=sysconfig.get_path("purelib"), lock_dir=str(locks))
        path = root / "server.json"
        path.write_text(json.dumps(values))
        with patch.object(launcher, "_trusted_path"):
            config, _ = launcher._worker_paths(["--python-audit-server", str(path)])

        def call(script, args, **limits):
            return _worker(config, script, args, **limits)

        binding = call("readback", ["sync_binding", str(cid), str(rid)])
        azure = binding["provider"] == "azure_devops"
        request = fixture.request(binding, "example/team/project" if azure else "owner/repo",
                                  str(uuid.uuid4()) if azure else None)
        request = replace(request, run_id=run)
        # Reserve a syntactically valid request whose binding has gone stale.
        stale = replace(request, run_id=stale_run, binding_sha256="0" * 64)
        status = "queued_work" if stale.work_present else "uninitialized"
        if stale.checkpoint_sha:
            status = "matching_at_read"
        identity, data = fixture.payload(stale, status, stale.checkpoint_sha)
        call("audit_reserve", ["reserve", *identity])
        call("audit_final", ["final", *identity, fixture.wire(data)], refuse=True)
        rolled_back = call("audit_receipt", ["receipt", *identity])
        aborted = call("audit_abort", ["abort", *identity, str(rid)])
        call("audit_abort", ["abort", *identity, str(rid)], refuse=True)

        policy = state.AuditPolicy(request.deployment_id, 1, frozenset({cid}), request.policy_sha256)
        ledger = state.ReservationLedger(root / "ledger", request.deployment_id, require_root_parent=False)
        ledger.provision_empty()
        coordinator = state.StateCoordinator(
            ledger, policy_loader=lambda: policy, broker_call=call,
            release_call=lambda key, digest: dict(status="released", run_id=key, request_fingerprint=digest))
        prepared = producer.PreparedAudit(request, state.request_fingerprint(request), None, None, binding, None, None)
        observations = []

        def observe(item):
            observations.append(item.request.run_id)
            return dict(connection_id=cid, repository_id=rid, provider=request.provider, ref=request.ref,
                        provider_head_sha="b" * 40 if azure else request.checkpoint_sha,
                        checked_at=fixture.HEAD_TIME, source="provider_api", authoritative=False, persisted=False)

        options = dict(prepare=lambda *args: prepared, state_call=state.StateService(coordinator).dispatch,
                       broker_call=call, observe=observe, recheck=lambda item: fixture.CONFIG_TIME)
        receipt = producer.run_pass(policy, None, None, cid, rid, run, **options)
        replay = producer.run_pass(policy, None, None, cid, rid, run, replay=True, **options)
        identity = [run, prepared.fingerprint, request.deployment_id, "1"]
        call("audit_abort", ["abort", *identity, str(rid)], refuse=True)
        existing = call("audit_reserve", ["reserve", *identity])
        return dict(receipt=receipt, replay=replay, existing=existing["fence_status"], observations=observations,
                    rollback=rolled_back["status"], aborted=aborted["status"])
