# SPDX-License-Identifier: GPL-2.0-or-later
"""Local browser credentials and Redmine session rows on standalone databases."""

import hashlib
import hmac
import re
import secrets
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from python_catalog import WriteOperation, _boolean, anonymous_id, browser_snapshot
from python_core_auth import Caller, _utc
from python_core_projects import ProjectUnavailable
from python_core_server import SESSION_UPDATE
from python_core_twofa import bound_verifier, factor_cookie
from python_core_user_policy import password_digest
from python_trackers_route import _id

COOKIE = b"__Host-redmine-python"
COOKIE_PATTERN = re.compile(re.escape(COOKIE) + rb"=([ps][a-f0-9]{64}|(?:st|e|[tq][1-3])[.][1-9][0-9]{0,18}[.][a-f0-9]{64})")
COOKIE_FLAGS = b"; Path=/; Secure; HttpOnly; SameSite=Strict"


def cookie_header(secret):
    return (b"set-cookie", COOKIE + b"=" + (secret or b"; Max-Age=0") + COOKIE_FLAGS)


def csrf(secret, host, path):
    return hmac.new(secret, b"form:" + host + path.encode("ascii"), hashlib.sha256).hexdigest()


def check_token(secret, received, expected):
    if not secret or not hmac.compare_digest(received.encode(), expected.encode()):
        raise ProjectUnavailable


def _verifier(db, secret, host):
    if secret.startswith(b"st."):
        return bound_verifier(db, secret, host)
    # Fit the Redmine token column without making its value a usable browser cookie.
    return hashlib.sha256(b"session:" + host + b":" + secret).hexdigest()[:40]


class LoginAttempts:
    """Bound failed checks per application process. Called under the database writer lock."""

    def __init__(self):
        self.failures = deque()

    def limited(self, login):
        now = time.monotonic()
        while self.failures and self.failures[0][0] <= now - 60:
            self.failures.popleft()
        identity = login.casefold()
        return len(self.failures) >= 200 or sum(name == identity for _, name in self.failures) >= 5

    def failed(self, login):
        self.failures.append((time.monotonic(), login.casefold()))

    def verify(self, login, password, user):
        if self.limited(login):
            return 429
        expected = user["hashed_password"] if user else ""
        salt = user["salt"] if user else ""
        digest = password_digest(password, salt or "")
        matches = hmac.compare_digest(digest.encode(), (expected or "").encode())
        if not password or not user or not matches:
            self.failed(login)
            return 401
        return 200


def settings(db):
    rows = db.execute("""
        SELECT name,value FROM settings WHERE name IN
          ('twofa','session_lifetime','session_timeout','password_max_age','rest_api_enabled') LIMIT 6
    """).fetchall()
    policy = dict(rows)
    if len(policy) != len(rows) or policy.get("twofa", "1") not in ("0", "1", "2", "3"):
        raise ValueError("Unsupported browser settings")
    for key, ceiling in (("session_lifetime", 1440), ("session_timeout", 60), ("password_max_age", 999999)):
        raw = policy.get(key, "0")
        if not isinstance(raw, str) or not re.fullmatch("[0-9]{1,6}", raw):
            raise ValueError("Unsupported session duration")
        value = int(raw)
        policy[key] = value if key == "password_max_age" else min(value or ceiling, ceiling)
    return policy


def local_user(db, policy, *, login=None, uid=None, allow_totp=False, enrolling=False):
    condition = "lower(login)=lower(?)" if login is not None else "id=?"
    rows = db.execute(f"""
        SELECT id,login,admin,auth_source_id,status,twofa_scheme,salt,hashed_password,
               last_login_on,must_change_passwd,passwd_changed_on
        FROM users WHERE type='User' AND {condition} LIMIT 2
    """, (login if login is not None else uid,)).fetchall()
    if len(rows) != 1:
        return None
    user = rows[0]
    # Some server collations also ignore accents or trailing spaces.
    if login is not None and user["login"].casefold() != login.casefold():
        return None
    uid = _id(user["id"])
    if user["status"] != 1 or user["auth_source_id"] is not None or not user["hashed_password"]:
        return None
    if user["twofa_scheme"]:
        if allow_totp and user["twofa_scheme"] == "totp" and policy.get("twofa", "1") != "0":
            return user
        return None
    if not enrolling and enrollment_required(db, policy, user):
        return None
    return user


