# SPDX-License-Identifier: GPL-2.0-or-later
"""Incoming mail preferences for the Rails handler."""

import re
from html import escape

from python_core_issue_list import _select
from python_core_projects import InvalidProjectQuery
from python_core_site_fields import fields, multiline, service_key, validate_key
from python_core_user_editor import YES_NO

KEY = "mail_handler_api_key"
BODY = "mail_handler_preferred_body_part"
TEXT = {"mail_handler_body_delimiters": "Body delimiters (one per line)",
        "mail_handler_excluded_filenames": "Excluded filenames (comma-separated)"}
FLAGS = {"mail_handler_enable_regex_delimiters": "Use regular expressions for delimiters",
         "mail_handler_enable_regex_excluded_filenames": "Use regular expressions for filenames",
         "mail_handler_api_enabled": "Enable incoming mail service"}
PARTS = {"plain": "Plain text", "html": "HTML"}
DEFAULTS = dict.fromkeys(TEXT, "") | dict.fromkeys(FLAGS, "0") | {KEY: "", BODY: "plain"}
NULLABLE = {KEY, *TEXT}


def choices(db, current):
    return bool(current[KEY])


def decode(name, raw):
    return raw or ""


def encode(name, value):
    return value


def unchanged(name, before, after):
    return before == after


def supported(values, options):
    return all(values[k] in YES_NO for k in FLAGS) and values[BODY] in PARTS


def submitted(pairs, options):
    form = fields(pairs, [f"settings[{k}]" for k in DEFAULTS], [])
    values = {k: form[f"settings[{k}]"] for k in DEFAULTS}
    if not supported(values, options):
        raise InvalidProjectQuery
    errors = validate_key(values, "mail_handler_api", options)
    errors.extend(multiline(values, TEXT))
    if not errors:
        for name, flag, separator in (
            ("mail_handler_body_delimiters", "mail_handler_enable_regex_delimiters", "\n"),
            ("mail_handler_excluded_filenames", "mail_handler_enable_regex_excluded_filenames", ","),
        ):
            if values[flag] == "1":
                try:
                    for pattern in values[name].split(separator):
                        if pattern.strip():
                            re.compile(pattern.strip())
                except (re.error, OverflowError, RecursionError):
                    errors.append(f"Check the regular expressions in {TEXT[name]}.")
    return values, errors


def controls(values, options, disabled):
    parts = [f'<fieldset{disabled}><legend>Incoming mail</legend>',
             '<p>These preferences apply to the Rails mail handler.</p>',
             _select(f"settings[{BODY}]", "Preferred message part", PARTS, values[BODY])]
    for key, label in TEXT.items():
        parts.append(f'<label>{label}<textarea rows="4" name="settings[{key}]">\n{escape(values[key])}</textarea></label>')
    for key, label in FLAGS.items():
        parts.append(_select(f"settings[{key}]", label, YES_NO, values[key]))
    return parts + [service_key(KEY, options), '</fieldset>']
