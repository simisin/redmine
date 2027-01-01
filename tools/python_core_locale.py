# SPDX-License-Identifier: GPL-2.0-or-later
"""Resolve principal names and event labels from the bundled Redmine locales."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date
from functools import lru_cache
from pathlib import Path

from python_core_projects import InvalidProjectQuery
from python_tracker_xml_route import _text

LOCALES = {path.stem.lower(): path for path in (Path(__file__).resolve().parents[1] / "config/locales").glob("*.yml")}


@lru_cache(maxsize=512)
def label(locale: str, key: str, *, indent: int = 2, form: str | None = None) -> str:
    # Only the single-line plain and quoted labels used in the distribution.
    source = LOCALES[locale].read_text(encoding="utf-8")
    prefix = rf"^{' ' * indent}{re.escape(key)}:"
    if form is not None:
        child = " " * (indent + 2)
        prefix += rf"\n(?:{child}.+\n)*?{child}{re.escape(form)}:"
    labels = re.findall(prefix + r" (.+)$", source, re.M)
    if not labels and key == "too_long" and indent == 8:
        # Some bundled validation messages use a separate non-singular form.
        labels = re.findall(r"^        too_long:\n(?:          .+\n)*?          other: +(.+)$", source, re.M)
    if len(labels) != 1:
        raise ValueError("Missing or ambiguous locale label")
    value = labels[0].strip()
    if value.startswith('"'):
        value = json.loads(value)
    elif re.fullmatch(r"'(?:[^']|'')*'", value):
        value = value[1:-1].replace("''", "'")
    elif not value or "#" in value or not (value[0].isalpha() or form and value[0].isdecimal()):
        raise ValueError("Unsupported locale label")
    return _text(value, required=True)


@lru_cache(maxsize=64)
def storage_units(locale):
    """Read the bundled number separator and storage units without loading arbitrary YAML."""
    source = LOCALES[locale].read_text(encoding="utf-8")
    separator = re.search(r"""^      separator: +['"]([.,٫])['"]""", source, re.M)
    human = re.search(r"^    human:\n((?:      .*\n)+)", source, re.M)
    delimiter = human and re.search(r"""^        delimiter: +['"]([., ]?)['"]""", human[1], re.M)
    # Missing human.format inherits the English format as a whole.
    if not delimiter and human and "\n      format:" in human[0]:
        delimiter = re.search(r"""^      delimiter: +['"]([., ]?)['"]""", source, re.M)
    block = re.search(r"^      storage_units:\n((?:        .*\n)+)", source, re.M)
    if not block:
        raise ValueError("Missing storage units")
    units = {key: value.strip().strip("'\"") for key, value in re.findall(
        r"^ +([a-z]+): +(.+)$", block[1], re.M)}
    if units.get("format") != "%n %u" or not all(units.get(k) for k in ("one", "other", "kb", "mb", "gb", "tb")):
        raise ValueError("Unsupported storage units")
    return separator[1] if separator else ".", delimiter[1] if delimiter else "", units


def format_date(db: sqlite3.Connection, locale: str, value: str) -> str:
    """Render validation dates with the site's format and the caller's bundled locale."""
    day = date.fromisoformat(value)
    row = db.execute("SELECT value FROM settings WHERE name='date_format'").fetchone()
    pattern = row and row[0]
    source = LOCALES[locale].read_text(encoding="utf-8")
    if not pattern:
        match = re.search(r'^  date:\n    formats:\n(?:      #.*\n)*      default:\s+"([^"]+)"', source, re.M)
        if not match:
            raise ValueError("Missing date format")
        pattern = match[1]
    parts = {"%Y": f"{day.year:04}", "%m": f"{day.month:02}", "%d": f"{day.day:02}", "%e": f"{day.day:2}"}
    for token, key in (("%b", "abbr_month_names"), ("%B", "month_names")):
        if token in pattern:
            names = re.search(rf"^    {key}:[ \t]+\[(.+)\]", source, re.M)
            if not names or len(months := names[1].split(",")) != 13:
                raise ValueError("Invalid month names")
            parts[token] = months[day.month].strip().strip("'\"")
    if len(pattern) > 64 or re.search(r"%(?![YmdebB])", pattern):
        raise ValueError("Unsupported date format")
    return re.sub(r"%[YmdebB]", lambda match: parts[match[0]], pattern)


def language_settings(db: sqlite3.Connection) -> dict:
    policy = db.execute("SELECT name,value FROM settings WHERE name IN "
                        "('default_language','force_default_language_for_anonymous') LIMIT 3").fetchall()
    settings = dict(policy)
    if len(settings) != len(policy):
        raise ValueError("Ambiguous language settings")
    return settings


def caller_language(db: sqlite3.Connection, uid: int | None, settings: dict) -> dict:
    """Apply the site override before the account language and request preferences."""
    if uid is not None:
        override = db.execute(
            "SELECT value FROM settings WHERE name='force_default_language_for_loggedin' LIMIT 2"
        ).fetchall()
        if len(override) > 1 or override and override[0][0] not in ("0", "1"):
            raise ValueError("Invalid signed-in language policy")
        if override and override[0][0] == "1":
            return dict(settings, force_default_language_for_anonymous="1")
        preferred = _text(db.execute("SELECT language FROM users WHERE id=?", (uid,)).fetchone()[0])
        if preferred and preferred.lower() in LOCALES:
            return dict(settings, default_language=preferred, force_default_language_for_anonymous="1")
    return settings


def anonymous_locale(settings: dict, header: bytes) -> str:
    default = settings.get("default_language", "en")
    forced = settings.get("force_default_language_for_anonymous", "0")
    if not isinstance(default, str) or forced not in ("0", "1"):
        raise ValueError("Invalid language settings")
    locale = default.lower()
    if header and forced == "0":
        if len(header) > 2048 or not header.isascii():
            raise InvalidProjectQuery
        # Rails tries only the highest-weight tag, then its base, then the default.
        preferred, best = "", -1.0
        for part in re.split(r",\s*", header.decode("ascii")):
            match = re.fullmatch(r"([^\s,]+?)(?:;\s*q=(\d+(?:\.\d+)?))?", part)
            if match:
                weight = float(match[2] or 1)
                if weight > best:
                    preferred, best = match[1].lower(), weight
        for candidate in (preferred, preferred.partition("-")[0]):
            if candidate in LOCALES:
                locale = candidate
                break
    if locale not in LOCALES:
        raise ValueError("Unsupported default language")
    return locale


def principal_label(settings: dict, header: bytes, kind: str) -> str:
    key = {"AnonymousUser": "label_user_anonymous", "GroupAnonymous": "label_group_anonymous",
           "GroupNonMember": "label_group_non_member"}[kind]
    return label(anonymous_locale(settings, header), key)


def anonymous_name(settings: dict, header: bytes) -> str:
    return principal_label(settings, header, "AnonymousUser")