def enrollment_required(db, policy, user):
    if policy.get("twofa") == "0":
        return False
    if policy.get("twofa") == "2" or policy.get("twofa") == "3" and _boolean(user["admin"]):
        return True
    return bool(db.execute("""
        SELECT 1 FROM groups_users g JOIN users u ON u.id=g.group_id
        WHERE g.user_id=? AND u.twofa_required=TRUE LIMIT 1
    """, (user["id"],)).fetchone())


def password_due(user, policy, now):
    age = policy["password_max_age"]
    changed = user["passwd_changed_on"]
    return _boolean(user["must_change_passwd"]) or bool(age and (
        not changed or _utc(changed) < now - timedelta(days=age)
    ))


def _stamp(now):
    # Avoid rounding into the future on second-precision token columns.
    return now.replace(tzinfo=None, microsecond=0).isoformat(" ")


def new_session(db, host, user, now, *, login=False):
    uid = user["id"]
    stamp = _stamp(now)
    if login and (not user["last_login_on"] or _utc(user["last_login_on"]) <= now - timedelta(minutes=1)):
        db.execute("UPDATE users SET last_login_on=? WHERE id=?", (stamp, uid))
    # MySQL cannot delete from the same table as a limited subquery.
    # Both statements run under the exclusive writer lock.
    recent = db.execute("""
        SELECT id FROM tokens WHERE user_id=? AND action='session' ORDER BY updated_on DESC,id DESC LIMIT 10
    """, (uid,)).fetchall()
    if len(recent) == 10:
        db.execute("""
            DELETE FROM tokens WHERE user_id=? AND action='session' AND id NOT IN (?,?,?,?,?,?,?,?,?)
        """, (uid, *(row[0] for row in recent[:9])))
    secret = factor_cookie(uid) if user["twofa_scheme"] else b"s" + secrets.token_hex(32).encode()
    db.execute("""
        INSERT INTO tokens(user_id,action,value,created_on,updated_on) VALUES(?,'session',?,?,?)
    """, (uid, _verifier(db, secret, host), stamp, stamp))
    return secret


def rotate_session(db, host, secret, uid):
    """Invalidate submitted key forms without extending the session's original lifetime."""
    replacement = factor_cookie(uid) if secret.startswith(b"st.") else b"s" + secrets.token_hex(32).encode()
    result = db.execute("""
        UPDATE tokens SET value=? WHERE action='session' AND value=? AND user_id=?
    """, (_verifier(db, replacement, host), _verifier(db, secret, host), uid))
    if result.rowcount != 1:
        raise ValueError("Missing browser session")
    return replacement


def end_session(db, host, secret):
    db.execute("DELETE FROM tokens WHERE action='session' AND value=?", (_verifier(db, secret, host),))


def session_user(db, host, secret, policy, now, *, refresh=True):
    if not secret.startswith(b"s"):
        return None
    verifier = _verifier(db, secret, host)
    rows = db.execute("""
        SELECT id,user_id,created_on,updated_on,value FROM tokens WHERE action='session' AND value=? LIMIT 2
    """, (verifier,)).fetchall()
    if len(rows) != 1 or not hmac.compare_digest(rows[0]["value"].encode(), verifier.encode()):
        return None
    token = rows[0]
    born, used = _utc(token["created_on"]), _utc(token["updated_on"])
    if (not born <= used <= now or born <= now - timedelta(minutes=policy["session_lifetime"])
            or used <= now - timedelta(minutes=policy["session_timeout"])):
        return None
    verified = secret.startswith(b"st.")
    user = local_user(db, policy, uid=_id(token["user_id"]), allow_totp=verified)
    if verified and (not user or user["twofa_scheme"] != "totp" or int(secret.split(b".")[1]) != user["id"]):
        return None
    if refresh and user and used <= now - timedelta(minutes=1):
        db.execute(SESSION_UPDATE, (_stamp(now), token["id"]))
    return user


