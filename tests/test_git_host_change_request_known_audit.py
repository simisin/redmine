# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline bounded journal-known PR/MR state audit tests."""

from __future__ import annotations

import io
import json
import re
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from tools import git_host_change_request_known_audit as known
from tools import git_host_change_request_readback as readback
from test_git_host_change_request_discover import detail
from test_git_host_change_request_readback import binding


EVENT_AT = "2026-12-10T00:00:00.000000Z"


def page(item: readback.Binding, numbers: list[int], *, after: int = 0,
         has_more: bool = False, state: str = "open") -> dict:
    return {
        "status": "ready", "connection_id": item.connection_id,
        "project_id": item.project_id, "provider": item.provider,
        "provider_instance": item.provider_instance,
        "external_repository_id": item.external_repository_id,
        "after_number": after, "numbers": numbers, "has_more": has_more,
        "observations": [
            {"number": number, "status": "observed", "state": state, "event_at": EVENT_AT}
            for number in numbers
        ],
    }


def provider_detail(provider: str, number: int, *, closed: bool = False) -> dict:
    payload = detail(provider, number)
    if closed:
        field = "status" if provider == "azure_devops" else "state"
        payload[field] = {"github": "closed", "gitlab": "closed", "bitbucket": "DECLINED", "azure_devops": "abandoned"}[provider]
    return payload


