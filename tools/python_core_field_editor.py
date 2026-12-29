# SPDX-License-Identifier: GPL-2.0-or-later
"""Built-in custom field directory, editor and enumeration choices."""

import re
from html import escape

from python_catalog import MAX_ROWS
from python_core_custom_fields import TYPES, _list_values, _settings
from python_core_field_forms import (
    InvalidField, checkbox, checked_name, deletion, flag, heading, inputs, number, replacement, revision, text_input,
)
from python_core_field_writes import FLAGS, MULTIPLE, OPTIONS, SEARCH, VERSIONS, Fields, field_params, supported
from python_core_issue_bulk_form import page
from python_core_issue_list import _select
from python_core_membership_writes import bounded_rows
from python_core_projects import InvalidProjectQuery, ProjectNotFound
from python_core_time_html import _hidden, _select as multiple
from python_core_workflow_forms import admin_form, confirm
from python_core_writes import WriteResponse, identifier

TITLES = {k: v.replace("_", " ").title() for k, v in TYPES.items()}
LABELS = {"is_required": "Required", "is_filter": "Use as a filter", "is_for_all": "For all projects",
          "visible": "Visible to everyone", "editable": "Editable", "multiple": "Multiple values", "searchable": "Searchable"}
SETTINGS = {
    "default_value_mode": {"fixed_date": "Fixed date", "date_offset": "Days from today"},
    "text_formatting": {"": "Plain", "full": "Full"},
    "edit_tag_style": {"": "Dropdown", "check_box": "Checkboxes", "radio": "Radio buttons"},
    "ratio_interval": {"5": "5%", "10": "10%"},
    "thousands_delimiter": {"0": "No", "1": "Yes"},
    "full_width_layout": {"0": "No", "1": "Yes"},
}


def directory(db, query, writable):
    kind = query.pop("tab", "")
    if query or kind and kind not in TYPES:
        raise InvalidProjectQuery
    parts = heading("Custom fields")
    if writable:
        parts.append('<a href="/custom_fields/new">New custom field</a>')
    parts.append('<form><div class="grid">' + _select("tab", "Type", {"": "All", **TITLES}, kind)
                 + "<button>Show</button></div></form>")
    current = None
    for row in bounded_rows(db, """
        SELECT f.id,f.name,f.type,f.field_format,f.is_for_all,
               (SELECT count(*) FROM custom_fields_projects p WHERE p.custom_field_id=f.id) AS projects
        FROM custom_fields f ORDER BY f.type,f.position,f.id
    """, (), MAX_ROWS):
        if row["type"] not in TYPES or kind and kind != row["type"]:
            continue
        fid, fmt = row["id"], row["field_format"]
        if current != row["type"]:
            current = row["type"]
            parts.append(f"<h2>{TITLES[current]}</h2>")
        detail = escape(fmt)
        if current == "IssueCustomField":
            detail += " · All projects" if row["is_for_all"] else f' · {row["projects"]} projects'
        parts.append(f'<div class="entry"><div><strong>{escape(row["name"])}</strong><br><small>{detail}</small></div>')
        if writable:
            parts.append(f'<a href="/custom_fields/{fid}/edit">Edit</a>'
                         f'<a href="/custom_fields/new?type={current}&amp;copy={fid}">Copy</a>')
        if fmt == "enumeration":
            parts.append(f'<a href="/custom_fields/{fid}/enumerations">Values</a>')
        parts.append("</div>")
    return page(parts)


def _many(key, title, items, selected):
    attr = f"custom_field[{key}][]"
    return _hidden(attr, "") + multiple(attr, title, items, list(map(str, selected)), multiple=True)


def _format(data, fmt, row):
    settings = _settings(row["format_store"])
    parts = ["<fieldset><legend>Format settings</legend>"]
    if fmt == "list":
        values = "\n".join(_list_values(row["possible_values"]))
        parts.append('<label>Possible values, one per line<textarea name="custom_field[possible_values]" required>'
                     + escape(values) + "</textarea></label>")
    if fmt in ("string", "link", "text"):
        for k in ("min_length", "max_length"):
            parts.append(text_input(f"custom_field[{k}]", k.replace("_", " ").capitalize(), row[k], 8))
    for k, formats in OPTIONS.items():
        if fmt not in formats:
            continue
        value = settings.get(k) or (data.interval if k == "ratio_interval" else "")
        if k == "user_role":
            parts.append(_many(k, "User roles", data.options["role_ids"], value))
        elif k == "version_status":
            parts.append(_many(k, "Version statuses", {v: v.title() for v in VERSIONS}, value))
        elif k in SETTINGS:
            parts.append(_select(f"custom_field[{k}]", k.replace("_", " ").capitalize(), SETTINGS[k], value))
        else:
            parts.append(text_input(f"custom_field[{k}]", k.replace("_", " ").capitalize(), value, 4096))
    return parts + ["</fieldset>"]


