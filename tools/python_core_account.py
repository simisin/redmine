# SPDX-License-Identifier: GPL-2.0-or-later
"""Resolve self-service and other-user grants inside the credential transaction."""

from __future__ import annotations

import re
from pathlib import Path

from python_catalog import ApiDisabled, LoginRequired, account_snapshot, document
from python_core_auth import authenticated_snapshot
from python_core_projects import InvalidProjectQuery, add_custom_fields, resource_snapshot, timestamp
from python_core_users import (
    admin_includes, default_address, memberships, profile_document, profile_fields, profile_includes,
)
from python_tracker_xml_route import _text

ACCOUNT_PATH = re.compile(r"/my/account\.(?P<format>json|xml)")


def read_account(path: Path, route: re.Match[str], query: bytes, avatar_server: str,
                 credential: tuple[bytes, bytes] | None, *, allow_self: bool, allow_other: bool) -> bytes:
    account = route.re is ACCOUNT_PATH
    if account and query:
        raise InvalidProjectQuery
    includes = set() if account else profile_includes(query)
    if credential is None:
        with account_snapshot(path, record_token_use=False):
            raise LoginRequired
    numeric_id = int(route["id"]) if not account and route["id"] != "current" else None
    # Only the directory reader can fall back to public visibility for an unknown API key.
    snapshot = resource_snapshot if numeric_id is not None and allow_other else authenticated_snapshot
    with snapshot(path, credential) as (db, caller):
        if numeric_id is not None and (caller is None or numeric_id != caller.user["id"]):
            if not allow_other:
                raise ApiDisabled
            return profile_document(db, numeric_id, caller, includes, avatar_server, route["format"])
        if not allow_self or caller is None:
            raise ApiDisabled
        user = caller.user
        uid = user["id"]
        admin = caller.admin
        if account:
            item = {
                "id": uid, "login": _text(user["login"]), "admin": admin,
                "firstname": _text(user["firstname"]), "lastname": _text(user["lastname"]),
                "mail": default_address(db, uid), "created_on": timestamp(user["created_on"]),
                "last_login_on": timestamp(user["last_login_on"]),
            }
        else:
            item = profile_fields(db, user, avatar_server, admin=admin)
            item["twofa_scheme"] = _text(user["twofa_scheme"])
        # Never issue a new key or expose a permanent key to an OAuth client.
        if caller.scopes is None:
            item["api_key"] = credential[1].decode("ascii")
        if admin and not account:
            item["status"] = 1
        add_custom_fields(db, "User", {uid: item}, {uid: []})
        if admin:
            admin_includes(db, user, includes, item)
        if "memberships" in includes:
            item["memberships"] = memberships(db, uid, caller)
        return document("user", item, route["format"])
