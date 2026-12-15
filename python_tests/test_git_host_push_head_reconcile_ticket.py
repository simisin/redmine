"""Offline tests for a bounded root-issued Stage C reconciliation ticket."""

import json
import os
import stat
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from tools import git_host_push_head_reconcile_ticket as ticket


RUN = "550e8400-e29b-41d4-a716-446655440000"
FRESH = "11111111-1111-4111-8111-111111111111"
TICKET = "22222222-2222-4222-8222-222222222222"
NOW = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)


class ReconcileTicketTest(unittest.TestCase):
    def publish(self, directory: Path, **changes):
        values = {
            "application_id": 7, "run_id": RUN, "target_digest": "a" * 64,
            "last_error_code": "preimport_retryable", "attempt_count": 3,
            "fresh_audit_run_id": FRESH, "operator_id": "operator-1",
            "directory": directory, "ticket_id": TICKET, "now": NOW,
        }
        values.update(changes)

        def trusted(path):
            self.assertEqual(path, directory)
            return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)

        real_stat = os.stat

        def root_stat(path, *args, **kwargs):
            info = real_stat(path, *args, **kwargs)
            if path == f"{values['ticket_id']}.json" and kwargs.get("dir_fd") is not None:
                fields = list(info)
                fields[stat.ST_UID] = 0
                fields[stat.ST_GID] = 0
                return os.stat_result(fields)
            return info

        with patch.object(ticket.os, "geteuid", return_value=0), \
             patch.object(ticket, "_trusted_directory", side_effect=trusted), \
             patch.object(ticket.os, "fchown"), \
             patch.object(ticket.os, "stat", side_effect=root_stat):
            return ticket.publish_ticket(**values)

    def test_canonical_short_lived_atomic_ticket_and_duplicate_refusal(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            issued = self.publish(directory)
            path = directory / f"{TICKET}.json"
            raw = path.read_bytes()
            self.assertEqual(raw, json.dumps(issued, sort_keys=True, separators=(",", ":"),
                                             ensure_ascii=True).encode("ascii"))
            self.assertEqual(set(issued), {
                "version", "ticket_id", "application_id", "run_id", "target_digest",
                "status", "last_error_code", "attempt_count", "fresh_audit_run_id",
                "reason", "operator_id", "issued_at", "expires_at",
            })
            self.assertEqual(issued["reason"], "retry_after_transient")
            self.assertEqual(issued["expires_at"], "2026-12-15T12:02:00Z")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)
            self.assertEqual(path.stat().st_nlink, 1)
            self.assertEqual(list(directory.iterdir()), [path])
            with self.assertRaisesRegex(ticket.TicketError, "ticket_unavailable"):
                self.publish(directory)
            self.assertEqual(path.read_bytes(), raw)
            self.assertEqual(list(directory.iterdir()), [path])

    def test_expired_window_reason_and_validation_refuse_unapproved_inputs(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            for changes in (
                {"last_error_code": "policy_changed"},
                {"last_error_code": "preimport_drift"},
                {"attempt_count": 2},
                {"application_id": True},
                {"fresh_audit_run_id": RUN},
                {"operator_id": "../operator"},
                {"ticket_id": "not-a-uuid"},
            ):
                with self.subTest(changes=changes):
                    with self.assertRaises(ticket.TicketError):
                        self.publish(directory, **changes)
                    self.assertEqual(list(directory.iterdir()), [])
            expired = self.publish(directory, last_error_code="reconciliation_expired",
                                   attempt_count=1)
            self.assertEqual(expired["reason"], "retry_after_expired_window")

    def test_nonroot_and_untrusted_directory_refuse_before_publication(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with patch.object(ticket.os, "geteuid", return_value=1000), \
                 patch.object(ticket, "_trusted_directory") as trusted:
                with self.assertRaisesRegex(ticket.TicketError, "root_required"):
                    ticket.publish_ticket(7, RUN, "a" * 64, "preimport_retryable", 3,
                                          FRESH, "operator-1", directory=directory)
                trusted.assert_not_called()
            with self.assertRaisesRegex(ticket.TicketError, "directory_untrusted"):
                ticket._trusted_directory(directory)
            self.assertEqual(list(directory.iterdir()), [])

        real_stat = Path.stat

        def wrong_group(path, *args, **kwargs):
            info = real_stat(path, *args, **kwargs)
            if path == Path("/etc"):
                fields = list(info)
                fields[stat.ST_GID] = 1000
                return os.stat_result(fields)
            return info

        with patch.object(Path, "stat", wrong_group):
            with self.assertRaisesRegex(ticket.TicketError, "directory_untrusted"):
                ticket._trusted_directory(Path("/etc"))

    def test_link_failure_removes_temporary_file_without_publishing(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with patch.object(ticket.os, "link", side_effect=OSError("synthetic failure")):
                with self.assertRaisesRegex(ticket.TicketError, "ticket_unavailable"):
                    self.publish(directory)
            self.assertEqual(list(directory.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
