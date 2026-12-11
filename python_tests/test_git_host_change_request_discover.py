# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline first-page discovery tests for four fixed provider APIs."""

from __future__ import annotations

import copy
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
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


def terminal_detail(provider: str, number: int, state: str) -> dict:
    value = detail(provider, number)
    if provider == "github":
        value["state"] = "closed"
        value["merged"] = state == "merged"
    elif provider == "gitlab":
        value["state"] = state
    elif provider == "bitbucket":
        value["state"] = {
            "closed": "DECLINED", "superseded": "SUPERSEDED", "merged": "MERGED"
        }[state]
    else:
        value["status"] = {"closed": "abandoned", "merged": "completed"}[state]
    return value


def bounded_page(provider: str, numbers: list[int], page: int, *, next_page: int | None = None) -> object:
    payload = list_payload(provider, numbers)
    if provider == "bitbucket":
        payload["page"] = page
        payload["pagelen"] = 10
        if next_page is not None:
            payload["next"] = (
                "https://api.bitbucket.org/2.0/repositories/workspace/repo/pullrequests"
                f"?state=OPEN&pagelen=10&page={next_page}"
            )
    return payload


class DiscoveryTest(unittest.TestCase):
    def test_terminal_first_page_uses_fixed_provider_filters_and_detail_paths(self) -> None:
        filters = {
            "github": {
                "closed": "/repos/example/sync/pulls?state=closed&per_page=10&page=1",
                "merged": "/repos/example/sync/pulls?state=closed&per_page=10&page=1",
            },
            "gitlab": {
                "closed": "/api/v4/projects/12345/merge_requests?state=closed&per_page=10&page=1",
                "merged": "/api/v4/projects/12345/merge_requests?state=merged&per_page=10&page=1",
            },
            "bitbucket": {
                "closed": "/2.0/repositories/workspace/repo/pullrequests?state=DECLINED&state=SUPERSEDED&pagelen=10&page=1",
                "merged": "/2.0/repositories/workspace/repo/pullrequests?state=MERGED&pagelen=10&page=1",
            },
            "azure_devops": {
                "closed": "/example/project/_apis/git/repositories/f5f5f5f5-aaaa-bbbb-cccc-d6d6d6d6d6d6/pullrequests?searchCriteria.status=abandoned&$top=10&$skip=0&api-version=7.1",
                "merged": "/example/project/_apis/git/repositories/f5f5f5f5-aaaa-bbbb-cccc-d6d6d6d6d6d6/pullrequests?searchCriteria.status=completed&$top=10&$skip=0&api-version=7.1",
            },
        }
        for provider, states in filters.items():
            for state, expected_path in states.items():
                with self.subTest(provider=provider, state=state):
                    item = binding(provider)
                    calls: list[tuple[str, str]] = []
                    observed = mock.Mock(return_value=metadata(item, [7]))
                    active = mock.Mock(return_value=metadata(item))

                    def fetch_list(host: str, path: str, _headers: dict) -> object:
                        calls.append((host, path))
                        return list_payload(provider, [7], malicious_link=True)

                    def fetch_detail(host: str, path: str, _headers: dict) -> dict:
                        calls.append((host, path))
                        return terminal_detail(provider, 7, state)

                    result = discover.discover(
                        item, state=state, binding_bridge=active, observed_bridge=observed,
                        fetch_list=fetch_list, fetch_detail=fetch_detail,
                        token_reader=lambda _: "synthetic-token",
                    )
                    self.assertEqual(expected_path, calls[0][1])
                    self.assertEqual(2, len(calls))
                    self.assertEqual(1, result["listed_terminal"])
                    self.assertEqual(1, result[f"verified_{state}"])
                    self.assertEqual(state, result["requested_state"])
                    self.assertEqual([7], [entry["number"] for entry in result["requests"]])
                    self.assertEqual([], result["possible_missing_event_numbers"])
                    self.assertEqual("first_provider_filter_page_only", result["coverage"])
                    self.assertFalse(result["authoritative"])
                    self.assertFalse(result["persisted"])
                    self.assertNotIn("synthetic-token", json.dumps(result))
                    self.assertNotIn("127.0.0.1", json.dumps(result))
                    self.assertEqual(2, active.call_count)
                    observed.assert_called_once_with(41, [7])

    def test_github_terminal_modes_classify_mixed_closed_page_without_claiming_full_coverage(self) -> None:
        item = binding("github")
        for requested, selected in (("closed", [7, 9]), ("merged", [8])):
            with self.subTest(requested=requested):
                observed = mock.Mock(return_value=metadata(item, []))
                details = mock.Mock(side_effect=lambda _host, path, _headers: terminal_detail(
                    "github", int(path.split("/")[-1]), "merged" if path.endswith("/8") else "closed"
                ))
                result = discover.discover(
                    item, state=requested,
                    binding_bridge=lambda _: metadata(item), observed_bridge=observed,
                    fetch_list=lambda *_: list_payload("github", [7, 8, 9]),
                    fetch_detail=details, token_reader=lambda _: "synthetic-token",
                )
                self.assertEqual(3, result["listed_terminal"])
                self.assertEqual(len(selected), result[f"verified_{requested}"])
                self.assertEqual(selected, [entry["number"] for entry in result["requests"]])
                self.assertEqual(selected, result["possible_missing_event_numbers"])
                self.assertEqual("first_provider_filter_page_only", result["coverage"])
                self.assertEqual(3, details.call_count)
                observed.assert_called_once_with(41, selected)

    def test_bitbucket_closed_filter_accepts_declined_and_superseded(self) -> None:
        item = binding("bitbucket")
        details = mock.Mock(side_effect=lambda _host, path, _headers: terminal_detail(
            "bitbucket", int(path.split("/")[-1]),
            "superseded" if path.endswith("/8") else "closed",
        ))
        result = discover.discover(
            item, state="closed", binding_bridge=lambda _: metadata(item),
            observed_bridge=lambda _id, numbers: metadata(item, numbers),
            fetch_list=lambda *_: list_payload("bitbucket", [7, 8]),
            fetch_detail=details, token_reader=lambda _: "synthetic-token",
        )
        self.assertEqual(2, details.call_count)
        self.assertEqual(2, result["listed_terminal"])
        self.assertEqual(2, result["verified_closed"])
        self.assertEqual([7, 8], [entry["number"] for entry in result["requests"]])

    def test_other_provider_terminal_filter_rejects_the_opposite_terminal_state(self) -> None:
        for provider in ("gitlab", "bitbucket", "azure_devops"):
            item = binding(provider)
            for requested, returned in (("closed", "merged"), ("merged", "closed")):
                with self.subTest(provider=provider, requested=requested):
                    observed = mock.Mock(side_effect=AssertionError("journal must not be read"))
                    with self.assertRaises(readback.ReadbackError):
                        discover.discover(
                            item, state=requested, binding_bridge=lambda _: metadata(item),
                            observed_bridge=observed,
                            fetch_list=lambda *_: list_payload(provider, [7]),
                            fetch_detail=lambda *_: terminal_detail(provider, 7, returned),
                            token_reader=lambda _: "synthetic-token",
                        )
                    observed.assert_not_called()

    def test_terminal_full_page_and_final_binding_revocation_remain_bounded(self) -> None:
        item = binding("gitlab")
        details = mock.Mock(side_effect=lambda _host, path, _headers: terminal_detail(
            "gitlab", int(path.split("/")[-1]), "merged"
        ))
        listing = mock.Mock(return_value=list_payload("gitlab", list(range(1, 11))))
        result = discover.discover(
            item, state="merged", binding_bridge=lambda _: metadata(item),
            observed_bridge=lambda _id, numbers: metadata(item, numbers),
            fetch_list=listing, fetch_detail=details, token_reader=lambda _: "synthetic-token",
        )
        listing.assert_called_once()
        self.assertEqual(10, details.call_count)
        self.assertEqual(10, result["listed_terminal"])
        self.assertEqual(10, result["verified_merged"])

        active = mock.Mock(side_effect=[metadata(item), {"status": "unavailable"}])
        with self.assertRaises(readback.ReadbackError):
            discover.discover(
                item, state="merged", binding_bridge=active,
                observed_bridge=lambda _id, numbers: metadata(item, numbers),
                fetch_list=lambda *_: list_payload("gitlab", [7]),
                fetch_detail=lambda *_: terminal_detail("gitlab", 7, "merged"),
                token_reader=lambda _: "synthetic-token",
            )
        self.assertEqual(2, active.call_count)

    def test_terminal_empty_page_reads_no_detail_and_reports_no_candidates(self) -> None:
        for provider in ("github", "gitlab", "bitbucket", "azure_devops"):
            with self.subTest(provider=provider):
                item = binding(provider)
                details = mock.Mock(side_effect=AssertionError("empty page has no details"))
                observed = mock.Mock(return_value=metadata(item, []))
                result = discover.discover(
                    item, state="closed", binding_bridge=lambda _: metadata(item),
                    observed_bridge=observed,
                    fetch_list=lambda *_: list_payload(provider, []), fetch_detail=details,
                    token_reader=lambda _: "synthetic-token",
                )
                details.assert_not_called()
                observed.assert_called_once_with(41, [])
                self.assertEqual(0, result["listed_terminal"])
                self.assertEqual(0, result["verified_closed"])
                self.assertEqual([], result["requests"])
                self.assertEqual([], result["possible_missing_event_numbers"])

    def test_terminal_detail_state_drift_and_repository_mismatch_fail_closed(self) -> None:
        for provider in ("github", "gitlab", "bitbucket", "azure_devops"):
            item = binding(provider)
            for state in ("closed", "merged"):
                for defect in ("open", "identity"):
                    with self.subTest(provider=provider, state=state, defect=defect):
                        value = detail(provider, 7) if defect == "open" else terminal_detail(provider, 7, state)
                        if defect == "identity":
                            if provider == "github":
                                value["base"]["repo"]["id"] = 999
                            elif provider == "gitlab":
                                value["target_project_id"] = 999
                            elif provider == "bitbucket":
                                value["destination"]["repository"]["uuid"] = "wrong"
                            else:
                                value["repository"]["project"]["id"] = "wrong"
                        observed = mock.Mock(side_effect=AssertionError("journal must not be read"))
                        with self.assertRaises(readback.ReadbackError):
                            discover.discover(
                                item, state=state, binding_bridge=lambda _: metadata(item),
                                observed_bridge=observed,
                                fetch_list=lambda *_: list_payload(provider, [7]),
                                fetch_detail=lambda *_: value,
                                token_reader=lambda _: "synthetic-token",
                            )
                        observed.assert_not_called()

    def test_terminal_invalid_state_or_pages_fails_before_binding_and_cli_config(self) -> None:
        item = binding("github")
        active = mock.Mock(side_effect=AssertionError("binding must not be read"))
        for state, pages, error in (("all", 1, "state_invalid"), (True, 1, "state_invalid"),
                                    ("closed", 2, "page_invalid"), ("merged", 2, "page_invalid")):
            with self.subTest(state=state, pages=pages):
                with self.assertRaisesRegex(readback.ReadbackError, error):
                    discover.discover(item, state=state, pages=pages, binding_bridge=active)
        active.assert_not_called()
        for state, pages, error in (("all", "1", "state_invalid"),
                                    ("closed", "2", "page_invalid")):
            with self.subTest(cli_state=state, pages=pages):
                output, errors = io.StringIO(), io.StringIO()
                with mock.patch("sys.argv", ["discover", "--config", "/private/config.json",
                                             "--connection-id", "41", "--state", state,
                                             "--pages", pages, "--fetch"]), \
                     mock.patch.object(discover.readback, "read_config") as config, \
                     redirect_stdout(output), redirect_stderr(errors):
                    self.assertEqual(2, discover.main())
                config.assert_not_called()
                self.assertEqual("", output.getvalue())
                self.assertIn(error, errors.getvalue())

    def test_two_bounded_pages_use_fixed_paths_and_per_page_bridge(self) -> None:
        second_paths = {
            "github": "/repos/example/sync/pulls?state=open&per_page=10&page=2",
            "gitlab": "/api/v4/projects/12345/merge_requests?state=opened&per_page=10&page=2",
            "bitbucket": "/2.0/repositories/workspace/repo/pullrequests?state=OPEN&pagelen=10&page=2",
            "azure_devops": "/example/project/_apis/git/repositories/f5f5f5f5-aaaa-bbbb-cccc-d6d6d6d6d6d6/pullrequests?searchCriteria.status=active&$top=10&$skip=10&api-version=7.1",
        }
        for provider, second_path in second_paths.items():
            with self.subTest(provider=provider):
                item = binding(provider)
                list_paths: list[str] = []
                detail_paths: list[str] = []
                observed_pages: list[list[int]] = []
                active = mock.Mock(return_value=metadata(item))

                def fetch_list(_host: str, path: str, _headers: dict) -> object:
                    list_paths.append(path)
                    page = len(list_paths)
                    return bounded_page(
                        provider, list(range(1, 11)) if page == 1 else [11, 12], page,
                        next_page=2 if page == 1 else None,
                    )

                def fetch_detail(_host: str, path: str, _headers: dict) -> dict:
                    detail_paths.append(path)
                    return detail(provider, int(path.split("pullrequests/")[-1].split("?")[0])
                                  if provider in {"bitbucket", "azure_devops"}
                                  else int(path.split("/")[-1]))

                def observed(_id: int, numbers: list[int]) -> dict:
                    observed_pages.append(numbers)
                    return metadata(item, [number for number in numbers if number % 2 == 0])

                result = discover.discover(
                    item, pages=2, binding_bridge=active, observed_bridge=observed,
                    fetch_list=fetch_list, fetch_detail=fetch_detail,
                    token_reader=lambda _: "synthetic-token",
                )
                self.assertEqual(second_path, list_paths[1])
                self.assertEqual(2, len(list_paths))
                self.assertEqual(12, len(detail_paths))
                self.assertEqual([list(range(1, 11)), [11, 12]], observed_pages)
                self.assertEqual(2, active.call_count)
                self.assertEqual("bounded_pages_only", result["coverage"])
                self.assertEqual(2, result["pages_fetched"])
                self.assertEqual(2, result["max_pages"])
                self.assertEqual(12, result["verified_open"])
                self.assertEqual([1, 3, 5, 7, 9, 11], result["possible_missing_event_numbers"])
                self.assertFalse(result["authoritative"])
                self.assertFalse(result["persisted"])
                self.assertNotIn("synthetic-token", json.dumps(result))
                self.assertNotIn("http://127.0.0.1", json.dumps(result))

    def test_two_pages_stop_after_short_first_page(self) -> None:
        for provider in ("github", "gitlab", "bitbucket", "azure_devops"):
            for numbers in ([], [7, 8]):
                with self.subTest(provider=provider, count=len(numbers)):
                    item = binding(provider)
                    fetch_list = mock.Mock(return_value=bounded_page(provider, numbers, 1))
                    result = discover.discover(
                        item, pages=2, binding_bridge=lambda _: metadata(item),
                        observed_bridge=lambda _id, values: metadata(item, values),
                        fetch_list=fetch_list, fetch_detail=lambda _host, path, _headers: detail(
                            provider, int(path.split("pullrequests/")[-1].split("?")[0])
                            if provider in {"bitbucket", "azure_devops"} else int(path.split("/")[-1])
                        ), token_reader=lambda _: "synthetic-token",
                    )
                    fetch_list.assert_called_once()
                    self.assertEqual(1, result["pages_fetched"])
                    self.assertEqual(len(numbers), result["verified_open"])

    def test_bitbucket_next_must_match_exact_api_origin_path_and_numeric_page(self) -> None:
        item = binding("bitbucket")
        base = "https://api.bitbucket.org/2.0/repositories/workspace/repo/pullrequests"
        hostile = (
            f"{base.replace('api.bitbucket.org', '127.0.0.1')}?state=OPEN&pagelen=10&page=2",
            f"{base.replace('api.bitbucket.org', 'api.bitbucket.org:8443')}?state=OPEN&pagelen=10&page=2",
            f"{base.replace('api.bitbucket.org', 'user@api.bitbucket.org')}?state=OPEN&pagelen=10&page=2",
            f"{base.replace('/workspace/repo/', '/workspace%2Frepo/')}?state=OPEN&pagelen=10&page=2",
            f"{base}?state=OPEN&pagelen=10&page=opaque",
            f"{base}?state=OPEN&pagelen=10&page=2&redirect=http://127.0.0.1",
            f"{base}?state=OPEN&pagelen=10&page=2&page=2",
            f"{base}?state=OPEN&pagelen=10&page=2#fragment",
            f"{base}?state=OPEN&pagelen=10&page=2#",
            f"http://api.bitbucket.org/2.0/repositories/workspace/repo/pullrequests?state=OPEN&pagelen=10&page=2",
        )
        for link in hostile:
            with self.subTest(link=link):
                first = bounded_page("bitbucket", [7], 1)
                first["next"] = link
                fetch_detail = mock.Mock(side_effect=AssertionError("detail must not happen"))
                with self.assertRaises(readback.ReadbackError):
                    discover.discover(
                        item, pages=2, binding_bridge=lambda _: metadata(item),
                        observed_bridge=lambda *_: metadata(item, []),
                        fetch_list=lambda *_: first, fetch_detail=fetch_detail,
                        token_reader=lambda _: "synthetic-token",
                    )
                fetch_detail.assert_not_called()

    def test_bitbucket_page_metadata_and_empty_next_fail_closed(self) -> None:
        item = binding("bitbucket")
        invalid = (
            {"page": 2}, {"page": True}, {"pagelen": 20}, {"pagelen": "10"},
            {"next": "https://api.bitbucket.org/2.0/repositories/workspace/repo/pullrequests?state=OPEN&pagelen=10&page=2", "empty": True},
        )
        for defect in invalid:
            with self.subTest(defect=defect):
                first = bounded_page("bitbucket", [] if defect.get("empty") else [7], 1)
                first.update({key: value for key, value in defect.items() if key != "empty"})
                with self.assertRaises(readback.ReadbackError):
                    discover.discover(
                        item, pages=2, binding_bridge=lambda _: metadata(item),
                        observed_bridge=lambda *_: metadata(item, []),
                        fetch_list=lambda *_: first,
                        fetch_detail=lambda *_: detail("bitbucket", 7),
                        token_reader=lambda _: "synthetic-token",
                    )

    def test_bitbucket_full_second_page_validates_unfetched_third_link(self) -> None:
        item = binding("bitbucket")
        lists = iter((bounded_page("bitbucket", list(range(1, 11)), 1, next_page=2),
                      bounded_page("bitbucket", list(range(11, 21)), 2, next_page=3)))
        fetch_list = mock.Mock(side_effect=lambda *_: next(lists))
        result = discover.discover(
            item, pages=2, binding_bridge=lambda _: metadata(item),
            observed_bridge=lambda _id, numbers: metadata(item, numbers),
            fetch_list=fetch_list,
            fetch_detail=lambda _host, path, _headers: detail("bitbucket", int(path.split("pullrequests/")[-1])),
            token_reader=lambda _: "synthetic-token",
        )
        self.assertEqual(2, fetch_list.call_count)
        self.assertEqual(20, result["verified_open"])
        self.assertEqual(2, result["pages_fetched"])
        self.assertEqual("bounded_pages_only", result["coverage"])

    def test_cli_rejects_invalid_pages_before_loading_config(self) -> None:
        output, errors = io.StringIO(), io.StringIO()
        with mock.patch("sys.argv", ["discover", "--config", "/private/config.json",
                                     "--connection-id", "41", "--pages", "3", "--fetch"]), \
             mock.patch.object(discover.readback, "read_config") as config, \
             redirect_stdout(output), redirect_stderr(errors):
            self.assertEqual(2, discover.main())
        config.assert_not_called()
        self.assertEqual("", output.getvalue())
        self.assertIn("page_invalid", errors.getvalue())

    def test_duplicate_across_pages_and_final_binding_revocation_fail_closed(self) -> None:
        item = binding("github")
        for defect in ("duplicate", "revoked"):
            with self.subTest(defect=defect):
                lists = iter((list(range(1, 11)), [10] if defect == "duplicate" else [11]))
                active = mock.Mock(side_effect=[metadata(item),
                                                {"status": "unavailable"} if defect == "revoked" else metadata(item)])
                with self.assertRaises(readback.ReadbackError):
                    discover.discover(
                        item, pages=2, binding_bridge=active,
                        observed_bridge=lambda _id, numbers: metadata(item, numbers),
                        fetch_list=lambda *_: list_payload("github", next(lists)),
                        fetch_detail=lambda _host, path, _headers: detail("github", int(path.split("/")[-1])),
                        token_reader=lambda _: "synthetic-token",
                    )

    def test_invalid_page_budget_fails_before_binding_or_network(self) -> None:
        item = binding("github")
        active = mock.Mock(side_effect=AssertionError("binding bridge must not happen"))
        for pages in (0, 3, True, "2"):
            with self.subTest(pages=pages):
                with self.assertRaisesRegex(readback.ReadbackError, "page_invalid"):
                    discover.discover(item, pages=pages, binding_bridge=active)
        active.assert_not_called()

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

    def test_audit_two_page_uses_only_vetted_bitbucket_continuation(self) -> None:
        item = binding("bitbucket")
        base = "https://api.bitbucket.org/2.0/repositories/workspace/repo/pullrequests"
        link = f"{base}?state=OPEN&pagelen=10&page=opaque_cursor-ABC_="
        first = bounded_page("bitbucket", list(range(1, 11)), 1)
        first["next"] = link
        second = bounded_page("bitbucket", [11, 12], 2)
        paths: list[str] = []
        captured: list[dict] = []

        def fetch_list(_host: str, path: str, _headers: dict) -> object:
            paths.append(path)
            return first if len(paths) == 1 else second

        result = discover.discover(
            item, pages=2, audit_two_page=True, capture_pages=captured,
            binding_bridge=lambda _: metadata(item),
            observed_bridge=lambda _, numbers: metadata(item, numbers),
            fetch_list=fetch_list,
            fetch_detail=lambda _, path, __: detail("bitbucket", int(path.split("/")[-1].split("?")[0])),
            token_reader=lambda _: "synthetic-token",
        )
        self.assertEqual(2, result["pages_fetched"])
        self.assertEqual("/2.0/repositories/workspace/repo/pullrequests?state=OPEN&pagelen=10&page=opaque_cursor-ABC_=", paths[1])
        self.assertEqual(link, captured[0]["continuation_link"])
        self.assertEqual(list(range(1, 11)), captured[0]["listed_numbers"])
        with self.assertRaises(readback.ReadbackError):
            discover._bitbucket_has_next(item, first, 1, list(range(1, 11)))

    def test_audit_two_page_rejects_bitbucket_next_link_variants(self) -> None:
        item = binding("bitbucket")
        base = "https://api.bitbucket.org/2.0/repositories/workspace/repo/pullrequests"
        invalid = (
            base.replace("api.bitbucket.org", "127.0.0.1") + "?state=OPEN&pagelen=10&page=2",
            base.replace("api.bitbucket.org", "api.bitbucket.org:8443") + "?state=OPEN&pagelen=10&page=2",
            base.replace("/workspace/repo/", "/workspace%2Frepo/") + "?state=OPEN&pagelen=10&page=2",
            base + "?state=OPEN&pagelen=10&page=3",
            base + "?state=OPEN&pagelen=10&page=02",
            base + "?state=OPEN&pagelen=10&page=cursor%2Fother",
            base + "?state=OPEN&pagelen=10&page=2&page=2",
            base + "?state=OPEN&pagelen=10&page=2&redirect=internal",
            base + "?state=MERGED&pagelen=10&page=2",
            base + "?state=OPEN&pagelen=10&page=2#",
            "http://api.bitbucket.org/2.0/repositories/workspace/repo/pullrequests?state=OPEN&pagelen=10&page=2",
        )
        for link in invalid:
            with self.subTest(link=link), self.assertRaises(readback.ReadbackError):
                discover._audit_bitbucket_next(item, {"page": 1, "pagelen": 10, "next": link}, [7])


if __name__ == "__main__":
    unittest.main()
