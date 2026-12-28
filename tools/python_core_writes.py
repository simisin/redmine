# SPDX-License-Identifier: GPL-2.0-or-later
"""Bounded input decoding for standalone API mutations."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from urllib.parse import parse_qsl
from xml.etree import ElementTree

from python_catalog import document
from python_core_locale import anonymous_locale, caller_language, format_date, label, language_settings
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_tracker_xml_route import _escape_text

MAX_BODY = 8192


def identifier(value) -> int:
    if isinstance(value, str) and re.fullmatch("[1-9][0-9]{0,18}", value):
        value = int(value)
    if type(value) is not int or not 0 < value < 2**63:
        raise InvalidProjectQuery
    return value


def unique_fields(pairs) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise InvalidProjectQuery
    return fields


def form_action(url, method, revision):
    if not re.fullmatch("[0-9a-f]{64}", revision):
        raise InvalidProjectQuery
    return f"{url}:{method}:{revision}"


def check_form_request(headers, host, *, content_type=b"application/x-www-form-urlencoded"):
    origins = [v.lower() for k, v in headers if k == b"origin"]
    if origins != [b"https://" + host] or any(k == b"sec-fetch-site" and v != b"same-origin" for k, v in headers):
        raise ProjectUnavailable
    media = [v.lower() for k, v in headers if k == b"content-type"]
    if len(media) != 1 or media[0].split(b";")[0].strip() != content_type:
        raise InvalidProjectQuery


def check_editor_post(session, headers, action, media):
    check_form_request(headers, session.host, content_type=media)
    tokens = [value for name, value in headers if name == b"x-csrf-token"]
    if len(tokens) != 1 or not tokens[0].isascii():
        raise ProjectUnavailable
    session.check_form_token(action, tokens[0].decode("ascii"))


def decode_body(headers: list, body: bytes, *, json_fields, xml_fields, form_fields, max_form_fields=100):
    types = [v.lower() for k, v in headers if k == b"content-type"]
    if len(types) != 1:
        raise InvalidProjectQuery
    media, _, charset = types[0].partition(b";")
    if charset.strip() not in (b"", b"charset=utf-8"):
        raise InvalidProjectQuery
    try:
        text = body.decode("utf-8")
        media = media.strip()
        if media == b"application/json":
            return json_fields(json.loads(text, object_pairs_hook=unique_fields))
        if media in (b"application/xml", b"text/xml"):
            if "<!" in text or "\x00" in text:
                raise InvalidProjectQuery
            return xml_fields(ElementTree.fromstring(text))
        if media == b"application/x-www-form-urlencoded":
            return form_fields(parse_qsl(text, keep_blank_values=True, strict_parsing=True,
                                         max_num_fields=max_form_fields, errors="strict"))
    except (ValueError, RecursionError, ElementTree.ParseError) as exc:
        raise InvalidProjectQuery from exc
    raise InvalidProjectQuery


@dataclass(frozen=True)
class WriteResponse:
    status: int
    body: bytes = b""
    location: bytes | None = None

    def response_headers(self, fmt):
        extra = ()
        if self.body:
            media = b"application/" + fmt.encode() + b"; charset=utf-8"
            extra = ((b"content-type", media), (b"x-content-type-options", b"nosniff"))
        if self.location:
            extra += ((b"location", self.location),)
        return extra


@dataclass(frozen=True)
class FieldError:
    field: str
    code: str
    count: int | None = None
    custom: bool = False
    substitutions: tuple[tuple[str, str], ...] = ()
    allowed_extensions: str | None = None


def validation_messages(db: sqlite3.Connection, uid: int, language: bytes, errors: list[FieldError]) -> list[str]:
    locale = anonymous_locale(caller_language(db, uid, language_settings(db)), language)
    messages = []
    for error in errors:
        indent = 2 if error.code.startswith(("error_", "warning_")) else 8
        try:
            text = label(locale, error.code, indent=indent)
        except ValueError:
            text = label("en", error.code, indent=indent)
        for key, value in error.substitutions:
            if key == "date" and error.code == "earlier_than_minimum_start_date":
                value = format_date(db, locale, value)
            text = text.replace("%{" + key + "}", value)
        if error.allowed_extensions:
            try:
                caption = label(locale, "setting_attachment_extensions_allowed")
            except ValueError:
                caption = label("en", "setting_attachment_extensions_allowed")
            text += f" ({caption}: {error.allowed_extensions})"
        if error.field == "base" and not error.custom:
            messages.append(text)
            continue
        if error.custom:
            name = error.field
        elif error.field == "relation_type":
            name = "Relation type"
        elif error.field == "wiki_page_title":
            name = "Wiki page title"
        else:
            name = label(locale, "field_" + error.field)
        if error.count is not None:
            text = text.replace("%{count}", str(error.count))
        messages.append(name + " " + text)
    return messages


def validation_errors(db: sqlite3.Connection, uid: int, language: bytes,
                      errors: list[FieldError], fmt: str) -> WriteResponse:
    messages = validation_messages(db, uid, language, errors)
    if fmt == "json":
        body = document("errors", messages, fmt)
    else:
        items = "".join(f"<error>{_escape_text(message)}</error>" for message in messages)
        body = f'<?xml version="1.0" encoding="UTF-8"?><errors type="array">{items}</errors>'.encode()
    return WriteResponse(422, body)
