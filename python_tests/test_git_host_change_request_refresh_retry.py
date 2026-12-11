# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline tests for explicit one-time refresh retry."""

from __future__ import annotations

import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr
from dataclasses import replace
from pathlib import Path
from unittest import mock

from tools import git_host_change_request_readback as readback
from tools import git_host_change_request_refresh_retry as retry
from test_git_host_change_request_readback import binding


OLD_ID = "12345678-1234-4234-8234-123456789abc"
NEW_ID = "87654321-1234-4234-8234-123456789abc"


class RefreshRetryTest(unittest.TestCase):
    def test_four_provider_retry_is_local_and_has_fixed_identity_arguments(self) -> None:
        for provider in ("github", "gitlab", "bitbucket", "azure_devops"):
            with self.subTest(provider=provider):
                item = binding(provider)
                calls = []

                def bridge(command: str, connection_id: int, *args: object,
                           timeout: float) -> dict[str, object]:
                    calls.append((command, connection_id, args, timeout))
                    return {"status": "pending", "replayed": False, "authoritative": False}

                with mock.patch.object(retry.refresh, "_worker_lock") as lock:
                    result = retry.retry_failed(
                        item, Path("/private/binding.json"), 33, OLD_ID, NEW_ID,
                        bridge=bridge, binding_recheck=lambda: item,
                    )
                lock.assert_called_once_with(Path("/private/binding.json"), item.connection_id)
                self.assertEqual(
                    ("retry_failed", item.connection_id,
                     (33, OLD_ID, NEW_ID, item.project_id, item.provider,
                      item.provider_instance, item.external_repository_id), 60), calls[0]
                )
                self.assertEqual({"connection_id": item.connection_id, "request_id": 33,
                                  "status": "pending", "replayed": False,
                                  "authoritative": False}, result)
                self.assertNotIn("token", json.dumps(result))

    def test_malformed_response_and_changed_binding_fail_closed(self) -> None:
        item = binding("github")
        for raw in ({"status": "pending", "replayed": True},
                    {"status": "pending", "replayed": 1, "authoritative": False},
                    {"status": "ready", "replayed": False, "authoritative": False},
                    {"status": "pending", "replayed": False, "authoritative": True}):
            with self.subTest(raw=raw), mock.patch.object(retry.refresh, "_worker_lock"):
                with self.assertRaises(readback.ReadbackError):
                    retry.retry_failed(item, Path("/private/binding.json"), 33, OLD_ID, NEW_ID,
                                       bridge=lambda *_args, **_kw: raw,
                                       binding_recheck=lambda: item)
        with mock.patch.object(retry.refresh, "_worker_lock"):
            with self.assertRaises(readback.ReadbackError) as context:
                retry.retry_failed(item, Path("/private/binding.json"), 33, OLD_ID, NEW_ID,
                                   bridge=lambda *_args, **_kw: {
                                       "status": "pending", "replayed": False, "authoritative": False},
                                   binding_recheck=lambda: replace(item, repository_path="other/repo"))
        self.assertEqual("binding_mismatch", context.exception.code)

    def test_invalid_ids_and_cli_flags_refuse_before_bridge(self) -> None:
        item = binding("github")
        for request_id, old_id, new_id in ((0, OLD_ID, NEW_ID), (True, OLD_ID, NEW_ID),
                                            (33, OLD_ID, OLD_ID), (33, "bad", NEW_ID)):
            with self.subTest(request_id=request_id, old_id=old_id, new_id=new_id):
                with self.assertRaises(readback.ReadbackError):
                    retry.retry_failed(item, Path("/private/binding.json"), request_id, old_id, new_id,
                                       bridge=lambda *_args, **_kw: self.fail("bridge called"),
                                       binding_recheck=lambda: item)

        argv = ["retry", "--config", "/private/binding.json", "--connection-id", str(item.connection_id),
                "--request-id", "33", "--expected-run-id", OLD_ID, "--new-run-id", NEW_ID,
                "--retry-failed"]
        for bad in (argv[:-1], argv[:6] + ["00"] + argv[7:]):
            with (mock.patch.object(sys, "argv", bad), mock.patch.object(os, "geteuid", return_value=1000),
                  mock.patch.object(readback, "read_config", side_effect=AssertionError("config read")),
                  redirect_stderr(io.StringIO()) as error):
                self.assertEqual(2, retry.main())
            self.assertEqual("argument_invalid", json.loads(error.getvalue())["code"])
        with (mock.patch.object(sys, "argv", argv), mock.patch.object(os, "geteuid", return_value=0),
              mock.patch.object(readback, "read_config", side_effect=AssertionError("config read")),
              redirect_stderr(io.StringIO()) as error):
            self.assertEqual(2, retry.main())
        self.assertEqual("config_unavailable", json.loads(error.getvalue())["code"])


if __name__ == "__main__":
    unittest.main()
