# SPDX-License-Identifier: GPL-2.0-or-later
"""Import a verified single-head Git history into the Redmine changeset tables."""

import re
from dataclasses import dataclass
from datetime import datetime

from python_core_custom_fields import _literal
from python_core_git_worker_common import require, stamp

MAX_LOG_BYTES = 32 * 1024**2
MAX_PATHS = 100_000
HASH = re.compile(rb"[0-9a-f]{40}")
TIME = r"(?:\d+(?:hours?|h)(?:\d+(?:min|m)?)?|\d+(?:min|m)|\d+:\d+|\d+(?:[.,]\d+)?h?)"
SEPARATOR = re.compile(r"[\s,;&]+")
REFERENCE = re.compile(r"#([0-9]+)(?:\s+@(" + TIME + r"))?(?=[^\w]|_|$)", re.I)


@dataclass(frozen=True)
class Revision:
    sha: str
    parents: tuple[str, ...]
    author: str
    committed: datetime
    message: str
    paths: tuple[tuple[str, bytes], ...]


def _parse(data, limit):
    if not data:
        return []
    require(data.endswith(b"\0") and data.count(b"\0") <= 6 * limit + MAX_PATHS * 2)
    fields = data[:-1].split(b"\0")
    i = paths = 0
    revisions = []
    while i < len(fields):
        require(i + 5 <= len(fields) and len(revisions) < limit)
        sha, parents, author, date, message = fields[i:i + 5]
        i += 5
        require(HASH.fullmatch(sha) and all(HASH.fullmatch(p) for p in parents.split()))
        require(len(message) <= 60 * 1024 and len(author) <= 65536)
        changes = []
        while i < len(fields) and not HASH.fullmatch(fields[i]):
            action = fields[i].removeprefix(b"\n")
            require(action in (b"A", b"D", b"M", b"T") and i + 1 < len(fields) and fields[i + 1])
            changes.append((action.decode("ascii"), fields[i + 1]))
            i += 2
            paths += 1
            require(paths <= MAX_PATHS)
        who = author.decode("utf-8", errors="replace")
        committed = datetime.fromisoformat(date.decode("ascii"))
        require(committed.tzinfo is not None)
        revisions.append(Revision(sha.decode("ascii"), tuple(p.decode("ascii") for p in parents.split()),
                                  who if len(who) <= 255 else who[:252] + "...", committed,
                                  message.decode("utf-8", errors="replace").strip(), tuple(changes)))
    return revisions


def history(worker, mirror, head, checkpoint, deadline, *, runner=None):
    """Read fixed-format NUL-delimited fields. Never interpret a file name as an option."""
    require(worker.SHA.fullmatch(head) and (checkpoint is None or worker.SHA.fullmatch(checkpoint)))
    commits = head if checkpoint is None else f"{checkpoint}..{head}"
    command = [str(worker.GIT), "-c", "protocol.allow=never", f"--git-dir={mirror}", "log",
               "--no-color", "--no-show-signature", "--no-renames", "--no-ext-diff", "--no-textconv",
               "--reverse", "--topo-order", "--encoding=UTF-8", "-z", "--name-status",
               "--format=%H%x00%P%x00%an <%ae>%x00%cI%x00%B", f"--max-count={worker.MAX_COMMITS+1}", commits, "--"]
    code, output = (runner or worker.run_bounded)(
        command, timeout=worker._remaining_timeout(deadline, 60), output_limit=MAX_LOG_BYTES,
        memory_limit=512 * 1024**2, failure_code="git_failed", env=worker.safe_git_environment())
    require(code == 0)
    revisions = _parse(output, worker.MAX_COMMITS)
    require((not revisions and head == checkpoint) or (revisions and revisions[-1].sha == head))
    return revisions


