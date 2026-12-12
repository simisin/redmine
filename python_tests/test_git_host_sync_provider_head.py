# SPDX-License-Identifier: GPL-2.0-or-later
"""Offline identity, branch, and no-write tests for provider-head readback."""

from __future__ import annotations

import copy
import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest import mock

from tools import git_host_sync_provider_head as head
from tools import git_host_change_request_readback as readback


BITBUCKET_ID = "{673a6070-3421-46c9-9d48-90745f7bfe8e}"
AZURE_ID = "f5f5f5f5-aaaa-bbbb-cccc-d6d6d6d6d6d6"
AZURE_PROJECT_ID = "11111111-2222-3333-4444-555555555555"
SHA = "a" * 40
REF = "refs/heads/feature/release"


def binding(provider: str) -> readback.Binding:
    common = {"connection_id": 41, "project_id": 5, "provider": provider, "token_file": Path("/private/token")}
    values = {
        "github": ("github.com", "12345", "example/sync", None),
        "gitlab": ("gitlab.com", "12345", "group/subgroup/sync", None),
        "bitbucket": ("bitbucket.org", BITBUCKET_ID, "workspace/repo", None),
        "azure_devops": ("dev.azure.com/example", AZURE_ID, "example/project/repo", AZURE_PROJECT_ID),
    }
    instance, external_id, path, project_id = values[provider]
    return readback.Binding(
        **common, provider_instance=instance, external_repository_id=external_id,
        repository_path=path, external_project_id=project_id,
    )


def mirror_config(item: readback.Binding) -> tuple[Path, str, str, str]:
    if item.provider == "azure_devops":
        remote = "https://dev.azure.com/example/project/_git/repo"
    else:
        remote = f"https://{item.provider_instance}/{item.repository_path}.git"
    return Path("/private/mirror.git"), item.provider, remote, REF


def bridge_result(item: readback.Binding, checkpoint_ref: str | None = None, checkpoint_sha: str | None = None) -> dict:
    return {
        "status": "ready", "connection_id": 41, "repository_id": 72,
        "project_id": 5, "provider": item.provider,
        "provider_instance": item.provider_instance,
        "external_repository_id": item.external_repository_id,
        "checkpoint_ref": checkpoint_ref, "checkpoint_sha": checkpoint_sha,
        "binding_sha256": "a" * 64, "work_present": False,
    }


def metadata(item: readback.Binding) -> dict:
    if item.provider == "github":
        return {"id": 12345, "full_name": item.repository_path, "url": "https://evil.invalid/"}
    if item.provider == "gitlab":
        return {"id": 12345, "path_with_namespace": item.repository_path,
                "_links": {"repo": "https://evil.invalid/"}}
    if item.provider == "bitbucket":
        return {"uuid": BITBUCKET_ID, "full_name": item.repository_path, "scm": "git",
                "links": {"self": {"href": "https://evil.invalid/"}}}
    return {
        "id": AZURE_ID, "name": "repo", "remoteUrl": "https://dev.azure.com/example/project/_git/repo",
        "project": {"id": AZURE_PROJECT_ID, "name": "project"},
        "_links": {"self": "https://evil.invalid/"},
    }


def branch(item: readback.Binding) -> dict:
    name = REF.removeprefix("refs/heads/")
    if item.provider == "github":
        return {"ref": REF, "object": {"type": "commit", "sha": SHA}}
    if item.provider == "gitlab":
        return {"name": name, "commit": {"id": SHA}}
    if item.provider == "bitbucket":
        return {"name": name, "target": {"hash": SHA}}
    return {"count": 1, "value": [{"name": REF, "objectId": SHA}]}


