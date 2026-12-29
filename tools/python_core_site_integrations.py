# SPDX-License-Identifier: GPL-2.0-or-later
"""Rails-compatible integration preferences for local administrators."""

from python_core_issue_list import _select
from python_core_projects import InvalidProjectQuery
from python_core_user_editor import YES_NO

CHOICES = {
    "rest_api_enabled": ("Enable REST web service", YES_NO),
    "jsonp_enabled": ("Enable JSONP support (Rails)", YES_NO),
    "webhooks_enabled": ("Enable webhooks", YES_NO),
}
DEFAULTS = dict.fromkeys(CHOICES, "0")


def controls(values, disabled):
    return [f'<fieldset{disabled}><legend>Integrations</legend>',
            *(_select(f"settings[{key}]", label, allowed, values[key]) for key, (label, allowed) in CHOICES.items()),
            '<p>REST access still requires the appropriate route and authentication settings. '
            'Only Rails serves JSONP. Leave it disabled unless required by a trusted integration.</p>',
            '<p>Outgoing webhooks require configured destinations and a delivery worker. '
            'Incoming Git host events use separate controls.</p></fieldset>']


def validate(values):
    if any(values[key] not in allowed for key, (_, allowed) in CHOICES.items()):
        raise InvalidProjectQuery
    return []
