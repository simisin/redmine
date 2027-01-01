# SPDX-License-Identifier: GPL-2.0-or-later
"""Personal Redmine dashboard, accessible layout controls and preference changes."""

from html import escape
import re

from python_catalog import WriteOperation
from python_core_activity import scope
from python_core_auth import authenticated_snapshot
from python_core_field_forms import StaleField, revision
from python_core_issue_bulk_form import page
from python_core_issue_order import SORTS
from python_core_my_blocks import issue_options, query_choices, render_block
from python_core_my_layout import COLUMNS, DEFAULT_COLUMNS, GROUPS, TITLES, Layout, kind
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_core_time_html import _hidden
from python_core_wiki_render import _start
from python_core_workflow_forms import form
from python_core_writes import WriteResponse, check_form_request, decode_body

MY_PAGE = re.compile(r"/my(?:/(?P<action>page|add_block|remove_block|order_blocks))?")
STYLE = """
body{background:#f3f6fa;max-width:88rem;margin:1.4rem auto 3rem;color:#192f46}
main{--teal:#08655f;--line:#d6e0eb;--muted:#48617a}
header,.heading,form,nav{display:flex;align-items:center;gap:.75rem;flex-wrap:wrap}
header,.heading{justify-content:space-between}header{margin:1.45rem 0}
nav{border-top:none;gap:1.35rem}nav strong{margin-right:auto}a{color:#165a91}
h1,h2,h3,p{margin:0}h1{font-size:1.9rem}h2{font-size:1.1rem}h3,.activity-day{font-size:1rem}
.board{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:1rem;align-items:start}
.group{display:grid;gap:1rem;min-width:0;grid-template-columns:minmax(0,1fr)}
.top{grid-column:1/-1}.group:empty{display:none}.left:has(+.right:empty),.left:empty+.right{grid-column:1/-1}
.mypage-box{border:1px solid var(--line);border-radius:.85rem;background:white;min-width:0;
box-shadow:0 3px 8px #162e4606;padding:1rem}
.heading{border-bottom:1px solid var(--line);padding-bottom:.75rem;margin-bottom:.85rem}
.heading span{color:var(--muted);font-size:.8rem;font-weight:600}
p,small{color:var(--muted)}li,article{overflow-wrap:anywhere}small,li a{display:block}ul{list-style:none;margin:0;padding:0}
li,article{padding:.65rem 0}li+li,article+article{border-top:1px solid var(--line)}
details{margin-top:1rem;font-size:.9rem}summary{cursor:pointer;color:var(--teal);font-weight:650}
details[open]{background:#f3f7fb;padding:.85rem;border-radius:.65rem}
form{align-items:end}details form{margin-top:.85rem}
label{display:grid;gap:.2rem;font-size:.85rem;font-weight:600;min-width:0}
button,select,input{font:inherit;border:1px solid #8598aa;box-sizing:border-box;
padding:.45rem .65rem;border-radius:.4rem;max-width:100%;min-width:0;color:inherit;background:white}
button{background:var(--teal);border-color:var(--teal);color:white;cursor:pointer;font-size:.9rem;font-weight:600}
.remove{color:#922e36;background:white;border-color:#b96067}
:focus-visible{outline:3px solid #2075bb;outline-offset:3px}button:hover{filter:brightness(.92)}
fieldset{display:flex;gap:.45rem .9rem;flex-wrap:wrap;border:1px solid var(--line);min-width:0;width:100%}
fieldset label{display:flex;align-items:center;font-weight:400}input[type=checkbox]{accent-color:var(--teal)}
.scroll{overflow:auto;margin-top:.8rem;max-height:32rem}table{border-collapse:collapse;width:100%;font-size:.88rem}
th,td{text-align:left;vertical-align:top;padding:.55rem;border:0;border-bottom:1px solid var(--line)}
thead th{background:#eaf1f8;position:sticky;top:0;color:#37546f}.subject{min-width:10rem}
tbody tr:hover{background:#f4faf9}.week li{display:grid;grid-template-columns:7rem 1fr}
.week time{font-weight:600;font-size:.9rem}.week [aria-current]{color:var(--teal);background:#e9f6f2}
@media(max-width:60rem){.board{grid-template-columns:minmax(0,1fr)}body{padding:0 .7rem}.mypage-box{padding:.85rem}}
"""


