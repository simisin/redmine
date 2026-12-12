# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise the guarded custom-field index renderer and its fallback gates."""

import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from python_custom_fields_route import (  # noqa: E402
    FIELD_COLUMNS, MAX_FIELDS, CustomFieldsRouteUnavailable, _digest,
    custom_fields_index_json,
)


class PythonCustomFieldsRouteTest(unittest.TestCase):
    def test_typed_approval_digest_has_unambiguous_tokens(self):
        self.assertEqual(
            hashlib.sha256(b"I7:I1:N:T:F:S6:\xe6\x97\xa5\xe6\x9c\xac").hexdigest(),
            _digest([7, 1, None, True, False, "日本"]),
        )

    def setUp(self):
        old_timezone = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

        def restore_timezone():
            if old_timezone is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_timezone
            time.tzset()

        self.addCleanup(restore_timezone)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "custom-fields.sqlite3"
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("CREATE TABLE settings (name TEXT, value TEXT)")
            db.execute("INSERT INTO settings VALUES ('rest_api_enabled', '1')")
            db.execute(
                "CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, "
                "status INTEGER, admin INTEGER)"
            )
            db.execute("INSERT INTO users VALUES (7, 'User', 1, 1)")
            db.execute(
                "CREATE TABLE custom_fields (id INTEGER PRIMARY KEY, type TEXT, "
                "name TEXT, description TEXT, field_format TEXT, regexp TEXT, "
                "min_length INTEGER, max_length INTEGER, is_required INTEGER, "
                "is_for_all INTEGER, is_filter INTEGER, searchable INTEGER, "
                "multiple INTEGER, default_value TEXT, visible INTEGER, editable INTEGER)"
            )
            db.execute(
                "CREATE TABLE custom_fields_roles "
                "(custom_field_id INTEGER, role_id INTEGER)"
            )
            db.execute(
                "CREATE TABLE custom_values (custom_field_id INTEGER, value TEXT)"
            )

    def field(self, identifier=1, **changes):
        raw = dict(zip(FIELD_COLUMNS, (
            identifier, "UserCustomField", "Display", None, "string", None,
            None, None, 0, 0, 1, None, 0, None, 1, 1,
        )))
        raw.update(changes)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(
                f"INSERT INTO custom_fields ({', '.join(FIELD_COLUMNS)}) "
                f"VALUES ({', '.join('?' for _ in FIELD_COLUMNS)})",
                tuple(raw[column] for column in FIELD_COLUMNS),
            )
        return raw

    @staticmethod
    def approved_values(row):
        predicate = lambda key: bool(row[key])
        raw_boolean = lambda key: None if row[key] is None else bool(row[key])
        return (
            row["id"], row["name"], row["description"], "user", row["field_format"],
            row["regexp"], row["min_length"], row["max_length"],
            predicate("is_required"), predicate("is_for_all"), predicate("is_filter"),
            raw_boolean("searchable"), predicate("multiple"), row["default_value"],
            predicate("visible"), predicate("editable"),
        )

    def render(self, rows=(), *, digest=None, ids=None):
        if ids is None:
            ids = tuple(row["id"] for row in rows)
        if digest is None:
            digest = _digest([7, len(ids), *(
                item for row in rows for item in self.approved_values(row)
            )])
        return custom_fields_index_json(self.database, 7, ids, len(ids), digest)

    def test_empty_collection_is_exact_and_does_not_write(self):
        before = self.database.read_bytes()
        self.assertEqual(b'{"custom_fields":[]}', self.render())
        self.assertEqual(before, self.database.read_bytes())
        self.assertFalse(Path(f"{self.database}-wal").exists())
        self.assertFalse(Path(f"{self.database}-shm").exists())

    def test_renders_ordered_simple_rows_with_exact_json_and_unrelated_values(self):
        first = self.field(1, name='日本語 "&<>\u2028\u2029', description="Alpha", default_value="D")
        second = self.field(2, name="Second", searchable=1, min_length=0, max_length=4)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO custom_values VALUES (1, 'ordinary user data')")
        before = self.database.read_bytes()
        body = self.render((second, first))
        self.assertEqual([2, 1], [row["id"] for row in json.loads(body)["custom_fields"]])
        self.assertEqual(
            ["id", "name", "description", "customized_type", "field_format", "regexp",
             "min_length", "max_length", "is_required", "is_for_all", "is_filter",
             "searchable", "multiple", "default_value", "visible", "editable"],
            list(json.loads(body)["custom_fields"][0]),
        )
        self.assertIn(b'"customized_type":"user"', body)
        self.assertIn(b'\\u0026\\u003c\\u003e\\u2028\\u2029', body)
        self.assertIn(b'"searchable":null', body)
        self.assertEqual(before, self.database.read_bytes())

    def test_accepts_maximum_and_rejects_extra_field(self):
        fields = tuple(self.field(index + 1, name=f"Field {index}") for index in range(MAX_FIELDS))
        self.assertEqual(MAX_FIELDS, len(json.loads(self.render(fields))["custom_fields"]))
        self.field(MAX_FIELDS + 1)
        with self.assertRaisesRegex(CustomFieldsRouteUnavailable, "set changed"):
            self.render(fields)

    def test_rejects_changed_digest_administrator_and_rest_api_setting(self):
        row = self.field()
        with self.assertRaisesRegex(CustomFieldsRouteUnavailable, "approval changed"):
            self.render((row,), digest="0" * 64)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE users SET admin = 0 WHERE id = 7")
        with self.assertRaisesRegex(CustomFieldsRouteUnavailable, "Administrator changed"):
            self.render((row,))
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE users SET admin = 1 WHERE id = 7")
            db.execute("UPDATE settings SET value = '0'")
        with self.assertRaisesRegex(CustomFieldsRouteUnavailable, "REST API policy changed"):
            self.render((row,))

    def test_rejects_other_type_format_and_role_rows(self):
        row = self.field()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE custom_fields SET type = 'IssueCustomField' WHERE id = 1")
        with self.assertRaisesRegex(CustomFieldsRouteUnavailable, "type changed"):
            self.render((row,))
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE custom_fields SET type = 'UserCustomField', field_format = 'date' WHERE id = 1")
        with self.assertRaisesRegex(CustomFieldsRouteUnavailable, "type changed"):
            self.render((row,))
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE custom_fields SET field_format = 'string' WHERE id = 1")
            db.execute("INSERT INTO custom_fields_roles VALUES (1, 3)")
        with self.assertRaisesRegex(CustomFieldsRouteUnavailable, "role assignment"):
            self.render((row,))

    def test_rejects_oversized_field_and_malformed_approval(self):
        row = self.field()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE custom_fields SET description = ? WHERE id = 1", ("日" * 1400,))
        with self.assertRaisesRegex(CustomFieldsRouteUnavailable, "exceeds the limit"):
            self.render((row,))
        for ids, digest in (([1], "0" * 64), ((1, 1), "0" * 64), ((1,), "bad")):
            with self.subTest(ids=ids, digest=digest):
                with self.assertRaises(CustomFieldsRouteUnavailable):
                    custom_fields_index_json(self.database, 7, ids, len(ids), digest)

    def test_rejects_large_blob_scalars_before_fetching_them(self):
        row = self.field()
        blob = sqlite3.Binary(b"x" * (256 * 1024))
        for table, column, original, predicate in (
            ("users", "type", "User", "id = 7"),
            ("users", "status", 1, "id = 7"),
            ("custom_fields", "min_length", None, "id = 1"),
            ("custom_fields", "visible", 1, "id = 1"),
        ):
            with self.subTest(table=table, column=column):
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(f"UPDATE {table} SET {column} = ? WHERE {predicate}", (blob,))
                with self.assertRaisesRegex(CustomFieldsRouteUnavailable, "shape"):
                    self.render((row,))
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(f"UPDATE {table} SET {column} = ? WHERE {predicate}", (original,))

    def test_rejects_noncanonical_database_path(self):
        link = self.database.parent / "shortcut.sqlite3"
        link.symlink_to(self.database)
        with self.assertRaises(CustomFieldsRouteUnavailable):
            custom_fields_index_json(link, 7, (), 0, _digest([7, 0]))


if __name__ == "__main__":
    unittest.main()
