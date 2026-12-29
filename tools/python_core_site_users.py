# SPDX-License-Identifier: GPL-2.0-or-later
"""Redmine email restrictions and defaults for newly created accounts."""

import re
from html import escape
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from python_catalog import MAX_ROWS
from python_core_custom_fields import _list_values
from python_core_issue_list import _select
from python_core_projects import InvalidProjectQuery
from python_core_site_fields import fields, yaml_array
from python_core_user_editor import NOTICES, YES_NO, _checks
from python_core_user_policy import DOMAIN_LABEL
from python_core_user_preferences import WATCH
from python_core_zones import ZONES

WATCHES = "default_users_auto_watch_on"
ZONE = "default_users_time_zone"
DOMAINS = {"email_domains_allowed": "Allowed email domains", "email_domains_denied": "Denied email domains"}
NULLABLE = {*DOMAINS, ZONE}
DEFAULTS = {
    "max_additional_emails": "5", "email_domains_allowed": "", "email_domains_denied": "", "unsubscribe": "1",
    "default_users_hide_mail": "1", "default_notification_option": "only_assigned", "default_users_no_self_notified": "1",
    ZONE: "", WATCHES: ("issue_created", "issue_contributed_to"),
}
LABELS = {
    "unsubscribe": "Allow users to delete their own accounts",
    "default_users_hide_mail": "Hide email address",
    "default_notification_option": "Email notifications",
    "default_users_no_self_notified": "Skip notifications about the user's own changes",
}
WATCH_INPUT = f"settings[{WATCHES}][]"


def choices(db, current):
    zones = {"": "None", **{name: name for name in sorted(ZONES)}}
    # Keep an existing IANA identifier available without widening the posted choices.
    zone = current[ZONE]
    if zone not in zones and "/" in zone and _known_zone(zone):
        zones[zone] = zone
    choices = dict.fromkeys(LABELS, YES_NO)
    choices["default_notification_option"] = {k: v for k, v in NOTICES.items() if k != "selected"}
    choices[ZONE] = zones
    return choices


def decode(name, raw):
    if name == WATCHES:
        return tuple(_list_values(raw))
    if name in DOMAINS:
        return (raw or "").replace("\r\n", "\n").replace("\r", "\n")
    return raw or ""


def encode(name, value):
    return "---" + yaml_array(value) if name == WATCHES else value


def unchanged(name, before, after):
    return set(before) == set(after) if name == WATCHES else before == after


def _known_zone(zone):
    if not zone:
        return True
    try:
        ZoneInfo(ZONES.get(zone, zone))
    except (ValueError, ZoneInfoNotFoundError, OSError):
        return False
    return True


def supported(values, options):
    watches = values[WATCHES]
    return (all(values[key] in allowed for key, allowed in options.items())
            and len(watches) == len(set(watches)) and set(watches) <= WATCH.keys() and _known_zone(values[ZONE]))


def controls(values, options, disabled):
    def choice(key):
        return _select(f"settings[{key}]", LABELS[key], options[key], values[key])

    parts = ['<div class="panels">', f'<fieldset{disabled}><legend>Account policy</legend>',
             f'<label>Additional email addresses per user<input type="number" min="0" max="{MAX_ROWS - 1}" '
             f'name="settings[max_additional_emails]" required value="{escape(values["max_additional_emails"])}"></label>',
             '<p>Separate domains with commas or spaces. Use .example.org for subdomains. Denied domains take priority.</p>']
    for key, title in DOMAINS.items():
        parts.append(f'<label>{title}<textarea name="settings[{key}]" rows="4" maxlength="4096">' + "\n"
                     + escape(values[key]) + '</textarea></label>')
    parts.extend([choice("unsubscribe"), '</fieldset>',
                  f'<fieldset{disabled}><legend>New users</legend>', choice("default_users_hide_mail"),
                  choice("default_notification_option"), choice("default_users_no_self_notified"),
                  _select(f"settings[{ZONE}]", "Time zone", options[ZONE], values[ZONE]),
                  '<fieldset><legend>Watch automatically</legend>', _checks(WATCH_INPUT, WATCH, values[WATCHES]),
                  '</fieldset></fieldset></div>'])
    return parts


def _valid_domains(raw):
    if len(raw) > 4096 or not raw.isascii() or re.search(r"[^a-zA-Z0-9., \t\n-]", raw):
        return False
    domains = [item for item in re.split(r"[\s,]+", raw.lower()) if item]
    if not domains and raw.strip():
        return False
    for item in domains:
        name = item.removeprefix(".")
        if len(name) > 253 or not all(DOMAIN_LABEL.fullmatch(part) for part in name.split(".")):
            return False
    return True


def submitted(pairs, options):
    form = fields(pairs, {f"settings[{key}]" for key in DEFAULTS if key != WATCHES}, [WATCH_INPUT])
    values = {key: decode(key, form[f"settings[{key}]"]) for key in DEFAULTS if key != WATCHES}
    values[WATCHES] = form[WATCH_INPUT]
    if not supported(values, options):
        raise InvalidProjectQuery
    errors = []
    count = values["max_additional_emails"]
    if not re.fullmatch(r"0|[1-9][0-9]{0,2}", count) or int(count) >= MAX_ROWS:
        errors.append(f"Use an additional email limit between 0 and {MAX_ROWS - 1}.")
    for key, label in DOMAINS.items():
        if not _valid_domains(values[key]):
            errors.append(f"{label} must use valid ASCII domains or their Punycode equivalents.")
    return values, errors
