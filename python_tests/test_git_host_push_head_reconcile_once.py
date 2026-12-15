"""Offline tests for one fixed fetch-UID reconciliation request."""

import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tools import git_host_rails_broker_client as broker
from tools import git_host_push_head_reconcile_once as reconcile


TICKET = "22222222-2222-4222-8222-222222222222"
BINDING = Path("/provider/binding.json")
MIRROR = Path("/provider/mirror.json")


class ReconcileOnceTest(unittest.TestCase):
    def setUp(self):
        self.policy = broker.Policy(1000, 1001, 1002, 2, 1003, 1004)

    def invoke(self, response, *, receipt=None):
        calls = []

        def call(script, argv):
            calls.append((script, argv))
            if script == "apply_receipt":
                return receipt or {"status": "absent", "ticket_id": TICKET,
                                   "application_id": 7}
            return response

        with patch.object(reconcile.os, "geteuid", return_value=1000):
            result = reconcile.run_once(TICKET, 7, BINDING, MIRROR,
                                        call=call, policy_loader=lambda: self.policy)
        return result, calls

    def test_absent_receipt_calls_only_fixed_broker_operations(self):
        reopened = {"status": "reopened", "application_id": 7,
                    "reconciliation_id": 9, "valid_until": "2026-12-15T12:02:00Z"}
        result, calls = self.invoke(reopened)
        self.assertEqual(result, reopened)
        self.assertEqual(calls, [
            ("apply_receipt", ["reconcile_receipt", TICKET, "7"]),
            ("apply_commit", ["reconcile", TICKET, "7", str(BINDING), str(MIRROR)]),
        ])

    def test_already_recorded_receipt_avoids_second_commit(self):
        recorded = {"status": "already_recorded", "ticket_id": TICKET,
                    "application_id": 7, "reconciliation_id": 9,
                    "valid_until": "2026-12-15T12:02:00Z"}
        result, calls = self.invoke({}, receipt=recorded)
        self.assertEqual(result, recorded)
        self.assertEqual(calls, [("apply_receipt", ["reconcile_receipt", TICKET, "7"])])

    def test_invalid_request_or_role_refuses_before_broker_call(self):
        for args in (
            ("bad-ticket", 7, BINDING, MIRROR),
            (TICKET, True, BINDING, MIRROR),
            (TICKET, 0, BINDING, MIRROR),
            (TICKET, 7, Path("relative/binding.json"), MIRROR),
            (TICKET, 7, Path("/provider/../binding.json"), MIRROR),
        ):
            calls = []
            with self.subTest(args=args), patch.object(reconcile.os, "geteuid", return_value=1000):
                with self.assertRaisesRegex(reconcile.ReconcileError, "request_invalid"):
                    reconcile.run_once(*args, call=lambda *value: calls.append(value),
                                       policy_loader=lambda: self.policy)
                self.assertEqual(calls, [])
        calls = []
        with patch.object(reconcile.os, "geteuid", return_value=0):
            with self.assertRaisesRegex(reconcile.ReconcileError, "role_refused"):
                reconcile.run_once(TICKET, 7, BINDING, MIRROR,
                                   call=lambda *value: calls.append(value),
                                   policy_loader=lambda: self.policy)
        self.assertEqual(calls, [])

    def test_wrong_or_typed_receipts_refuse_without_extra_calls(self):
        malformed_prior = (
            {"status": "absent", "ticket_id": TICKET, "application_id": True},
            {"status": "already_recorded", "ticket_id": TICKET,
             "application_id": 7, "reconciliation_id": True, "valid_until": "time"},
            {"status": "already_recorded", "ticket_id": TICKET,
             "application_id": 7, "reconciliation_id": 9, "valid_until": "time", "extra": 1},
        )
        for receipt in malformed_prior:
            with self.subTest(receipt=receipt):
                calls = []

                def call(script, argv):
                    calls.append((script, argv))
                    return receipt

                with patch.object(reconcile.os, "geteuid", return_value=1000):
                    with self.assertRaisesRegex(reconcile.ReconcileError, "receipt_invalid"):
                        reconcile.run_once(TICKET, 7, BINDING, MIRROR,
                                           call=call, policy_loader=lambda: self.policy)
                self.assertEqual(len(calls), 1)

        for result in (
            {"status": "reopened", "application_id": True,
             "reconciliation_id": 9, "valid_until": "time"},
            {"status": "reopened", "application_id": 7,
             "reconciliation_id": 0, "valid_until": "time"},
            {"status": "reopened", "application_id": 7,
             "reconciliation_id": 9, "valid_until": "time", "extra": 1},
        ):
            with self.subTest(result=result):
                with self.assertRaisesRegex(reconcile.ReconcileError, "receipt_invalid"):
                    self.invoke(result)

    def test_cli_outputs_one_canonical_receipt_line(self):
        receipt = {"status": "reopened", "application_id": 7,
                   "reconciliation_id": 9, "valid_until": "2026-12-15T12:02:00Z"}
        arguments = ["reconcile-once", "--ticket-id", TICKET, "--application-id", "7",
                     "--binding-config", str(BINDING), "--mirror-config", str(MIRROR)]
        output = io.StringIO()
        with patch.object(sys, "argv", arguments), \
             patch.object(reconcile, "run_once", return_value=receipt), \
             redirect_stdout(output):
            self.assertEqual(reconcile.main(), 0)
        self.assertEqual(output.getvalue(),
                         json.dumps(receipt, sort_keys=True, separators=(",", ":")) + "\n")


if __name__ == "__main__":
    unittest.main()
