# SPDX-License-Identifier: GPL-2.0-or-later
"""Compute HTML issue totals using the complete authorized issue query."""

from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP, localcontext
from html import escape

from python_catalog import MAX_VALUES
from python_core_issue_columns import _preferences
from python_core_issue_includes import _rows
from python_core_issues import BASE, _marks
from python_core_time_totals import saved_totals


def _selection(db, params):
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


def _number(value):
    number = Decimal(str(value or 0))
    if not number.is_finite():
        raise ValueError("Invalid issue total")
    return number


def _rounded(value):
    # Rails rounds aggregate hours and floating custom fields to two places.
    with localcontext() as context:
        context.rounding = ROUND_HALF_UP
        return format(_number(value), ".2f")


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
    return {k: str(int(sums[k])) if custom[k][0]["field_format"] == "int" else _rounded(sums[k]).rstrip("0").rstrip(".")
            for k in ids.values()}


def summary(db, access, params, available, custom, where, args):
    selected = dict.fromkeys(k for k in _selection(db, params) if k in available)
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
    labels = [f"{escape(available[key])}: {values[key]}" for key in selected if key in values]
    return '<p class="issue-totals"><strong>Totals</strong> · ' + " · ".join(labels) + '</p>' if labels else ""
