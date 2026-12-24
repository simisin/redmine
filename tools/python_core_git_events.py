# SPDX-License-Identifier: GPL-2.0-or-later
"""Normalize verified Git host deliveries into the existing push and change request queues."""

import json
import math
import re
from datetime import UTC, datetime
from urllib.parse import urlsplit

from python_core_git_evidence import Refused

GUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")
ORG = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,47}[a-z0-9])?")
SHA = re.compile(r"[0-9a-f]{40}")
ZERO = "0" * 40
BITBUCKET_ACTIONS = {b"pullrequest:created": "opened", b"pullrequest:updated": "updated",
                     b"pullrequest:fulfilled": "merged", b"pullrequest:rejected": "closed"}


def require(condition, status=400):
    if not condition:
        raise Refused(status)


def _unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def _invalid_number(_):
    raise Refused(400)


def _validate_tree(value, depth=1):
    if isinstance(value, dict):
        require(depth <= 32)
        for key, child in value.items():
            key.encode("utf-8")
            _validate_tree(child, depth + 1)
    elif isinstance(value, list):
        require(depth <= 32)
        for child in value:
            _validate_tree(child, depth + 1)
    elif isinstance(value, str):
        value.encode("utf-8")
    elif isinstance(value, float):
        require(math.isfinite(value))


def parse_json(body):
    try:
        obj = json.loads(body.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_invalid_number)
        _validate_tree(obj)
        return obj
    except (ValueError, RecursionError) as exc:
        raise Refused(400) from exc


def _object(value):
    require(isinstance(value, dict))
    return value


def _namespace(name, *, nested=False):
    if not isinstance(name, str):
        return False
    parts = name.split("/")
    size_ok = (len(parts) >= 2 and len(name) <= 255) if nested else len(parts) == 2
    return size_ok and all(re.fullmatch("[a-zA-Z0-9_.-]+", s) and s not in (".", "..") for s in parts)


def _path(url, host):
    require(isinstance(url, str) and re.fullmatch(r"[!-~]+", url) and not any(c in url for c in "?#\\"), 403)
    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        raise Refused(400) from exc
    require(parsed.scheme == "https" and parsed.netloc.lower() in (host, f"{host}:443"), 403)
    return parsed.path


def _push(ref, after, before=None):
    require(isinstance(ref, str) and re.fullmatch(r"refs/heads/[A-Za-z0-9][A-Za-z0-9._/-]{0,200}", ref)
            and ".." not in ref and "//" not in ref and not ref.endswith((".", "/"))
            and all(not p.startswith(".") and not p.endswith(".lock") for p in ref.split("/")))
    require(isinstance(after, str) and SHA.fullmatch(after))
    if before is not None:
        require(isinstance(before, str) and SHA.fullmatch(before))
    return dict(ref=ref, after_sha=after, before_sha=before)


def _request(number, title, state, action, url, value):
    require(type(number) is int and 0 < number < 2**63 and state and action)
    require(isinstance(title, str) and title.strip() and len(title.encode()) <= 255 and "\0" not in title)
    require(len(url.encode()) <= 2048 and isinstance(value, str) and len(value) <= 64)
    require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                         r"(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:?[0-9]{2})", value))
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as exc:
        raise Refused(400) from exc
    require(2000 <= moment.year <= 2100)
    return dict(number=number, title=title, state=state, action=action, url=url, event_at=moment.astimezone(UTC))


def _github(c, event, data):
    repo = _object(data.get("repository"))
    name = repo.get("full_name")
    require(type(repo.get("id")) is int and repo["id"] > 0 and str(repo["id"]) == c["external_repository_id"]
            and _namespace(name) and _path(repo.get("html_url"), "github.com") == "/" + name, 403)
    if event == b"push":
        require(type(data.get("forced")) is bool and type(data.get("deleted")) is bool)
        if data["forced"] or data["deleted"]:
            return None
        require(data.get("after") != ZERO)
        return _push(data.get("ref"), data.get("after"))

    request = _object(data.get("pull_request"))
    number, action = data.get("number"), data.get("action")
    require(request.get("number") == number)
    if action not in ("opened", "reopened", "edited", "synchronize", "closed", "converted_to_draft", "ready_for_review"):
        return None
    state = request.get("state")
    require(state in ("open", "closed") and type(request.get("merged")) is bool)
    require(not (state == "open" and (request["merged"] or action == "closed")))
    if request["merged"]:
        state = "merged"
    change = "opened" if action in ("opened", "reopened") else state if action == "closed" else "updated"
    return _request(number, request.get("title"), state, change, f"https://github.com/{name}/pull/{number}",
                    request.get("updated_at"))


