# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline first-page discovery tests for four fixed provider APIs."""

from __future__ import annotations

import copy
import json
import unittest
from unittest import mock

from tools import git_host_change_request_discover as discover
from tools import git_host_change_request_readback as readback
from test_git_host_change_request_readback import binding, provider_payload


def metadata(item: readback.Binding, observed: list[int] | None = None) -> dict:
    result = {
        "status": "ready", "connection_id": item.connection_id,
        "project_id": item.project_id, "provider": item.provider,
        "provider_instance": item.provider_instance,
        "external_repository_id": item.external_repository_id,
    }
    if observed is not None:
        result["observed_numbers"] = observed
    return result


def list_payload(provider: str, numbers: list[int], *, malicious_link: bool = False) -> object:
    key = {"github": "number", "gitlab": "iid", "bitbucket": "id", "azure_devops": "pullRequestId"}[provider]
    values = [{key: number, "html_url": "http://127.0.0.1/private"} for number in numbers]
    if provider in {"github", "gitlab"}:
        return values
    result = {"values" if provider == "bitbucket" else "value": values}
    if malicious_link:
        result["next"] = "http://127.0.0.1/private"
    return result


def detail(provider: str, number: int) -> dict:
    value = copy.deepcopy(provider_payload(provider))
    if number == 7:
        return value
    field = {"github": "number", "gitlab": "iid", "bitbucket": "id", "azure_devops": "pullRequestId"}[provider]
    value[field] = number
    if provider == "github":
        value["html_url"] = f"https://github.com/example/sync/pull/{number}"
    elif provider == "gitlab":
        value["web_url"] = f"https://gitlab.example.test/group/sync/-/merge_requests/{number}"
    elif provider == "bitbucket":
        value["links"]["html"]["href"] = f"https://bitbucket.org/workspace/repo/pull-requests/{number}"
    return value