def _editor(data, key, source, fmt, rev, session, deletable):
    row = data.row
    parts = heading("Edit custom field" if key else "New custom field")
    if row["regexp"]:
        return page(parts + ["<p>Use Rails to edit this field with a Ruby regular expression.</p>"])
    if not (key or source):
        parts += ['<form action="/custom_fields/new">', _hidden("type", data.kind),
                  _select("custom_field[field_format]", "Format", {k: k for k in sorted(supported(data.kind))}, fmt),
                  "<button>Choose format</button></form>"]
    base = f"/custom_fields/{key}" if key else "/custom_fields"
    parts.extend([admin_form(base, rev, session, "patch" if key else "post"), _hidden("custom_field[field_format]", fmt)])
    if not key:
        parts.append(_hidden("type", data.kind))
    if source:
        parts.append(_hidden("copy", source))
    parts.extend(['<div class="grid"><fieldset>', f"<legend>{TITLES[data.kind]} · {fmt}</legend>",
                  text_input("custom_field[name]", "Name", row["name"] if key else "", required=True),
                  '<label>Description<textarea name="custom_field[description]">'
                  + escape(row["description"] or "") + "</textarea></label>",
                  text_input("custom_field[position]", "Position", list(data.rows).index(key) + 1 if key else len(data.rows) + 1)])
    if fmt == "enumeration":
        if key:
            parts.append(f'<a href="{base}/enumerations">Manage values</a>')
            options = {str(k): r["name"] for k, r in data.enums.items()}
            parts.append(_select("custom_field[default_value]", "Default value", {"": "None", **options}, row["default_value"]))
    elif fmt not in ("user", "attachment"):
        parts.append(text_input("custom_field[default_value]", "Default value", row["default_value"] if key else "", 4096))
    for k in FLAGS:
        if k == "multiple" and fmt not in MULTIPLE or k == "searchable" and fmt not in SEARCH:
            continue
        if k == "editable" and data.kind != "UserCustomField" or k == "is_for_all" and data.kind != "IssueCustomField":
            continue
        parts.append(checkbox(f"custom_field[{k}]", LABELS[k], row[k]))
    parts.append("</fieldset>")
    parts.extend(_format(data, fmt, row))
    if data.links:
        parts.append("<fieldset><legend>Scope</legend>")
        for name, ids in data.links.items():
            parts.append(_many(name, name.removesuffix("_ids").title() + "s", data.options[name], ids))
        parts.append("</fieldset>")
    parts.append("</div>")
    if key and row["multiple"] and data.usage[0]:
        parts.append(confirm("If disabling multiple values, keep only the latest value per record"))
    parts.append('<div class="actions"><button>Save</button>')
    if not key:
        parts.append('<button name="continue" value="1">Save and add another</button>')
    parts.append("</div></form>")
    if key and deletable:
        parts.extend(deletion(base, rev, f"Delete this field, its rules and {data.usage[0]} stored values",
                              session=session, admin=True))
    return page(parts)


def fields(db, actor, key, method, query, meta, pairs, writable, token, *, new=False, nested=False, option=None,
           session=None, deletable=True):
    if not key and not new and method != "POST":
        return directory(db, query, writable)
    source = None
    if key:
        found = db.execute("SELECT type FROM custom_fields WHERE id=?", (key,)).fetchone()
        if not found or found[0] not in TYPES:
            raise ProjectNotFound
        kind = found[0]
    else:
        params = query if new else meta
        kind = params.pop("type", None)
        if not kind and new and not params:
            return page(heading("New custom field") + ['<form action="/custom_fields/new">',
                        _select("type", "Type", TITLES, "IssueCustomField"), "<button>Continue</button></form>"])
        if kind not in TYPES:
            raise InvalidProjectQuery
        source = identifier(params.pop("copy")) if "copy" in params else None
    data = Fields(db, kind, key, source)
    fmt = query.pop("custom_field[field_format]", data.row["field_format"]) if new else data.row["field_format"]
    if query or fmt not in supported(kind):
        raise InvalidProjectQuery
    attrs = field_params(pairs) if token is not None and not nested and method != "DELETE" else None
    if session and not key:
        if attrs is not None:
            fmt = attrs.get("field_format", fmt)
        rev = revision(token, actor, "field", source, fmt, vars(data))
    else:
        rev = revision(token, actor, "choices" if nested else "field", key, source, vars(data))
    if nested:
        if fmt != "enumeration" or option and option not in data.enums:
            raise ProjectNotFound
        return _choices(db, data, key, option, rev, method, meta, pairs, writable, session, deletable)
    if token is None:
        return _editor(data, key, source, fmt, rev, session, deletable)
    again = meta.pop("continue", "") if not key else None
    confirmed = meta.pop("confirm", "") == "1" if key else False
    if meta:
        raise InvalidProjectQuery
    target = f"/custom_fields?tab={kind}"
    if method == "DELETE":
        if not confirmed or pairs:
            raise InvalidField("Confirm deletion first.")
        data.delete(db, key)
    else:
        data.save(db, key, source, attrs, confirmed)
        if key:
            target = f"/custom_fields/{key}/edit"
        elif again:
            target = f"/custom_fields/new?type={kind}"
    return WriteResponse(302, location=target.encode())


