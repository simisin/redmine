# SPDX-License-Identifier: GPL-2.0-or-later
"""Contract tests for read-only inspection of one signed pending delivery."""

import json
import sys
import unittest
from unittest import mock

from tools import git_host_sync_pending_inspect as inspector
from tools import git_host_sync_worker as worker


class GitHostSyncPendingInspectTest(unittest.TestCase):
    def setUp(self):
        self.payload = {
            "status": "ready", "connection_id": 3, "repository_id": 2,
            "delivery_id": 7, "provider": "github", "ref": "refs/heads/main",
            "before": None, "after": "b" * 40, "checkpoint_ref": None,
            "checkpoint_sha": None, "identity": "a" * 64,
            "observed_at": "2026-12-12T00:00:00Z", "authoritative": False,
        }

    def test_inspect_calls_only_exact_target_and_rejects_bad_response(self):
        bridge = mock.Mock()
        bridge.call.return_value = self.payload
        self.assertEqual(self.payload, inspector.inspect(3, 2, 7, bridge=bridge))
        bridge.call.assert_called_once_with("target", 3, 2, 7)
        bridge.call.return_value = {**self.payload, "authoritative": True}
        with self.assertRaisesRegex(worker.SyncError, "bridge_failed"):
            inspector.inspect(3, 2, 7, bridge=bridge)

    def test_cli_emits_bounded_non_authoritative_observation(self):
        argv = ["inspect", "--connection-id", "3", "--repository-id", "2", "--delivery-id", "7"]
        with mock.patch.object(sys, "argv", argv), mock.patch.object(inspector.os, "geteuid", return_value=1000), \
                mock.patch.object(inspector, "inspect", return_value=self.payload), \
                mock.patch("builtins.print") as output:
            self.assertEqual(0, inspector.main())
            self.assertEqual(self.payload, json.loads(output.call_args.args[0]))
            self.assertFalse(json.loads(output.call_args.args[0])["authoritative"])

    def test_cli_rejects_root_noncanonical_ids_and_large_output(self):
        argv = ["inspect", "--connection-id", "3", "--repository-id", "2", "--delivery-id", "7"]
        with mock.patch.object(sys, "argv", argv), mock.patch.object(inspector.os, "geteuid", return_value=0), \
                mock.patch.object(inspector, "inspect") as call, mock.patch("builtins.print"):
            self.assertEqual(2, inspector.main())
            call.assert_not_called()
        for bad in ("0", "07", "-7", "9223372036854775808"):
            with self.subTest(bad=bad), mock.patch.object(sys, "argv", [*argv[:-1], bad]), \
                    mock.patch.object(inspector, "inspect") as call, mock.patch("builtins.print"):
                self.assertEqual(2, inspector.main())
                call.assert_not_called()
        with mock.patch.object(sys, "argv", argv), mock.patch.object(inspector.os, "geteuid", return_value=1000), \
                mock.patch.object(inspector, "inspect", return_value={**self.payload, "identity": "a" * 3000}), \
                mock.patch("builtins.print") as output:
            self.assertEqual(2, inspector.main())
            self.assertIn("response_too_large", str(output.call_args_list))


if __name__ == "__main__":
    unittest.main()
