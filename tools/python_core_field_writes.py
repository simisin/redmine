# SPDX-License-Identifier: GPL-2.0-or-later
"""Store built-in Redmine field definitions and their scoped associations."""

import json
import re
from datetime import date
from urllib.parse import urlsplit

from python_catalog import MAX_ROWS, MAX_VALUES
from python_core_custom_fields import FORMATS, ROLE_TYPES, TYPES, _list_values, _settings
from python_core_field_forms import InvalidField, checked_name, flag, inputs, number, ordered, related
from python_core_membership_writes import bounded_rows
from python_core_projects import InvalidProjectQuery, ProjectNotFound
from python_core_workflow_writes import _rule_key, choices
from python_core_write_fields import _validate, field_default

FLAGS = ("is_required", "is_for_all", "is_filter", "searchable", "editable", "visible", "multiple")
ARRAYS = ("role_ids", "project_ids", "tracker_ids", "version_status", "user_role", "possible_values")
MULTIPLE = {"list", "enumeration", "user", "version"}
SEARCH = {"string", "text", "list"}
VERSIONS = ("open", "locked", "closed")
OPTIONS = {
    "url_pattern": FORMATS - {"attachment"},
    "full_width_layout": {"string", "text", "link", "list"},
    "text_formatting": {"string", "link", "text"},
    "thousands_delimiter": {"int", "float"},
    "default_value_mode": {"date"},
    "edit_tag_style": MULTIPLE | {"bool"},
    "ratio_interval": {"progressbar"},
    "extensions_allowed": {"attachment"},
    "user_role": {"user"},
    "version_status": {"version"},
}
DEFAULTS = dict(name="", description=None, field_format="string", regexp="", min_length=None, max_length=None,
                default_value=None, is_required=0, is_for_all=0, is_filter=0, editable=1, visible=1,
                multiple=0, searchable=0, possible_values=None, format_store=None)
LINKS = {"project_ids": ("custom_fields_projects", "project_id"), "role_ids": ("custom_fields_roles", "role_id"),
         "tracker_ids": ("custom_fields_trackers", "tracker_id")}


def supported(kind):
    return FORMATS if TYPES[kind] in ("issue", "time_entry", "version", "document", "project") else FORMATS - {"user", "version"}


def field_params(pairs):
    values = inputs(pairs, {f"custom_field[{k}][]" for k in ARRAYS}, {f"custom_field[{k}]" for k in FLAGS})
    attrs = {}
    for key, value in values.items():
        match = re.fullmatch(r"custom_field\[([a-z_]+)\](\[\])?", key)
        if not match or match[1] in attrs or match[2] and match[1] not in ARRAYS:
            raise InvalidProjectQuery
        attrs[match[1]] = value
    return attrs


def _sequence(value):
    if not isinstance(value, list):
        raise InvalidProjectQuery
    return [v for v in value if v]


def _scalar(value):
    # JSON-quoted strings are safe YAML scalars, including numeric-looking labels.
    return json.dumps(value, ensure_ascii=False).replace("\u2028", "\\L").replace("\u2029", "\\P").replace("\x85", "\\x85")


def _yaml(lines):
    raw = "---\n" + "\n".join(lines) + "\n"
    if len(raw.encode()) > 4096:
        raise InvalidField("The serialized field options exceed 4 KiB.")
    return raw


def _options(row, attrs, roles, interval):
    fmt = row["field_format"]
    settings = _settings(row["format_store"])
    previous = settings.copy()
    for key in OPTIONS.keys() & attrs.keys():
        value = attrs.pop(key)
        if fmt not in OPTIONS[key]:
            if value:
                raise InvalidProjectQuery
            continue
        if key == "url_pattern":
            try:
                if urlsplit(value).scheme not in ("", "http", "https", "ftp", "mailto") or re.search(r"[\s\\]", value):
                    raise InvalidField("Invalid URL pattern.")
            except ValueError as exc:
                raise InvalidField("Invalid URL pattern.") from exc
        elif key == "user_role":
            value = [str(r) for r in choices(_sequence(value), roles)]
        elif key == "version_status":
            value = _sequence(value)
            if set(value) - set(VERSIONS):
                raise InvalidProjectQuery
        elif key == "ratio_interval" and value not in ("5", "10"):
            raise InvalidField("Choose an interval of 5 or 10.")
        elif key == "default_value_mode" and value not in ("fixed_date", "date_offset"):
            raise InvalidProjectQuery
        elif key == "text_formatting" and value not in ("", "full"):
            raise InvalidProjectQuery
        elif key == "edit_tag_style" and value not in ("", "check_box", "radio"):
            raise InvalidProjectQuery
        elif key in ("full_width_layout", "thousands_delimiter") and value not in ("", "0", "1"):
            raise InvalidProjectQuery
        if value:
            settings[key] = value
        else:
            settings.pop(key, None)
    if fmt == "date":
        settings.setdefault("default_value_mode", "fixed_date")
    if fmt == "progressbar":
        settings.setdefault("ratio_interval", interval)
    if previous != settings:
        lines = []
        for key, value in sorted(settings.items()):
            if isinstance(value, list):
                lines.append(key + ":")
                lines.extend("- " + _scalar(v) for v in value)
            else:
                lines.append(key + ": " + _scalar(value))
        row["format_store"] = _yaml(lines) if lines else None