def methods(route, writable):
    if not route["action"]:
        return ("GET", "HEAD")
    if route["action"] == "page":
        return ("GET", "HEAD", "POST") if writable else ("GET", "HEAD")
    return ("POST",) if writable else ()


def _fields(pairs):
    data = {}
    for key, value in pairs:
        if key == "blocks[]" or key.endswith("[columns][]"):
            data.setdefault(key, []).append(value)
        elif key in data:
            raise InvalidProjectQuery
        else:
            data[key] = value
    return data


def _select(label, field, choices, selected=None):
    options = "".join(f'<option value="{escape(key)}"{" selected" if selected == key else ""}>{escape(value)}</option>'
                      for key, value in choices)
    return f'<label>{label}<select name="{field}">{options}</select></label>'


def _controls(layout, group, index, block, options, start_form, queries, allowed):
    parts = ['<details><summary>Customize block</summary>', start_form("/my/order_blocks"),
             _hidden("block", block), _select("Section", "group", [(g, g.title()) for g in GROUPS], group),
             f'<label>Position<input type="number" min="1" max="{len(layout.blocks)}" name="position" '
             f'value="{index}" required></label><button>Move</button></form>']
    name = kind(block)
    prefix = f"settings[{block}]"
    if name in allowed and name == "timelog":
        parts.extend([start_form("/my/page"), f'<label>Days<input name="{prefix}[days]" type="number" '
                      f'min="1" max="365" value="{options.get("days", 7)}" required></label>',
                      "<button>Save period</button></form>"])
    if name in allowed and name.startswith("issue"):
        if name == "issuequery" and queries:
            choices = [(key, q["name"]) for key, q in queries.items()]
            parts.extend([start_form("/my/page"), _select("Saved query", prefix + "[query_id]", choices,
                                                          options.get("query_id")),
                          "<button>Apply query</button></form>"])
        parts.extend([start_form("/my/page"), "<fieldset><legend>Columns</legend>"])
        selected = options.get("columns", DEFAULT_COLUMNS)
        for col in [*selected, *(c for c in options.get("available", COLUMNS) if c not in selected)]:
            checked = " checked" if col in selected else ""
            parts.append(f'<label><input type="checkbox" name="{prefix}[columns][]" value="{col}"{checked}>'
                         f'{COLUMNS[col]}</label>')
        parts.append("</fieldset><button>Save columns</button></form>")
        choices = [(f"{key}:{direction}", f"{COLUMNS.get(key, 'ID')} · {label}") for key in SORTS
                   if key == "id" or key in options.get("available", COLUMNS)
                   for direction, label in (("asc", "Ascending"), ("desc", "Descending"))]
        choices.extend((f"{key}:{direction}", f"{title} · {label}")
                       for key, title in options.get("custom_sorts", {}).items()
                       for direction, label in (("asc", "Ascending"), ("desc", "Descending")))
        current = options.get("sort")
        if current and current not in dict(choices):
            choices.insert(0, (current, current))
        parts.extend([start_form("/my/page"), _select("Sort by", prefix + "[sort]", choices, current),
                      "<button>Apply sort</button></form>"])
    parts.extend([start_form("/my/remove_block"), _hidden("block", block),
                  '<button class="remove">Remove block</button></form></details>'])
    return "".join(parts)


