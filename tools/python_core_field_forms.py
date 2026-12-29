# SPDX-License-Identifier: GPL-2.0-or-later
"""Shared controls, validation and revisions for field and enumeration editors."""

import re
from hashlib import sha256
from html import escape

from python_core_issue_list import _select
from python_core_projects import InvalidProjectQuery
from python_core_role_admin import _check
from python_core_time_html import _hidden
from python_core_wiki_render import _start
from python_core_workflow_forms import CSS, admin_form, confirm, project_form
from python_core_writes import identifier

STYLE = CSS + """
form{display:grid;gap:1rem;margin:1rem 0}select,input,textarea{box-sizing:border-box;width:100%}
input[type=checkbox]{width:1.2rem}textarea{min-height:6rem}fieldset{min-width:0}
.actions{display:flex;flex-wrap:wrap;gap:.5rem}details{padding:.8rem;background:#f7f9fc;border-radius:.6rem}
summary{cursor:pointer;font-weight:600}.entry a{white-space:nowrap}.grid{align-items:start}
"""


class InvalidField(Exception):
    """A validation failure that must unwind the whole database transaction."""


class StaleField(Exception):
    pass


def heading(title, *, admin=True):
    parts = [_start(title, STYLE), f"<h1>{escape(title)}</h1>"]
    if admin:
        parts.append('<nav><a href="/custom_fields">Custom fields</a><a href="/enumerations">Enumerations</a></nav>')
    return parts


def revision(token, *parts):
    digest = sha256()
    for part in parts:
        digest.update(repr(part).encode())
        digest.update(b"\0")
    current = digest.hexdigest()
    if token is not None and current != token:
        raise StaleField
    return current


def related(rows):
    digest = sha256()
    count = 0
    for row in rows:
        digest.update(repr(tuple(row)).encode())
        count += 1
    return count, digest.hexdigest()


def checked_name(value, limit=30):
    if not value or not value.strip() or len(value) > limit or any(ord(c) < 32 for c in value):
        raise InvalidField(f"Enter a name of up to {limit} characters.")
    return value


def flag(value):
    if value not in ("0", "1", 0, 1):
        raise InvalidProjectQuery
    return int(value)


def checkbox(key, title, enabled):
    return _hidden(key, 0) + _check(key, "1", title, bool(enabled))


def inputs(pairs, arrays=(), flags=()):
    values = {}
    for key, value in pairs:
        if "\0" in value or len(value.encode()) > 32768:
            raise InvalidProjectQuery
        if key in arrays:
            values.setdefault(key, []).append(value)
            continue
        if key in values and not (key in flags and values[key] == "0" and value == "1"):
            raise InvalidProjectQuery
        values[key] = value
    return values


def number(value):
    if not re.fullmatch(r"[0-9]{1,8}", str(value)):
        raise InvalidField("Enter a non-negative whole number.")
    return int(value)


def ordered(db, sql, rows, key, position=None, *, deleting=False):
    keys = [i for i in rows if i != key]
    if not deleting:
        index = list(rows).index(key) if key in rows else len(keys)
        if position is not None:
            index = max(0, number(position) - 1)
        keys.insert(index, key)
    db.executemany(sql, [(i, item) for i, item in enumerate(keys, 1)
                         if item not in rows or rows[item]["position"] != i])


def text_input(key, label, value, limit=30, *, required=False):
    return (f'<label>{escape(label)}<input name="{key}" maxlength="{limit}" value="{escape(str(value if value is not None else ""))}"'
            + (" required" if required else "") + "></label>")


def deletion(url, rev, message, options=None, *, session=None, admin=False):
    opening = admin_form if admin else project_form
    parts = ['<details><summary>Delete</summary>', opening(url, rev, session, "delete")]
    if options is not None:
        parts.append(_select("reassign_to_id", "Reassign to", {"": "Select replacement", **options}, ""))
    return parts + [confirm(message), '<button class="danger">Delete</button></form></details>']


def replacement(params, items, key, used):
    if params.pop("confirm", "") != "1":
        raise InvalidField("Confirm deletion first.")
    value = params.pop("reassign_to_id", "")
    if params:
        raise InvalidProjectQuery
    if not value:
        if used:
            raise InvalidField("Select a replacement for the existing values.")
        return None
    target = identifier(value)
    if target == key or target not in items:
        raise InvalidProjectQuery
    return target
