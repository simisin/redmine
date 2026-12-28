# SPDX-License-Identifier: GPL-2.0-or-later
"""Shared standalone workflow administration form controls."""

from html import escape

from python_core_issue_bulk_form import page, token_input
from python_core_projects import InvalidProjectQuery
from python_core_role_admin import STYLE, _check
from python_core_time_html import _hidden
from python_core_user_editor import admin_confirmation
from python_core_wiki_render import _start
from python_core_writes import form_action as project_action

CSS = STYLE + """
nav{display:flex;flex-wrap:wrap;gap:.75rem;margin-bottom:1rem}
.matrix{max-width:100%;border:1px solid #dce4ed;border-radius:.5rem}
.matrix table{display:table;border-collapse:separate;border-spacing:0}.matrix tbody{display:table-row-group}
.matrix thead{display:table-header-group;position:static;width:auto;height:auto;clip-path:none;overflow:visible}
.matrix tr{display:table-row}.matrix th,.matrix td{display:table-cell;min-width:6rem;vertical-align:middle}
.matrix td::before{content:none}.matrix tbody th{top:auto}.matrix tbody th:first-child{min-width:7rem}
.matrix select{min-width:7rem}.matrix th{white-space:normal}.matrix td{vertical-align:middle}
.matrix th:first-child{max-width:14rem}.matrix label{display:inline}.matrix select{margin:0}
fieldset{overflow-wrap:anywhere}fieldset select[multiple]{height:9rem}input,textarea,select{max-width:100%}
"""


def heading(title):
    return [_start(title, CSS), '<small>Administration</small>', f'<h1>{escape(title)}</h1>',
            '<nav><a href="/workflows">Workflows</a><a href="/trackers">Trackers</a>'
            '<a href="/issue_statuses">Issue statuses</a></nav>']


def failure(message, status=422):
    return page(heading("Workflow administration") + [f'<p role="alert">{escape(message)}</p>'], status)


def form(url, revision, method="post"):
    return (f'<form method="post" action="{url}">' + _hidden("revision", revision)
            + (_hidden("_method", method) if method != "post" else ""))


def admin_form(url, revision, session, method="post"):
    return form(url, revision, method) + admin_confirmation(session, url, revision, method)


def project_form(url, revision, session, method="post"):
    opening = form(url, revision, method)
    if session:
        opening += token_input(session, project_action(url, method, revision))
    return opening


def confirm(message):
    return _check("confirm", "1", message, False)


def matrix(title, columns):
    return (f'<div class="matrix" tabindex="0" role="region" aria-label="{escape(title)}"><table>'
            f'<thead><tr><th scope="col">{escape(title)}</th>'
            + "".join(f'<th scope="col">{escape(name)}</th>' for name in columns) + "</tr></thead><tbody>")


END = "</tbody></table></div>"


def parameters(pairs, arrays=()):
    result = {}
    for name, value in pairs:
        if name in arrays:
            result.setdefault(name, []).append(value)
        elif name in result:
            if result[name] != "0" or value != "1" or not (
                name.startswith("transitions[") or name in ("used_statuses_only", "tracker[is_in_roadmap]",
                                                            "tracker[private_by_default]", "issue_status[is_closed]")
            ):
                raise InvalidProjectQuery
            result[name] = value
        else:
            result[name] = value
    return result