def _heads(value, sha, existing):
    """Replace only Rails' heads sequence and initialize its ordering marker."""
    lines = []
    if value not in (None, "", "--- {}\n"):
        require(value.startswith("---\n"))
        lines = value.splitlines()[1:]
    output, keys = ["---"], set()
    current = None
    ordering = False
    for line in lines:
        if not line.startswith((" ", "- ")):
            match = re.fullmatch(r"([a-zA-Z_][a-zA-Z_0-9]*):(?: .*)?", line)
            require(match and match[1] not in keys)
            current = match[1]
            keys.add(current)
        require(current)
        if current == "heads":
            require(line in ("heads:", "heads: []") or re.fullmatch(r"- ['\"]?[0-9a-f]{40}['\"]?", line))
            continue
        if current == "db_consistent":
            if line.startswith("db_consistent:"):
                require(line in ("db_consistent:", "db_consistent: {}"))
                line = "db_consistent:"
            if line.startswith("  ordering:"):
                require(not ordering and line in ("  ordering: 0", "  ordering: 1"))
                ordering = True
                line = line if existing else "  ordering: 1"
        output.append(line)
    if "db_consistent" not in keys:
        output.append("db_consistent:")
    if not ordering:
        output.insert(output.index("db_consistent:") + 1, f"  ordering: {int(not existing)}")
    return "\n".join([*output, "heads:", f"- '{sha}'", ""])


def commit_settings(db, names):
    marks = ",".join("?" for _ in names)
    settings = {}
    for name, value in db.execute(f"SELECT name,value FROM settings WHERE name IN ({marks})", names):
        require(name in names and name not in settings)
        settings[name] = value
    return settings


def _keywords(db):
    settings = commit_settings(db, ("commit_ref_keywords", "commit_cross_project_ref", "commit_update_keywords"))
    words = (settings.get("commit_ref_keywords", "refs,references,IssueID") or "").split(",")
    wildcard = "*" in (word.strip() for word in words)
    raw = settings.get("commit_update_keywords")
    if raw not in (None, "", "--- []\n"):
        require(raw.startswith("---\n"))
        for line in raw.splitlines()[1:]:
            match = re.fullmatch(r"(?:- |  )([a-z_]+):(?: (.*))?", line)
            require(match)
            if match[1] == "keywords" and match[2] not in (None, "", "''", '""'):
                words.extend(_literal(match[2]).split(","))
    words = [re.escape(word.strip()) for word in words if word.strip() and word.strip() != "*"]
    require(len(words) <= 256)
    prefix = "|".join(words) or r"(?!)"
    keyword = r"(" + prefix + r")[\s:]+"
    if wildcard:
        keyword = "(?:" + keyword + ")?"
    start = re.compile(r"(?:^|(?<=[\s(\[,-]))" + keyword + r"(?=#)", re.I)
    return start, settings.get("commit_cross_project_ref") == "1"


def _references(message, keywords):
    consumed = 0
    for match in keywords[0].finditer(message):
        position = match.end()
        action = (match[1] or "").lower()
        if position < consumed:
            continue
        while match := REFERENCE.match(message, position):
            if len(match[1]) <= 19 and 0 < int(match[1]) < 2**63:
                yield int(match[1]), action, match[2]
            consumed = match.end()
            separator = SEPARATOR.match(message, consumed)
            if not separator:
                break
            position = separator.end()


def _author(db, rid, author):
    known = db.execute("""SELECT u.id FROM changesets c LEFT JOIN users u ON u.id=c.user_id AND u.type='User'
        WHERE c.repository_id=? AND c.committer=? ORDER BY c.committed_on DESC,c.id DESC LIMIT 1""",
        (rid, author)).fetchone()
    if known and known[0]:
        return known[0]
    match = re.fullmatch(r"([^<]+)(?:<(.*)>)?", author.strip())
    if not match:
        return None
    name, mail = match[1].strip(), match[2]
    user = db.execute("""SELECT id FROM users WHERE type='User' AND lower(login)=?
        ORDER BY login=? DESC,id LIMIT 1""", (name.lower(), name)).fetchone()
    if not user and mail:
        user = db.execute("""SELECT u.id FROM users u JOIN email_addresses e ON e.user_id=u.id
            WHERE u.type='User' AND lower(e.address)=? ORDER BY u.id LIMIT 1""", (mail.lower(),)).fetchone()
    return user[0] if user else None


