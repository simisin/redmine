# SPDX-License-Identifier: GPL-2.0-or-later
"""Route-specific checks for the opt-in supervised issue status service."""

import os
from pathlib import Path
import socket
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import python_issue_status_supervisor as supervisor  # noqa: E402
from python_puma_release import ReleasePin  # noqa: E402


class SupervisedStatusTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        self.db = root / "db"
        with sqlite3.connect(self.db) as database:
            database.execute("CREATE TABLE example (id INTEGER)")
        database.close()
        self.path = root / "app.sock"
        self.listener = socket.socket(socket.AF_UNIX)
        self.addCleanup(self.listener.close)
        self.child = mock.Mock(pid=os.getpid())
        self.child.poll.return_value = None
        self.options = dict(
            root=root, ruby=Path(sys.executable).resolve(), database=self.db, socket=self.path,
            public_host="example.test", release_pin=ReleasePin("0" * 64),
            gemfile_sha256="1" * 64, lock_sha256="2" * 64, secret_key_base="a" * 128,
            output=None, gem_paths=(root,),
        )
        tz = mock.patch.dict(os.environ, TZ="UTC")
        tz.start()
        self.addCleanup(tz.stop)
        launcher = mock.patch.object(supervisor, "launch_puma", side_effect=self.start)
        self.launch = launcher.start()
        self.addCleanup(launcher.stop)
        verify = mock.patch.object(ReleasePin, "verify_child")
        self.verify = verify.start()
        self.addCleanup(verify.stop)
        self.headers = [(b"host", b"example.test"), (b"accept-encoding", b"identity")]

    def start(self, **_options):
        self.listener.bind(str(self.path))
        self.path.chmod(0o600)
        return self.child

    def test_no_unchecked_release_or_legacy_admission(self):
        for pin in (None, ReleasePin("0" * 64, protected=False)):
            with self.assertRaises(ValueError):
                with supervisor.supervised_issue_status_front(**(self.options | {"release_pin": pin})):
                    self.fail("unexpected front")
        self.launch.assert_not_called()

    @unittest.skipUnless(sys.platform == "linux", "Linux process identity")
    def test_only_canonical_status_requests_can_use_the_private_token(self):
        with supervisor.supervised_issue_status_front(**self.options) as front:
            self.verify.assert_called_once()
            self.assertFalse(front._owner_admitted())
            self.assertIsNone(self.launch.call_args.kwargs["reference_tokens"])
            for name in supervisor.REFERENCE_JSON_ROUTES + supervisor.REFERENCE_XML_ROUTES:
                self.assertFalse(getattr(front, f"{name}_owner_mode"))
            host, token = self.launch.call_args.kwargs["status_approval"]
            self.assertEqual(host, self.options["public_host"])
            self.assertEqual(token, front.issue_status_owner_token)
            self.assertEqual(len(token), 64)
            self.assertTrue(front._supervised_reference_request(self.headers, b"application/json"))
            for extra in ((b"accept", b"text/html"), (b"cookie", b"x"),
                          (b"authorization", b"x"), (b"x-redmine-python-test", b"x"),
                          (b"x-forwarded-for", b"x"), (b"range", b"bytes=0-9"),
                          (b"accept-encoding", b"identity"), (b"content-length", b"0")):
                self.assertFalse(front._supervised_reference_request(self.headers + [extra], b"application/json"))
            self.assertFalse(front._supervised_reference_request(self.headers[:1], b"application/json"))
            self.db.rename(self.db.with_suffix(".old"))
            self.db.write_bytes(self.db.with_suffix(".old").read_bytes())
            with self.assertRaises(OSError):
                front._supervised_reference_request(self.headers, b"application/json")
        self.child.terminate.assert_called_once()
        self.child.wait.assert_called_once()
        self.assertFalse(self.path.exists())

    def test_reference_json_is_a_separate_opt_in(self):
        with self.assertRaises(ValueError):
            with supervisor.supervised_issue_status_front(**self.options, reference_json="yes"):
                self.fail("unexpected front")
        self.launch.assert_not_called()
        with supervisor.supervised_issue_status_front(**self.options, reference_json=True) as front:
            self.assertFalse(front._owner_admitted())
            tokens = self.launch.call_args.kwargs["reference_tokens"]
            self.assertEqual(len(set(tokens.values()) | {front.issue_status_owner_token}), 5)
            for name, token in tokens.items():
                self.assertEqual(getattr(front, f"{name}_owner_token"), token)
                self.assertEqual(getattr(front, f"{name}_database"), self.db)
                self.assertTrue(getattr(front, f"{name}_owner_mode"))
            self.assertFalse(front.tracker_xml_owner_mode)
            self.assertFalse(front.projects_index_owner_mode)

    def test_reference_xml_is_independent_and_checks_the_requested_format(self):
        with self.assertRaises(ValueError):
            with supervisor.supervised_issue_status_front(**self.options, reference_xml=1):
                self.fail("unexpected front")
        self.launch.assert_not_called()
        with supervisor.supervised_issue_status_front(**self.options, reference_xml=True) as front:
            self.assertFalse(front._owner_admitted())
            tokens = self.launch.call_args.kwargs["reference_tokens"]
            self.assertEqual(set(tokens), set(supervisor.REFERENCE_XML_ROUTES))
            self.assertEqual(len(set(tokens.values()) | {front.issue_status_owner_token}), 6)
            for name, token in tokens.items():
                self.assertEqual(getattr(front, f"{name}_owner_token"), token)
                self.assertEqual(getattr(front, f"{name}_database"), self.db)
                self.assertTrue(getattr(front, f"{name}_owner_mode"))
            for name in supervisor.REFERENCE_JSON_ROUTES + ("roles_xml",):
                self.assertFalse(getattr(front, f"{name}_owner_mode"))
            for media in (b"application/json", b"application/xml"):
                for accept in (b"*/*", b"application/json", b"application/xml", b"text/xml"):
                    headers = self.headers + [(b"accept", accept)]
                    self.assertEqual(front._supervised_reference_request(headers, media),
                                     accept in (media, b"*/*"))

    def test_roles_option_enables_only_approved_anonymous_role_protocols(self):
        with self.assertRaises(ValueError):
            with supervisor.supervised_issue_status_front(**self.options, roles=1):
                self.fail("unexpected front")
        with supervisor.supervised_issue_status_front(**self.options, roles=True) as front:
            tokens = self.launch.call_args.kwargs["reference_tokens"]
            self.assertEqual(set(tokens), set(supervisor.ROLE_ROUTES))
            self.assertEqual(len(set(tokens.values()) | {front.issue_status_owner_token}), 5)
            for name, token in tokens.items():
                self.assertEqual(getattr(front, f"{name}_owner_token"), token)
            self.assertFalse(front._owner_admitted())
            self.assertFalse(front.tracker_xml_owner_mode)
            self.assertFalse(front._owned_json_routes)
            self.assertEqual(front.roles_xml_database, self.db)
            self.assertEqual(front.role_detail_xml_database, self.db)

    def test_failed_readiness_reaps_child_and_preserves_replacement(self):
        self.verify.side_effect = ValueError("changed release")
        with self.assertRaisesRegex(ValueError, "changed release"):
            with supervisor.supervised_issue_status_front(**self.options):
                self.fail("unexpected front")
        self.child.terminate.assert_called_once()
        self.child.wait.assert_called_once()
        self.assertFalse(self.path.exists())

    def test_new_socket_at_same_path_is_never_removed(self):
        with socket.socket(socket.AF_UNIX) as replacement:
            with supervisor.supervised_issue_status_front(**self.options):
                self.path.unlink()
                replacement.bind(str(self.path))
                self.path.chmod(0o600)
            self.assertTrue(self.path.is_socket())