def _validate_definition(db, row, attrs, data):
    fmt = row["field_format"]
    if fmt not in supported(row["type"]):
        raise InvalidField("This format is unavailable for the selected type.")
    if row["regexp"] or attrs.pop("regexp", ""):
        raise InvalidField("Use Rails for fields with Ruby regular expressions.")
    row["name"] = checked_name(attrs.pop("name", row["name"]))
    for key in ("description", "default_value"):
        if key in attrs:
            row[key] = attrs.pop(key)
            if len(row[key].encode()) > 4096:
                raise InvalidField("Field text exceeds 4 KiB.")
    for key in FLAGS:
        if key in attrs:
            row[key] = flag(attrs.pop(key))
    if fmt not in MULTIPLE:
        row["multiple"] = 0
    if fmt not in SEARCH:
        row["searchable"] = 0
    for key in ("min_length", "max_length"):
        if key in attrs:
            value = attrs.pop(key)
            row[key] = number(value) if value else None
    if row["max_length"] and (row["min_length"] or 0) > row["max_length"]:
        raise InvalidField("Maximum length must not be smaller than minimum length.")
    if "possible_values" in attrs:
        values = attrs.pop("possible_values")
        entries = values if isinstance(values, list) else values.splitlines()
        options = [v.strip() for v in entries if v.strip()]
        if len(options) > MAX_VALUES or any("\n" in v or "\r" in v for v in options):
            raise InvalidField("Enter one value per line.")
        if options != _list_values(row["possible_values"]):
            row["possible_values"] = _yaml(["- " + _scalar(v) for v in options]) if options else None
    if fmt == "list" and not _list_values(row["possible_values"]):
        raise InvalidField("Enter at least one possible value.")
    _options(row, attrs, data.options.get("role_ids", {}), data.interval)
    if attrs:
        raise InvalidProjectQuery
    value = row["default_value"]
    if not value:
        return
    if fmt == "attachment":
        raise InvalidField("Attachments cannot have a default file.")
    if fmt == "date" and _settings(row["format_store"]).get("default_value_mode") == "date_offset":
        row["default_value"] = value.strip()
        try:
            if not re.fullmatch(r"[+-]?[0-9]+", row["default_value"]):
                raise ValueError
            field_default(row, date.today())
        except (ValueError, OverflowError) as exc:
            raise InvalidField("Enter a valid number of days.") from exc
    elif fmt == "version":
        if not db.execute("SELECT 1 FROM versions WHERE id=? AND sharing='system'", (value,)).fetchone():
            raise InvalidField("Choose a shared version.")
    elif fmt == "user" or (fmt == "bool" and value not in ("0", "1")) or _validate(db, None, row, [value], []):
        raise InvalidField("Invalid default value.")


