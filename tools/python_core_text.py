# SPDX-License-Identifier: GPL-2.0-or-later
"""Redmine text and journal predicates for SQLite issue searches."""

from __future__ import annotations

import re

from python_core_auth import Caller
from python_core_projects import permissions_for

TEXT_FIELDS = {"subject", "description", "notes", "attachment", "attachment_description"}
JOURNAL_USERS = {"updated_by", "last_updated_by"}
MATCH = ("!~", "*~", "~", "^", "$")
TEXT_OPERATORS = (*MATCH, "!*", "*")
SPACES = "\u0020\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000"
WORDS = re.compile(f'"[^"]+"|[^{SPACES}]+')
QUOTES = re.compile(f'^"[{SPACES}]*|[{SPACES}]*"$')
# Python's re lacks the Han script property. Match Ruby 3.3's Unicode 15.0 ranges.
HAN = re.compile(
    r"[\u2e80-\u2e99\u2e9b-\u2ef3\u2f00-\u2fd5\u3005\u3007\u3021-\u3029\u3038-\u303b"
    r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufa6d\ufa70-\ufad9\U00016fe2-\U00016fe3"
    r"\U00016ff0-\U00016ff1\U00020000-\U0002a6df\U0002a700-\U0002b739\U0002b740-\U0002b81d"
    r"\U0002b820-\U0002cea1\U0002ceb0-\U0002ebe0\U0002f800-\U0002fa1d"
    r"\U00030000-\U0003134a\U00031350-\U000323af]"
)


def search_tokens(value: str) -> list[str]:
    """Match the Rails five-token limit and preserve quoted phrases."""
    result = []
    for match in WORDS.finditer(value):
        word = QUOTES.sub("", match[0])
        if not word or word in result:
            continue
        if len(word) == 1 and not HAN.fullmatch(word):
            continue
        result.append(word)
        if len(result) == 5:
            break
    return result


def tokens(value: str) -> list[str]:
    return search_tokens(value) or [value]


def like_literal(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def text_expression(raw: str, kind: str) -> tuple[str, list[str]]:
    # Rails treats leading equality signs and bare bangs as literals on long text.
    operators = TEXT_OPERATORS
    if kind == "string":
        operators = (*TEXT_OPERATORS, "!", "=")
    elif kind in JOURNAL_USERS:
        operators = ("!", "=")
    operator = next((op for op in operators if raw.startswith(op)), "")
    return operator or "=", raw[len(operator):].split("|")


def text_match(column: str, operator: str, values: list[str], args: list) -> str:
    if operator not in (*TEXT_OPERATORS, "=") or len(values) != 1:
        raise ValueError("Unsupported text operator or value count")
    value = values[0]
    if operator in ("*", "!*"):
        if value:
            raise ValueError("Unexpected text presence value")
        if operator == "*":
            return f"({column} IS NOT NULL AND {column}<>'')"
        return f"({column} IS NULL OR {column}='')"
    if not value.strip() or "\0" in value:
        raise ValueError("Invalid text filter")
    if operator == "=":
        args.append(value)
        return f"{column} = ?"
    joiner = " OR " if operator in ("*~", "^", "$") else " AND "
    comparison = "NOT LIKE" if operator == "!~" else "LIKE"
    left = "" if operator == "^" else "%"
    right = "" if operator == "$" else "%"
    clauses = []
    for word in tokens(value):
        literal = like_literal(word)
        args.append(left + literal + right)
        clauses.append(f"{column} {comparison} ? ESCAPE '\\'")
    return "(" + joiner.join(clauses) + ")"


def journal_scope(roles: dict, args: list, caller: Caller | None = None, *, include_own: bool = True) -> str:
    projects = []
    if not caller or caller.permits_scope("view_private_notes"):
        projects = [pid for pid, grants in roles.items()
                    if (caller and caller.admin) or "view_private_notes" in permissions_for(grants)]
    private = ""
    if projects:
        private = " OR i.project_id IN (" + ",".join("?" for _ in projects) + ")"
        args.extend(projects)
    if caller and include_own:
        private += " OR j.user_id=?"
        args.append(caller.user["id"])
    return ("FROM journals j WHERE j.journalized_type='Issue' AND j.journalized_id=i.id "
            f"AND (j.private_notes=FALSE{private})")


def _journal_user(name: str, operator: str, values: list[str], roles: dict, args: list, caller: Caller | None) -> str:
    if operator not in ("=", "!") or not 1 <= len(values) <= 100:
        raise ValueError("Unsupported journal user condition")
    scope = journal_scope(roles, args, caller)
    marks = ",".join("?" for _ in values)
    for value in values:
        if not re.fullmatch(r"[0-9]{1,18}|me", value):
            raise ValueError("Invalid journal user")
        args.append((caller.user["id"] if caller else 0) if value == "me" else int(value))
    if name == "last_updated_by":
        # The latest visible journal is determined by ID, not its edit timestamp.
        condition = f"EXISTS (SELECT 1 FROM (SELECT j.user_id {scope} ORDER BY j.id DESC LIMIT 1) last_note WHERE user_id IN ({marks}))"
    else:
        condition = f"EXISTS (SELECT 1 {scope} AND j.user_id IN ({marks}))"
    return ("NOT " if operator == "!" else "") + condition


def issue_text(name: str, expression: str | tuple, roles: dict, args: list, caller: Caller | None = None) -> str:
    operator, values = text_expression(expression, name) if isinstance(expression, str) else expression
    if name in JOURNAL_USERS:
        return _journal_user(name, operator, values, roles, args, caller)
    if name in ("subject", "description"):
        return text_match("i." + name, operator, values, args)
    if name == "notes":
        scope = journal_scope(roles, args, caller)
        condition = text_match("j.notes", operator.removeprefix("!"), values, args)
        negate = operator.startswith("!")
    else:
        scope = "FROM attachments a WHERE a.container_type='Issue' AND a.container_id=i.id"
        if operator not in TEXT_OPERATORS:
            raise ValueError("Unsupported attachment filter")
        if name == "attachment":
            negate = operator.startswith("!")
            if operator in ("*", "!*"):
                if values != [""]:
                    raise ValueError("Unexpected attachment presence value")
                return ("NOT " if negate else "") + f"EXISTS (SELECT 1 {scope})"
            condition = text_match("a.filename", operator.removeprefix("!"), values, args)
        else:
            # A negative description test needs a nonblank, nonmatching description.
            condition = text_match("a.description", operator, values, args)
            if operator == "!~":
                condition = "a.description<>'' AND " + condition
            negate = False
    return ("NOT " if negate else "") + f"EXISTS (SELECT 1 {scope} AND ({condition}))"