def _link(db, repo, revision, change_id, keywords, *, subversion=False, effects=None, uid=None):
    identity = "cs.revision" if subversion else "cs.scmid"
    vendor = "Repository::Subversion" if subversion else "Repository::Git"
    # One link per issue. Distinct time annotations still run in message order.
    seen = {}
    for number, action, hours in _references(revision.message, keywords):
        if number in seen:
            if effects and seen[number]:
                effects(revision, uid, number, action, hours)
            continue
        # MySQL cannot read the insert target in this nested duplicate check.
        # The caller holds the writer lock throughout both statements.
        eligible = db.execute(f"""SELECT i.id FROM issues i
            JOIN projects p ON p.id=i.project_id JOIN projects owner ON owner.id=?
            WHERE i.id=? AND (? OR p.id=owner.id OR (p.lft<owner.lft AND p.rgt>owner.rgt)
                OR (owner.lft<p.lft AND owner.rgt>p.rgt)) AND NOT EXISTS (
                SELECT 1 FROM changesets_issues ci JOIN changesets cs ON ci.changeset_id=cs.id
                JOIN repositories r ON r.id=cs.repository_id WHERE ci.issue_id=i.id AND {identity}=?
                AND r.url=? AND (r.root_url=? OR (r.root_url IS NULL AND ? IS NULL))
                AND r.type=?)""",
            (repo["project_id"], number, keywords[1], revision.sha, repo["url"],
             repo["root_url"], repo["root_url"], vendor)).fetchone()
        seen[number] = bool(eligible)
        if eligible:
            if effects:
                effects(revision, uid, number, action, hours)
            db.execute("INSERT INTO changesets_issues(changeset_id,issue_id) VALUES(?,?)", (change_id, number))


def save(db, repo, revisions, ref, head, *, effects=None):
    """Host workers always use the reference-only default and corresponding grants."""
    rid = repo["id"]
    existing = db.execute("SELECT 1 FROM changesets WHERE repository_id=? LIMIT 1", (rid,)).fetchone()
    extra = _heads(repo["extra_info"], head, bool(existing))
    keywords = _keywords(db)
    encoding = repo["path_encoding"] or "utf-8"
    authors = {}
    for revision in revisions:
        if db.execute("SELECT 1 FROM changesets WHERE repository_id=? AND scmid=? LIMIT 1",
                      (rid, revision.sha)).fetchone():
            continue
        if revision.author not in authors:
            authors[revision.author] = _author(db, rid, revision.author)
        change_id = db.execute("""INSERT INTO changesets
            (repository_id,revision,scmid,committer,committed_on,commit_date,comments,user_id)
            VALUES(?,?,?,?,?,?,?,?)""",
            (rid, revision.sha, revision.sha, revision.author, stamp(revision.committed),
             revision.committed.date().isoformat(), revision.message, authors[revision.author])).lastrowid
        for parent in revision.parents:
            row = db.execute("SELECT id FROM changesets WHERE repository_id=? AND scmid=?",
                             (rid, parent)).fetchone()
            require(row)
            db.execute("INSERT INTO changeset_parents(changeset_id,parent_id) VALUES(?,?)", (change_id, row[0]))
        db.executemany("INSERT INTO changes(changeset_id,action,path) VALUES(?,?,?)",
                       [(change_id, action, path.decode(encoding, errors="replace")) for action, path in revision.paths])
        _link(db, repo, revision, change_id, keywords, effects=effects, uid=authors[revision.author])
    db.execute("""UPDATE repositories SET extra_info=?,git_host_checkpoint_ref=?,git_host_checkpoint_sha=?
        WHERE id=?""", (extra, ref, head, rid))
