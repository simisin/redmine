# SPDX-License-Identifier: GPL-2.0-or-later
"""Bounded input decoding for standalone API mutations."""

from __future__ import annotations

import json
import re
from urllib.parse import parse_qsl
from xml.etree import ElementTree

from python_core_projects import InvalidProjectQuery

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


def decode_body(headers: list, body: bytes, *, json_fields, xml_fields, form_fields):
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
                                         max_num_fields=100, errors="strict"))
    except (ValueError, RecursionError, ElementTree.ParseError) as exc:
        raise InvalidProjectQuery from exc
    raise InvalidProjectQuery