class DiscoveryTest(unittest.TestCase):
    def test_four_provider_fixed_list_and_detail_paths_and_sanitized_result(self) -> None:
        expected = {
            "github": ("api.github.com", "/repos/example/sync/pulls?state=open&per_page=10&page=1"),
            "gitlab": ("gitlab.example.test", "/api/v4/projects/12345/merge_requests?state=opened&per_page=10&page=1"),
            "bitbucket": ("api.bitbucket.org", "/2.0/repositories/workspace/repo/pullrequests?state=OPEN&pagelen=10&page=1"),
            "azure_devops": ("dev.azure.com", "/example/project/_apis/git/repositories/f5f5f5f5-aaaa-bbbb-cccc-d6d6d6d6d6d6/pullrequests?searchCriteria.status=active&$top=10&$skip=0&api-version=7.1"),
        }
        for provider, endpoint in expected.items():
            with self.subTest(provider=provider):
                item = binding(provider)
                calls: list[tuple[str, str]] = []
                def fetch_list(host: str, path: str, _headers: dict) -> object:
                    calls.append((host, path))
                    return list_payload(provider, [7, 8], malicious_link=True)
                def fetch_detail(host: str, path: str, _headers: dict) -> dict:
                    calls.append((host, path))
                    return detail(provider, int(path.split("pullrequests/")[-1].split("?")[0]) if provider in {"bitbucket", "azure_devops"} else int(path.split("/")[-1]))
                observed = mock.Mock(return_value=metadata(item, [7]))
                result = discover.discover(
                    item, binding_bridge=lambda _: metadata(item), observed_bridge=observed,
                    fetch_list=fetch_list, fetch_detail=fetch_detail,
                    token_reader=lambda _: "synthetic-token",
                )
                self.assertEqual(endpoint, calls[0])
                self.assertEqual(3, len(calls))
                self.assertEqual([7, 8], [entry["number"] for entry in result["requests"]])
                self.assertEqual([8], result["possible_missing_event_numbers"])
                self.assertEqual("first_page_only", result["coverage"])
                self.assertFalse(result["authoritative"])
                self.assertFalse(result["persisted"])
                self.assertNotIn("synthetic-token", json.dumps(result))
                self.assertNotIn("Current", json.dumps(result))
                observed.assert_called_once_with(41, [7, 8])
                self.assertTrue(all("127.0.0.1" not in path for _, path in calls))

    def test_zero_and_ten_results_are_bounded_and_first_page_only(self) -> None:
        item = binding("github")
        for numbers in ([], list(range(1, 11))):
            with self.subTest(count=len(numbers)):
                details = mock.Mock(side_effect=lambda _host, path, _headers: detail("github", int(path.split("/")[-1])))
                result = discover.discover(
                    item, binding_bridge=lambda _: metadata(item),
                    observed_bridge=lambda _id, _numbers: metadata(item, []),
                    fetch_list=lambda *_: list_payload("github", numbers), fetch_detail=details,
                    token_reader=lambda _: "synthetic-token",
                )
                self.assertEqual(len(numbers), result["verified_open"])
                self.assertEqual("first_page_only", result["coverage"])
                self.assertEqual(len(numbers), details.call_count)

    def test_bad_list_shapes_and_numbers_fail_closed_before_detail(self) -> None:
        item = binding("github")
        invalid = [None, {}, [{"number": True}], [{"number": 0}], [{"number": 2**63}],
                   [{"number": 7}, {"number": 7}], [{"number": 7}] * 11, ["7"]]
        for payload in invalid:
            with self.subTest(payload=payload):
                detail_fetch = mock.Mock(side_effect=AssertionError("detail must not happen"))
                with self.assertRaises(readback.ReadbackError):
                    discover.discover(
                        item, binding_bridge=lambda _: metadata(item),
                        observed_bridge=lambda *_: metadata(item, []),
                        fetch_list=lambda *_: payload, fetch_detail=detail_fetch,
                        token_reader=lambda _: "synthetic-token",
                    )
                detail_fetch.assert_not_called()

    def test_preflight_mismatch_precedes_token_and_network(self) -> None:
        item = binding("github")
        wrong = metadata(item)
        wrong["external_repository_id"] = "54321"
        token = mock.Mock(side_effect=AssertionError("token must not be read"))
        fetch = mock.Mock(side_effect=AssertionError("network must not happen"))
        with self.assertRaises(readback.ReadbackError):
            discover.discover(item, binding_bridge=lambda _: wrong, fetch_list=fetch, token_reader=token)
        token.assert_not_called()
        fetch.assert_not_called()

    def test_detail_identity_closed_state_and_final_revocation_fail_closed(self) -> None:
        for provider in ("github", "gitlab", "bitbucket", "azure_devops"):
            item = binding(provider)
            for defect in ("identity", "closed", "revoked"):
                with self.subTest(provider=provider, defect=defect):
                    value = detail(provider, 7)
                    if defect == "identity":
                        if provider == "github":
                            value["base"]["repo"]["id"] = 999
                        elif provider == "gitlab":
                            value["target_project_id"] = 999
                        elif provider == "bitbucket":
                            value["destination"]["repository"]["uuid"] = "wrong"
                        else:
                            value["repository"]["project"]["id"] = "wrong"
                    elif defect == "closed":
                        value["state" if provider != "azure_devops" else "status"] = {
                            "github": "closed", "gitlab": "closed", "bitbucket": "DECLINED", "azure_devops": "abandoned"
                        }[provider]
                    final = {"status": "unavailable"} if defect == "revoked" else metadata(item, [])
                    with self.assertRaises(readback.ReadbackError):
                        discover.discover(
                            item, binding_bridge=lambda _: metadata(item),
                            observed_bridge=lambda *_: final,
                            fetch_list=lambda *_: list_payload(provider, [7]),
                            fetch_detail=lambda *_: value, token_reader=lambda _: "synthetic-token",
                        )

    def test_final_journal_numbers_must_be_unique_requested_integers(self) -> None:
        item = binding("github")
        for observed in ([8], [7, 7], [True], [2**63], "7"):
            with self.subTest(observed=observed):
                with self.assertRaises(readback.ReadbackError):
                    discover.discover(
                        item, binding_bridge=lambda _: metadata(item),
                        observed_bridge=lambda *_: metadata(item, observed),
                        fetch_list=lambda *_: list_payload("github", [7]),
                        fetch_detail=lambda *_: detail("github", 7),
                        token_reader=lambda _: "synthetic-token",
                    )


if __name__ == "__main__":
    unittest.main()
