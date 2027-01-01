# SPDX-License-Identifier: GPL-2.0-or-later
"""Compute HTML issue totals using the complete authorized issue query."""

import re
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP, localcontext
from html import escape

from python_catalog import MAX_VALUES
from python_core_issue_columns import _preferences
from python_core_issue_includes import _rows
from python_core_issues import BASE, _marks
from python_core_projects import InvalidProjectQuery
from python_core_time_totals import saved_totals
from python_core_user_preferences import _sections


HOURS = ("estimated_hours", "estimated_remaining_hours", "spent_hours")


def parameters(pairs):
    """Keep an explicit empty choice across page links and distinguish it from an absent option."""
    fields = {name for name, _ in pairs if name in ("t[]", "query[totalable_names][]")}
    if not fields:
        return pairs, {}
    values = [value for name, value in pairs if name in fields]
    if len(fields) != 1 or len(set(values)) != len(values) or any(
            value and value not in HOURS and not re.fullmatch(r"cf_[1-9][0-9]{0,18}", value) for value in values):
        raise InvalidProjectQuery
    return [(k, v) for k, v in pairs if k not in fields], {"t[]": [v for v in values if v] or [""]}


def editable(row):
    # Keep unsupported or ambiguous option documents out of the full editor.
    _sections(row["options"])
    names = saved_totals(row)
    if names is None:
        return {}
    if len(set(names)) != len(names):
        raise InvalidProjectQuery
    return {"t[]": names or [""]}


def serialize(raw, names):
    sections = _sections(raw)
    fields = "".join(f"- :{key}\n" for key in names if key)
    sections["totalable_names"] = ":totalable_names:" + ("\n" + fields if fields else " []\n")
    result = "---\n" + "".join(part if part.endswith("\n") else part + "\n" for part in sections.values())
    if len(result) > 131072:
        raise InvalidProjectQuery
    return result


def _selection(db, params):
    if "t[]" in params:
        return params["t[]"]
    if "query_id" in params:
        # The list reader has already checked query access in this snapshot.
        saved = db.execute("SELECT * FROM queries WHERE id=?", (params["query_id"],)).fetchone()
        override = saved_totals(saved)
        if override is not None:
            return override
    rows = db.execute("SELECT value FROM settings WHERE name='issue_list_default_totals' LIMIT 2").fetchall()
    if len(rows) > 1:
        raise ValueError("Ambiguous issue totals")
    return _preferences(rows[0][0]) if rows else ()


def picker(db, params, available, custom):
    options = {k: label for k, label in available.items()
               if k in HOURS or (k in custom and custom[k][0]["field_format"] in ("int", "float"))}
    names = _selection(db, params)
    if "t[]" in params and any(k and k not in options for k in names):
        raise InvalidProjectQuery
    selected = {k: options[k] for k in names if k in options}
    if not options:
        return "", selected
    parts = ['<details class="picker"><summary>Totals</summary><div class="total-options">',
             '<input type="hidden" name="t[]" value="">']
    for key, label in (selected | options).items():
        checked = " checked" if key in selected else ""
        parts.append(f'<label><input type="checkbox" name="t[]" value="{key}"{checked}>{escape(label)}</label>')
    return "".join(parts) + "</div></details>", selected


def _number(value):
    number = Decimal(str(value or 0))
    if not number.is_finite():
        raise ValueError("Invalid issue total")
    return number


def _rounded(value, delimiter=""):
    # Rails rounds aggregate hours and floating custom fields to two places.
    with localcontext() as context:
        context.rounding = ROUND_HALF_UP
        return format(_number(value), delimiter + ".2f")


def _custom(db, selected, custom, where, args):
    # The same field can be available only for particular project/tracker pairs.
    ids = {custom[k][0]["id"]: k for k in selected if k in custom and custom[k][0]["field_format"] in ("int", "float")}
    if not ids:
        return {}
    sums = defaultdict(Decimal)
    sql = f"""
        SELECT i.project_id,i.tracker_id,cv.custom_field_id,
               SUM(CAST(NULLIF(cv.value,'') AS DECIMAL(30,3)))
        {BASE} JOIN custom_values cv ON cv.customized_id=i.id AND cv.customized_type='Issue'
        {where} AND cv.custom_field_id IN ({_marks(ids)})
        GROUP BY i.project_id,i.tracker_id,cv.custom_field_id"""
    for pid, tracker, fid, total in _rows(db, sql, (*args, *ids), MAX_VALUES):
        key = ids[fid]
        if (pid, tracker) in custom[key][1]:
            sums[key] += _number(total)
    totals = {}
    for key in ids.values():
        field, _ = custom[key]
        delimiter = "," if (field["options"] or {}).get("thousands_delimiter") == "1" else ""
        if field["field_format"] == "int":
            totals[key] = format(int(sums[key]), delimiter)
        else:
            totals[key] = _rounded(sums[key], delimiter)
    return totals


def summary(db, access, selected, custom, where, args):
    if not selected:
        return ""
    values = _custom(db, selected, custom, where, args)
    if selected.keys() & {"estimated_hours", "estimated_remaining_hours"}:
        hours, remaining = db.execute("""
            SELECT SUM(i.estimated_hours),
                   SUM(i.estimated_hours * (100 - COALESCE(i.done_ratio,0)) / 100.0)
        """ + BASE + where, args).fetchone()
        values.update(estimated_hours=_rounded(hours), estimated_remaining_hours=_rounded(remaining))
    if "spent_hours" in selected:
        scope, bindings = access.time_scope()
        spent = db.execute("SELECT SUM(t.hours)" + BASE +
                           " JOIN time_entries t ON t.issue_id=i.id AND t.project_id=i.project_id" +
                           where + " AND " + scope, (*args, *bindings)).fetchone()[0]
        values["spent_hours"] = _rounded(spent)
    labels = [f"{escape(selected[key])}: {values[key]}" for key in selected if key in values]
    return '<p class="issue-totals"><strong>Totals</strong> · ' + " · ".join(labels) + '</p>' if labels else ""
