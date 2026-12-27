# SPDX-License-Identifier: GPL-2.0-or-later
"""Check attachment ownership for custom value removal and reassignment."""

from python_core_server import Reader


def attachment_reference(db):
    # Preserve SQLite's numeric affinity when detecting noncanonical references.
    return "CAST(a.id AS CHAR(20))" if isinstance(db, Reader) else "a.id"


def custom_file_filter(db, values, args, *, model=None):
    """Validate owner links before their custom values disappear.

    The selection is an internal SQL predicate over custom_values. Project
    and issue trees use numbered parameters shared with ordinary files.
    """
    owners = f"SELECT id FROM custom_values WHERE {values}"
    linked = f"container_type='CustomValue' AND container_id IN ({owners})"
    # Both server adapters require the complete Rails schema.
    if isinstance(db, Reader) or db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='active_storage_attachments'").fetchone():
        if db.execute(f"""
            SELECT 1 FROM active_storage_attachments
            WHERE record_type='CustomValue' AND record_id IN ({owners}) LIMIT 1
        """, args).fetchone():
            raise ValueError("Unsupported custom value storage")

    # Only activity overrides are owned by a project. A direct owner deletion
    # supplies its concrete Rails class for Principal and Enumeration records.
    expected = "?" if model else """(CASE v.customized_type WHEN 'Enumeration'
                                   THEN 'TimeEntryActivity' ELSE v.customized_type END || 'CustomField')"""
    if not model and isinstance(db, Reader):
        expected = """CONCAT(CASE v.customized_type WHEN 'Enumeration'
                       THEN 'TimeEntryActivity' ELSE v.customized_type END, 'CustomField')"""
    missing_owner = "" if model else "OR v.customized_type IS NULL"
    if db.execute(f"""
        SELECT 1 FROM (SELECT * FROM custom_values WHERE {values}) v
        LEFT JOIN custom_fields f ON f.id=v.custom_field_id
        LEFT JOIN attachments a ON a.container_type='CustomValue' AND a.container_id=v.id
        WHERE (a.id IS NOT NULL OR (f.field_format='attachment' AND coalesce(v.value,'')<>''))
          AND (f.field_format IS NULL OR f.field_format<>'attachment' OR f.type IS NULL {missing_owner} OR f.type<>{expected}
               OR (coalesce(v.value,'')<>'' AND NOT EXISTS (
                   SELECT 1 FROM attachments ref WHERE CAST(ref.id AS CHAR(20))=v.value
                       AND ref.container_type='CustomValue' AND ref.container_id=v.id)))
        LIMIT 1
    """, (*args, model + "CustomField") if model else args).fetchone():
        raise ValueError("Inconsistent attachment field ownership")

    # A separate attachment row may share the same bytes. A different custom
    # value that points to this very row would lose its reference on removal.
    if not db.execute(f"SELECT 1 FROM attachments WHERE {linked} LIMIT 1", args).fetchone():
        return linked
    if db.execute(f"""
        SELECT 1 FROM custom_values cv JOIN custom_fields f ON f.id=cv.custom_field_id
        JOIN (SELECT id,container_id FROM attachments WHERE {linked}) a ON {attachment_reference(db)}=cv.value
        WHERE f.field_format='attachment' AND cv.id<>a.container_id LIMIT 1
    """, args).fetchone():
        raise ValueError("Attachment referenced by another custom value")
    return linked


def check_field_owners(db, owners, model):
    """Require every attached file to be the current value of its owner."""
    args = tuple(owners)
    marks = ",".join("?" for _ in args)
    linked = custom_file_filter(db, f"id IN ({marks})", args, model=model)
    if db.execute(f"""
        SELECT 1 FROM attachments WHERE {linked} AND NOT EXISTS (
            SELECT 1 FROM custom_values v WHERE v.id=attachments.container_id
            AND v.value=CAST(attachments.id AS CHAR(20))
        ) LIMIT 1
    """, args).fetchone():
        raise ValueError("Unexpected file on custom value")


def check_issue_move_files(db, original, destination, existing):
    """Verify file ownership before Rails-style reassignment drops custom values."""
    source_ids = {field["id"] for field in original}
    target_ids = {field["id"] for field in destination}
    files = {field["id"]: field for field in (*original, *destination) if field["field_format"] == "attachment"}
    owners = set()
    detached = []
    for fid in files.keys() & existing.keys():
        rows = existing[fid]
        if fid not in source_ids or files[fid]["multiple"] or len(rows) != 1:
            raise ValueError("Ambiguous file field on issue move")
        owner, value = rows[0]["id"], rows[0]["value"]
        if owner <= 0:
            raise ValueError("Invalid file owner")
        owners.add(owner)
        if fid not in target_ids and value:
            detached.append(owner)
    if not owners:
        return
    check_field_owners(db, owners, "Issue")
    if detached:
        if isinstance(db, Reader):
            raise ValueError("Cannot guarantee retired custom value IDs on a server")
        # Rails deletes only the CustomValue on a move. Its former ID must stay retired
        # because the attachment keeps that container_id even after moving back.
        sequence = db.execute("""
            SELECT seq FROM sqlite_sequence WHERE name='custom_values' AND EXISTS (
                SELECT 1 FROM sqlite_master WHERE type='table' AND name='custom_values'
                AND sql LIKE '%AUTOINCREMENT%'
            ) LIMIT 2
        """).fetchall()
        if len(sequence) != 1 or type(sequence[0][0]) is not int or sequence[0][0] < max(detached):
            raise ValueError("Unsafe custom value sequence")
