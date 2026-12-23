# SPDX-License-Identifier: GPL-2.0-or-later
"""Select files removed by Redmine's acts_as_customizable destroy callbacks."""


def custom_file_filter(db, values, args, *, model=None):
    """Validate owner links before their custom values disappear.

    The selection is an internal SQL predicate over custom_values. Project
    and issue trees use numbered parameters shared with ordinary files.
    """
    owners = f"SELECT id FROM custom_values WHERE {values}"
    linked = f"container_type='CustomValue' AND container_id IN ({owners})"
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='active_storage_attachments'").fetchone():
        if db.execute(f"""
            SELECT 1 FROM active_storage_attachments
            WHERE record_type='CustomValue' AND record_id IN ({owners}) LIMIT 1
        """, args).fetchone():
            raise ValueError("Unsupported custom value storage")

    # Only activity overrides are owned by a project. A direct owner deletion
    # supplies its concrete Rails class for Principal and Enumeration records.
    expected = "?" if model else """CASE v.customized_type WHEN 'Enumeration'
                                   THEN 'TimeEntryActivity' ELSE v.customized_type END"""
    if db.execute(f"""
        SELECT 1 FROM (SELECT * FROM custom_values WHERE {values}) v
        LEFT JOIN custom_fields f ON f.id=v.custom_field_id
        LEFT JOIN attachments a ON a.container_type='CustomValue' AND a.container_id=v.id
        WHERE (a.id IS NOT NULL OR (f.field_format='attachment' AND coalesce(v.value,'')<>''))
          AND (f.field_format IS NOT 'attachment' OR f.type IS NOT ({expected} || 'CustomField')
               OR (coalesce(v.value,'')<>'' AND NOT EXISTS (
                   SELECT 1 FROM attachments ref WHERE ref.id=v.value AND CAST(ref.id AS TEXT)=v.value
                       AND ref.container_type='CustomValue' AND ref.container_id=v.id)))
        LIMIT 1
    """, (*args, model) if model else args).fetchone():
        raise ValueError("Inconsistent attachment field ownership")

    # A separate attachment row may share the same bytes. A different custom
    # value that points to this very row would lose its reference on removal.
    if not db.execute(f"SELECT 1 FROM attachments WHERE {linked} LIMIT 1", args).fetchone():
        return linked
    if db.execute(f"""
        SELECT 1 FROM custom_values cv JOIN custom_fields f ON f.id=cv.custom_field_id
        JOIN (SELECT id,container_id FROM attachments WHERE {linked}) a ON a.id=cv.value
        WHERE f.field_format='attachment' AND cv.id<>a.container_id LIMIT 1
    """, args).fetchone():
        raise ValueError("Attachment referenced by another custom value")
    return linked
