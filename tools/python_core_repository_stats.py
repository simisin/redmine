# SPDX-License-Identifier: GPL-2.0-or-later
"""Commit and file change counts for a signed repository checkpoint."""

from calendar import month_name
from collections import defaultdict
from datetime import UTC, datetime
from html import escape

from python_catalog import MAX_VALUES
from python_core_projects import assignees
from python_core_repository_views import author_label
from python_core_time_policy import local_day

GRAPHS = {"commits_per_month": "Commits per month", "commits_per_author": "Commits per author"}


def _add(bucket, commits, changes):
    bucket[0] += commits
    bucket[1] += changes


def _series(items):
    return {"labels": [name for name, counts in items],
            "commits": [counts[0] for name, counts in items],
            "changes": [counts[1] for name, counts in items]}


def statistics(db, repo, pending):
    """Consume the request's set of reachable revisions once, counting each at most once."""
    today = local_day(db, repo.uid, datetime.now(UTC))
    cutoff = today.isoformat()
    months = {}
    for offset in reversed(range(12)):
        year, month = divmod(today.year * 12 + today.month - 1 - offset, 12)
        months[f"{year:04d}-{month+1:02d}"] = [0, 0]
    authors = defaultdict(lambda: [0, 0])
    rows = db.execute(f"""SELECT c.{repo.column},c.commit_date,c.user_id,c.committer,
        (SELECT count(*) FROM changes f WHERE f.changeset_id=c.id)
        FROM changesets c WHERE c.repository_id=? ORDER BY c.id""", (repo.id,))
    for sha, day, uid, committer, count in rows:
        if sha not in pending:
            continue
        pending.remove(sha)
        if day and day[:7] in months and day <= cutoff:
            _add(months[day[:7]], 1, count)
        _add(authors[(uid, author_label(committer))], 1, count)
        if len(authors) > MAX_VALUES:
            raise ValueError("Too many commit authors")
        if not pending:
            break
    if pending:
        raise ValueError("Incomplete repository history")
    ids = {uid for uid, name in authors if uid}
    users = assignees(db, ids, anonymous="Anonymous")
    mapped = defaultdict(lambda: [0, 0])
    for (uid, name), totals in authors.items():
        if uid in users:
            name = author_label(users[uid]["name"])
        _add(mapped[name], *totals)
    by_month = [(month_name[int(key[-2:])], values) for key, values in months.items()]
    by_author = sorted(mapped.items(), key=lambda item: (item[1][0], item[0].casefold()))
    by_author = [("", (0, 0))] * max(0, 10 - len(by_author)) + by_author
    return {"commits_per_month": _series(by_month), "commits_per_author": _series(by_author)}


def charts(graphs, base):
    parts = ['<div class="charts">']
    for key, title in GRAPHS.items():
        data = graphs[key]
        parts.append(f'<div><h2>{title}</h2><table><thead><tr><th>'
                     + ("Month" if key == "commits_per_month" else "Author")
                     + "</th><th>Commits</th><th>Changes</th></tr></thead><tbody>")
        scale = max(1, max(data["commits"]), max(data["changes"]))
        for name, commits, changes in zip(data["labels"], data["commits"], data["changes"]):
            if name:
                parts.append(f'<tr><th scope="row">{escape(name)}</th>')
                for count in (commits, changes):
                    parts.append(f'<td><span style="--value:{count / scale:.2%}">{count:,}</span></td>')
                parts.append("</tr>")
        parts.append(f'</tbody></table><a href="{base}/graph?graph={key}">View JSON</a></div>')
    return "".join(parts) + "</div>"