def login_required(db):
    rows = db.execute("SELECT value FROM settings WHERE name='login_required' LIMIT 2").fetchall()
    if len(rows) > 1 or rows and rows[0][0] not in ("0", "1"):
        raise ValueError("Invalid site login policy")
    return not rows or rows[0][0] != "0"


class BrowserRedirect(Exception):
    def __init__(self, path, cookie=None):
        self.path = path
        self.cookie = cookie


@dataclass(frozen=True)
class BrowserSession:
    host: bytes
    secret: bytes = field(repr=False)
    dashboard: bool
    schedules: bool
    agile: bool
    issue_files: str = "off"
    time_mode: str = "off"
    query_writes: bool = False
    issue_actions: frozenset[str] = frozenset()
    project_links: bool = False
    roadmap: bool = False
    project_files: bool = False
    wiki_mode: str = "off"
    wiki_admin: bool = False
    content_files: frozenset[str] = frozenset()
    search: bool = False
    user_directory: bool = False
    imports: frozenset[str] = frozenset()
    attachment_mode: str = "off"
    attachment_edits: frozenset[str] = frozenset()
    git_hosts: bool = False
    factor_admin: bool = False
    repository_fetch: object | None = None

    def attachment_link(self, collection, owner):
        if self.attachment_mode == "off" or self.visitor:
            return ""
        return f'<a href="/attachments/{collection}/{owner}/edit">Attachment details</a>'

    @property
    def time_writable(self):
        return self.time_mode in ("edit", "edit+files")

    def form_token(self, action):
        return csrf(self.secret, self.host, action)

    def check_form_token(self, action, received):
        check_token(self.secret, received, self.form_token(action))

    def navigation(self, *, home=True):
        links = [("/my/account", "My account"), ("/logout", "Sign out")]
        if self.dashboard:
            links.insert(0, ("/my/page", "My page"))
        if self.search:
            links.insert(0, ("/search", "Search"))
        if self.project_links:
            links.insert(0, ("/projects", "Projects"))
        if home:
            links.insert(0, ("/", "Home"))
        return links

    @property
    def visitor(self):
        return not self.secret.startswith(b"s")

    def workspace_nav(self):
        if self.visitor:
            return '<nav aria-label="Workspace"><a href="/">Home</a> <a href="/login">Sign in</a></nav>'
        links = "".join(f'<a href="{url}">{label}</a>' for url, label in self.navigation())
        return f'<nav aria-label="Workspace">{links}</nav>'

    @contextmanager
    def public_read(self, path):
        """Only home and news allow visitors. Never downgrade a signed-in cookie."""
        if not self.visitor:
            with self.snapshot(path) as (db, caller):
                login_required(db)
                yield db, caller
            return
        with browser_snapshot(path, WriteOperation.BROWSER_SESSION) as db:
            if login_required(db):
                raise BrowserRedirect("/login")
            anonymous_id(db)
            yield db, None

    @contextmanager
    def snapshot(self, path, operation=None):
        """Authenticate inside the reader's transaction, with no public fallback."""
        with browser_snapshot(path, operation or WriteOperation.BROWSER_SESSION) as db:
            yield db, self.authenticate(db, refresh=True)

    def authenticate(self, db, *, refresh=False):
        now = datetime.now(UTC)
        policy = settings(db)
        user = session_user(db, self.host, self.secret, policy, now, refresh=refresh)
        if not user:
            raise BrowserRedirect("/login", b"" if self.secret.startswith(b"s") else None)
        if password_due(user, policy, now):
            raise BrowserRedirect("/my/password")
        return Caller(user, None)
