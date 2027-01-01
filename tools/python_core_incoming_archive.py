# SPDX-License-Identifier: GPL-2.0-or-later
"""Index trusted Rails issue mail headers for replies after a database migration."""

from dataclasses import dataclass
from email import policy
from email.message import EmailMessage
from email.parser import BytesHeaderParser
import os
import re
import stat

from python_core_project_mail import mail_settings, set_sender, thread_id
from python_core_projects import InvalidProjectQuery
from python_core_storage import _directory
from python_core_writes import identifier

TOKEN = re.compile(r"<redmine\.(issue|journal)-([1-9][0-9]{0,18})\.[0-9]{14}\.([1-9][0-9]{0,18})@([A-Za-z0-9.-]+)>")
MAX_HEADER = 64 << 10
MAX_INDEX = 64 << 20


@dataclass(frozen=True)
class Notice:
    kind: str
    record: int
    uid: int
    issue: int
    reference: str
    project: str
    host: str
    sender: str
    recipients: frozenset[str]


def _check(condition):
    if not condition:
        raise ValueError("Invalid Rails mail archive")


def _notice(raw):
    message = BytesHeaderParser(policy=policy.default).parsebytes(raw)
    _check(not message.defects)

    def header(name):
        values = message.get_all(name, [])
        _check(len(values) == 1 and not values[0].defects and str(values[0]).strip())
        return values[0]

    _check(header("X-Mailer") == "Redmine" and header("Auto-Submitted") == "auto-generated")
    token = header("Message-ID").strip()
    match = TOKEN.fullmatch(token)
    _check(match)
    kind, rid, uid, domain = match.groups()
    source = header("From").addresses
    _check(len(source) == 1 and source[0].username and source[0].domain == domain)
    addresses = header("To").addresses
    _check(0 < len(addresses) <= 100 and all(a.username and a.domain for a in addresses))
    iid = identifier(header("X-Redmine-Issue-Id").strip())
    reference = header("References").strip()
    root = TOKEN.fullmatch(reference)
    _check(root and root[1] == "issue" and identifier(root[2]) == iid and root[3] == uid and root[4] == domain)
    _check(kind == "journal" or token == reference)
    return token, Notice(kind, identifier(rid), identifier(uid), iid, reference,
                         header("X-Redmine-Project").strip(), header("X-Redmine-Host").strip(),
                         source[0].addr_spec, frozenset(a.addr_spec.casefold() for a in addresses))


def _read_header(parent, name):
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        _check(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
               and not info.st_mode & 0o077 and info.st_nlink == 1)
        raw = bytearray()
        while len(raw) < MAX_HEADER:
            line = stream.readline(MAX_HEADER - len(raw))
            _check(line)
            raw.extend(line)
            if line in (b"\n", b"\r\n"):
                _check(info.st_ctime_ns == os.fstat(fd).st_ctime_ns)
                return bytes(raw)
        raise ValueError("Rails mail header too large")


def load_archive(root):
    """Read only original outgoing headers once. Never use a relay inbox or attachment tree."""
    try:
        info = root.lstat()
        _check(root.is_absolute() and root.resolve(strict=True) == root and not info.st_mode & 0o077)
        index = {}
        total = 0
        with _directory(root, (info.st_dev, info.st_ino), "") as parent, os.scandir(parent) as entries:
            for number, entry in enumerate(entries, 1):
                _check(number <= 100000 and entry.name.endswith(".eml") and entry.is_file(follow_symlinks=False))
                raw = _read_header(parent, entry.name)
                total += len(raw)
                _check(total <= MAX_INDEX)
                token, notice = _notice(raw)
                _check(index.setdefault(token, notice) == notice)
            _check(index and os.fstat(parent).st_ctime_ns == info.st_ctime_ns)
        return index
    except Exception:
        raise ValueError("Check the private Rails issue mail archive") from None


def archived_target(db, token, uid, notice, parents, references):
    """Rebuild both IDs from the migrated records inside the authorized write transaction."""
    def require(condition):
        if not condition:
            raise InvalidProjectQuery

    require(uid == notice.uid and parents in ([], [token]))
    require(references in ([], [token], [notice.reference], [notice.reference, token]))
    settings, _ = mail_settings(db)
    sender = set_sender(EmailMessage(), settings)
    require(notice.sender == sender.addr_spec and notice.host == settings.get("host_name", "localhost:3000"))
    addresses = db.execute("SELECT address FROM email_addresses WHERE user_id=? LIMIT 101", (uid,)).fetchall()
    require(len(addresses) <= 100 and notice.recipients.intersection(row[0].casefold() for row in addresses))
    issue = db.execute("""
        SELECT i.created_on,p.identifier FROM issues i JOIN projects p ON p.id=i.project_id WHERE i.id=?
    """, (notice.issue,)).fetchone()
    require(issue and issue[1] == notice.project
            and notice.reference == thread_id("issue", notice.issue, issue[0], uid, sender.domain))
    if notice.kind == "journal":
        journal = db.execute("""
            SELECT created_on,updated_on,updated_by_id,private_notes FROM journals
            WHERE id=? AND journalized_type='Issue' AND journalized_id=?
        """, (notice.record, notice.issue)).fetchone()
        require(journal and token == thread_id("journal", notice.record, journal[0], uid, sender.domain))
        # A public journal edited since delivery may originally have been private.
        require(journal[3] or (journal[2] is None and journal[1] in (None, journal[0])))
    return notice.kind, notice.record, notice.issue
