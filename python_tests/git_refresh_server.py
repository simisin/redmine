# SPDX-License-Identifier: GPL-2.0-or-later
"""Drive the isolated v1 broker against disposable Rails change requests."""

import os
import sysconfig
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from python_core_git_worker import dispatch
from python_core_server import Writer, configured_database
from tools import git_host_change_request_discovered_state as states
from tools import git_host_change_request_discovery_snapshot as discovery
from tools import git_host_change_request_readback as readback
from tools import git_host_change_request_snapshot as pages
from tools import git_host_rails_broker as broker
from tools.git_host_discovery_keys import observation_key


def exercise(cid, project, provider, instance, external, retry):
    azure = provider == "azure_devops"
    b = readback.Binding(cid, project, provider, instance, external,
                         "example/team/project" if azure else "team/project", Path("/unused/token"),
                         "22345678-1234-4234-8234-123456789abc" if azure else None)
    policy = broker.client.Policy(os.geteuid() + 1, os.geteuid(), os.getegid())
    prefix = "REDMINE_GIT_BROKER_"
    env = {prefix + "DB_" + k: os.environ["REDMINE_PYTHON_CORE_DB_" + k] for k in ("ENGINE", "SOCKET", "NAME")}
    env[prefix + "DB_USER"] = os.environ["REDMINE_SERVER_TEST_GIT_READER"]
    env[prefix + "DB_WRITER"] = os.environ["REDMINE_SERVER_TEST_GIT_WRITER"]
    env[prefix + "DRIVER_DIR"] = sysconfig.get_path("purelib")

    def call(script, *args):
        request = dict(script=script, argv=list(map(str, args)), timeout=10, output_limit=broker.SCRIPTS[script][1])
        # The disposable checkout and drivers belong to the test user.
        return broker.dispatch(request, policy.fetch_uid, policy, check_source=False)

    def refused(script, *args):
        try:
            call(script, *args)
        except broker.client.BrokerError:
            return True
        raise AssertionError("Unexpected broker success")

    with tempfile.TemporaryDirectory() as root:
        locks = Path(root).resolve() / "locks"
        locks.mkdir(mode=0o700)
        env[prefix + "LOCK_DIR"] = str(locks)
        with patch.dict(os.environ, env):
            result = {"known": call("known_audit", "known_page", cid, 6)}
            item = call("refresh", "next", cid)
            rid, run = item["request_id"], item["run_id"]
            result["queued"] = item
            result["premature"] = refused("refresh", "complete", cid, rid, run)
            meta = pages._metadata_args(b)
            if retry:
                result["failures"] = [call("refresh", "fail", cid, rid, run, "timeout")["status"] for _ in range(4)]
                result["failed"] = call("refresh", "inspect_failed", cid, rid, *meta[:4])
                replacement = str(uuid.uuid4())
                result["retry"] = [call("refresh", "retry_failed", cid, rid, run, replacement, *meta[:4])
                                   for _ in range(2)]
                result["stale"] = refused("refresh", "fail", cid, rid, run, "timeout")
                run = replacement

            now = datetime.now(UTC)
            fetched, checked = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y-%m-%dT%H:%M:%SZ")
            digest = pages.page_sha256(b, run, 6, False, [(7, "closed", fetched)])
            page = ("persist", cid, run, *meta, 6, 0, pages.binding_sha256(b), "7:closed:" + fetched, digest)
            result["mismatch"] = refused("snapshot", *page[:3], project + 1, *page[4:])
            if retry:
                _interrupt(configured_database(prefix=prefix), locks, page)
                result["rollback"] = call("snapshot", "lookup", cid, run, *meta, pages.binding_sha256(b))
            result["page"] = call("snapshot", *page)["receipt"]
            result["replay"] = call("snapshot", *page)["receipt"]
            result["complete"] = [call("refresh", "complete", cid, rid, run)["status"] for _ in range(2)]
            result["next"] = call("refresh", "next", cid)

            source = str(uuid.uuid4())
            meta, binding = discovery._metadata_args(b), discovery.binding_sha256(b)
            digest = discovery.result_sha256(b, source, "open", 2, checked, [(0, 7, True), (1, 8, False)])
            result["discovery"] = call("discovery_snapshot", "persist", cid, source, *meta, "open", 2,
                                       checked, binding, "0:7:1,1:8:0", digest)["receipt"]
            result["saved"] = call("discovery_snapshot", "lookup", cid, source, *meta, "open", binding)["receipt"]
            observation = observation_key(binding, source, 8)
            digest = states.provider_input_sha256(b, source, observation, 8, "open", checked)
            keys = (cid, source, observation, 8, *meta, binding)
            result["state"] = call("discovered_state", "persist", *keys, "open", checked, digest)["receipt"]
            result["observed"] = call("discovered_state", "lookup", *keys)["receipt"]
            return result


def _interrupt(database, locks, page):
    execute = Writer.execute

    def interrupt(self, sql, args=()):
        if sql.lstrip().startswith("INSERT INTO git_host_change_request_provider_snapshots"):
            raise InterruptedError("Simulated interruption after the parent insert")
        return execute(self, sql, args)

    with patch.object(Writer, "execute", interrupt):
        try:
            dispatch(database, locks, "snapshot", list(map(str, page)))
        except InterruptedError:
            return
        raise AssertionError("Expected an interrupted snapshot")
