"""Stage C broker roles and fixed Ruby entrypoint are offline only."""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tools import git_host_rails_broker as broker
from tools import git_host_rails_broker_client as client
from tools import git_host_push_head_apply_policy as apply_policy
from python_tests.test_git_host_push_head_apply_policy import RECORD


RUN = "550e8400-e29b-41d4-a716-446655440000"


class ApplyBrokerTest(unittest.TestCase):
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
            calls.append((script, kwargs.get("expected_uid")))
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
        self.assertEqual(calls, [("apply_receipt", None), ("apply_preflight", None),
                                 ("apply_observe", 2001), ("apply_preflight", None),
                                 ("apply_internal", None)])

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
