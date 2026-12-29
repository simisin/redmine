# SPDX-License-Identifier: GPL-2.0-or-later
"""Outgoing notification settings for local administrators."""

from email.errors import HeaderParseError
from email.message import EmailMessage
from html import escape

from python_core_custom_fields import _list_values
from python_core_issue_list import _select
from python_core_notifications import DEFAULT_FOOTER
from python_core_project_mail import set_sender
from python_core_projects import InvalidProjectQuery
from python_core_site_fields import fields, multiline, yaml_array
from python_core_user_editor import YES_NO, _checks
from python_core_user_mail import valid_recipient

EVENTS = {key: key.replace("_", " ").capitalize() for key in (
    "issue_added", "issue_updated", "issue_note_added", "issue_status_updated", "issue_assigned_to_updated",
    "issue_priority_updated", "issue_fixed_version_updated", "issue_attachment_added", "news_added",
    "news_comment_added", "document_added", "file_added", "message_posted", "wiki_content_added", "wiki_content_updated",
)}
FLAGS = {"plain_text_mail": "Plain text only", "show_status_changes_in_mail_subject": "Show status changes in subject"}
TEXT = {"emails_header": "Header", "emails_footer": "Footer"}
GROUP = "settings[notified_events][]"
DEFAULTS = {"mail_from": "redmine@example.net", "plain_text_mail": "0", "show_status_changes_in_mail_subject": "1",
            "emails_header": "", "emails_footer": DEFAULT_FOOTER, "notified_events": ("issue_added", "issue_updated")}
NULLABLE = set(TEXT)


def choices(db, current):
    return None


def decode(name, raw):
    return tuple(_list_values(raw)) if name == "notified_events" else raw or ""


def encode(name, value):
    return "---" + yaml_array(value) if name == "notified_events" else value


def unchanged(name, before, after):
    return set(before) == set(after) if name == "notified_events" else before == after


def supported(values, options):
    selected = values["notified_events"]
    return (len(set(selected)) == len(selected) and set(selected) <= EVENTS.keys()
            and all(values[name] in YES_NO for name in FLAGS))


def submitted(pairs, options):
    names = DEFAULTS.keys() - {"notified_events"}
    form = fields(pairs, [f"settings[{key}]" for key in names], [GROUP])
    values = {key: form[f"settings[{key}]"] for key in names}
    values["notified_events"] = form[GROUP]
    if not supported(values, options):
        raise InvalidProjectQuery
    errors = multiline(values, TEXT)
    sender = values["mail_from"]
    try:
        if not sender.isprintable() or not 1 <= len(sender) <= 255:
            raise ValueError
        message = EmailMessage()
        address = set_sender(message, values)
        if message["From"].groups[0].display_name is not None or not address.domain or not valid_recipient(address.addr_spec):
            raise ValueError
    except (HeaderParseError, ValueError, IndexError, RecursionError):
        errors.append("Enter one valid sender address.")
    return values, errors


def controls(values, options, disabled):
    parts = [f'<div class="panels"><fieldset{disabled}><legend>Delivery</legend>',
             '<label>Sender<input name="settings[mail_from]" maxlength="255" required '
             f'value="{escape(values["mail_from"])}"></label>']
    for name, label in FLAGS.items():
        parts.append(_select(f"settings[{name}]", label, YES_NO, values[name]))
    for name, label in TEXT.items():
        parts.append(f'<label>{label}<textarea name="settings[{name}]" rows="5">\n{escape(values[name])}</textarea></label>')
    parts.extend([f'</fieldset><fieldset{disabled}><legend>Events</legend>',
                  _checks(GROUP, EVENTS, values["notified_events"]), '</fieldset></div>'])
    return parts
