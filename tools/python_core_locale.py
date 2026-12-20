# SPDX-License-Identifier: GPL-2.0-or-later
"""Resolve principal names and event labels from the bundled Redmine locales."""

from __future__ import annotations

import json
import re
import sqlite3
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
        prefix += rf"\n(?:    .+\n)*?    {re.escape(form)}:"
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
    elif not value or not value[0].isalpha() or "#" in value:
        raise ValueError("Unsupported locale label")
    return _text(value, required=True)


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
