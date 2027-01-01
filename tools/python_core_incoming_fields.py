# SPDX-License-Identifier: GPL-2.0-or-later
"""Resolve mail keywords against the sender's current issue form choices."""

from python_catalog import MAX_ROWS, MAX_VALUES
from python_core_issue_fields import custom_controls
from python_core_issue_form import controls
from python_core_issue_includes import _rows
from python_core_issue_new import _issue, check_context
from python_core_issue_policy import workflow
from python_core_issue_updates import editor_context
from python_core_issues import _marks
from python_core_locale import LOCALES, anonymous_locale, label, language_settings
from python_core_projects import InvalidProjectQuery
from python_core_users import _mail_policy


def normalized(name):
    return "_".join(name.casefold().split())


def languages(db, uid):
    site = anonymous_locale(language_settings(db), b"")
    preferred = db.execute("SELECT language FROM users WHERE id=?", (uid,)).fetchone()[0]
    return {site, (preferred or "").lower()} & LOCALES.keys()


def boolean_choices(locales):
    choices = {"1": "1", "0": "0", "yes": "1", "no": "0"}
    for locale in locales:
        for word, value in (("yes", "1"), ("no", "0")):
            for key in (word, word.title()):
                try:
                    name = label(locale, "general_text_" + key).casefold()
                except ValueError:
                    continue
                if choices.setdefault(name, value) != value:
                    raise InvalidProjectQuery
    return choices


def _index(pairs):
    result = {}
    for name, value in pairs:
        if name:
            key = name.casefold()
            if result.setdefault(key, value) != value:
                result[key] = None
    return result


def _principals(db, access, choices):
    """Prefer login, visible primary email, full name, then formatted user or group name."""
    names = {int(uid): name for uid, name in choices.items()}
    hidden_by_default = _mail_policy(db, None)[0]
    rows = _rows(db, f"""
        SELECT u.id,u.type,u.login,u.firstname,u.lastname,e.address,p.user_id,p.hide_mail
        FROM users u LEFT JOIN user_preferences p ON p.user_id=u.id
        LEFT JOIN email_addresses e ON e.user_id=u.id AND e.is_default=TRUE
        WHERE u.id IN ({_marks(names)}) AND u.status=1
    """, tuple(names), MAX_VALUES)
    if len(rows) != len({row[0] for row in rows}):
        raise InvalidProjectQuery
    logins, addresses, full, displayed = [], [], [], []
    for uid, kind, login, first, last, address, pref, hidden in rows:
        displayed.append((names[uid], uid))
        if kind == "User":
            logins.append((login, uid))
            full.append((f"{first} {last}", uid))
            if access.admin or uid == access.uid or (hidden == 0 if pref else not hidden_by_default):
                addresses.append((address, uid))
    return _index(displayed) | _index(full) | _index(addresses) | _index(logins)


def _select(index, name):
    value = index.get(name.strip().casefold())
    if value is None:
        raise InvalidProjectQuery
    return value


def _multiple(index, text):
    # Match the longest available label first. A label can itself contain commas.
    pieces = text.split(",")
    if len(pieces) > MAX_ROWS:
        raise InvalidProjectQuery
    width = max((name.count(",") for name in index), default=0) + 1
    values = []
    start = 0
    while start < len(pieces):
        for end in range(min(len(pieces), start + width), start, -1):
            candidate = ",".join(pieces[start:end]).strip().casefold()
            if candidate in index:
                values.append(str(_select(index, candidate)))
                start = end
                break
        else:
            raise InvalidProjectQuery
    return values


def _custom(db, access, target, source, rules, submitted):
    fields = custom_controls(db, access, target, access, source, rules, creating=source is None)
    names = _index((normalized(field["name"]), fid) for fid, (field, *_) in fields.items())
    result = {}
    for name, raw in submitted.items():
        fid = _select(names, name)
        field, choices, _, _ = fields[fid]
        if choices is None:
            value = raw
        else:
            if field["field_format"] == "user":
                index = _principals(db, access, choices)
            elif field["field_format"] == "bool":
                index = boolean_choices(languages(db, access.uid))
            else:
                index = _index((label, key) for key, label in choices.items())
            value = _multiple(index, raw) if field["multiple"] else str(_select(index, raw))
        result[str(fid)] = value
    return result


def resolve_choices(db, project, access, source, attrs):
    requested = {key + "_id" for key in ("assigned_to", "fixed_version") if key in attrs}
    if not requested and "custom_field_values" not in attrs:
        return
    if source is None:
        errors = []
        tracker, status, rules, _ = workflow(db, access, project["id"], attrs, errors)
        if errors:
            raise InvalidProjectQuery
        check_context(attrs, tracker, status)
        target = _issue(access, project["id"], tracker, status)
    else:
        _, _, target, _, _, rules = editor_context(db, project, access, source, dict(attrs))
    if requested:
        fields = controls(db, access, target, False, False, requested=requested, rules=rules,
                          creating=source is None, lookup=True)
        if not requested <= fields.keys():
            raise InvalidProjectQuery
        if "fixed_version" in attrs:
            versions = _index((name, vid) for vid, name in fields["fixed_version_id"].items())
            attrs["fixed_version_id"] = _select(versions, attrs.pop("fixed_version"))
        if "assigned_to" in attrs:
            choices = fields["assigned_to_id"]
            name = attrs.pop("assigned_to").strip()
            if name.casefold() == "me":
                if access.uid not in choices:
                    raise InvalidProjectQuery
                attrs["assigned_to_id"] = access.uid
            else:
                attrs["assigned_to_id"] = _select(_principals(db, access, choices), name)
    if "custom_field_values" in attrs:
        attrs["custom_field_values"] = _custom(db, access, target, source, rules, attrs["custom_field_values"])
