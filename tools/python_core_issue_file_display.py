# SPDX-License-Identifier: GPL-2.0-or-later
"""Present issue files without changing the API or resolving untrusted attachment IDs."""

from dataclasses import dataclass
from html import escape

from python_catalog import MAX_VALUES
from python_core_attachments import encoded_filename, thumbnail_kind
from python_core_issue_includes import _rows
from python_core_issues import _marks
from python_tracker_xml_route import _text
from python_trackers_route import _id


@dataclass(frozen=True)
class IssueFile:
    id: int
    name: str

    def __post_init__(self):
        _id(self.id)
        name = _text(self.name, required=True)
        if name in (".", "..") or "/" in name or "\\" in name or len(name) > 255 or not name.isprintable():
            raise ValueError("Invalid attachment filename")

    def html(self, thumbnails):
        label = escape(self.name)
        if thumbnails is None:
            return label
        url = f"/attachments/download/{self.id}/{escape(encoded_filename(self.name))}"
        preview = ""
        if thumbnail_kind(self.name, thumbnails):
            preview = f' <a href="/attachments/{self.id}" aria-label="Preview {label}">Preview</a>'
        return f'<span class="attachment-filename"><a href="{url}">{label}</a>{preview}</span>'


def file_values(db, requested):
    """Bind already visible issue and field pairs to their current CustomValue attachment."""
    if not requested:
        return {}
    issues = {iid for iid, _ in requested}
    fields = {fid for _, fid in requested}
    rows = _rows(db, f"""
        SELECT v.customized_id,v.custom_field_id,a.id,a.filename FROM custom_values v
        JOIN custom_fields f ON f.id=v.custom_field_id AND f.type='IssueCustomField'
          AND f.field_format='attachment' AND f.multiple=0
        JOIN attachments a ON a.container_type='CustomValue' AND a.container_id=v.id
          AND a.id=v.value AND CAST(a.id AS TEXT)=v.value
        WHERE v.customized_type='Issue' AND v.customized_id IN ({_marks(issues)})
          AND v.custom_field_id IN ({_marks(fields)})
    """, (*issues, *fields), MAX_VALUES)
    files = {}
    for iid, fid, aid, name in rows:
        if requested.get((iid, fid)) == str(aid):
            files[iid, fid] = IssueFile(aid, name)
    return files


def display_fields(db, issue, journal_keys):
    """Return visible attributes and file labels for already filtered journal details."""
    fields = issue.get("custom_fields", [])
    keys = {str(field["id"]) for field in fields}
    keys.update(journal_keys)
    if not keys:
        return [], {}
    if any(not key.isascii() or not key.isdecimal() or key.startswith("0") for key in keys):
        raise ValueError("Invalid issue field key")
    labels = {str(fid): _text(name, required=True) for fid, name in _rows(db, f"""
        SELECT id,name FROM custom_fields WHERE type='IssueCustomField' AND field_format='attachment'
          AND id IN ({_marks(keys)})
    """, tuple(keys), MAX_VALUES)}
    iid = issue["id"]
    requested = {(iid, f["id"]): f["value"] for f in fields if str(f["id"]) in labels and f.get("value")}
    files = file_values(db, requested)
    attrs = []
    for field in fields:
        fid = field["id"]
        value = files.get((iid, fid)) if str(fid) in labels else field.get("value")
        if value:
            attrs.append((field["name"], ", ".join(map(str, value)) if isinstance(value, list) else value))
    return attrs, labels
