# SPDX-License-Identifier: GPL-2.0-or-later
"""CSV column selection and lookup helpers shared by import types."""

from python_core_import_csv import convert_date
from python_core_locale import anonymous_locale, caller_language, label, language_settings
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_core_time_html import _select
from python_core_users import _mail_policy, default_address
from python_core_writes import identifier

BATCH = 5


def mapping_form(db, access, language, header, choices, previous, *, private=False):
    locale = anonymous_locale(caller_language(db, access.uid, language_settings(db)), language)
    columns = {str(i): f"Column {i + 1}" if private else f"{i + 1}. {name[:80]}" for i, name in enumerate(header)}
    parts = []
    for key, constants in choices.constants().items():
        if key in choices.flags:
            mark = " checked" if previous.get(key) == "1" else ""
            parts.append(f'<label><input type="checkbox" name="import_settings[mapping][{key}]" '
                         f'value="1"{mark}> {choices.flags[key]}</label>')
            continue
        if key in choices.labels:
            english = label("en", choices.labels[key])
            try:
                name = label(locale, choices.labels[key])
            except ValueError:
                name = english
            names = {name, english, key}
        else:
            name = choices.custom[int(key[3:])][0]["name"]
            names = {name}
        aliases = {value.casefold() for value in names}
        found = [str(i) for i, title in enumerate(header) if title.strip().casefold() in aliases]
        selected = found[0] if len(found) == 1 else f"value:{access.uid}" if key == "user" else ""
        selected = previous.get(key, "" if key == "admin" else selected)
        options = {**columns, **{f"value:{k}": f"Use {v}" for k, v in constants.items()}}
        required = key in choices.required
        parts.append(_select(f"import_settings[mapping][{key}]", name, options, selected,
                             blank="Select a value" if required else "Skip"))
    return parts


def validate_mapping(pairs, choices, header, pid):
    mapping = {"project_id": str(pid)} if pid is not None else {}
    for key, constants in choices.constants().items():
        selection = pairs.pop(f"import_settings[mapping][{key}]", "")
        if key in choices.flags and selection:
            if selection != "1":
                raise InvalidProjectQuery
            mapping[key] = selection
            continue
        if not selection and key not in choices.required:
            continue
        if selection.startswith("value:"):
            if identifier(selection[6:]) not in constants:
                raise ProjectUnavailable
        elif not selection.isascii() or not selection.isdigit() or len(selection) > 3 or int(selection) >= len(header):
            raise InvalidProjectQuery
        mapping[key] = selection
    if pairs:
        raise InvalidProjectQuery
    return mapping


def recheck_mapping(mapping, choices):
    # Lost grants invalidate the batch before it can consume any row.
    constants = choices.constants()
    for key, value in mapping.items():
        if key != "project_id" and (key not in constants or value.startswith("value:")
                                    and identifier(value[6:]) not in constants[key]):
            raise ProjectUnavailable


def match_choice(values, keyword):
    found = [key for key, name in values.items() if keyword.casefold() == name.casefold()]
    return found[0] if len(found) == 1 else None


def match_worker(db, workers, keyword):
    if not keyword:
        return None
    if not workers:
        return None
    marks = ",".join("?" for _ in workers)
    rows = db.execute(f"SELECT id,login,firstname,lastname FROM users WHERE id IN ({marks})", tuple(workers)).fetchall()
    for uid, login, _, _ in rows:
        if login and login.casefold() == keyword.casefold():
            return uid
    for uid in workers:
        if not _mail_policy(db, uid)[0] and (default_address(db, uid) or "").casefold() == keyword.casefold():
            return uid
    names = {uid: f"{first} {last}" for uid, _, first, last in rows}
    return match_choice(names, keyword) or match_choice(workers, keyword)


def custom_value(field, options, value, fmt):
    if field["field_format"] == "date":
        return convert_date(value, fmt)
    if field["field_format"] == "bool":
        if value.casefold() in ("1", "yes", "true"):
            return "1"
        if value.casefold() in ("0", "no", "false"):
            return "0"
        raise InvalidProjectQuery
    if options is not None:
        match = match_choice(options, value)
        if match is None:
            raise InvalidProjectQuery
        return str(match)
    return value
