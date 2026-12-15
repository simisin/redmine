# SPDX-License-Identifier: GPL-2.0-or-later
"""Binding and historical classification gates for one push-head audit."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from tools import git_host_change_request_readback as readback
from tools import git_host_push_head_audit_once as audit
from tools.git_host_push_head_audit_state import AuditPolicy, AuditStateError, ConfigIdentity


RUN_ID = "e0bf87a7-d8c4-4cf6-8d2c-1bf6d6cab053"
DEPLOYMENT_ID = "521b90d9-996b-4e75-ac3c-5a3a50fec490"
REF = "refs/heads/main"
CHECKPOINT = "a" * 40


def fixture(work_present: bool = False, checkpoint: str | None = CHECKPOINT):
    policy = AuditPolicy(DEPLOYMENT_ID, 7, frozenset({41}), "1" * 64)
    binding = readback.Binding(
        connection_id=41, project_id=5, provider="github", provider_instance="github.com",
        external_repository_id="12345", repository_path="owner/repository",
        token_file=Path("/private/token"),
    )
    mirror = (Path("/private/mirror.git"), "github",
              "https://github.com/owner/repository.git", REF)
    details = {
        "status": "ready", "connection_id": 41, "repository_id": 72,
        "project_id": 5, "provider": "github", "provider_instance": "github.com",
        "external_repository_id": "12345", "checkpoint_ref": REF if checkpoint else None,
        "checkpoint_sha": checkpoint, "binding_sha256": "2" * 64,
        "work_present": work_present,
    }
    identities = (ConfigIdentity("3" * 64, "4" * 64),
                  ConfigIdentity("5" * 64, "6" * 64))
    return policy, binding, mirror, details, identities


class OnceAuthorityTest(unittest.TestCase):
    def prepare(self, *, work_present: bool = False, checkpoint: str | None = CHECKPOINT,
                details_override: dict[str, object] | None = None,
                capture: mock.Mock | None = None):
        policy, binding, mirror, details, identities = fixture(work_present, checkpoint)
        details = details_override or details
        bridge = mock.Mock(return_value=details)
        capture = capture or mock.Mock(return_value=identities)
        read = mock.Mock(return_value=(binding, mirror))
        prepared = audit.prepare_audit(
            policy, Path("/private/binding.json"), Path("/private/mirror.json"),
            41, 72, RUN_ID, bridge=bridge, capture=capture, read=read,
        )
        return prepared, bridge, capture, read

    def test_preparation_binds_active_unique_db_tuple_before_reservation(self) -> None:
        prepared, bridge, capture, read = self.prepare()
        self.assertEqual(41, prepared.request.connection_id)
        self.assertEqual(72, prepared.request.repository_id)
        self.assertEqual(REF, prepared.request.ref)
        self.assertEqual("3" * 64, prepared.request.binding_config_sha256)
        self.assertEqual("4" * 64, prepared.request.binding_config_identity_sha256)
        self.assertEqual(64, len(prepared.fingerprint))
        self.assertEqual(1, bridge.call_count)
        self.assertEqual(2, capture.call_count)
        self.assertEqual(2, read.call_count)

    def test_unconfigured_connection_and_changed_binding_refuse_before_provider(self) -> None:
        policy, binding, mirror, details, identities = fixture()
        bridge = mock.Mock(return_value=details)
        capture = mock.Mock(return_value=identities)
        read = mock.Mock(return_value=(binding, mirror))
        with self.assertRaises(AuditStateError):
            audit.prepare_audit(replace(policy, connection_ids=frozenset({42})),
                                Path("/private/binding.json"), Path("/private/mirror.json"),
                                41, 72, RUN_ID, bridge=bridge, capture=capture, read=read)
        capture.assert_not_called()
        bridge.assert_not_called()
        with self.assertRaises(AuditStateError):
            audit.prepare_audit(policy, Path("/private/binding.json"), Path("/private/mirror.json"),
                                41, 72, RUN_ID, bridge=mock.Mock(return_value=dict(details, repository_id=73)),
                                capture=capture, read=read)

    def test_same_semantic_byte_rewrite_refuses(self) -> None:
        _policy, _binding, _mirror, _details, identities = fixture()
        rewritten = (ConfigIdentity("7" * 64, identities[0].file_identity_sha256), identities[1])
        capture = mock.Mock(side_effect=[identities, rewritten])
        with self.assertRaisesRegex(AuditStateError, "config_changed"):
            self.prepare(capture=capture)

    def test_pre_final_recheck_requires_exact_config_and_db_tuple(self) -> None:
        prepared, bridge, capture, read = self.prepare()
        policy = fixture()[0]
        timestamp = audit.pre_final_recheck(prepared, policy_loader=lambda: policy,
                                            bridge=bridge, capture=capture, read=read)
        self.assertTrue(timestamp.endswith("Z"))
        changed = (ConfigIdentity(prepared.request.binding_config_sha256,
                                  "9" * 64), capture.return_value[1])
        with self.assertRaisesRegex(AuditStateError, "config_changed"):
            audit.pre_final_recheck(prepared, policy_loader=lambda: policy, bridge=bridge,
                                    capture=mock.Mock(return_value=changed), read=read)
        changed_binding = dict(prepared.first_db_binding, work_present=True)
        with self.assertRaisesRegex(AuditStateError, "binding_mismatch"):
            audit.pre_final_recheck(prepared, policy_loader=lambda: policy,
                                    bridge=mock.Mock(return_value=changed_binding),
                                    capture=capture, read=read)
        with self.assertRaisesRegex(AuditStateError, "policy_changed"):
            audit.pre_final_recheck(prepared,
                                    policy_loader=lambda: replace(policy, generation=8),
                                    bridge=bridge, capture=capture, read=read)

    def test_four_classes_and_observation_integrity(self) -> None:
        queued, *_ = self.prepare(work_present=True)
        uninitialized, *_ = self.prepare(checkpoint=None)
        matching, *_ = self.prepare()
        self.assertEqual("queued_work", audit.classify(queued, None))
        self.assertEqual("uninitialized", audit.classify(uninitialized, None))
        observation = {
            "connection_id": 41, "repository_id": 72, "provider": "github",
            "ref": REF, "provider_head_sha": CHECKPOINT,
            "checked_at": "2026-12-14T00:00:00Z", "source": "provider_api",
            "authoritative": False, "persisted": False,
        }
        self.assertEqual("matching_at_read", audit.classify(matching, observation))
        self.assertEqual("head_diverged_at_read", audit.classify(
            matching, dict(observation, provider_head_sha="b" * 40)))
        for invalid in (dict(observation, connection_id=42),
                        dict(observation, checked_at="2026-12-14T00:00:00+00:00"),
                        dict(observation, persisted=True)):
            with self.subTest(invalid=tuple(invalid)), self.assertRaises(AuditStateError):
                audit.classify(matching, invalid)
        with self.assertRaises(AuditStateError):
            audit.classify(queued, observation)

    def test_pass_reserves_state_and_fence_before_any_provider_read(self) -> None:
        for work_present, checkpoint, head, expected_class in (
                (True, CHECKPOINT, None, "queued_work"),
                (False, None, None, "uninitialized"),
                (False, CHECKPOINT, CHECKPOINT, "matching_at_read"),
                (False, CHECKPOINT, "b" * 40, "head_diverged_at_read")):
            with self.subTest(expected_class=expected_class):
                prepared, *_ = self.prepare(work_present=work_present, checkpoint=checkpoint)
                calls: list[str] = []
                receipt: dict[str, object] = {}

                def state_call(role: str, request: dict[str, object]) -> dict[str, object]:
                    self.assertEqual("worker", role)
                    calls.append("state:" + request["operation"])
                    if request["operation"] == "reserve":
                        return {"status": "reserved", "state": "inflight",
                                "run_id": RUN_ID, "request_fingerprint": prepared.fingerprint,
                                "connection_id": 41, "repository_id": 72, "sequence": 1}
                    return receipt

                def broker_call(script: str, argv: list[str], **kwargs) -> dict[str, object]:
                    calls.append("broker:" + script)
                    if script == "audit_reserve":
                        return {"status": "reserved", "run_id": RUN_ID,
                                "request_fingerprint": prepared.fingerprint}
                    data = json.loads(argv[5])
                    self.assertEqual(expected_class, data["classification"])
                    receipt.update({"status": "committed", "run_id": RUN_ID,
                                    "request_fingerprint": prepared.fingerprint,
                                    "connection_id": 41, "repository_id": 72,
                                    "provider": data["provider"], "ref": data["ref"],
                                    "classification": data["classification"],
                                    "checkpoint_sha": data["checkpoint_sha"],
                                    "provider_head_sha": data["provider_head_sha"],
                                    "work_present": data["work_present"],
                                    "checked_at": data["checked_at"],
                                    "config_checked_at": data["config_checked_at"],
                                    "recorded_at": "2026-12-14T00:00:02.000000Z",
                                    "authoritative": False})
                    return receipt

                def observe(_prepared):
                    calls.append("observe")
                    return {"connection_id": 41, "repository_id": 72,
                            "provider": "github", "ref": REF,
                            "provider_head_sha": head,
                            "checked_at": "2026-12-14T00:00:00Z",
                            "source": "provider_api", "authoritative": False,
                            "persisted": False}

                def recheck(_prepared):
                    calls.append("recheck")
                    return "2026-12-14T00:00:01.000000Z"

                output = audit.run_pass(
                    fixture()[0], prepared.binding_config, prepared.mirror_config,
                    41, 72, RUN_ID, prepare=lambda *args: prepared,
                    state_call=state_call, broker_call=broker_call,
                    observe=observe, recheck=recheck)
                self.assertEqual(expected_class, output["classification"])
                self.assertEqual("one_bound_branch", output["coverage"])
                self.assertEqual(prepared.request.binding_sha256, output["binding_sha256"])
                expected = ["state:reserve", "broker:audit_reserve"]
                if head is not None:
                    expected.append("observe")
                self.assertEqual(expected + ["recheck", "broker:audit_final", "state:commit"], calls)

    def test_replay_and_failed_fence_never_read_provider(self) -> None:
        prepared, *_ = self.prepare()
        observation = mock.Mock()
        broker = mock.Mock(return_value={"status": "existing", "run_id": RUN_ID,
                                         "request_fingerprint": prepared.fingerprint})
        state = mock.Mock(return_value={"status": "reserved", "state": "inflight",
                                        "run_id": RUN_ID,
                                        "request_fingerprint": prepared.fingerprint,
                                        "connection_id": 41, "repository_id": 72,
                                        "sequence": 1})
        with self.assertRaisesRegex(AuditStateError, "fence_unavailable"):
            audit.run_pass(fixture()[0], prepared.binding_config, prepared.mirror_config,
                           41, 72, RUN_ID, prepare=lambda *args: prepared,
                           state_call=state, broker_call=broker, observe=observation)
        observation.assert_not_called()
        broker.assert_called_once()
        state.reset_mock()
        state.return_value = {"status": "committed", "run_id": RUN_ID,
                              "request_fingerprint": prepared.fingerprint,
                              "connection_id": 41, "repository_id": 72,
                              "provider": "github", "ref": REF,
                              "classification": "matching_at_read",
                              "checkpoint_sha": CHECKPOINT,
                              "provider_head_sha": CHECKPOINT,
                              "work_present": False,
                              "checked_at": "2026-12-14T00:00:00Z",
                              "config_checked_at": "2026-12-14T00:00:01.000000Z",
                              "recorded_at": "2026-12-14T00:00:02.000000Z",
                              "authoritative": False}
        broker.reset_mock()
        result = audit.run_pass(fixture()[0], prepared.binding_config, prepared.mirror_config,
                                41, 72, RUN_ID, replay=True,
                                prepare=lambda *args: prepared,
                                state_call=state, broker_call=broker, observe=observation)
        self.assertEqual("matching_at_read", result["classification"])
        self.assertEqual("replay", state.call_args.args[1]["operation"])
        broker.assert_not_called()
        observation.assert_not_called()

    def test_out_of_domain_prepared_request_never_reserves_or_reads_provider(self) -> None:
        prepared, *_ = self.prepare()
        for field in ("policy_generation", "connection_id", "repository_id", "project_id"):
            with self.subTest(field=field):
                invalid = replace(prepared, request=replace(
                    prepared.request, **{field: 2**63}))
                state_call = mock.Mock()
                broker_call = mock.Mock()
                observe = mock.Mock()
                with self.assertRaisesRegex(AuditStateError, "request_invalid"):
                    audit.run_pass(
                        fixture()[0], prepared.binding_config, prepared.mirror_config,
                        41, 72, RUN_ID, prepare=lambda *args: invalid,
                        state_call=state_call, broker_call=broker_call, observe=observe)
                state_call.assert_not_called()
                broker_call.assert_not_called()
                observe.assert_not_called()

    def test_provider_child_is_isolated_bounded_and_does_not_inherit_environment(self) -> None:
        prepared, *_ = self.prepare()
        observed = {"connection_id": 41, "repository_id": 72,
                    "provider": "github", "ref": REF,
                    "provider_head_sha": CHECKPOINT,
                    "checked_at": "2026-12-14T00:00:00Z",
                    "source": "provider_api", "authoritative": False,
                    "persisted": False}
        output = json.dumps(observed, separators=(",", ":")).encode("ascii") + b"\n"
        with (mock.patch.dict(audit.os.environ, {"PYTHONPATH": "/unsafe",
                                                  "GITHUB_TOKEN": "synthetic-only"}),
              mock.patch.object(audit, "run_bounded", return_value=(0, output)) as runner):
            self.assertEqual(observed, audit.observe_child(prepared))
            command = runner.call_args.args[0]
            options = runner.call_args.kwargs
            self.assertEqual(["-I", "-S", "-B"], command[1:4])
            self.assertEqual("--fetch", command[-1])
            self.assertEqual(180, options["timeout"])
            self.assertEqual(8192, options["output_limit"])
            self.assertNotIn("PYTHONPATH", options["env"])
            self.assertNotIn("GITHUB_TOKEN", options["env"])
        with mock.patch.object(audit, "run_bounded", return_value=(0, b'{"a":1,"a":2}\n')):
            with self.assertRaisesRegex(AuditStateError, "observation_invalid"):
                audit.observe_child(prepared)


if __name__ == "__main__":
    unittest.main()
