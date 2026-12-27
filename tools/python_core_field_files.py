# SPDX-License-Identifier: GPL-2.0-or-later
"""Resolve staged custom field uploads before changing any attachment ownership."""

import re
from pathlib import PurePath

from python_core_attachments import extension_allowed
from python_core_content_writes import _upload
from python_core_custom_attachments import attachment_reference, check_field_owners
from python_core_custom_fields import _settings
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_core_writes import FieldError


def _input(raw):
    if not isinstance(raw, dict):
        return "id", raw
    if "blank" in raw and raw["blank"] != "":
        raise InvalidProjectQuery
    parts = {key: value for key, value in raw.items() if key != "blank"}
    if not parts:
        return "id", ""
    # The Rails form wraps a single file control in an indexed slot.
    if len(parts) == 1 and re.fullmatch(r"(?:p)?[0-9]{1,19}", next(iter(parts))):
        parts = next(iter(parts.values()))
    if not isinstance(parts, dict) or parts.keys() - {"id", "token", "filename", "description", "content_type"}:
        raise InvalidProjectQuery
    if "id" in parts:
        if len(parts) != 1 or parts["id"] in ("", None):
            raise InvalidProjectQuery
        return "id", parts["id"]
    if "token" in parts:
        return "token", parts["token"]
    raise InvalidProjectQuery


class FieldFiles:
    def __init__(self, db, storage, uid, settings, model, *, uploads=None):
        self.model = model
        self.db = db
        self.storage = storage
        self.uid = uid
        self.settings = settings
        self.changes = {}
        # An issue and its new time entry reserve uploads from the same request.
        self.uploads = set() if uploads is None else uploads

    def resolve(self, field, rows, raw, errors):
        if field["multiple"] or len(rows) > 1:
            raise ValueError("Ambiguous attachment custom value")
        old = rows[0]["value"] if rows else None
        kind, value = _input(raw)
        if value is not None and type(value) not in (str, int):
            raise InvalidProjectQuery
        invalid = FieldError(field["name"], "invalid", custom=True)
        if kind == "id" and value not in ("", None):
            if str(value) != old:
                errors.append(invalid)
            return old
        if not old and kind == "id":
            return ""
        if self.storage is None or self.storage.root is None:
            raise ProjectUnavailable
        if rows:
            check_field_owners(self.db, [rows[0]["id"]], self.model)
        new = None
        if kind == "token":
            staged = _upload(self.db, self.uid, {"token": value}, self.settings) if value else None
            if not staged or staged[0] in self.uploads:
                errors.append(invalid)
                return old
            new, filename, _, _ = staged
            allowed = _settings(field["format_store"]).get("extensions_allowed")
            if isinstance(allowed, list):
                allowed = ",".join(allowed)
            if not extension_allowed(filename, {"attachment_extensions_allowed": allowed}):
                errors.append(FieldError(field["name"], "invalid", custom=True, allowed_extensions=allowed))
                return old
            if not extension_allowed(filename, self.settings):
                errors.append(FieldError(field["name"], "error_attachment_extension_not_allowed", custom=True,
                                         substitutions=(("extension", PurePath(filename).suffix),)))
                return old
            self.uploads.add(new)
        self.changes[field["id"]] = (int(old) if old else None, new)
        return str(new) if new else ""

    def verify(self, ordinary, errors):
        overlaps = self.uploads.intersection(ordinary)
        if overlaps:
            errors.append(FieldError("base", "warning_attachments_not_saved",
                                     substitutions=(("count", str(len(overlaps))),)))
        if errors:
            return
        if self.uploads:
            marks = ",".join("?" for _ in self.uploads)
            if self.db.execute(f"""
                SELECT 1 FROM custom_values v JOIN custom_fields f ON f.id=v.custom_field_id
                JOIN attachments a ON {attachment_reference(self.db)}=v.value
                WHERE f.field_format='attachment' AND a.id IN ({marks}) LIMIT 1
            """, tuple(self.uploads)).fetchone():
                raise ValueError("Staged file is already referenced")
        if ordinary or self.uploads:
            self.storage.inventory(self.db, [*ordinary, *self.uploads])

    def bind(self, record_id):
        for fid, (old, new) in self.changes.items():
            rows = self.db.execute("""
                SELECT id,value FROM custom_values
                WHERE customized_type=? AND customized_id=? AND custom_field_id=? LIMIT 2
            """, (self.model, record_id, fid)).fetchall()
            if len(rows) != 1 or rows[0]["value"] != (str(new) if new else ""):
                raise ValueError("Attachment field did not persist")
            owner = rows[0]["id"]
            if new:
                if self.db.execute("""
                    UPDATE attachments SET container_type='CustomValue',container_id=?
                    WHERE id=? AND author_id=? AND container_type IS NULL AND container_id IS NULL
                """, (owner, new, self.uid)).rowcount != 1:
                    raise ValueError("Staged field file changed")
            if old:
                if not self.db.execute("""
                    SELECT 1 FROM attachments WHERE id=? AND container_type='CustomValue' AND container_id=?
                """, (old, owner)).fetchone():
                    raise ValueError("Previous field file changed")
                self.storage.remove(self.db, [old])
