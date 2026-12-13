# SPDX-License-Identifier: GPL-2.0-or-later
"""Verify the bounded tracker XML renderer and approved snapshot checks."""

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from python_tracker_xml_route import (  # noqa: E402
    TrackerXmlUnavailable,
    _digest,
    _text,
    tracker_xml,
)


class TrackerXmlRouteTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "trackers.sqlite3"
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.addCleanup(self.restore_tz, old_tz)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, name TEXT, value TEXT);
                CREATE TABLE users (id INTEGER PRIMARY KEY, type TEXT, status INTEGER,
                    lastname TEXT);
                CREATE TABLE issue_statuses (id INTEGER PRIMARY KEY, name TEXT);
                CREATE TABLE trackers (id INTEGER PRIMARY KEY, position INTEGER, name TEXT,
                    description TEXT, fields_bits INTEGER, default_status_id INTEGER);
                INSERT INTO settings VALUES (1, 'login_required', '0');
                INSERT INTO settings VALUES (2, 'rest_api_enabled', '1');
                INSERT INTO users VALUES (7, 'AnonymousUser', 0, 'Anonymous');
                INSERT INTO issue_statuses VALUES (5, 'New " & <Ready>' || char(10) || char(13) || char(9));
                INSERT INTO trackers VALUES (3, 1, 'A & <B> "', NULL, 1022, 5);
                INSERT INTO trackers VALUES (4, 2, '第二', '', 1023, NULL);
            """)
        self.digest = _digest((
            "tracker-xml-v1", 7, "login_required=0", "rest_api_enabled=1", 2,
            3, 1, 'A & <B> "', None, 1022, 5, 5,
            'New " & <Ready>\n\r\t', 1, "assigned_to_id",
            4, 2, "第二", "", 1023, None, None, None, 0,
        ))

    @staticmethod
    def restore_tz(old_tz):
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
        time.tzset()

    def render(self, *, count=2, digest=None):
        return tracker_xml(
            self.database, expected_anonymous_id=7, expected_count=count,
            expected_digest=self.digest if digest is None else digest,
        )

    def test_exact_xml_attribute_text_empty_field_and_description_bytes(self):
        expected = (
            '<?xml version="1.0" encoding="UTF-8"?><trackers type="array">'
            '<tracker><id>3</id><name>A &amp; &lt;B&gt; "</name>'
            '<default_status id="5" name="New &quot; &amp; &lt;Ready&gt;&#10;&#13;\t"/>'
            '<description/><enabled_standard_fields type="array">'
            '<field>assigned_to_id</field></enabled_standard_fields></tracker>'
            '<tracker><id>4</id><name>第二</name><description></description>'
            '<enabled_standard_fields type="array"></enabled_standard_fields></tracker></trackers>'
        ).encode("utf-8")
        self.assertEqual(expected, self.render())

    def test_empty_list_has_builder_array_shape(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM trackers")
        digest = _digest((
            "tracker-xml-v1", 7, "login_required=0", "rest_api_enabled=1", 0,
        ))
        self.assertEqual(
            b'<?xml version="1.0" encoding="UTF-8"?><trackers type="array"></trackers>',
            self.render(count=0, digest=digest),
        )

    def test_stale_approval_and_changed_authority_are_rejected(self):
        with self.assertRaises(TrackerXmlUnavailable):
            self.render(digest="0" * 64)
        with self.assertRaises(TrackerXmlUnavailable):
            self.render(count=1)
        for change in (
            "UPDATE settings SET value = '1' WHERE name = 'login_required'",
            "UPDATE users SET status = 1 WHERE id = 7",
            "UPDATE trackers SET name = 'Changed' WHERE id = 3",
            "UPDATE issue_statuses SET name = 'Changed' WHERE id = 5",
        ):
            with self.subTest(change=change):
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(change)
                with self.assertRaises(TrackerXmlUnavailable):
                    self.render()
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute("UPDATE settings SET value = '0' WHERE name = 'login_required'")
                    db.execute("UPDATE users SET status = 0 WHERE id = 7")
                    db.execute("UPDATE trackers SET name = 'A & <B> \"' WHERE id = 3")
                    db.execute(
                        "UPDATE issue_statuses SET name = 'New \" & <Ready>' || char(10) || "
                        "char(13) || char(9) WHERE id = 5"
                    )

    def test_unsupported_xml_bits_order_and_broken_link_are_rejected(self):
        for change in (
            "UPDATE trackers SET name = 'A' || char(0) || 'B' WHERE id = 3",
            "UPDATE trackers SET name = CAST(x'80' AS TEXT) WHERE id = 3",
            "UPDATE trackers SET description = char(128) WHERE id = 3",
            "UPDATE trackers SET fields_bits = -1 WHERE id = 3",
            "UPDATE trackers SET fields_bits = 1024 WHERE id = 3",
            "UPDATE trackers SET position = 1 WHERE id = 4",
            "UPDATE trackers SET default_status_id = 99 WHERE id = 3",
        ):
            with self.subTest(change=change):
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(change)
                with self.assertRaises(TrackerXmlUnavailable):
                    self.render()
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute(
                        "UPDATE trackers SET name = 'A & <B> \"', description = NULL, "
                        "fields_bits = 1022, default_status_id = 5, position = 1 WHERE id = 3"
                    )
                    db.execute("UPDATE trackers SET position = 2 WHERE id = 4")

    def test_invalid_text_and_approval_values_are_rejected(self):
        for value in ("\u0080", "\x00", "\x01", "\ud800"):
            with self.assertRaises(TrackerXmlUnavailable):
                _text(value, required=True)
        for kwargs in (
            {"expected_anonymous_id": 0, "expected_count": 2, "expected_digest": self.digest},
            {"expected_anonymous_id": 7, "expected_count": 257, "expected_digest": self.digest},
            {"expected_anonymous_id": 7, "expected_count": 2, "expected_digest": "bad"},
        ):
            with self.assertRaises(TrackerXmlUnavailable):
                tracker_xml(self.database, **kwargs)

    def test_wal_snapshot_requires_live_owned_sidecars(self):
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual("wal", db.execute("PRAGMA journal_mode=WAL").fetchone()[0])
            db.execute("UPDATE trackers SET name = name WHERE id = 3")
            db.commit()
            self.assertTrue(Path(f"{self.database}-wal").exists())
            self.assertTrue(Path(f"{self.database}-shm").exists())
            self.assertIn(b"<trackers type=", self.render())
        with self.assertRaises(TrackerXmlUnavailable):
            self.render()

    def test_too_many_rows_and_oversized_body_are_rejected(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM trackers")
            db.executemany(
                "INSERT INTO trackers VALUES (?, ?, 'A', NULL, 1023, NULL)",
                ((identifier, identifier) for identifier in range(1, 258)),
            )
        with self.assertRaises(TrackerXmlUnavailable):
            self.render(count=256)

        values = ["tracker-xml-v1", 7, "login_required=0", "rest_api_enabled=1", 20]
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("DELETE FROM trackers")
            db.executemany(
                "INSERT INTO trackers VALUES (?, ?, 'A', ?, 1023, NULL)",
                ((identifier, identifier, "B" * 4096) for identifier in range(1, 21)),
            )
        for identifier in range(1, 21):
            values.extend((identifier, identifier, "A", "B" * 4096, 1023,
                           None, None, None, 0))
        with self.assertRaises(TrackerXmlUnavailable):
            self.render(count=20, digest=_digest(tuple(values)))


if __name__ == "__main__":
    unittest.main()