class KnownAuditTest(unittest.TestCase):
    def test_four_provider_fixed_detail_gets_and_state_only_comparison(self) -> None:
        hosts = {
            "github": "api.github.com", "gitlab": "gitlab.example.test",
            "bitbucket": "api.bitbucket.org", "azure_devops": "dev.azure.com",
        }
        for provider in hosts:
            with self.subTest(provider=provider):
                item = binding(provider)
                calls: list[tuple[str, str]] = []
                def fetch(host: str, path: str, _headers: dict) -> dict:
                    calls.append((host, path))
                    match = re.search(r"/(?:pulls|merge_requests|pullrequests)/([0-9]+)(?:\?|$)", path)
                    self.assertIsNotNone(match)
                    number = int(match.group(1))
                    return provider_detail(provider, number, closed=number == 8)
                bridge = mock.Mock(return_value=page(item, [7, 8]))
                result = known.audit(
                    item, 0, bridge=bridge, fetch=fetch,
                    token_reader=lambda _: "synthetic-token",
                )
                self.assertEqual([hosts[provider]] * 2, [host for host, _ in calls])
                self.assertEqual(["same", "different"], [entry["comparison"] for entry in result["requests"]])
                self.assertEqual([8], result["possible_missed_state_transition_numbers"])
                self.assertEqual("journal_known_page", result["coverage"])
                self.assertFalse(result["authoritative"])
                self.assertFalse(result["persisted"])
                self.assertIsNone(result["next_after_number"])
                self.assertNotIn("Current", json.dumps(result))
                self.assertNotIn("synthetic-token", json.dumps(result))
                self.assertTrue(all("http://" not in path for _, path in calls))
                self.assertEqual(2, bridge.call_count)

    def test_empty_and_ten_item_pages_and_cursor(self) -> None:
        item = binding("github")
        for numbers, has_more in (([], False), (list(range(1, 11)), True)):
            with self.subTest(count=len(numbers)):
                token = mock.Mock(return_value="synthetic-token")
                fetch = mock.Mock(side_effect=lambda _host, path, _headers: detail("github", int(path.split("/")[-1])))
                result = known.audit(
                    item, 0, bridge=lambda *_: page(item, numbers, has_more=has_more),
                    fetch=fetch, token_reader=token,
                )
                self.assertEqual(len(numbers), len(result["requests"]))
                self.assertEqual(numbers[-1] if has_more else None, result["next_after_number"])
                self.assertEqual(len(numbers), fetch.call_count)
                self.assertEqual(1 if numbers else 0, token.call_count)

    def test_conflict_is_indeterminate_and_never_a_state_candidate(self) -> None:
        item = binding("gitlab")
        snapshot = page(item, [7])
        snapshot["observations"][0]["status"] = "conflict"
        snapshot["observations"][0]["state"] = None
        result = known.audit(
            item, 0, bridge=lambda *_: snapshot,
            fetch=lambda *_: detail("gitlab", 7), token_reader=lambda _: "synthetic-token",
        )
        self.assertEqual("indeterminate", result["requests"][0]["comparison"])
        self.assertEqual([], result["possible_missed_state_transition_numbers"])

    def test_preflight_binding_or_page_failure_precedes_token_and_network(self) -> None:
        item = binding("github")
        invalid = [page(item, [7]), page(item, [7, 7]), page(item, list(range(1, 12)))]
        invalid[0]["external_repository_id"] = "54321"
        for snapshot in invalid:
            with self.subTest(snapshot=snapshot):
                token = mock.Mock(side_effect=AssertionError("token should not be read"))
                fetch = mock.Mock(side_effect=AssertionError("network should not happen"))
                with self.assertRaises(readback.ReadbackError):
                    known.audit(item, 0, bridge=lambda *_: snapshot, fetch=fetch, token_reader=token)
                token.assert_not_called()
                fetch.assert_not_called()

    def test_postcheck_requires_exact_binding_page_and_has_more(self) -> None:
        item = binding("github")
        for changed in ("binding", "numbers", "has_more", "after"):
            with self.subTest(changed=changed):
                first = page(item, list(range(1, 11)), has_more=True)
                second = page(item, list(range(1, 11)), has_more=True)
                if changed == "binding":
                    second["project_id"] = 999
                elif changed == "numbers":
                    second = page(item, list(range(1, 10)) + [11], has_more=True)
                elif changed == "has_more":
                    second["has_more"] = False
                else:
                    second["after_number"] = 1
                bridge = mock.Mock(side_effect=[first, second])
                with self.assertRaises(readback.ReadbackError):
                    known.audit(
                        item, 0, bridge=bridge,
                        fetch=lambda _host, path, _headers: detail("github", int(path.split("/")[-1])),
                        token_reader=lambda _: "synthetic-token",
                    )
                self.assertEqual(2, bridge.call_count)

    def test_has_more_requires_a_full_ten_number_page(self) -> None:
        item = binding("github")
        for count in range(10):
            with self.subTest(count=count):
                snapshot = page(item, list(range(1, count + 1)), has_more=True)
                with self.assertRaises(readback.ReadbackError):
                    known._checked_page(item, 0, snapshot)

    def test_final_observation_is_used_after_concurrent_journal_append(self) -> None:
        item = binding("github")
        first = page(item, [7], state="open")
        second = page(item, [7], state="closed")
        result = known.audit(
            item, 0, bridge=mock.Mock(side_effect=[first, second]),
            fetch=lambda *_: detail("github", 7),
            token_reader=lambda _: "synthetic-token",
        )
        self.assertEqual("different", result["requests"][0]["comparison"])
        self.assertEqual("closed", result["requests"][0]["journal_state"])

    def test_bridge_projection_rejects_title_url_body_and_malformed_observations(self) -> None:
        item = binding("github")
        for key in ("title", "url", "body"):
            with self.subTest(key=key):
                snapshot = page(item, [7])
                snapshot["observations"][0][key] = "private value"
                with self.assertRaises(readback.ReadbackError):
                    known._checked_page(item, 0, snapshot)
        for bad in (True, [], "unknown"):
            snapshot = page(item, [7])
            snapshot["observations"][0]["state"] = bad
            with self.assertRaises(readback.ReadbackError):
                known._checked_page(item, 0, snapshot)

    def test_provider_or_bridge_failure_has_no_result(self) -> None:
        item = binding("github")
        for failing in ("provider", "final_bridge"):
            with self.subTest(failing=failing):
                final = page(item, [7]) if failing == "provider" else {"status": "unavailable"}
                bridge = mock.Mock(side_effect=[page(item, [7]), final])
                def fetch(*_args: object) -> dict:
                    if failing == "provider":
                        raise readback.ReadbackError("provider_unavailable")
                    return detail("github", 7)
                with self.assertRaises(readback.ReadbackError):
                    known.audit(item, 0, bridge=bridge, fetch=fetch,
                                token_reader=lambda _: "synthetic-token")

    def test_all_four_provider_detail_identity_mismatches_fail_closed(self) -> None:
        for provider in ("github", "gitlab", "bitbucket", "azure_devops"):
            with self.subTest(provider=provider):
                item = binding(provider)
                wrong = detail(provider, 7)
                if provider == "github":
                    wrong["base"]["repo"]["id"] = 999
                elif provider == "gitlab":
                    wrong["target_project_id"] = 999
                elif provider == "bitbucket":
                    wrong["destination"]["repository"]["uuid"] = "wrong"
                else:
                    wrong["repository"]["project"]["id"] = "wrong"
                with self.assertRaises(readback.ReadbackError):
                    known.audit(item, 0, bridge=lambda *_: page(item, [7]),
                                fetch=lambda *_: wrong, token_reader=lambda _: "synthetic-token")

    def test_invalid_decimal_cursor_and_connection_id(self) -> None:
        invalid = ("", "00", "01", "-1", "+1", " 1", "1 ", "１", "١", "9223372036854775808", "1" * 20)
        for raw in invalid:
            with self.subTest(raw=raw):
                with self.assertRaises(readback.ReadbackError):
                    known._decimal(raw, zero_allowed=True)
        self.assertEqual(0, known._decimal("0", zero_allowed=True))
        self.assertEqual(readback.MAX_ID, known._decimal(str(readback.MAX_ID), zero_allowed=True))
        with self.assertRaises(readback.ReadbackError):
            known._decimal("0", zero_allowed=False)

    def test_all_cli_failures_have_empty_stdout_and_machine_error(self) -> None:
        item = binding("github")
        cases = [
            ([], "argument_invalid"),
            (["--unknown"], "argument_invalid"),
            (["--config", "/unused", "--connection-id", "41", "--after-number", "01", "--fetch"], "argument_invalid"),
            (["--config", "/unused", "--connection-id", "41", "--after-number", "0"], "fetch_required"),
            (["--config", "/unused", "--connection-id", "41", "--after-number", "0", "--fetch"], "snapshot_changed"),
        ]
        for arguments, expected in cases:
            with self.subTest(arguments=arguments):
                stdout, stderr = io.StringIO(), io.StringIO()
                with mock.patch.object(sys, "argv", ["known_audit", *arguments]):
                    with mock.patch.object(readback, "read_config", return_value=item):
                        with mock.patch.object(known, "audit", side_effect=readback.ReadbackError("snapshot_changed")):
                            with redirect_stdout(stdout), redirect_stderr(stderr):
                                code = known.main()
                self.assertEqual(2, code)
                self.assertEqual("", stdout.getvalue())
                self.assertEqual({"status": "refused", "code": expected}, json.loads(stderr.getvalue()))
                self.assertEqual(1, stderr.getvalue().count("\n"))

    def test_output_size_failure_has_no_stdout(self) -> None:
        item = binding("github")
        arguments = ["known_audit", "--config", "/unused", "--connection-id", "41",
                     "--after-number", "0", "--fetch"]
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", arguments):
            with mock.patch.object(readback, "read_config", return_value=item):
                with mock.patch.object(known, "audit", return_value={"large": "x" * 100}):
                    with mock.patch.object(known, "MAX_OUTPUT_BYTES", 16):
                        with redirect_stdout(stdout), redirect_stderr(stderr):
                            code = known.main()
        self.assertEqual(2, code)
        self.assertEqual("", stdout.getvalue())
        self.assertEqual({"status": "refused", "code": "response_too_large"}, json.loads(stderr.getvalue()))

    def test_repeated_read_does_not_mutate_state(self) -> None:
        item = binding("azure_devops")
        bridge = mock.Mock(return_value=page(item, [7]))
        fetch = mock.Mock(return_value=detail("azure_devops", 7))
        first = known.audit(item, 0, bridge=bridge, fetch=fetch,
                            token_reader=lambda _: "synthetic-token")
        second = known.audit(item, 0, bridge=bridge, fetch=fetch,
                             token_reader=lambda _: "synthetic-token")
        self.assertEqual(first["requests"], second["requests"])
        self.assertFalse(first["persisted"])
        self.assertEqual(4, bridge.call_count)
        self.assertEqual(2, fetch.call_count)


if __name__ == "__main__":
    unittest.main()
