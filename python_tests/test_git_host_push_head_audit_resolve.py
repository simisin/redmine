# SPDX-License-Identifier: GPL-2.0-or-later
"""Operator-only audit resolution command boundary."""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from tools import git_host_push_head_audit_resolve as resolver
from tools.git_host_rails_broker_client import Policy


RUN_ID = "12345678-1234-4234-8234-123456789abc"
DIGEST = "a" * 64
POLICY = Policy(1001, 1002, 1005, 2, 1003, 1004)


class ResolverCommandTest(unittest.TestCase):
    def invoke(self, arguments: list[str], uid: int = 1004) -> tuple[int, str]:
        output, errors = io.StringIO(), io.StringIO()
        with (mock.patch.object(resolver.sys, "argv", ["resolve", *arguments]),
              mock.patch.object(resolver.broker, "load_policy", return_value=POLICY),
              mock.patch.object(resolver.broker, "_check_source"),
              mock.patch.object(resolver.os, "geteuid", return_value=uid),
              redirect_stdout(output), redirect_stderr(errors)):
            code = resolver.main()
        return code, output.getvalue()

    def test_abort_sends_only_exact_intent_without_repository_id(self) -> None:
        expected = {"status": "aborted", "run_id": RUN_ID,
                    "request_fingerprint": DIGEST}
        with (mock.patch.object(resolver, "call_state", return_value=expected) as state,
              mock.patch.object(resolver.broker, "release_terminal") as release):
            code, output = self.invoke(["--abort-run-id", RUN_ID, "--fingerprint", DIGEST,
                                        "--actor", "operator-1", "--evidence-sha256", "b" * 64])
            self.assertEqual(0, code)
            self.assertEqual(expected, json.loads(output))
            self.assertEqual({"operation": "abort", "run_id": RUN_ID,
                              "fingerprint": DIGEST, "actor": "operator-1",
                              "evidence_sha256": "b" * 64}, state.call_args.args[1])
            release.assert_not_called()

    def test_release_is_resolver_only_and_cannot_carry_abort_evidence(self) -> None:
        expected = {"status": "released", "run_id": RUN_ID,
                    "request_fingerprint": DIGEST}
        with (mock.patch.object(resolver, "call_state") as state,
              mock.patch.object(resolver.broker, "release_terminal",
                                return_value=expected) as release):
            code, output = self.invoke(["--release-run-id", RUN_ID,
                                        "--fingerprint", DIGEST])
            self.assertEqual(0, code)
            self.assertEqual(expected, json.loads(output))
            release.assert_called_once_with(RUN_ID, DIGEST)
            for uid, extra in ((1001, []), (1004, ["--actor", "operator-1"]),
                               (1004, ["--evidence-sha256", "b" * 64])):
                code, output = self.invoke(["--release-run-id", RUN_ID,
                                            "--fingerprint", DIGEST, *extra], uid=uid)
                self.assertEqual(2, code)
                self.assertEqual("", output)
            self.assertEqual(1, release.call_count)
            state.assert_not_called()


if __name__ == "__main__":
    unittest.main()
