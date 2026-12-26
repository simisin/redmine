# SPDX-License-Identifier: GPL-2.0-or-later
"""Translate Redmine searches into live and saved issue filters."""

from urllib.parse import urlencode

from python_core_projects import InvalidProjectQuery
from python_core_text import search_tokens

FIELDS = {"search_field", "match_words", "project_scope"}
LOCAL = {"current": "This project", "subprojects": "Include subprojects"}
GLOBAL = {"all": "All projects", "mine": "My projects", "bookmarks": "Bookmarks"}
TARGETS = {"subject": "Subject", "any_searchable": "All searchable fields"}
WORDS = {"all": "All words", "any": "Any word"}


def issue_link(pid, params):
    """Match SearchHelper#issues_filter_path, including repeated f[] parameters."""
    field = "subject" if params.get("titles_only") else "any_searchable"
    fields = ["status_id", field]
    query = {"f[]": fields, "set_filter": "1", "sort": "updated_on:desc",
             "op[status_id]": "o" if params.get("open_issues") else "*",
             f"op[{field}]": "~" if params.get("all_words", "1") else "*~",
             f"v[{field}][]": params["q"]}
    scope = params.get("scope", "")
    if scope in ("my_projects", "bookmarks"):
        fields.append("project_id")
        query["op[project_id]"] = "="
        query["v[project_id][]"] = "mine" if scope == "my_projects" else "bookmarks"
    elif scope in ("", "subprojects"):
        fields.append("subproject_id")
        query["op[subproject_id]"] = "*" if scope else "!*"
        query["project_id"] = str(pid)
    return "/issues?" + urlencode(sorted(query.items()), doseq=True)


def normalize(pairs):
    """Accept only the nested query shape produced by the Rails search helper."""
    fields = [v for k, v in pairs if k == "f[]"]
    other = [(k, v) for k, v in pairs if k != "f[]"]
    values = dict(other)
    if (len(other) != len(values) or len(fields) not in (2, 3)
            or fields[0] != "status_id" or fields[1] not in TARGETS
            or values.pop("set_filter", None) != "1"):
        raise InvalidProjectQuery
    field = fields[1]
    status = values.pop("op[status_id]", None)
    operator = values.pop(f"op[{field}]", None)
    question = values.pop(f"v[{field}][]", "")
    if status not in ("o", "*") or operator not in ("~", "*~") or not question.strip():
        raise InvalidProjectQuery
    scope = "all"
    if len(fields) == 3:
        if fields[2] == "project_id" and values.pop("op[project_id]", None) == "=":
            scope = values.pop("v[project_id][]", None)
            if scope not in ("mine", "bookmarks"):
                raise InvalidProjectQuery
        elif fields[2] == "subproject_id":
            sub = values.pop("op[subproject_id]", None)
            if sub not in ("*", "!*"):
                raise InvalidProjectQuery
            scope = "subprojects" if sub == "*" else "current"
        else:
            raise InvalidProjectQuery
    if values.keys() - {"sort", "page", "per_page", "project_id"}:
        raise InvalidProjectQuery
    values.update(status_id="open" if status == "o" else "*", search_field=field, q=question,
                  match_words="all" if operator == "~" else "any", project_scope=scope)
    return list(values.items())


def filters(params):
    if "search_field" in params:
        return {key: params[key] for key in (*FIELDS, "q") if key in params}
    return None


def validate(params, key):
    if not FIELDS.intersection(params):
        return
    if (params.get("search_field") not in TARGETS or params.get("match_words") not in WORDS
            or params.get("project_scope") not in (LOCAL if key else GLOBAL)
            or "query_id" in params or "issue_id" in params
            or any(ord(c) < 32 or ord(c) == 127 for c in params.get("q", ""))):
        raise InvalidProjectQuery


def restrict_projects(db, access, pid, params, clauses, args):
    from python_core_issues import _marks
    from python_core_search import _projects

    scope = params["project_scope"]
    if scope == "all":
        return
    ids = _projects(db, pid, "my_projects" if scope == "mine" else scope, access.caller)
    clauses.append(f"p.id IN ({_marks(ids)})")
    args.extend(ids)


def search_condition(params):
    question = params.get("q", "").strip()
    if not question:
        return {}
    return {params.get("search_field", "subject"): ("*~" if params.get("match_words") == "any" else "~", question)}


def restore_search(filters, params, pid):
    """Extract only search combinations the form can reproduce without changing scope."""
    scope = None
    if "subproject_id" in filters and pid is not None:
        operator, values = filters.pop("subproject_id")
        if operator not in ("*", "!*") or values != [""]:
            raise ValueError("Unsupported subproject selection")
        scope = "current" if operator == "!*" else "subprojects"
    elif "project_id" in filters and pid is None:
        operator, values = filters.pop("project_id")
        if operator != "=" or values not in (["mine"], ["bookmarks"]):
            raise ValueError("Unsupported project selection")
        scope = values[0]
    fields = filters.keys() & TARGETS.keys()
    if not fields and not scope:
        return
    field = next(iter(fields), "subject")
    operator, values = filters.pop(field, ("~", [""]))
    if len(fields) > 1 or operator not in ("~", "*~") or len(values) != 1:
        raise ValueError("Unsupported search combination")
    question = values[0]
    if fields and (not question or question.strip() != question):
        raise ValueError("Unsupported search terms")
    params["q"] = question
    if not scope and field == "subject" and operator == "~" and len(question) <= 128:
        return
    if pid is not None and not scope:
        raise ValueError("Implicit subproject selection")
    params.update(search_field=field, match_words="any" if operator == "*~" else "all", project_scope=scope or "all")


def searchable(access, operator, values, args):
    # Import here because the search engine also consumes issue visibility.
    from python_core_search import SOURCES, _predicate

    if operator not in ("~", "*~", "!~") or len(values) != 1 or not values[0].strip():
        raise ValueError("Unsupported saved search")
    words = search_tokens(values[0])
    options = {"all_words": "1" if operator == "~" else ""}
    predicate = _predicate(SOURCES["issues"], words, options, access, args) if words else "0"
    # A NULL description must not hide non-matches from a negative search.
    return f"({predicate}) IS NOT TRUE" if operator == "!~" else predicate
