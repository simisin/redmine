# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline tests for local inspection of one terminal failed refresh."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest import mock

from tools import git_host_change_request_readback as readback
from tools import git_host_change_request_refresh_inspect as inspect
from test_git_host_change_request_readback import binding


RUN_ID = "12345678-1234-4234-8234-123456789abc"


class RefreshInspectTest(unittest.TestCase):
    def test_four_provider_inspection_uses_fixed_binding_and_lock(self) -> None:
        for provider in ("github", "gitlab", "bitbucket", "azure_devops"):
            with self.subTest(provider=provider):
                item = binding(provider)
                calls = []

                def bridge(command: str, connection_id: int, *args: object,
                           timeout: float) -> dict[str, object]:
                    calls.append((command, connection_id, args, timeout))
                    return {"status": "failed", "connection_id": connection_id,
                            "request_id": 33, "run_id": RUN_ID, "authoritative": False}

                with mock.patch.object(inspect.refresh, "_worker_lock") as lock:
                    result = inspect.inspect_failed(
                        item, Path("/private/binding.json"), 33,
                        bridge=bridge, binding_recheck=lambda: item,
                    )
                lock.assert_called_once_with(Path("/private/binding.json"), item.connection_id)
                self.assertEqual(
                    ("inspect_failed", item.connection_id,
                     (33, item.project_id, item.provider, item.provider_instance,
                      item.external_repository_id), 60), calls[0]
                )
                self.assertEqual({"status": "failed", "connection_id": item.connection_id,
                                  "request_id": 33, "run_id": RUN_ID,
                                  "authoritative": False}, result)
                self.assertEqual(5, len(result))
                self.assertNotIn("token", json.dumps(result))
                self.assertNotIn("https", json.dumps(result))

    def test_malformed_response_and_changed_binding_fail_closed(self) -> None:
        item = binding("github")
        valid = {"status": "failed", "connection_id": item.connection_id,
                 "request_id": 33, "run_id": RUN_ID, "authoritative": False}
        malformed = (
            {**valid, "status": "pending"}, {**valid, "authoritative": True},
            {**valid, "connection_id": True}, {**valid, "connection_id": item.connection_id + 1},
            {**valid, "request_id": 34}, {**valid, "run_id": "invalid"},
            {**valid, "url": "https://example.invalid"},
        )
        for raw in malformed:
            with self.subTest(raw=raw), mock.patch.object(inspect.refresh, "_worker_lock"):
                with self.assertRaises(readback.ReadbackError):
                    inspect.inspect_failed(item, Path("/private/binding.json"), 33,
                                           bridge=lambda *_args, **_kw: raw,
                                           binding_recheck=lambda: item)
        with mock.patch.object(inspect.refresh, "_worker_lock"):
            with self.assertRaises(readback.ReadbackError) as context:
                inspect.inspect_failed(item, Path("/private/binding.json"), 33,
                                       bridge=lambda *_args, **_kw: valid,
                                       binding_recheck=lambda: replace(item, repository_path="other/repo"))
        self.assertEqual("binding_mismatch", context.exception.code)

    def test_invalid_ids_root_and_missing_flag_refuse_before_config(self) -> None:
        item = binding("github")
        for request_id in (0, True, readback.MAX_ID + 1):
            with self.subTest(request_id=request_id):
                with self.assertRaises(readback.ReadbackError):
                    inspect.inspect_failed(item, Path("/private/binding.json"), request_id,
                                           bridge=lambda *_args, **_kw: self.fail("bridge called"),
                                           binding_recheck=lambda: item)

        argv = ["inspect", "--config", "/private/binding.json",
                "--connection-id", str(item.connection_id), "--request-id", "33",
                "--inspect-failed"]
        for bad in (argv[:-1], argv[:6] + ["00"] + argv[7:],
                    argv[:4] + ["0001"] + argv[5:]):
            with (mock.patch.object(sys, "argv", bad), mock.patch.object(os, "geteuid", return_value=1000),
                  mock.patch.object(readback, "read_config", side_effect=AssertionError("config read")),
                  redirect_stderr(io.StringIO()) as error):
                self.assertEqual(2, inspect.main())
            self.assertEqual("argument_invalid", json.loads(error.getvalue())["code"])
        with (mock.patch.object(sys, "argv", argv), mock.patch.object(os, "geteuid", return_value=0),
              mock.patch.object(readback, "read_config", side_effect=AssertionError("config read")),
              redirect_stderr(io.StringIO()) as error):
            self.assertEqual(2, inspect.main())
        self.assertEqual("config_unavailable", json.loads(error.getvalue())["code"])

    def test_cli_checks_binding_and_emits_one_bounded_receipt(self) -> None:
        item = binding("github")
        argv = ["inspect", "--config", "/private/binding.json",
                "--connection-id", str(item.connection_id), "--request-id", "33",
                "--inspect-failed"]
        receipt = {"status": "failed", "connection_id": item.connection_id,
                   "request_id": 33, "run_id": RUN_ID, "authoritative": False}
        with (mock.patch.object(sys, "argv", argv), mock.patch.object(os, "geteuid", return_value=1000),
              mock.patch.object(readback, "read_config", return_value=item) as config,
              mock.patch.object(inspect, "inspect_failed", return_value=receipt),
              redirect_stdout(io.StringIO()) as output):
            self.assertEqual(0, inspect.main())
        self.assertEqual(receipt, json.loads(output.getvalue()))
        self.assertLessEqual(len(output.getvalue().encode("ascii")), inspect.MAX_OUTPUT_BYTES)
        self.assertEqual(1, config.call_count)

        with (mock.patch.object(sys, "argv", argv), mock.patch.object(os, "geteuid", return_value=1000),
              mock.patch.object(readback, "read_config", return_value=replace(item, connection_id=item.connection_id + 1)),
              mock.patch.object(inspect, "inspect_failed", side_effect=AssertionError("bridge called")),
              redirect_stderr(io.StringIO()) as error):
            self.assertEqual(2, inspect.main())
        self.assertEqual("binding_mismatch", json.loads(error.getvalue())["code"])

    def test_bridge_timeout_and_config_errors_are_generic(self) -> None:
        item = binding("github")
        with mock.patch.object(inspect.refresh, "_worker_lock"):
            with self.assertRaises(readback.ReadbackError) as context:
                inspect.inspect_failed(item, Path("/private/binding.json"), 33,
                                       bridge=lambda *_args, **_kw: (_ for _ in ()).throw(
                                           readback.ReadbackError("timeout")),
                                       binding_recheck=lambda: item)
        self.assertEqual("timeout", context.exception.code)

        argv = ["inspect", "--config", "/private/binding.json",
                "--connection-id", str(item.connection_id), "--request-id", "33",
                "--inspect-failed"]
        with (mock.patch.object(sys, "argv", argv), mock.patch.object(os, "geteuid", return_value=1000),
              mock.patch.object(readback, "read_config", side_effect=readback.ReadbackError("config_unavailable")),
              redirect_stderr(io.StringIO()) as error):
            self.assertEqual(2, inspect.main())
        self.assertEqual("config_unavailable", json.loads(error.getvalue())["code"])

    def test_cli_refuses_unsafe_mode_and_symlinked_config_before_bridge(self) -> None:
        item = binding("github")
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            config = directory / "binding.json"
            payload = {
                "version": 1, "connection_id": item.connection_id,
                "project_id": item.project_id, "provider": item.provider,
                "provider_instance": item.provider_instance,
                "external_repository_id": item.external_repository_id,
                "repository_path": item.repository_path,
                "token_file": str(directory / "missing-token"),
            }
            config.write_text(json.dumps(payload))
            argv = ["inspect", "--config", str(config), "--connection-id",
                    str(item.connection_id), "--request-id", "33", "--inspect-failed"]
            config.chmod(0o644)
            for unsafe in (config, directory / "link.json"):
                if unsafe != config:
                    config.chmod(0o600)
                    unsafe.symlink_to(config)
                    argv[2] = str(unsafe)
                with (self.subTest(path=unsafe.name), mock.patch.object(sys, "argv", argv),
                      mock.patch.object(inspect, "inspect_failed", side_effect=AssertionError("bridge called")),
                      redirect_stderr(io.StringIO()) as error):
                    self.assertEqual(2, inspect.main())
                self.assertEqual("config_unavailable", json.loads(error.getvalue())["code"])


if __name__ == "__main__":
    unittest.main()
