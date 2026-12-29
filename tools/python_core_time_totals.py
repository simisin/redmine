# SPDX-License-Identifier: GPL-2.0-or-later
"""Filtered time list totals, independent of the visible page and column selection."""

from collections import defaultdict
from decimal import Decimal
from html import escape

from python_catalog import MAX_VALUES
from python_core_issue_includes import _rows
from python_core_time_columns import read_lists
from python_core_time_entries import BASE, GROUPS
from python_core_time_policy import _format


def saved_totals(saved):
    if saved and "options" in saved.keys() and saved["options"]:
        # Saved totals take precedence even if the user explicitly selected none.
        lines = saved["options"].splitlines()
        starts = [i for i, line in enumerate(lines) if line.startswith(("totalable_names:", ":totalable_names:"))]
        if len(starts) > 1:
            raise ValueError("Ambiguous saved totals")
        if starts:
            start = starts[0]
            end = start + 1
            while end < len(lines) and lines[end].lstrip().startswith("- "):
                end += 1
            return read_lists("---\n" + "\n".join(lines[start:end]))["totalable_names"]
    return None


def _custom(db, access, fields, selected, predicate, args, group, groups):
    batches = defaultdict(dict)
    for key in selected:
        if key not in fields:
            continue
        field, allowed = fields[key]
        if field["type"] == "IssueCustomField" or field["field_format"] not in ("int", "float"):
            continue
        projects = None
        if allowed is not None:
            projects = tuple(pid for pid in sorted(access.show_hours)
                             if any(role["id"] in allowed for role in access.roles[pid]))
            if not projects:
                continue
        model = "Project" if field["type"] == "ProjectCustomField" else "TimeEntry"
        batches[model, projects][field["id"]] = key

    results = defaultdict(dict)
    for (model, projects), keys in batches.items():
        owner = "t.project_id" if model == "Project" else "t.id"
        scope = predicate
        bindings = list(args)
        if projects:
            scope += " AND t.project_id IN (" + ",".join("?" for _ in projects) + ")"
            bindings.extend(projects)
        # Count a project field once per matching project in each scope. Never sum
        # per-group totals to derive the overall figure across overlapping groups.
        for grouped in (False, True) if group and groups else (False,):
            dimension = GROUPS[group] if grouped else "NULL"
            clause = ""
            extra = []
            if grouped:
                extra = [value for value in groups if value is not None]
                filters = [dimension + " IS NULL"] if None in groups else []
                if extra:
                    filters.append(dimension + " IN (" + ",".join("?" for _ in extra) + ")")
                clause = " AND (" + " OR ".join(filters) + ")"
            sql = f"""
                SELECT scope.bucket,cv.custom_field_id,sum(CAST(NULLIF(cv.value,'') AS DECIMAL(30,3)))
                FROM (SELECT DISTINCT {owner} AS owner_id, {dimension} AS bucket {BASE} {scope} {clause}) scope
                JOIN custom_values cv ON cv.customized_id=scope.owner_id AND cv.customized_type=?
                WHERE cv.custom_field_id IN ({",".join("?" for _ in keys)})
                GROUP BY scope.bucket,cv.custom_field_id"""
            for bucket, fid, total in _rows(db, sql, (*bindings, *extra, model, *keys), MAX_VALUES):
                results[grouped, bucket][keys[fid]] = total
    return results, {key for batch in batches.values() for key in batch.values()}


def summaries(db, access, fields, saved, settings, predicate, args, group, rows, hours, lists):
    override = saved_totals(saved)
    selected = list(dict.fromkeys(lists.get("totalable_names", ["hours"]) if override is None else override))
    groups = {row["group_id"]: row["group_hours"] for row in rows} if group else {}
    values, numeric = _custom(db, access, fields, selected, predicate, args, group, groups)

    def summary(grouped, bucket, duration):
        parts = []
        for key in selected:
            if key == "hours":
                parts.append(("" if grouped else "Total time ") + _format(duration, settings))
            elif key in numeric:
                amount = Decimal(str(values[grouped, bucket].get(key) or 0))
                if not amount.is_finite():
                    raise ValueError("Invalid time list total")
                title = escape(fields[key][0]["name"])
                number = format(amount, ".3f").rstrip("0").rstrip(".")
                parts.append(f"{title}: {number}")
        return "".join(" · " + part for part in parts)

    return summary(False, None, hours), {key: summary(True, key, duration) for key, duration in groups.items()}
