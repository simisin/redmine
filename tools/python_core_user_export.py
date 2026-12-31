# SPDX-License-Identifier: GPL-2.0-or-later
"""Administrator CSV downloads from the authenticated user index snapshot."""

import re
from collections import defaultdict
from urllib.parse import parse_qsl

from python_catalog import MAX_VALUES
from python_core_custom_fields import _settings
from python_core_issue_columns import _preferences
from python_core_locale import anonymous_locale, caller_language, label, language_settings
from python_core_projects import InvalidProjectQuery
from python_core_queries import CUSTOM_FIELD
from python_core_time_columns import CSVTooLarge, csv_document, date_cells
from python_core_user_query import INDEX_PARAMETERS, user_query
from python_core_wiki_names import _titleize
from python_core_wiki_render import MAX_OUTPUT

MAX_COLUMNS = 256
BASE = ("login", "firstname", "lastname", "mail", "admin", "created_on", "updated_on",
        "last_login_on", "passwd_changed_on", "status", "auth_source.name")
STATES = {1: "status_active", 2: "status_registered", 3: "status_locked"}
PARAMS = (INDEX_PARAMETERS - {"include", "nometa"}) | {
    "query_name", "encoding", "field_separator", "set_filter", "group_by", "per_page",
}


def _parse(query):
    if len(query) > 8192 or re.search(rb"%(?![0-9a-fA-F]{2})", query):
        raise InvalidProjectQuery
    try:
        pairs = parse_qsl(query.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                          max_num_fields=300, errors="strict")
    except ValueError as error:
        raise InvalidProjectQuery from error
    params, columns, fields, operators, values = {}, [], None, {}, defaultdict(list)
    aliases = {}
    for name, value in pairs:
        root = name.partition("[")[0]
        canonical = {"fields": "f", "operators": "op", "values": "v", "query": "c"}.get(root, root)
        if aliases.setdefault(canonical, root) != root:
            raise InvalidProjectQuery
        if "\0" in value:
            raise InvalidProjectQuery
        if name in ("c[]", "query[column_names][]"):
            if value in columns:
                raise InvalidProjectQuery
            if value:
                columns.append(value)
        elif name in ("f[]", "fields[]"):
            if fields is None:
                fields = set()
            if value in fields:
                raise InvalidProjectQuery
            if value:
                fields.add(value)
        elif match := re.fullmatch(r"(?:op|operators)\[([a-z0-9_]+)\]", name):
            if match[1] in operators:
                raise InvalidProjectQuery
            operators[match[1]] = value
        elif match := re.fullmatch(r"(?:v|values)\[([a-z0-9_]+)\]\[\]", name):
            values[match[1]].append(value)
        elif (name in PARAMS or CUSTOM_FIELD.fullmatch(name)) and name not in params:
            params[name] = value
        else:
            raise InvalidProjectQuery
    if (operators.keys() != (fields or set()) or values.keys() - operators.keys()
            or params.get("field_separator", "") not in ("", ",", ";", ".")
            or params.get("group_by") or params.get("set_filter", "1") != "1"):
        raise InvalidProjectQuery
    explicit = None if fields is None else {k: (v, values.get(k, [""])) for k, v in operators.items()}
    return params, columns, explicit


def _bounded(db, sql, args=()):
    rows = []
    remaining = MAX_OUTPUT * 4
    for row in db.execute(sql + " LIMIT ?", (*args, MAX_VALUES + 1)):
        remaining -= sum(len(value.encode()) for value in row if isinstance(value, str))
        if remaining < 0 or len(rows) >= MAX_VALUES:
            raise CSVTooLarge
        rows.append(row)
    return rows


def _columns(db, selected, settings):
    if not selected:
        names = ["firstname", "lastname"]
        if settings.get("user_format") in ("lastname_firstname", "lastnamefirstname", "lastname_comma_firstname"):
            names.reverse()
        return ["login", *names, "mail", "admin", "created_on", "last_login_on"], {}
    available = list(BASE)
    if settings.get("twofa", "1") in ("1", "2", "3"):
        available.append("twofa_scheme")
    custom = {}
    if "all_inline" in selected or any(key.startswith("cf_") for key in selected):
        for field in _bounded(db, """
            SELECT id,name,field_format,format_store FROM custom_fields
            WHERE type='UserCustomField' ORDER BY position,id
        """):
            key = f"cf_{field['id']}"
            inline = "all_inline" in selected and _settings(field["format_store"]).get("full_width_layout") != "1"
            if inline or key in selected:
                custom[key] = field
            if inline:
                available.append(key)
    if "all_inline" in selected:
        selected = available + [key for key in selected if key != "all_inline" and key not in available]
    if len(selected) > MAX_COLUMNS:
        raise CSVTooLarge
    if len(set(selected)) != len(selected) or set(selected) - set(available) - custom.keys():
        raise InvalidProjectQuery
    return selected, {key: custom[key] for key in selected if key in custom}