def _choices(db, data, key, option, rev, method, meta, pairs, writable, session, deletable):
    base = f"/custom_fields/{key}/enumerations"
    if method == "DELETE":
        if pairs:
            raise InvalidProjectQuery
        default = data.row["default_value"] == str(option)
        used = db.execute("SELECT 1 FROM custom_values WHERE custom_field_id=? AND value=? LIMIT 1",
                          (key, str(option))).fetchone()
        target = replacement(meta, data.enums, option, default or used)
        if target:
            db.execute("UPDATE custom_values SET value=? WHERE custom_field_id=? AND value=?",
                       (str(target), key, str(option)))
            if default:
                db.execute("UPDATE custom_fields SET default_value=? WHERE id=?", (str(target), key))
        db.execute("DELETE FROM custom_field_enumerations WHERE id=? AND custom_field_id=?", (option, key))
    elif meta:
        raise InvalidProjectQuery
    elif method == "POST":
        if len(data.enums) >= MAX_ROWS:
            raise InvalidField("Too many choices.")
        params = inputs(pairs, flags={"custom_field_enumeration[active]"})
        name = checked_name(params.pop("custom_field_enumeration[name]", ""), 60)
        active = flag(params.pop("custom_field_enumeration[active]", "1"))
        if params:
            raise InvalidProjectQuery
        position = max((r["position"] for r in data.enums.values()), default=0) + 1
        db.execute("INSERT INTO custom_field_enumerations(custom_field_id,name,active,position) VALUES(?,?,?,?)",
                   (key, name, bool(active), position))
    elif method in ("PUT", "PATCH"):
        updates = {}
        flags = {f"custom_field_enumerations[{k}][active]" for k in data.enums}
        for name, value in inputs(pairs, flags=flags).items():
            match = re.fullmatch(r"custom_field_enumerations\[([0-9]+)\]\[(name|active|position)\]", name)
            if not match or identifier(match[1]) not in data.enums:
                raise InvalidProjectQuery
            item = int(match[1])
            updates.setdefault(item, data.enums[item].copy())[match[2]] = value
        if not updates:
            raise InvalidProjectQuery
        for item, row in updates.items():
            db.execute("UPDATE custom_field_enumerations SET name=?,active=?,position=? WHERE id=? AND custom_field_id=?",
                       (checked_name(row["name"], 60), bool(flag(row["active"])), number(row["position"]), item, key))
    else:
        parts = heading(data.row["name"] + " values")
        if not writable:
            return page(parts + [f'<p>{escape(r["name"])}</p>' for r in data.enums.values()])
        parts += [admin_form(base, rev, session), text_input("custom_field_enumeration[name]", "New value", "", 60, required=True),
                  checkbox("custom_field_enumeration[active]", "Active", True), "<button>Add value</button></form>"]
        if data.enums:
            parts.append(admin_form(base, rev, session, "put"))
            for item, row in data.enums.items():
                prefix = f"custom_field_enumerations[{item}]"
                parts.extend(['<div class="grid">', text_input(prefix + "[name]", "Name", row["name"], 60, required=True),
                              text_input(prefix + "[position]", "Position", row["position"]),
                              checkbox(prefix + "[active]", "Active", row["active"]), "</div>"])
            parts.append("<button>Save values</button></form>")
        if not deletable:
            return page(parts)
        for item, row in data.enums.items():
            options = {str(k): r["name"] for k, r in data.enums.items() if item != k}
            parts.append(f'<p>{escape(row["name"])}</p>')
            parts.extend(deletion(f"{base}/{item}", rev, "Delete " + row["name"], options,
                                  session=session, admin=True))
        return page(parts)
    return WriteResponse(302, location=base.encode())
