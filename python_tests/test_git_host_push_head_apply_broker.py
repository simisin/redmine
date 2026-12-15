"""Stage C broker roles and fixed Ruby entrypoint are offline only."""

import hashlib
import json
import os
import select
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tools import git_host_rails_broker as broker
from tools import git_host_rails_broker_client as client
from tools import git_host_push_head_apply_policy as apply_policy
from tools import git_host_rails_launcher as launcher
from python_tests.test_git_host_push_head_apply_policy import RECORD


RUN = "550e8400-e29b-41d4-a716-446655440000"


class ApplyBrokerTest(unittest.TestCase):
    def test_observation_output_sha_matches_fixed_ruby_canonical_fixture(self):
        value = {
            "authoritative": False,
            "binding_semantic": {"connection_id": 3, "external_project_id": None,
                                 "provider": "github"},
            "checked_at": "2026-12-15T00:00:00Z", "connection_id": 3,
            "mirror_semantic": {"mirror": "/synthetic/mirror.git",
                                "ref": "refs/heads/main"},
            "persisted": False, "provider_head_sha": "b" * 40,
            "source": "provider_api",
        }
        self.assertEqual(hashlib.sha256(broker._canonical_json(value) + b"\n").hexdigest(),
                         "bc271f2c37632b6e94cd8e9526bfe20f1273d126eabf48d83d5c7a8b532c3e18")

    def setUp(self):
        self.policy = client.Policy(1000, 1001, 1002, 2, 1003, 1004)

    def test_fetch_role_only_and_exact_receipt(self):
        self.assertTrue(client._allowed_script(self.policy, 1000, "apply_receipt"))
        self.assertTrue(client._allowed_script(self.policy, 1000, "apply_commit"))
        for uid in (0, 1001, 1003, 1004):
            self.assertFalse(client._allowed_script(self.policy, uid, "apply_commit"))
        self.assertTrue(broker.valid_argv("apply_receipt", ["receipt", RUN, "3", "4"]))
        self.assertFalse(broker.valid_argv("apply_receipt", ["receipt", RUN, "3", "0"]))
        self.assertEqual(broker.SCRIPTS["apply_receipt"][0], "git_host_push_head_apply_bridge.rb")

    def test_direct_caller_cannot_supply_head_time_or_internal_observer(self):
        value = {
            "run_id": RUN, "connection_id": 3, "repository_id": 4,
            "observed_head_sha": "b" * 40,
            "provider_observed_at": "2026-12-15T00:00:00Z",
            "deployment_id": RUN, "generation": 7, "policy_sha256": "a" * 64,
        }
        raw = json.dumps(value, sort_keys=True, separators=(",", ":"))
        self.assertFalse(broker.valid_argv("apply_commit", ["apply", raw]))
        args = ["apply", RUN, "3", "4", "/provider/binding.json", "/provider/mirror.json"]
        self.assertTrue(broker.valid_argv("apply_commit", args))
        for changed in (args + ["extra"], args[:4] + ["relative", args[5]],
                        args[:1] + ["bad-run"] + args[2:]):
            self.assertFalse(broker.valid_argv("apply_commit", changed))
        self.assertFalse(client._allowed_script(self.policy, 1000, "apply_observe"))
        self.assertFalse(client._allowed_script(self.policy, 1000, "apply_internal"))
        self.assertFalse(client._allowed_script(self.policy, 1000, "apply_preflight"))
        with self.assertRaises(client.BrokerError):
            broker.validate_v2_request({"script": "apply_observe", "argv": args,
                                        "timeout": 30, "output_limit": 8192}, 1000, self.policy)

    def test_internal_apply_requires_dedicated_uid_and_eight_provenance_fields(self):
        value = {
            "run_id": RUN, "connection_id": 3, "repository_id": 4,
            "observed_head_sha": "b" * 40,
            "provider_observed_at": "2026-12-15T00:00:00Z",
            "deployment_id": RUN, "generation": 7,
            "policy_sha256": "a" * 64, "provider_uid": 2001,
        }
        for prefix in ("audit", "provider"):
            for suffix in ("binding_config_sha256", "binding_file_identity_sha256",
                           "mirror_config_sha256", "mirror_file_identity_sha256"):
                value[f"{prefix}_{suffix}"] = "c" * 64

        def accepted(payload):
            raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
            return broker.valid_argv("apply_internal", ["apply", raw])

        self.assertTrue(accepted(value))
        for bad in (dict(value, provider_uid=0), dict(value, provider_uid=True),
                    {key: item for key, item in value.items() if key != "provider_uid"}):
            with self.subTest(bad=bad.get("provider_uid")):
                self.assertFalse(accepted(bad))
        self.assertFalse(client._allowed_script(self.policy, 1000, "apply_internal"))

    def test_malformed_reconciliation_ids_refuse_at_broker_and_root_boundaries(self):
        active, before, _observed = self.broker_fixture()
        snapshot = {
            "connection_id": 3, "repository_id": 4,
            "sync_binding": before["sync_binding"], "policy": before["policy"],
            "selected_binding": active.binding(3),
            "reconciliation": {"ticket_id": 42, "application_id": 1},
        }
        encoded = broker._canonical_json(snapshot).decode("ascii")
        observe = [
            "--supervised-observe", "--binding-config", "/provider/binding.json",
            "--mirror-config", "/provider/mirror.json", "--connection-id", "3",
            "--repository-id", "4", "--preflight", encoded,
            "--preflight-sha256", hashlib.sha256(encoded.encode("ascii")).hexdigest(),
            "--provider-uid", "2001",
        ]
        commit = {
            "ticket_id": 42, "application_id": 1, "fresh_audit_id": 2,
            "provider_uid": 2001, "provider_gid": 2002, "observed": {},
            "proof_run_id": RUN, "proof_fingerprint": "a" * 64,
            "proof_record_sha256": "b" * 64,
            "archive_id": f"{RUN}-{'c' * 32}", "archive_sha256": "d" * 64,
            "observation_output_sha256": "e" * 64,
        }
        for script, argv in (
            ("apply_observe", observe),
            ("apply_internal", ["reconcile_commit", broker._canonical_json(commit).decode("ascii")]),
            ("apply_internal", ["reconcile_commit", broker._canonical_json(
                dict(commit, ticket_id=RUN, proof_run_id=False)).decode("ascii")]),
        ):
            with self.subTest(script=script, argv=argv[0]):
                self.assertFalse(broker.valid_argv(script, argv))
                request = {
                    "script": script, "argv": argv, "timeout": 10, "output_limit": 8192,
                    "run_id": RUN, "fingerprint": "a" * 64, "nonce": "b" * 32,
                    "broker_instance": RUN,
                }
                with self.assertRaisesRegex(launcher.LauncherError, "request_invalid"):
                    launcher.parse_launch_request(request)

    def broker_fixture(self):
        selected = dict(RECORD, binding_config_sha256="2" * 64,
                        mirror_config_sha256="4" * 64)
        active = apply_policy.ApplyPolicy(RUN, 7, frozenset({3}), 2001, "a" * 64,
                                          (selected,))
        binding = {
            "status": "ready", "connection_id": 3, "repository_id": 4,
            "project_id": 5, "provider": "github", "provider_instance": "github.com",
            "external_repository_id": "123", "checkpoint_ref": "refs/heads/main",
            "checkpoint_sha": "1" * 40, "binding_sha256": "b" * 64,
            "work_present": False,
        }
        audit = {
            "provider": "github", "ref": "refs/heads/main",
            "checkpoint_sha": "1" * 40, "provider_head_sha": "2" * 40,
            "checked_at": "2026-12-15T00:00:00Z", "request_fingerprint": "c" * 64,
            "binding_digest": "b" * 64,
            "binding_config_sha256": "d" * 64,
            "binding_file_identity_sha256": "e" * 64,
            "mirror_config_sha256": "f" * 64,
            "mirror_file_identity_sha256": "1" * 64,
        }
        before = {"status": "ready", "run_id": RUN, "connection_id": 3,
                  "repository_id": 4, "sync_binding": binding,
                  "mirror": "/synthetic/mirror.git", "audit": audit,
                  "policy": {"deployment_id": RUN, "generation": 7,
                             "policy_sha256": "a" * 64, "provider_uid": 2001}}
        observed = {
            "connection_id": 3, "repository_id": 4, "provider": "github",
            "ref": "refs/heads/main", "provider_head_sha": "2" * 40,
            "checked_at": "2026-12-15T00:00:01Z", "source": "provider_api",
            "authoritative": False, "persisted": False,
            "binding_semantic": {"connection_id": 3, "project_id": 5,
                                 "provider": "github", "provider_instance": "github.com",
                                 "external_project_id": None,
                                 "external_repository_id": "123",
                                 "repository_path": "org/repo"},
            "mirror_semantic": {"mirror": "/synthetic/mirror.git",
                                "provider": "github",
                                "remote": "https://github.com/org/repo.git",
                                "ref": "refs/heads/main"},
            "provider_binding_config_sha256": "2" * 64,
            "provider_binding_file_identity_sha256": "3" * 64,
            "provider_mirror_config_sha256": "4" * 64,
            "provider_mirror_file_identity_sha256": "5" * 64,
            "provider_binding_metadata_sha256": selected["binding_metadata_sha256"],
            "provider_mirror_metadata_sha256": selected["mirror_metadata_sha256"],
            "provider_token_metadata_sha256": selected["token_metadata_sha256"],
        }
        return active, before, observed

    def test_unapproved_same_semantics_config_paths_refuse_before_preflight_or_token(self):
        active, _before, _observed = self.broker_fixture()
        calls = []

        def read(script, *_args, **_kwargs):
            calls.append(script)
            return {"status": "absent", "run_id": RUN}

        for binding, mirror in (("/provider/unapproved-binding.json", "/provider/mirror.json"),
                                ("/provider/binding.json", "/provider/unapproved-mirror.json")):
            with self.subTest(binding=binding, mirror=mirror), \
                 patch.object(broker, "supervised_v2_read", side_effect=read), \
                 patch.object(apply_policy, "load_policy", return_value=active), \
                 patch.object(broker.pwd, "getpwuid", return_value=SimpleNamespace(pw_gid=2001)):
                with self.assertRaises(client.BrokerError):
                    broker.supervised_v2_apply(
                        ["apply", RUN, "3", "4", binding, mirror],
                        self.policy, object(), check_source=False)
                self.assertEqual(calls, ["apply_receipt"])
            calls.clear()

    def test_observation_semantic_or_metadata_drift_never_reaches_application(self):
        active, before, observed = self.broker_fixture()
        args = ["apply", RUN, "3", "4", "/provider/binding.json", "/provider/mirror.json"]
        changes = (
            {"binding_semantic": dict(observed["binding_semantic"], repository_path="renamed/repo")},
            {"binding_semantic": dict(observed["binding_semantic"], external_project_id="new-project")},
            {"mirror_semantic": dict(observed["mirror_semantic"], remote="https://github.com/other/repo.git")},
            {"provider_token_metadata_sha256": "f" * 64},
        )
        for change in changes:
            calls = []

            def read(script, *_args, **_kwargs):
                calls.append(script)
                if script == "apply_receipt":
                    return {"status": "absent", "run_id": RUN}
                if script == "apply_preflight":
                    return before
                if script == "apply_observe":
                    return dict(observed, **change)
                self.fail("application reached after mismatched provider identity")

            with self.subTest(change=change), \
                 patch.object(broker, "supervised_v2_read", side_effect=read), \
                 patch.object(apply_policy, "load_policy", return_value=active), \
                 patch.object(broker.pwd, "getpwuid", return_value=SimpleNamespace(pw_gid=2001)):
                with self.assertRaises(client.BrokerError):
                    broker.supervised_v2_apply(args, self.policy, object(), check_source=False)
                self.assertEqual(calls, ["apply_receipt", "apply_preflight", "apply_observe"])

    def test_supervised_apply_accepts_only_distinct_uid_observation_and_rechecks(self):
        active, before, observed = self.broker_fixture()
        calls = []

        def read(script, arguments, _timeout, _limit, _policy, _journal,
                 **kwargs):
            calls.append((script, kwargs.get("expected_uid"), kwargs.get("expected_gid")))
            if script == "apply_receipt":
                return {"status": "absent", "run_id": RUN}
            if script == "apply_preflight":
                return before
            if script == "apply_observe":
                self.assertTrue(broker.valid_argv(script, arguments))
                return observed
            if script == "apply_internal":
                self.assertTrue(broker.valid_argv(script, arguments))
                data = json.loads(arguments[1])
                self.assertEqual(data["provider_uid"], 2001)
                self.assertNotEqual(data["audit_binding_config_sha256"],
                                    data["provider_binding_config_sha256"])
                return {"status": "pending", "run_id": RUN,
                        "connection_id": 3, "repository_id": 4}
            self.fail(script)

        args = ["apply", RUN, "3", "4", "/provider/binding.json", "/provider/mirror.json"]
        with patch.object(broker, "supervised_v2_read", side_effect=read), \
             patch.object(apply_policy, "load_policy", return_value=active), \
             patch.object(broker.pwd, "getpwuid", return_value=SimpleNamespace(pw_gid=2001)):
            result = broker.supervised_v2_apply(args, self.policy, object(), check_source=False)
        self.assertEqual(result["status"], "pending")
        self.assertEqual(calls, [("apply_receipt", None, None), ("apply_preflight", None, None),
                                 ("apply_observe", 2001, 2001),
                                 ("apply_preflight", None, None),
                                 ("apply_internal", None, None)])

    def test_reconcile_attests_new_observation_and_commits_exact_original_id(self):
        active, before, observed = self.broker_fixture()
        before.pop("run_id")
        before.update(ticket_id=RUN, application_id=17, fresh_audit_id=23)
        proof = {
            "proof_run_id": "550e8400-e29b-41d4-a716-446655440001",
            "proof_fingerprint": "a" * 64, "proof_record_sha256": "b" * 64,
            "observation_output_sha256": "c" * 64,
            "archive_id": "550e8400-e29b-41d4-a716-446655440001-" + "d" * 32,
            "archive_sha256": "e" * 64,
        }
        calls = []

        def read(script, arguments, _timeout, _limit, _policy, _journal, **kwargs):
            calls.append(script)
            if script == "apply_receipt":
                self.assertEqual(arguments, ["reconcile_receipt", RUN, "17"])
                return {"status": "absent", "ticket_id": RUN, "application_id": 17}
            if script == "apply_preflight":
                self.assertEqual(arguments, ["reconcile_preflight", RUN, "17"])
                return before
            if script == "apply_observe":
                self.assertTrue(kwargs["archive_reconciliation"])
                self.assertEqual(kwargs["expected_uid"], 2001)
                self.assertEqual(kwargs["expected_gid"], 2001)
                self.assertTrue(broker.valid_argv(script, arguments))
                snapshot = json.loads(arguments[10])
                self.assertEqual(snapshot["reconciliation"],
                                 {"ticket_id": RUN, "application_id": 17})
                return observed, proof
            if script == "apply_internal":
                self.assertTrue(broker.valid_argv(script, arguments))
                self.assertEqual(arguments[0], "reconcile_commit")
                self.assertEqual(json.loads(arguments[1])["application_id"], 17)
                return {"status": "reopened", "application_id": 17,
                        "reconciliation_id": 31, "valid_until": "2026-12-15T00:02:00Z"}
            self.fail(script)

        with patch.object(broker, "supervised_v2_read", side_effect=read), \
             patch.object(apply_policy, "load_policy", return_value=active), \
             patch.object(broker.pwd, "getpwuid", return_value=SimpleNamespace(pw_gid=2001)):
            result = broker.supervised_v2_apply(
                ["reconcile", RUN, "17", "/provider/binding.json", "/provider/mirror.json"],
                self.policy, object(), check_source=False)
        self.assertEqual(result["status"], "reopened")
        self.assertEqual(calls, ["apply_receipt", "apply_preflight", "apply_observe",
                                 "apply_preflight", "apply_internal"])

    def test_late_nss_change_cannot_change_vetted_observation_gid(self):
        active, before, observed = self.broker_fixture()
        args = ["apply", RUN, "3", "4", "/provider/binding.json", "/provider/mirror.json"]
        for later in (KeyError("missing"), SimpleNamespace(pw_gid=3001)):
            with self.subTest(later=later):
                calls = []

                def read(script, _args, *_rest, **kwargs):
                    calls.append((script, kwargs.get("expected_gid")))
                    if script == "apply_receipt":
                        return {"status": "absent", "run_id": RUN}
                    if script == "apply_preflight":
                        return before
                    if script == "apply_observe":
                        return observed
                    if script == "apply_internal":
                        return {"status": "pending", "run_id": RUN,
                                "connection_id": 3, "repository_id": 4}
                    self.fail(script)

                with patch.object(broker, "supervised_v2_read", side_effect=read), \
                     patch.object(apply_policy, "load_policy", return_value=active), \
                     patch.object(broker.pwd, "getpwuid",
                                  side_effect=[SimpleNamespace(pw_gid=2001), later]) as nss:
                    self.assertEqual(broker.supervised_v2_apply(
                        args, self.policy, object(), check_source=False)["status"], "pending")
                self.assertEqual(nss.call_count, 1)
                self.assertIn(("apply_observe", 2001), calls)

    def test_observation_attestation_uses_exact_vetted_gid_without_nss(self):
        request = launcher.LaunchRequest("apply_observe", ("synthetic",), 10, 8192,
                                         RUN, "a" * 64, "b" * 32, RUN)
        boot_id = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        instance = "c2d12996-6ce5-4f14-998a-17430af1bc51"
        body = {"state": "reaped", "run_id": RUN, "fingerprint": request.fingerprint,
                "nonce": request.nonce, "broker_instance": request.broker_instance,
                "launcher_instance": instance, "boot_id": boot_id,
                "child_pid": 44, "pidfd_inode": 123,
                "cgroup_path": str(launcher.CGROUP_ROOT / f"{RUN}-{request.nonce}"),
                "exit_code": 0, "cgroup_dev": 17, "cgroup_inode": 23,
                "output_sha256": "c" * 64, "target_uid": 2001, "target_gid": 2001}
        def record(value):
            return {**value, "record_sha256": hashlib.sha256(
                broker._canonical_json(value)).hexdigest()}
        poller = type("Poller", (), {"register": lambda self, _fd, _events: None,
                                      "poll": lambda self, _timeout: [(43, select.POLLIN)]})()
        with patch.object(broker.os, "fstat", return_value=SimpleNamespace(st_ino=123)), \
             patch.object(broker.os, "readlink", return_value="anon_inode:[pidfd]"), \
             patch.object(broker.select, "poll", return_value=poller), \
             patch.object(broker.pwd, "getpwuid", side_effect=KeyError("missing")) as nss:
            self.assertEqual(broker.verify_launcher_attestation(
                record(body), request, 43, boot_id, 2001, 2001), instance)
            with self.assertRaises(client.BrokerError):
                broker.verify_launcher_attestation(record(dict(body, target_gid=3001)),
                                                   request, 43, boot_id, 2001, 2001)
            self.assertEqual(nss.call_count, 0)

    def test_verified_observation_proof_retires_once_and_next_request_survives(self):
        policy = client.Policy(1000, os.geteuid(), 1002, 2, 1003, 1004)
        instance = "c2d12996-6ce5-4f14-998a-17430af1bc51"
        journal = SimpleNamespace(instance=RUN, boot_id="f47ac10b-58cc-4372-a567-0e02b2c3d479")
        operations = []
        exit_codes = [1, 0]

        def root_call(value, _policy):
            operations.append(value["operation"])
            if value["operation"] == "identity":
                return {"ok": True, "broker_instance": RUN,
                        "launcher_instance": instance, "boot_id": journal.boot_id}, None
            if value["operation"] == "retire":
                return {"ok": True, "retired": True}, None
            read_fd, write_fd = os.pipe()
            os.close(write_fd)
            return {"ok": True, "result": {"status": "ready"},
                    "attestation": {"exit_code": exit_codes.pop(0)}}, read_fd

        with patch.object(broker, "valid_argv", return_value=True), \
             patch.object(broker, "verify_launcher_attestation", return_value=instance) as verify:
            with self.assertRaises(client.BrokerError):
                broker.supervised_v2_read("apply_observe", ["synthetic"], 10, 8192,
                                          policy, journal, root_call=root_call,
                                          check_source=False, expected_uid=2001,
                                          expected_gid=2001)
            self.assertEqual(broker.supervised_v2_read(
                "apply_observe", ["synthetic"], 10, 8192, policy, journal,
                root_call=root_call, check_source=False,
                expected_uid=2001, expected_gid=2001), {"status": "ready"})
            self.assertEqual(verify.call_count, 2)
            self.assertEqual(verify.call_args.args[-2:], (2001, 2001))
            self.assertEqual(verify.call_args.kwargs, {})
            self.assertEqual(operations, ["identity", "launch", "retire"] * 2)
            operations.clear()
            exit_codes.append(0)
            verify.side_effect = client.BrokerError()
            with self.assertRaises(client.BrokerError):
                broker.supervised_v2_read("apply_observe", ["synthetic"], 10, 8192,
                                          policy, journal, root_call=root_call,
                                          check_source=False, expected_uid=2001,
                                          expected_gid=2001)
        self.assertEqual(operations, ["identity", "launch"])

    def test_reconciliation_read_requires_matching_durable_archive_receipt(self):
        policy = client.Policy(1000, os.geteuid(), 1002, 2, 1003, 1004)
        instance = "c2d12996-6ce5-4f14-998a-17430af1bc51"
        journal = SimpleNamespace(instance=RUN, boot_id="f47ac10b-58cc-4372-a567-0e02b2c3d479")
        result = {"status": "ready"}
        output_sha = hashlib.sha256(broker._canonical_json(result) + b"\n").hexdigest()

        def run_case(wrong_archive):
            state = {}

            def root_call(value, _policy):
                if value["operation"] == "identity":
                    return {"ok": True, "broker_instance": RUN,
                            "launcher_instance": instance, "boot_id": journal.boot_id}, None
                if value["operation"] == "launch":
                    state.update(value)
                    read_fd, write_fd = os.pipe()
                    os.close(write_fd)
                    return {"ok": True, "result": result,
                            "attestation": {"exit_code": 0, "record_sha256": "a" * 64,
                                            "output_sha256": output_sha}}, read_fd
                self.assertEqual(value["operation"], "retire")
                archive_id = f"{state['run_id']}-{state['nonce']}"
                if wrong_archive:
                    archive_id = f"{state['run_id']}-{'f' * 32}"
                return {"ok": True, "retired": True, "archive_id": archive_id,
                        "archive_sha256": "b" * 64, "record_sha256": "a" * 64}, None

            with patch.object(broker, "valid_argv", return_value=True), \
                 patch.object(broker, "verify_launcher_attestation", return_value=instance):
                return broker.supervised_v2_read(
                    "apply_observe", ["synthetic"], 10, 8192, policy, journal,
                    root_call=root_call, check_source=False,
                    expected_uid=2001, expected_gid=2001,
                    archive_reconciliation=True)

        observed, proof = run_case(False)
        self.assertEqual(observed, result)
        self.assertEqual(proof["observation_output_sha256"], output_sha)
        self.assertEqual(proof["archive_sha256"], "b" * 64)
        with self.assertRaises(client.BrokerError):
            run_case(True)

    def test_supervised_apply_refuses_without_root_policy_before_observation(self):
        calls = []

        def read(script, *_args, **_kwargs):
            calls.append(script)
            return {"status": "absent", "run_id": RUN}

        args = ["apply", RUN, "3", "4", "/provider/binding.json", "/provider/mirror.json"]
        with patch.object(broker, "supervised_v2_read", side_effect=read), \
             patch.object(apply_policy, "load_policy", side_effect=apply_policy.ApplyPolicyError()):
            with self.assertRaises(client.BrokerError):
                broker.supervised_v2_apply(args, self.policy, object(), check_source=False)
        self.assertEqual(calls, ["apply_receipt"])

    def test_provider_primary_gid_must_be_an_exact_bounded_integer(self):
        active, _before, _observed = self.broker_fixture()
        args = ["apply", RUN, "3", "4", "/provider/binding.json", "/provider/mirror.json"]
        for gid in (0, 4294967295, -1, True, None, "2001"):
            calls = []

            def read(script, *_args, **_kwargs):
                calls.append(script)
                return {"status": "absent", "run_id": RUN}

            with self.subTest(gid=gid), \
                 patch.object(broker, "supervised_v2_read", side_effect=read), \
                 patch.object(apply_policy, "load_policy", return_value=active), \
                 patch.object(broker.pwd, "getpwuid", return_value=SimpleNamespace(pw_gid=gid)):
                with self.assertRaises(client.BrokerError):
                    broker.supervised_v2_apply(args, self.policy, object(), check_source=False)
            self.assertEqual(calls, ["apply_receipt"])

        calls = []

        def read(script, *_args, **_kwargs):
            calls.append(script)
            return {"status": "absent", "run_id": RUN}

        with patch.object(broker, "supervised_v2_read", side_effect=read), \
             patch.object(apply_policy, "load_policy", return_value=active), \
             patch.object(broker.pwd, "getpwuid", side_effect=KeyError("missing")):
            with self.assertRaises(client.BrokerError):
                broker.supervised_v2_apply(args, self.policy, object(), check_source=False)
        self.assertEqual(calls, ["apply_receipt"])

    def test_existing_pending_work_refuses_before_provider_child(self):
        active, _before, _observed = self.broker_fixture()
        calls = []

        def read(script, *_args, **_kwargs):
            calls.append(script)
            if script == "apply_receipt":
                return {"status": "absent", "run_id": RUN}
            raise client.BrokerError("work_present")

        args = ["apply", RUN, "3", "4", "/provider/binding.json", "/provider/mirror.json"]
        with patch.object(broker, "supervised_v2_read", side_effect=read), \
             patch.object(apply_policy, "load_policy", return_value=active), \
             patch.object(broker.pwd, "getpwuid", return_value=SimpleNamespace(pw_gid=2001)):
            with self.assertRaises(client.BrokerError):
                broker.supervised_v2_apply(args, self.policy, object(), check_source=False)
        self.assertEqual(calls, ["apply_receipt", "apply_preflight"])


if __name__ == "__main__":
    unittest.main()