def _custom_values(db, rows, custom, locale, day):
    if not custom or not rows:
        return {}
    ids = [row["id"] for row in rows]
    fields = {field["id"]: field["field_format"] for field in custom.values()}
    columns, joins = "v.customized_id,v.custom_field_id,v.value", ""
    if "enumeration" in fields.values():
        columns += ",e.name"
        joins += " LEFT JOIN custom_field_enumerations e ON e.custom_field_id=v.custom_field_id AND CAST(e.id AS CHAR(20))=v.value"
    if "attachment" in fields.values():
        columns += ",a.filename"
        joins += " LEFT JOIN attachments a ON a.container_type='CustomValue' AND a.container_id=v.id AND CAST(a.id AS CHAR(20))=v.value"
    records = _bounded(db, f"""
        SELECT {columns} FROM custom_values v {joins}
        WHERE v.customized_type='Principal' AND v.customized_id IN ({','.join('?' for _ in ids)})
          AND v.custom_field_id IN ({','.join('?' for _ in fields)}) ORDER BY v.value,v.id
    """, (*ids, *fields))

    def render(record, kind):
        raw = record["value"] or ""
        if kind in ("string", "text", "link", "progressbar"):
            return raw
        if not raw.strip():
            return None
        if kind == "bool":
            return label(locale, "general_text_Yes" if raw == "1" else "general_text_No")
        if kind == "date":
            return day(raw)
        if kind == "int":
            return str(int(raw))
        if kind == "float":
            return f"{float(raw):.2f}".replace(".", label(locale, "general_csv_decimal_separator"))
        if kind == "enumeration":
            return record["name"]
        if kind == "attachment":
            return record["filename"]
        if kind == "list":
            return raw
        raise InvalidProjectQuery

    values = defaultdict(list)
    for record in records:
        fid = record["custom_field_id"]
        values[record["customized_id"], f"cf_{fid}"].append(render(record, fields[fid]))
    return {key: items[0] if len(items) == 1 else ", ".join(v for v in items if v is not None)
            for key, items in values.items()}


def user_export(db, caller, query, language):
    params, selected, explicit = _parse(query)
    where, args, order = user_query(db, caller, params, language, explicit=explicit)
    title = params.get("query_name", "").strip()
    if "query_id" in params:
        # user_query has checked the saved query's type, scope and visibility.
        name, raw = db.execute("SELECT name,column_names FROM queries WHERE id=?", (params["query_id"],)).fetchone()
        selected = _preferences(raw)
        title = title or name
    if len(title) > 255 or any(not char.isprintable() for char in title):
        raise InvalidProjectQuery
    filename = re.sub(r"[^\w-]+", "_", _titleize(title).lower()).strip("_")[:120] or "users"
    _, _, header, cells, locale = user_table(db, caller, language, selected, where, args, order)
    return csv_document(header, cells, locale, params.get("encoding", "").lower(),
                        filename=filename + ".csv", separator=params.get("field_separator"))


def user_table(db, caller, language, selected, where, args, order, *, page=None):
    """Render saved columns from one authorized snapshot, paging only browser reads."""
    settings = dict(db.execute("SELECT name,value FROM settings WHERE name IN ('user_format','twofa','time_format')"))
    locale = anonymous_locale(caller_language(db, caller.uid, language_settings(db)), language)
    selected, custom = _columns(db, selected, settings)
    sql = """
        SELECT u.id,u.login,u.firstname,u.lastname,u.admin,u.created_on,u.updated_on,u.last_login_on,
               u.passwd_changed_on,u.status,u.twofa_scheme,
               (SELECT name FROM auth_sources WHERE id=u.auth_source_id) AS "auth_source.name",
               (SELECT address FROM email_addresses WHERE user_id=u.id AND is_default=TRUE) AS mail,
               (SELECT count(*) FROM email_addresses WHERE user_id=u.id AND is_default=TRUE) AS addresses
    """ + where + f" ORDER BY {order},u.id"
    if page is None:
        rows = _bounded(db, sql, args)
    else:
        rows = db.execute(sql + " LIMIT ? OFFSET ?", (*args, *page)).fetchall()
    if any(row["addresses"] > 1 for row in rows):
        raise ValueError("Ambiguous primary email")
    day, moment = date_cells(db, caller.uid, settings, locale)
    values = _custom_values(db, rows, custom, locale, day)

    def cell(row, key):
        if key in custom:
            return values.get((row["id"], key), "")
        value = row[key]
        if key == "admin":
            return label(locale, "general_text_Yes" if value else "general_text_No")
        if key == "status":
            if value not in STATES:
                raise ValueError("Invalid account status")
            return label(locale, STATES[value])
        if key == "twofa_scheme":
            return label(locale, f"twofa__{value}__name" if value else "label_disabled")
        if key.endswith("_on") and value:
            return moment(value)
        return value or ""

    header = [custom[key]["name"] if key in custom else label(locale, "field_" + key.split(".")[0])
              for key in selected]
    cells = ([cell(row, key) for key in selected] for row in rows)
    return rows, selected, header, cells, locale