def _gitlab(c, event, data):
    push = event == b"Push Hook"
    kind = "push" if push else "merge_request"
    require(data.get("object_kind") == kind and data.get("event_name" if push else "event_type") == kind)
    repo = _object(data.get("project"))
    name, url = repo.get("path_with_namespace"), repo.get("web_url")
    require(_namespace(name, nested=True) and isinstance(url, str))
    require(type(repo.get("id")) is int and repo["id"] > 0 and type(data.get("project_id")) is int
            and data["project_id"] == repo["id"])
    require(str(repo["id"]) == c["external_repository_id"] and _path(url, c["provider_instance"]) == "/" + name, 403)
    if push:
        require(isinstance(data.get("before"), str))
        result = _push(data.get("ref"), data.get("after"), data["before"])
        if data["after"] == ZERO and data.get("checkout_sha") is None:
            return None
        require(data.get("checkout_sha") == data["after"] and data["after"] != ZERO)
        return result

    request = _object(data.get("object_attributes"))
    number = request.get("iid")
    state = {"opened": "open", "locked": "open", "merged": "merged", "closed": "closed"}.get(request.get("state"))
    action = {"open": "opened", "reopen": "opened", "merge": "merged", "close": "closed"}.get(request.get("action"), "updated")
    return _request(number, request.get("title"), state, action, f"{url}/-/merge_requests/{number}", request.get("updated_at"))


def _bitbucket(c, event, data):
    repo = _object(data.get("repository"))
    name, uid = repo.get("full_name"), repo.get("uuid")
    url = _object(_object(repo.get("links")).get("html")).get("href")
    require(isinstance(uid, str) and uid.lower() == c["external_repository_id"]
            and uid.startswith("{") and uid.endswith("}") and GUID.fullmatch(uid[1:-1].lower())
            and repo.get("scm") == "git" and _namespace(name)
            and _path(url, "bitbucket.org").removesuffix("/") == "/" + name, 403)
    if event == b"repo:push":
        changes = _object(data.get("push")).get("changes")
        require(isinstance(changes, list))
        if len(changes) != 1:
            return None
        change = _object(changes[0])
        require(all(type(change.get(k)) is bool for k in ("created", "closed", "forced")))
        if change["closed"] or change["forced"]:
            return None
        new = _object(change.get("new"))
        if new.get("type") != "branch":
            return None
        branch, after = new.get("name"), _object(new.get("target")).get("hash")
        require(isinstance(branch, str) and after != ZERO)
        if change["created"]:
            require(change.get("old") is None)
            before = ZERO
        else:
            old = _object(change.get("old"))
            require(old.get("type") == "branch" and old.get("name") == branch)
            before = _object(old.get("target")).get("hash")
            require(isinstance(before, str))
        return _push("refs/heads/" + branch, after, before)

    request = _object(data.get("pullrequest"))
    number, action = request.get("id"), BITBUCKET_ACTIONS[event]
    state = {"OPEN": "open", "DECLINED": "closed", "SUPERSEDED": "closed", "MERGED": "merged"}.get(request.get("state"))
    require(action not in ("closed", "merged") or action == state)
    return _request(number, request.get("title"), state, action, f"https://bitbucket.org/{name}/pull-requests/{number}",
                    request.get("updated_on"))


def _azure(c, data):
    event = data.get("eventType")
    if event not in ("git.push", "git.pullrequest.created", "git.pullrequest.updated"):
        return None
    require(data.get("publisherId") == "tfs")
    resource = _object(data.get("resource"))
    repo = _object(resource.get("repository"))
    account = _object(_object(data.get("resourceContainers")).get("account"))
    uid, url = repo.get("id"), repo.get("remoteUrl")
    require(isinstance(uid, str) and GUID.fullmatch(uid.lower()) and uid.lower() == c["external_repository_id"], 403)
    parts = _path(url, "dev.azure.com").split("/")
    require(len(parts) == 5 and parts[3] == "_git" and all(x not in ("", ".", "..") for x in parts[1:]), 403)
    org = parts[1].lower()
    require(ORG.fullmatch(org) and c["provider_instance"] == f"dev.azure.com/{org}"
            and _path(account.get("baseUrl"), "dev.azure.com").removesuffix("/").lower() == "/" + org, 403)
    if event == "git.push":
        updates = resource.get("refUpdates")
        require(isinstance(updates, list))
        if len(updates) != 1:
            return None
        update = _object(updates[0])
        require(isinstance(update.get("oldObjectId"), str))
        push = _push(update.get("name"), update.get("newObjectId"), update["oldObjectId"])
        return None if push["after_sha"] == ZERO else push

    number = resource.get("pullRequestId")
    state = {"active": "open", "completed": "merged", "abandoned": "closed"}.get(resource.get("status"))
    action = "opened" if event == "git.pullrequest.created" else "updated"
    return _request(number, resource.get("title"), state, action, f"{url}/pullrequest/{number}", data.get("createdDate"))


def normalize(c, headers, body, azure):
    if not c["sync_enabled"]:
        return None
    try:
        if c["provider"] == "azure_devops":
            return _azure(c, azure)
        if c["provider"] == "github":
            require(c["provider_instance"] == "github.com")
            event = headers.get(b"x-github-event")
            if event in (b"push", b"pull_request"):
                return _github(c, event, _object(parse_json(body)))
        elif c["provider"] == "gitlab":
            event = headers.get(b"x-gitlab-event")
            if event in (b"Push Hook", b"Merge Request Hook"):
                return _gitlab(c, event, _object(parse_json(body)))
        elif c["provider"] == "bitbucket":
            require(c["provider_instance"] == "bitbucket.org")
            event = headers.get(b"x-event-key")
            data = parse_json(body)
            if event == b"repo:push" or event in BITBUCKET_ACTIONS:
                return _bitbucket(c, event, _object(data))
    except (TypeError, ValueError) as exc:
        raise Refused(400) from exc
    return None
