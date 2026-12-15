# SPDX-License-Identifier: GPL-2.0-or-later
"""Check certified Wiki index XML projection and stale-state fallback."""

import sqlite3
import sys
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from python_wiki_index_route import _digest
from python_wiki_index_xml_route import WikiIndexXmlUnavailable, wiki_index_xml
import test_python_wiki_index_route as fixture


class WikiIndexXmlRouteTest(unittest.TestCase):
    setUp = fixture.WikiIndexRouteTest.setUp
    restore_tz = fixture.WikiIndexRouteTest.restore_tz

    def render(self, ids=(10,)):
        return wiki_index_xml(
            self.path, project_identifier="ecookbook", expected_project_id=1,
            expected_wiki_id=2, expected_ids=ids, expected_count=len(ids),
            expected_digest=_digest(self.values),
        )

    def test_one_page_exact_xml_and_no_database_write(self):
        before = self.path.read_bytes()
        body = self.render()
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<wiki_pages type="array"><wiki_page><title>Start</title>'
            b'<version>1</version><project id="1" name="A &amp; &lt; '
            + '海'.encode() + b'"/><created_on>2020-01-01T00:00:00Z</created_on>'
            b'<updated_on>2020-01-02T00:00:00Z</updated_on>'
            b'</wiki_page></wiki_pages>', body,
        )

    def test_zero_pages_and_nullable_times(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM wiki_contents")
            db.execute("DELETE FROM wiki_pages")
        self.values = self.values[:16] + self.values[-2:]
        self.values[15] = 0
        self.assertEqual(
            b'<?xml version="1.0" encoding="UTF-8"?><wiki_pages type="array"></wiki_pages>',
            self.render(()),
        )
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO wiki_pages VALUES (10, 2, 'Start', NULL, '')")
            db.execute("INSERT INTO wiki_contents VALUES (20, 10, 1, '')")
        self.values[15] = 1
        self.values[16:16] = [10, 10, 2, "Start", None, None, 20, 1, None, None]
        self.assertIn(b'<created_on/><updated_on/>', self.render())

    def test_stale_certificate_and_invalid_xml_scalar_fall_back(self):
        with self.assertRaises(WikiIndexXmlUnavailable):
            wiki_index_xml(
                self.path, project_identifier="ecookbook", expected_project_id=1,
                expected_wiki_id=2, expected_ids=(10,), expected_count=1,
                expected_digest="0" * 64,
            )
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE wiki_pages SET title='bad' || char(1) WHERE id=10")
        self.values[self.values.index("Start")] = "bad\x01"
        with self.assertRaises(WikiIndexXmlUnavailable):
            self.render()


if __name__ == "__main__":
    unittest.main()