class Fields:
    def __init__(self, db, kind, key, source):
        self.kind = kind
        self.rows = {r["id"]: dict(r) for r in bounded_rows(db, """
            SELECT * FROM custom_fields WHERE type=? ORDER BY position,id
        """, (kind,), MAX_ROWS)}
        origin = key or source
        if origin and origin not in self.rows:
            raise ProjectNotFound
        self.row = self.rows.get(origin, dict(DEFAULTS, id=None, type=kind))
        self.options = {}
        if TYPES[kind] in ROLE_TYPES or "user" in supported(kind):
            self.options["role_ids"] = dict(bounded_rows(db, """
                SELECT id,name FROM roles WHERE builtin=0 ORDER BY position,id
            """, (), MAX_ROWS))
        if kind == "IssueCustomField":
            self.options["tracker_ids"] = dict(bounded_rows(db, "SELECT id,name FROM trackers ORDER BY position,id", (), MAX_ROWS))
            self.options["project_ids"] = dict(bounded_rows(db, "SELECT id,name FROM projects ORDER BY lft,id", ()))
        self.links = {}
        for name, (table, column) in LINKS.items():
            if name in self.options and (name != "role_ids" or TYPES[kind] in ROLE_TYPES):
                self.links[name] = [r[0] for r in bounded_rows(db, f"""
                    SELECT {column} FROM {table} WHERE custom_field_id=? ORDER BY {column}
                """, (origin,))]
        self.enums = {r["id"]: dict(r) for r in bounded_rows(db, """
            SELECT * FROM custom_field_enumerations WHERE custom_field_id=? ORDER BY position,id
        """, (origin,), MAX_ROWS)}
        self.usage = related(db.execute("""
            SELECT id,customized_type,customized_id,value FROM custom_values WHERE custom_field_id=? ORDER BY id
        """, (key,)))
        self.rules = related(db.execute(f"""
            SELECT tracker_id,role_id,old_status_id,rule FROM workflows
            WHERE type='WorkflowPermission' AND field_name=? ORDER BY {_rule_key(db)}
        """, (str(key),)))
        interval = db.execute("SELECT value FROM settings WHERE name='issue_done_ratio_interval'").fetchone()
        self.interval = interval[0] if interval and interval[0] in ("5", "10") else "10"

    def save(self, db, key, source, attrs, confirmed):
        row = dict(self.row)
        if not key:
            if db.execute("SELECT count(*) FROM custom_fields").fetchone()[0] >= MAX_ROWS:
                raise InvalidField("Too many custom fields.")
            row["name"] = ""
            if self.enums:
                row["default_value"] = None
                row["id"] = None
        fmt = attrs.pop("field_format", row["field_format"])
        if (key or source) and fmt != row["field_format"]:
            raise InvalidField("A saved field cannot change format.")
        row["field_format"] = fmt
        position = attrs.pop("position", None)
        links = self.links.copy()
        for name in self.links:
            if name in attrs:
                links[name] = choices(_sequence(attrs.pop(name)), self.options[name])
        _validate_definition(db, row, attrs, self)
        if any(i != key and r["name"] == row["name"] for i, r in self.rows.items()):
            raise InvalidField("Name has already been taken.")
        if row["visible"]:
            links["role_ids"] = self.links.get("role_ids", []) if key and self.row["visible"] else []
        elif self.kind in ("IssueCustomField", "TimeEntryCustomField") and not links.get("role_ids"):
            raise InvalidField("Select at least one role for a restricted field.")
        for name in FLAGS:
            if row[name] is not None:
                row[name] = bool(flag(row[name]))
        if key:
            if self.row["multiple"] and not row["multiple"]:
                if self.usage[0] and not confirmed:
                    raise InvalidField("Confirm keeping only the latest value for each record.")
                # MySQL requires a materialized result when reading the deletion target.
                db.execute("""
                    DELETE FROM custom_values WHERE custom_field_id=?
                    AND customized_type IS NOT NULL AND customized_id IS NOT NULL AND id NOT IN (
                        SELECT latest FROM (
                            SELECT MAX(id) AS latest FROM custom_values WHERE custom_field_id=?
                            GROUP BY customized_type,customized_id
                        ) retained
                    )
                """, (key, key))
            columns = [k for k in DEFAULTS if k not in ("field_format", "regexp")]
            db.execute("UPDATE custom_fields SET " + ",".join(k + "=?" for k in columns) + " WHERE id=?",
                       (*[row[k] for k in columns], key))
        else:
            # The Rails schema defaults regexp to an empty string. It is a reserved word on MySQL.
            columns = ["type", *(k for k in DEFAULTS if k != "regexp")]
            key = db.execute("INSERT INTO custom_fields(" + ",".join(columns) + ") VALUES("
                             + ",".join("?" for _ in columns) + ")", [row[k] for k in columns]).lastrowid
            db.executemany("""
                INSERT INTO custom_field_enumerations(custom_field_id,name,active,position) VALUES(?,?,?,?)
            """, [(key, r["name"], bool(flag(r["active"])), i) for i, r in enumerate(self.enums.values(), 1)])
        for name in self.links:
            table, column = LINKS[name]
            if key in self.rows:
                if links[name] == self.links[name]:
                    continue
                db.execute(f"DELETE FROM {table} WHERE custom_field_id=?", (key,))
            db.executemany(f"INSERT INTO {table}(custom_field_id,{column}) VALUES(?,?)",
                           [(key, target) for target in links[name]])
        ordered(db, "UPDATE custom_fields SET position=? WHERE id=?", self.rows, key, position)

    def delete(self, db, key):
        if self.row["field_format"] == "attachment" and self.usage[0]:
            raise InvalidField("Use Rails to remove a field containing attachments.")
        for table in ("custom_values", "custom_field_enumerations", "custom_fields_roles",
                      "custom_fields_trackers", "custom_fields_projects"):
            db.execute(f"DELETE FROM {table} WHERE custom_field_id=?", (key,))
        db.execute("DELETE FROM workflows WHERE type='WorkflowPermission' AND field_name=?", (str(key),))
        db.execute("DELETE FROM custom_fields WHERE id=?", (key,))
        ordered(db, "UPDATE custom_fields SET position=? WHERE id=?", self.rows, key, deleting=True)
