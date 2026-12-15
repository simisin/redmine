# SPDX-License-Identifier: GPL-2.0-or-later
"""Render a Rails-approved public project wiki index as bounded XML."""

from __future__ import annotations

import json
from pathlib import Path

from python_news_detail_xml_route import (
    NewsDetailXmlUnavailable,
    _attribute,
    _element,
    _text as _xml_text,
)
from python_wiki_index_route import WikiIndexRouteUnavailable, wiki_index_json

MAX_BODY_BYTES = 64 * 1024
MAX_PAGES = 25
MAX_ID = 2**63 - 1


class WikiIndexXmlUnavailable(ValueError):
    """The request must use the ordinary Rails wiki index."""


def _checked_text(value: object, limit: int) -> str:
    if type(value) is not str:
        raise WikiIndexXmlUnavailable("Wiki XML text is invalid")
    checked = _xml_text(value, limit)
    if type(checked) is not str:
        raise WikiIndexXmlUnavailable("Wiki XML text is unavailable")
    return checked


def _checked_time(value: object) -> str | None:
    if value is None:
        return None
    return _checked_text(value, 32)


def wiki_index_xml(
    database_path: Path, *, project_identifier: str,
    expected_project_id: int, expected_wiki_id: int,
    expected_ids: tuple[int, ...], expected_count: int, expected_digest: str,
) -> bytes:
    """Use the certified JSON snapshot to render the matching native XML view."""
    try:
        source = wiki_index_json(
            database_path, project_identifier=project_identifier,
            expected_project_id=expected_project_id,
            expected_wiki_id=expected_wiki_id, expected_ids=expected_ids,
            expected_count=expected_count, expected_digest=expected_digest,
        )
        payload = json.loads(source)
        if type(payload) is not dict or set(payload) != {"wiki_pages"}:
            raise WikiIndexXmlUnavailable("Wiki JSON shape changed")
        pages = payload["wiki_pages"]
        if (
            type(pages) is not list or type(expected_count) is not int
            or len(pages) != expected_count or len(pages) > MAX_PAGES
        ):
            raise WikiIndexXmlUnavailable("Wiki page count changed")

        parts = ['<?xml version="1.0" encoding="UTF-8"?><wiki_pages type="array">']
        size = len(parts[0].encode("utf-8"))
        for page in pages:
            if type(page) is not dict or set(page) not in (
                {"title", "version", "project", "created_on", "updated_on"},
                {"title", "parent", "version", "project", "created_on", "updated_on"},
            ):
                raise WikiIndexXmlUnavailable("Wiki page shape changed")
            title = _checked_text(page["title"], 4096)
            version = page["version"]
            if type(version) is not int or not 0 < version <= MAX_ID:
                raise WikiIndexXmlUnavailable("Wiki version changed")
            project = page["project"]
            if (
                type(project) is not dict or set(project) != {"id", "name"}
                or type(project["id"]) is not int
                or project["id"] != expected_project_id
            ):
                raise WikiIndexXmlUnavailable("Wiki project changed")
            project_name = _checked_text(project["name"], 4096)
            fragments = ["<wiki_page>", _element("title", title)]
            if "parent" in page:
                parent = page["parent"]
                if type(parent) is not dict or set(parent) != {"title"}:
                    raise WikiIndexXmlUnavailable("Wiki parent changed")
                parent_title = _checked_text(parent["title"], 4096)
                fragments.append(f'<parent title="{_attribute(parent_title)}"/>')
            fragments.extend((
                _element("version", str(version)),
                f'<project id="{expected_project_id}" name="{_attribute(project_name)}"/>',
                _element("created_on", _checked_time(page["created_on"])),
                _element("updated_on", _checked_time(page["updated_on"])),
                "</wiki_page>",
            ))
            size += sum(len(fragment.encode("utf-8")) for fragment in fragments)
            if size > MAX_BODY_BYTES:
                raise WikiIndexXmlUnavailable("Wiki XML exceeds the body limit")
            parts.extend(fragments)
        parts.append("</wiki_pages>")
        body = "".join(parts).encode("utf-8")
        if len(body) > MAX_BODY_BYTES:
            raise WikiIndexXmlUnavailable("Wiki XML exceeds the body limit")
        return body
    except WikiIndexXmlUnavailable:
        raise
    except (
        WikiIndexRouteUnavailable, NewsDetailXmlUnavailable, ValueError,
        TypeError, KeyError, UnicodeError, OverflowError,
    ) as exc:
        raise WikiIndexXmlUnavailable("Wiki XML is unavailable") from exc
