# SPDX-License-Identifier: GPL-2.0-or-later
"""Disposable guest proof for root-owned cgroup placement and exact child reap."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

from tools import git_host_rails_launcher as launcher


@unittest.skipUnless(os.environ.get("REDMINE_GIT_LAUNCHER_OS_TEST") == "1"
                     and os.geteuid() == 0 and Path("/sys/fs/cgroup/cgroup.controllers").is_file(),
                     "requires an explicitly enabled disposable cgroup-v2 root guest")
class LauncherOsBoundaryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.uids = tuple(int(os.environ[f"REDMINE_GIT_{role}_UID"])
                         for role in ("FETCH", "BROKER", "RAILS", "RESOLVER"))
        if len(set(cls.uids)) != 4 or any(uid <= 0 for uid in cls.uids):
            raise RuntimeError("dedicated_uid_boundary_missing")
        cls.cgroup_root = Path("/sys/fs/cgroup/redmine-stageb-launcher-os-test")
        cls.cgroup_root.mkdir(mode=0o700)
        if stat.S_IMODE(cls.cgroup_root.stat().st_mode) != 0o700:
            raise RuntimeError("cgroup_mode_invalid")
        cls.journal_root = Path("/run/redmine-stageb-launcher-os-test-journal")
        cls.journal_root.mkdir(mode=0o700)

    @classmethod
    def tearDownClass(cls) -> None:
        for path in cls.journal_root.iterdir():
            path.unlink()
        cls.journal_root.rmdir()
        cls.cgroup_root.rmdir()

    def launch(self, code: str) -> bytes:
        proof = launcher.launch_isolated(
            (sys.executable, "-c", code), {"PATH": "/usr/bin", "LANG": "C.UTF-8"},
            self.uids[2], self.cgroup_root, str(uuid.uuid4()), "a" * 64,
            os.urandom(16).hex(), timeout=10, output_limit=1024,
        )
        try:
            self.assertGreater(proof.child_pid, 0)
            self.assertEqual(0, proof.exit_code)
            return proof.output
        finally:
            launcher.release_proof(proof)

    def test_distinct_uid_token_and_cgroup_write_are_denied(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            parent.chmod(0o755)
            credential = parent / "credentials"
            credential.mkdir(mode=0o700)
            os.chown(credential, self.uids[0], self.uids[0])
            token = credential / "synthetic-token"
            token.write_text("synthetic-only", encoding="ascii")
            os.chown(token, self.uids[0], self.uids[0])
            token.chmod(0o600)
            code = (
                "import os; from pathlib import Path; "
                f"p=Path({str(token)!r}); "
                "print('token_denied' if not os.access(p, os.R_OK) else 'token_visible'); "
                "print('cgroup_denied' if not os.access('/sys/fs/cgroup/cgroup.procs', os.W_OK) "
                "else 'cgroup_writable')"
            )
            self.assertEqual(b"token_denied\ncgroup_denied\n", self.launch(code))

    def test_rails_child_cannot_open_supervisor_state_or_inspect_parent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            root.chmod(0o755)
            token_parent = root / "credentials"
            token_parent.mkdir(mode=0o700)
            os.chown(token_parent, self.uids[0], self.uids[0])
            token = token_parent / "token"
            token.write_bytes(b"synthetic-only")
            os.chown(token, self.uids[0], self.uids[0])
            token.chmod(0o600)

            broker_parent = root / "broker"
            broker_parent.mkdir(mode=0o755)
            broker_private = broker_parent / "private"
            broker_private.mkdir(mode=0o700)
            os.chown(broker_private, self.uids[1], self.uids[1])
            gate = broker_private / "run.gate"
            gate.write_bytes(b"")
            os.chown(gate, self.uids[1], self.uids[1])
            gate.chmod(0o600)

            state_parent = root / "state"
            state_parent.mkdir(mode=0o755)
            state_private = state_parent / "private"
            state_private.mkdir(mode=0o700)
            os.chown(state_private, self.uids[3], self.uids[3])
            ledger = state_private / "ledger.jsonl"
            ledger.write_bytes(b"")
            os.chown(ledger, self.uids[3], self.uids[3])
            ledger.chmod(0o600)

            root_journal = self.journal_root / "private-proof"
            root_journal.write_bytes(b"synthetic-only")
            root_journal.chmod(0o600)
            try:
                paths = (token, gate, ledger, root_journal)
                code = (
                    "import os\n"
                    "from pathlib import Path\n"
                    f"paths={tuple(str(path) for path in paths)!r}\n"
                    f"parent={os.getpid()}\n"
                    "results=[]\n"
                    "for path in paths:\n"
                    "    try:\n"
                    "        with open(path, 'rb') as stream:\n"
                    "            stream.read(1)\n"
                    "        results.append('visible')\n"
                    "    except OSError:\n"
                    "        results.append('denied')\n"
                    "try:\n"
                    "    os.kill(parent, 0)\n"
                    "    results.append('signal_visible')\n"
                    "except OSError:\n"
                    "    results.append('signal_denied')\n"
                    "try:\n"
                    "    os.readlink('/proc/%d/fd/0' % parent)\n"
                    "    results.append('fd_visible')\n"
                    "except OSError:\n"
                    "    results.append('fd_denied')\n"
                    "group=Path('/sys/fs/cgroup') / Path('/proc/self/cgroup').read_text().strip().split(':')[-1].lstrip('/') / 'cgroup.procs'\n"
                    "try:\n"
                    "    with open(group, 'w') as stream:\n"
                    "        stream.write(str(os.getpid()))\n"
                    "    results.append('cgroup_writable')\n"
                    "except OSError:\n"
                    "    results.append('cgroup_denied')\n"
                    "print(','.join(results))\n"
                )
                self.assertEqual(
                    b"denied,denied,denied,denied,signal_denied,fd_denied,cgroup_denied\n",
                    self.launch(code),
                )
            finally:
                root_journal.unlink()

    def test_descendant_is_killed_before_empty_cgroup_proof(self) -> None:
        code = ("import os,time; p=os.fork(); "
                "time.sleep(20) if p==0 else print('forked',flush=True); "
                "os._exit(0) if p==0 else None")
        self.assertEqual(b"forked\n", self.launch(code))

    def test_prepared_journal_is_durable_before_terminal_proof(self) -> None:
        request = launcher.LaunchRequest(
            "readback", ("sync_binding", "41", "72"), 10, 1024,
            str(uuid.uuid4()), "a" * 64, os.urandom(16).hex(),
        )
        broker_instance, launcher_instance, boot_id = (str(uuid.uuid4()) for _ in range(3))
        journal = launcher.LaunchJournal(self.journal_root, self.cgroup_root)
        prepared = journal.prepare(request, broker_instance, launcher_instance, boot_id)
        self.assertEqual("launch_prepared", prepared["state"])
        with self.assertRaises(launcher.LauncherError):
            journal.prepare(request, broker_instance, launcher_instance, boot_id)
        proof = launcher.launch_isolated(
            ("/usr/bin/true",), {"PATH": "/usr/bin"}, self.uids[2], self.cgroup_root,
            request.run_id, request.fingerprint, request.nonce, timeout=10, output_limit=1024,
        )
        try:
            reaped = journal.mark_reaped(request, proof, broker_instance, launcher_instance, boot_id)
            self.assertEqual("reaped", reaped["state"])
            self.assertEqual(os.fstat(proof.pidfd).st_ino, reaped["pidfd_inode"])
            with self.assertRaises(launcher.LauncherError):
                journal.mark_reaped(request, proof, broker_instance, launcher_instance, boot_id)
        finally:
            launcher.release_proof(proof)

    def test_nonzero_bridge_exit_retains_exact_reaped_child_proof(self) -> None:
        request = launcher.LaunchRequest(
            "audit_final", ("final", "synthetic"), 10, 1024,
            str(uuid.uuid4()), "a" * 64, os.urandom(16).hex(),
        )
        broker_instance, launcher_instance, boot_id = (str(uuid.uuid4()) for _ in range(3))
        journal = launcher.LaunchJournal(self.journal_root, self.cgroup_root)
        journal.prepare(request, broker_instance, launcher_instance, boot_id)
        proof = launcher.launch_isolated(
            ("/usr/bin/false",), {"PATH": "/usr/bin"}, self.uids[2], self.cgroup_root,
            request.run_id, request.fingerprint, request.nonce, timeout=10, output_limit=1024,
        )
        try:
            self.assertEqual(1, proof.exit_code)
            reaped = journal.mark_reaped(request, proof, broker_instance, launcher_instance, boot_id)
            self.assertEqual(1, reaped["exit_code"])
            self.assertEqual("reaped", reaped["state"])
        finally:
            launcher.release_proof(proof)

    def test_no_launch_bar_is_durable_and_blocks_same_nonce(self) -> None:
        service = launcher.RootLauncherService(self.uids[2],
                                               launcher.LaunchJournal(self.journal_root, self.cgroup_root),
                                               self.cgroup_root)
        request = launcher.LaunchRequest(
            "audit_final", ("final", "41"), 10, 1024,
            str(uuid.uuid4()), "a" * 64, os.urandom(16).hex(), str(uuid.uuid4()),
        )
        value = {
            "operation": "no_launch", "script": request.script,
            "run_id": request.run_id, "fingerprint": request.fingerprint,
            "nonce": request.nonce, "broker_instance": request.broker_instance,
            "launcher_instance": service.instance, "boot_id": service.boot_id,
        }
        with launcher._run_gate(self.journal_root, request.run_id):
            with self.assertRaises(launcher.LauncherError):
                service.handle(value)
        response, pidfd = service.handle(value)
        self.assertIsNone(pidfd)
        self.assertEqual("not_launched", response["attestation"]["state"])
        self.assertEqual(response, service.handle(value)[0])
        for changed in (dict(value, launcher_instance=str(uuid.uuid4())),
                        dict(value, argv=["final"]), dict(value, script="audit_abort")):
            with self.assertRaises(launcher.LauncherError):
                service.handle(changed)
        with launcher._run_gate(self.journal_root, request.run_id):
            with self.assertRaises(launcher.LauncherError):
                service.journal.prepare(request, request.broker_instance,
                                        service.instance, service.boot_id)
            abort_request = launcher.LaunchRequest(
                "audit_abort", request.argv, 10, 1024, request.run_id,
                request.fingerprint, os.urandom(16).hex(), request.broker_instance,
            )
            prepared = service.journal.prepare(abort_request, request.broker_instance,
                                               service.instance, service.boot_id)
            self.assertEqual("launch_prepared", prepared["state"])
        next_request = launcher.LaunchRequest(
            "audit_final", request.argv, 10, 1024, str(uuid.uuid4()),
            request.fingerprint, os.urandom(16).hex(), request.broker_instance,
        )
        service.journal.prepare(next_request, request.broker_instance,
                                service.instance, service.boot_id)
        next_value = dict(value, run_id=next_request.run_id, nonce=next_request.nonce)
        with self.assertRaises(launcher.LauncherError):
            service.handle(next_value)


if __name__ == "__main__":
    unittest.main()