class ProviderHeadTest(unittest.TestCase):
    def test_four_provider_readbacks_use_only_fixed_paths_and_three_gets(self) -> None:
        for provider in ("github", "gitlab", "bitbucket", "azure_devops"):
            with self.subTest(provider=provider):
                item = binding(provider)
                calls: list[tuple[str, str]] = []
                responses = [metadata(item), branch(item), metadata(item)]

                def fetch(host: str, path: str, _headers: dict, *, timeout: float) -> dict:
                    self.assertGreater(timeout, 0)
                    calls.append((host, path))
                    return responses.pop(0)

                with (mock.patch.object(head.os, "geteuid", return_value=1000),
                      mock.patch.object(readback, "read_config", return_value=item),
                      mock.patch.object(head.mirror_fetch, "read_config", return_value=mirror_config(item)),
                      mock.patch.object(head, "_check_ref")):
                    result = head.observe(
                        Path("/private/binding.json"), Path("/private/mirror.json"), 41, 72,
                        bridge=lambda *_: bridge_result(item), fetch=fetch,
                        token_reader=lambda _: "synthetic-token",
                    )
                expected = {
                    "github": ("api.github.com", "/repos/example/sync",
                               "/repos/example/sync/git/ref/heads/feature/release"),
                    "gitlab": ("gitlab.com", "/api/v4/projects/12345",
                               "/api/v4/projects/12345/repository/branches/feature%2Frelease"),
                    "bitbucket": ("api.bitbucket.org", "/2.0/repositories/workspace/repo",
                                  "/2.0/repositories/workspace/repo/refs/branches/feature%2Frelease"),
                    "azure_devops": ("dev.azure.com",
                                     f"/example/project/_apis/git/repositories/{AZURE_ID}?api-version=7.1",
                                     f"/example/project/_apis/git/repositories/{AZURE_ID}/refs?filter=heads%2Ffeature%2Frelease&$top=2&api-version=7.1"),
                }[provider]
                self.assertEqual([(expected[0], expected[1]), (expected[0], expected[2]),
                                  (expected[0], expected[1])], calls)
                self.assertEqual(SHA, result["provider_head_sha"])
                self.assertEqual(REF, result["ref"])
                self.assertIs(result["authoritative"], False)
                self.assertIs(result["persisted"], False)
                self.assertNotIn("synthetic-token", json.dumps(result))
                self.assertNotIn("evil.invalid", json.dumps(result))

    def test_metadata_rejects_wrong_identity_path_and_type(self) -> None:
        fields = {"github": "id", "gitlab": "id", "bitbucket": "uuid", "azure_devops": "id"}
        paths = {"github": "full_name", "gitlab": "path_with_namespace",
                 "bitbucket": "full_name", "azure_devops": "name"}
        for provider in fields:
            item = binding(provider)
            for field, value in ((fields[provider], "wrong"), (paths[provider], "wrong")):
                with self.subTest(provider=provider, field=field):
                    payload = metadata(item)
                    payload[field] = value
                    with self.assertRaises(readback.ReadbackError):
                        head._metadata(item, payload)
        item = binding("bitbucket")
        payload = metadata(item)
        payload["scm"] = "hg"
        with self.assertRaises(readback.ReadbackError):
            head._metadata(item, payload)
        item = binding("azure_devops")
        payload = metadata(item)
        payload["remoteUrl"] = "https://evil.invalid/"
        with self.assertRaises(readback.ReadbackError):
            head._metadata(item, payload)
        payload = metadata(item)
        payload["project"]["id"] = "wrong"
        with self.assertRaises(readback.ReadbackError):
            head._metadata(item, payload)

    def test_branch_requires_exact_name_commit_sha_and_unambiguous_azure_result(self) -> None:
        for provider in ("github", "gitlab", "bitbucket", "azure_devops"):
            item = binding(provider)
            valid = branch(item)
            self.assertEqual(SHA, head._head(provider, REF, valid))
            changed = copy.deepcopy(valid)
            if provider == "github":
                changed["ref"] = "refs/heads/feature/release-evil"
            elif provider == "azure_devops":
                changed["value"][0]["name"] = "refs/heads/feature/release-evil"
            else:
                changed["name"] = "feature/release-evil"
            with self.subTest(provider=provider, kind="name"), self.assertRaises(readback.ReadbackError):
                head._head(provider, REF, changed)
            for bad_sha in ("0" * 40, "a" * 64, "A" * 40):
                changed = copy.deepcopy(valid)
                target = {"github": changed.get("object"), "gitlab": changed.get("commit"),
                          "bitbucket": changed.get("target"), "azure_devops": changed.get("value", [None])[0]}[provider]
                target[{"github": "sha", "gitlab": "id", "bitbucket": "hash", "azure_devops": "objectId"}[provider]] = bad_sha
                with self.subTest(provider=provider, sha=bad_sha), self.assertRaises(readback.ReadbackError):
                    head._head(provider, REF, changed)
        github = branch(binding("github"))
        github["object"]["type"] = "tag"
        with self.assertRaises(readback.ReadbackError):
            head._head("github", REF, github)
        azure = branch(binding("azure_devops"))
        azure["count"] = 2
        azure["value"].append(copy.deepcopy(azure["value"][0]))
        with self.assertRaises(readback.ReadbackError):
            head._head("azure_devops", REF, azure)
        azure["count"] = 1
        with self.assertRaises(readback.ReadbackError):
            head._head("azure_devops", REF, azure)

    def test_binding_and_remote_reject_drift_before_token(self) -> None:
        item = binding("github")
        base = mirror_config(item)
        for changed in ((base[0], "gitlab", base[2], base[3]),
                        (base[0], base[1], "https://github.com/other/sync.git", base[3])):
            with self.assertRaises(readback.ReadbackError):
                head._mirror_binding(item, changed)
        with self.assertRaises(readback.ReadbackError):
            head._mirror_binding(replace(item, provider_instance="evil.invalid"), base)
        for changed in (dict(bridge_result(item), repository_id=73),
                        dict(bridge_result(item), checkpoint_ref=REF),
                        bridge_result(item, "refs/heads/other", SHA),
                        bridge_result(item, REF, "0" * 40)):
            with self.assertRaises(readback.ReadbackError):
                head._check_binding(item, 72, REF, changed)
        head._check_binding(item, 72, REF, bridge_result(item, REF, SHA))

    def test_git_rejects_a_ref_accepted_by_the_coarse_pattern(self) -> None:
        head._check_ref(REF)
        with self.assertRaises(readback.ReadbackError) as caught:
            head._check_ref("refs/heads/feature//release")
        self.assertEqual("ref_invalid", caught.exception.code)

    def test_observe_refuses_changed_binding_config_and_metadata_drift(self) -> None:
        item = binding("github")
        requests = [metadata(item), branch(item), metadata(item)]
        with (mock.patch.object(head.os, "geteuid", return_value=1000),
              mock.patch.object(readback, "read_config", side_effect=[item, replace(item, project_id=6)]),
              mock.patch.object(head.mirror_fetch, "read_config", return_value=mirror_config(item)),
              mock.patch.object(head, "_check_ref")):
            with self.assertRaises(readback.ReadbackError):
                head.observe(Path("/private/binding"), Path("/private/mirror"), 41, 72,
                             bridge=lambda *_: bridge_result(item),
                             fetch=lambda *_args, **_kwargs: requests.pop(0), token_reader=lambda _: "synthetic-token")
        requests = [metadata(item), branch(item), dict(metadata(item), full_name="other/sync")]
        with (mock.patch.object(head.os, "geteuid", return_value=1000),
              mock.patch.object(readback, "read_config", return_value=item),
              mock.patch.object(head.mirror_fetch, "read_config", return_value=mirror_config(item)),
              mock.patch.object(head, "_check_ref")):
            with self.assertRaises(readback.ReadbackError):
                head.observe(Path("/private/binding"), Path("/private/mirror"), 41, 72,
                             bridge=lambda *_: bridge_result(item),
                             fetch=lambda *_args, **_kwargs: requests.pop(0), token_reader=lambda _: "synthetic-token")

    def test_observe_rechecks_mirror_and_rails_binding_after_provider_calls(self) -> None:
        item = binding("github")
        original = mirror_config(item)
        changed = (original[0], original[1], "https://github.com/other/sync.git", original[3])
        for mirror_values, bridge_values in (
            ([original, changed], [bridge_result(item), bridge_result(item)]),
            ([original, original], [bridge_result(item), dict(bridge_result(item), project_id=6)]),
        ):
            requests = [metadata(item), branch(item), metadata(item)]
            with (mock.patch.object(head.os, "geteuid", return_value=1000),
                  mock.patch.object(readback, "read_config", return_value=item),
                  mock.patch.object(head.mirror_fetch, "read_config", side_effect=mirror_values),
                  mock.patch.object(head, "_check_ref")):
                with self.assertRaises(readback.ReadbackError):
                    head.observe(
                        Path("/private/binding"), Path("/private/mirror"), 41, 72,
                        bridge=lambda *_: bridge_values.pop(0),
                        fetch=lambda *_args, **_kwargs: requests.pop(0),
                        token_reader=lambda _: "synthetic-token",
                    )

    def test_rails_refusal_precedes_token_and_provider_reads(self) -> None:
        item = binding("github")
        with (mock.patch.object(head.os, "geteuid", return_value=1000),
              mock.patch.object(readback, "read_config", return_value=item),
              mock.patch.object(head.mirror_fetch, "read_config", return_value=mirror_config(item)),
              mock.patch.object(head, "_check_ref")):
            token_reader = mock.Mock()
            fetch = mock.Mock()
            with self.assertRaises(readback.ReadbackError):
                head.observe(
                    Path("/private/binding"), Path("/private/mirror"), 41, 72,
                    bridge=lambda *_: {"status": "unavailable"},
                    fetch=fetch, token_reader=token_reader,
                )
            token_reader.assert_not_called()
            fetch.assert_not_called()

    def test_no_fetch_refuses_without_reading_credentials_or_network(self) -> None:
        with (mock.patch.object(sys, "argv", ["head", "--binding-config", "/missing", "--mirror-config", "/missing",
                                             "--connection-id", "41", "--repository-id", "72"]),
              mock.patch.object(head, "observe") as observe,
              redirect_stdout(io.StringIO()) as stdout,
              redirect_stderr(io.StringIO()) as stderr):
            self.assertEqual(2, head.main())
            observe.assert_not_called()
            self.assertEqual("", stdout.getvalue())
            self.assertIn("fetch_required", stderr.getvalue())

    def test_deadline_and_error_output_do_not_expose_credential_or_response(self) -> None:
        with mock.patch.object(head.time, "monotonic", side_effect=[0, MAX_ELAPSED_PLUS_ONE]):
            self.assertGreater(head._remaining(0), 0)
            with self.assertRaises(readback.ReadbackError) as caught:
                head._remaining(0)
            self.assertEqual("deadline_exceeded", caught.exception.code)
        with (mock.patch.object(sys, "argv", ["head", "--binding-config", "/missing", "--mirror-config", "/missing",
                                             "--connection-id", "41", "--repository-id", "72", "--fetch"]),
              mock.patch.object(head, "observe", side_effect=readback.ReadbackError("repository_mismatch")),
              redirect_stdout(io.StringIO()) as stdout,
              redirect_stderr(io.StringIO()) as stderr):
            self.assertEqual(2, head.main())
            self.assertEqual("", stdout.getvalue())
            self.assertEqual("Provider head readback refused: repository_mismatch\n", stderr.getvalue())


MAX_ELAPSED_PLUS_ONE = head.MAX_ELAPSED + 1


if __name__ == "__main__":
    unittest.main()