def _render(db, context, policy, language, enabled, layout, token, allowed, queries, form_token):
    def start_form(path):
        opening = form(path, token)
        if form_token:
            opening += _hidden("authenticity_token", form_token(path))
        return opening

    parts = [_start("My page", STYLE), '<nav aria-label="Workspace"><strong>Redmine</strong>']
    for feature, path, label in (("directory", "projects", "Projects"), ("issues", "issues", "Issues"),
                                 ("activity", "activity", "Activity"), ("time_entries", "time_entries", "Spent time"),
                                 ("account", "my/account", "My account")):
        if feature in enabled and (not form_token or feature == "account"
                                   or feature in ("directory", "activity") and "project_links" in enabled
                                   or feature == "issues" and "issue_links" in enabled
                                   or feature == "time_entries" and "time_links" in enabled):
            parts.append(f'<a href="/{path}">{label}</a>')
    if form_token:
        parts.append('<a href="/logout">Sign out</a>')
    parts.append("</nav><header><h1>My page</h1>")
    choices = [(b, TITLES[kind(b)]) for b in layout.available() if kind(b) in allowed]
    if token and choices:
        parts.extend([start_form("/my/add_block"), _select("Add to my page", "block", choices),
                      "<button>Add block</button></form>"])
    parts.append('</header><div class="board">')
    issue_menus = {}
    for group in GROUPS:
        parts.append(f'<div class="group {group}">')
        for index, block in enumerate(layout.groups.get(group, []), 1):
            name = kind(block)
            options = layout.settings.get(block, {})
            if name in allowed and name.startswith("issue"):
                options = issue_options(db, context.access, name, options, queries, issue_menus)
            parts.append(f'<section class="mypage-box" id="block-{block}" aria-labelledby="title-{block}">'
                         f'<div class="heading"><h2 id="title-{block}">{TITLES.get(name, "Unavailable block")}</h2>'
                         f'<span>{group.title()} · {index}</span></div>')
            if name in allowed:
                parts.append(render_block(db, context, name, options, queries, policy, language, enabled,
                                          links=form_token is None))
            else:
                parts.append("<p>This block is unavailable.</p>")
            if token:
                parts.append(_controls(layout, group, index, block, options, start_form, queries, allowed))
            parts.append("</section>")
        parts.append("</div>")
    parts.append("</div>")
    if not layout.blocks:
        parts.append("<p>Your page is empty.</p>")
    return page(parts)


def dashboard_fields(headers, host, body):
    check_form_request(headers, host)
    return decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=_fields, max_form_fields=64)


def my_page(path, credential, route, method, query, language, headers, host, body, enabled):
    if query:
        raise InvalidProjectQuery
    data = dashboard_fields(headers, host, body) if method == "POST" else None
    operation = WriteOperation.SAVE_PROJECT_PREFERENCES if data is not None else None
    with authenticated_snapshot(path, credential, operation=operation) as (db, caller):
        return personal_page(db, caller, route, data, language, enabled)


def personal_page(db, caller, route, data, language, enabled, *, form_token=None):
    """Handle a header or browser request within the caller's authenticated transaction."""
    submit = data is not None
    if not caller.permits_scope("view_project") or (submit and "preferences" not in enabled):
        raise ProjectUnavailable
    rows = db.execute("SELECT others FROM user_preferences WHERE user_id=? LIMIT 2", (caller.uid,)).fetchall()
    if len(rows) > 1:
        raise ValueError("Ambiguous user preferences")
    raw = rows[0][0] if rows else None
    layout = Layout.read(raw)
    token = None
    if "preferences" in enabled:
        try:
            token = revision(data.pop("revision", "") if submit else None, "my-page", caller.uid, bool(rows), raw)
        except StaleField:
            return page([_start("Page changed", STYLE), "<h1>Page changed</h1>",
                         '<p><a href="/my/page">Reload my page</a> before saving again.</p>'], 409)
    policy = dict(db.execute("""SELECT name,value FROM settings WHERE name IN (
        'default_users_time_zone','default_users_hide_mail','default_users_auto_watch_on',
        'default_users_no_self_notified','default_language','force_default_language_for_anonymous',
        'timespan_format','issue_done_ratio','display_subprojects_issues')"""))
    context = scope(db, caller, None, False)
    allowed = {name for name in ("news", "documents", "activity") if name in enabled}
    if "time_entries" in enabled and caller.permits_scope("view_time_entries"):
        allowed.add("timelog")
    if "issues" in enabled and caller.permits_scope("view_issues"):
        allowed.update(("issuesassignedtome", "issuesreportedbyme", "issuesupdatedbyme", "issueswatched", "calendar"))
        if "queries" in enabled:
            allowed.add("issuequery")
    queries = {}
    if "issuequery" in allowed and any(kind(b) == "issuequery" for b in layout.blocks):
        queries = query_choices(db, context.access)
    if submit:
        layout.change(route["action"], data, allowed, queries)
        layout.save(db, caller.uid, policy)
        return WriteResponse(302, location=b"/my/page")
    return _render(db, context, policy, language, enabled, layout, token, allowed, queries, form_token)
