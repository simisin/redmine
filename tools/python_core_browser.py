# SPDX-License-Identifier: GPL-2.0-or-later
"""Opt-in browser account flows, separate from Rails cookies and REST credentials."""

import re
import secrets
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from html import escape

from python_catalog import WriteOperation, browser_snapshot
from python_core_account_links import LOST, REGISTER, RESEND, account_policy, enabled
from python_core_agile import AGILE, agile_page
from python_core_auth import Caller
from python_core_browser_sessions import (
    COOKIE_PATTERN, BrowserRedirect, BrowserSession, check_token, cookie_header, csrf, end_session, local_user, new_session,
    _stamp, enrollment_required, password_due, rotate_session, session_user, settings,
)
from python_core_pairing import ACTIVATE, SELECT
from python_core_twofa import CONFIRM, VERIFY, challenge as start_challenge, pending
from python_core_browser_relations import RELATION_FORM, relation_request
from python_core_reactions import REACTION_FORM, reaction_request
from python_core_browser_watchers import WATCHER_FORM, watcher_request
from python_core_journal_actions import JOURNAL_DIFF, QUOTE_FORM, journal_diff, quote_request
from python_core_journal_editor import JOURNAL_FORM, journal_request
from python_core_calendar import CALENDAR_PATH, read_calendar
from python_core_email_addresses import address_operation, address_page
from python_core_gantt import GANTT_PATH, GANTT_SAVE, read_gantt, save_gantt
from python_core_issue_bulk_form import page
from python_core_issue_editor import ISSUE_EDITOR_PATH, ISSUE_NEW_PATH, issue_editor
from python_core_issue_list import ISSUE_LIST_PATH, read_issue_list
from python_core_issue_reports import REPORT_PATH, read_issue_report
from python_core_issue_view import ISSUE_VIEW_PATH, read_issue_view
from python_core_my_page import dashboard_fields, personal_page
from python_core_personal_account import BrowserForm, _render, _save
from python_core_projects import InvalidProjectQuery, ProjectUnavailable
from python_core_time_html import _hidden
from python_core_user_deletion import can_remove_self
from python_core_user_editor import STYLE, _editor, _submission
from python_core_user_mail import enqueue_changes
from python_core_user_policy import user_policy
from python_core_user_writes import _password, _update, load_account
from python_core_wiki import WikiRedirect
from python_core_wiki_admin import WIKI_ADMIN_PATH, wiki_admin
from python_core_wiki_editor import WIKI_EDITOR_PATH, wiki_editor
from python_core_wiki_export import WikiDocument, read_wiki_view
from python_core_wiki_history import WIKI_HISTORY_PATH, read_wiki_history
from python_core_wiki_render import _start
from python_core_writes import WriteResponse, check_form_request, decode_body, form_action, identifier, unique_fields, validation_messages

OPERATIONS = {
    "/login": WriteOperation.BROWSER_LOGIN,
    CONFIRM: WriteOperation.BROWSER_SESSION,
    VERIFY: WriteOperation.BROWSER_TWOFA,
    "/logout": WriteOperation.BROWSER_TOKENS,
    "/my/account": WriteOperation.BROWSER_ACCOUNT,
    "/my/password": WriteOperation.BROWSER_PASSWORD,
    "/my/api_key": WriteOperation.BROWSER_KEYS,
    "/my/atom_key": WriteOperation.BROWSER_KEYS,
}
DASHBOARD_FEATURES = frozenset({
    "account", "issues", "queries", "time_entries", "news", "documents", "activity",
    "repository", "wiki", "files", "messages",
})
EMAIL_GRANTS = {
    WriteOperation.ADD_EMAIL: WriteOperation.BROWSER_ADD_EMAIL,
    WriteOperation.TOGGLE_EMAIL: WriteOperation.BROWSER_TOGGLE_EMAIL,
    WriteOperation.DELETE_EMAIL: WriteOperation.BROWSER_DELETE_EMAIL,
}
KEYS = {"/my/api_key": ("api", "API key"), "/my/atom_key": ("feeds", "Feeds key")}
TITLES = {VERIFY: "Verify sign-in", "/login": "Sign in", "/logout": "Sign out", "/my/password": "Change password"}
FORM_STYLE = STYLE + """
main{max-width:32rem;margin:6vh auto}form{display:grid;gap:1rem}code{overflow-wrap:anywhere}
nav{display:flex;flex-wrap:wrap;gap:1rem}input{box-sizing:border-box;width:100%}
"""
CURRENT = '<input type="password" name="password" autocomplete="current-password" required>'


def _document(doc, cookie=None):
    headers = doc.headers() + [(b"referrer-policy", b"same-origin")]
    if cookie is not None:
        headers.append(cookie_header(cookie))
    return doc.status, doc.content, headers


def _redirect(path, cookie=None):
    headers = [(b"location", path.encode("ascii")), (b"referrer-policy", b"same-origin")]
    if cookie is not None:
        headers.append(cookie_header(cookie))
    return 302, b"", headers


def _form(path, token, *, status=200, errors=(), due=False, links=None):
    title = KEYS[path][1] if path in KEYS else TITLES[path]
    parts = [_start(title, FORM_STYLE), f"<h1>{title}</h1>"]
    parts.extend(f'<p role="alert">{escape(error)}</p>' for error in errors)
    if due:
        parts.append("<p>Please change your password before continuing.</p>")
    parts.extend([f'<form action="{path}" method="post">', _hidden("authenticity_token", token)])
    if path == "/login":
        parts.extend(['<label>Login<input name="username" autocomplete="username" required></label>',
                      f"<label>Password{CURRENT}</label>"])
    elif path == VERIFY:
        parts.append('<label>Authenticator or backup code<input name="twofa_code" type="password" '
                     'autocomplete="one-time-code" maxlength="128" required autofocus></label>')
    elif path != "/logout":
        parts.append(f"<label>Current password{CURRENT}</label>")
    if path == "/my/password":
        for name, caption in (("new_password", "New password"), ("new_password_confirmation", "Confirm password")):
            parts.append(f'<label>{caption}<input type="password" name="{name}" autocomplete="new-password" required></label>')
    if path in KEYS:
        parts.extend(['<button name="intent" value="show">Show key</button>',
                      '<p>Resetting this key stops clients using the previous key.</p>',
                      '<button name="intent" value="reset">Reset key</button>'])
    else:
        parts.append(f"<button>{title}</button>")
    if path == VERIFY:
        parts.append('<button name="cancel" value="1" formnovalidate>Start over</button>')
    parts.append("</form>")
    if links:
        parts.append("<nav>")
        for url, label in ((REGISTER, "Register"), (LOST, "Lost password"), (RESEND, "Resend activation email")):
            if enabled(url, links):
                parts.append(f'<a href="{url}">{label}</a>')
        parts.append("</nav>")
    if path not in ("/login", VERIFY):
        parts.append('<nav><a href="/my/account">My account</a> <a href="/logout">Sign out</a></nav>')
    return page(parts, status)


def _email_fields(headers, host, body, path, aid, secret, form_token):
    check_form_request(headers, host)
    fields = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=unique_fields,
                         max_form_fields=5)
    received = fields.pop("authenticity_token", "")
    password = fields.pop("password", None)
    if password is None or "\x00" in password:
        raise InvalidProjectQuery
    operation = address_operation("POST", aid, fields)
    check_token(secret, received, form_token(path, operation, fields["revision"]))
    return operation, fields, password


def _fields(headers, host, body, path, secret):
    check_form_request(headers, host)
    pairs = decode_body(headers, body, json_fields=None, xml_fields=None, form_fields=list, max_form_fields=4096)
    auth = {"authenticity_token", "password"}
    fields = unique_fields([(k, v) for k, v in pairs if k in auth])
    received = fields.pop("authenticity_token", "")
    check_token(secret, received, csrf(secret, host, path))
    rest = [(k, v) for k, v in pairs if k not in auth]
    if path == "/my/account":
        meta, data = _submission(rest)
        if set(meta) != {"revision", "_method"} or meta["_method"] != "put":
            raise InvalidProjectQuery
        fields.update(revision=meta["revision"], data=data)
    else:
        fields.update(unique_fields(rest))
    expected = {
        VERIFY: {"twofa_code"}, "/login": {"username", "password"}, "/logout": set(), "/my/account": {"revision", "data", "password"},
        "/my/password": {"password", "new_password", "new_password_confirmation"},
    }
    if path == VERIFY and fields.get("cancel") == "1" and fields.keys() <= {"cancel", "twofa_code"}:
        return {"cancel": "1"}
    if fields.keys() != expected.get(path, {"password", "intent"}):
        raise InvalidProjectQuery
    if any("\x00" in fields.get(k, "") for k in ("username", "password", "new_password", "new_password_confirmation")):
        raise InvalidProjectQuery
    if path in KEYS and fields["intent"] not in ("show", "reset"):
        raise InvalidProjectQuery
    return fields


def _change_password(db, user, fields, token, language, now):
    old, address = load_account(db, user["id"])
    if address is None:
        raise ProjectUnavailable
    new = fields["new_password"]
    if not new.strip() or new == fields["password"]:
        return _form("/my/password", token, status=422, errors=["Choose a different, nonblank password."])
    values = dict(old, must_change_passwd=False)
    attrs = {"password": new, "password_confirmation": fields["new_password_confirmation"]}
    errors = []
    _password(db, user["id"], attrs, old, values, address["address"], user_policy(db), errors)
    if errors:
        messages = validation_messages(db, user["id"], language, errors)
        return _form("/my/password", token, status=422, errors=messages)
    _update(db, user["id"], old, values, new, address, address["address"], now)
    enqueue_changes(db, user["login"], user["id"], old, values, address, address["address"], True, False)
    return None


def _key(db, path, uid, intent, now):
    action, title = KEYS[path]
    rows = db.execute("SELECT value FROM tokens WHERE user_id=? AND action=? LIMIT 2", (uid, action)).fetchall()
    if len(rows) > 1:
        raise ValueError("Ambiguous access key")
    if intent == "reset" or not rows:
        db.execute("DELETE FROM tokens WHERE user_id=? AND action=?", (uid, action))
        value = secrets.token_hex(20)
        stamp = now.replace(tzinfo=None).isoformat(" ")
        db.execute("INSERT INTO tokens(user_id,action,value,created_on,updated_on) VALUES(?,?,?,?,?)",
                   (uid, action, value, stamp, stamp))
    else:
        value = rows[0][0]
    if not isinstance(value, str) or not re.fullmatch("[A-Za-z0-9]{1,255}", value):
        raise ValueError("Invalid access key")
    return page([_start(title, FORM_STYLE), f"<h1>{title}</h1>", f"<p><code>{value}</code></p>",
                 '<a href="/my/account">My account</a>'])


def _account(db, user, fields, browser, language, host, now, dashboard):
    caller = Caller(user, None)
    old, address = load_account(db, caller.uid)
    editor = _editor(db, caller, caller.uid, old, address, groups=False, personal=True)
    editor.show_emails = address is not None
    if fields is None:
        return _document(_render(editor, dashboard, browser=browser))
    if fields["revision"] != editor.revision:
        return _document(page([_start("Account changed", STYLE), '<h1>Account changed</h1>',
                               '<a href="/my/account">Reload the form</a>'], 409))
    result = _save(db, editor, address, fields["data"], language, "html", dashboard, browser=browser)
    if result.status != 302:
        return _document(result)
    # A primary email change removes all login tokens, including this one.
    if browser.primary_changed:
        return _redirect("/my/account", new_session(db, host, user, now))
    return _redirect("/my/account")


def _cookie(headers, credential):
    # Cross-origin navigation can omit Strict cookies. Do not overwrite an unseen session.
    if any(k == b"sec-fetch-site" and v not in (b"none", b"same-origin") for k, v in headers):
        raise ProjectUnavailable
    secret = b""
    if credential:
        match = COOKIE_PATTERN.fullmatch(credential[1]) if credential[0] == b"cookie" else None
        if not match:
            raise ProjectUnavailable
        secret = match[1]
    return secret


def browser_response(result, *, workspace=None):
    """Apply local browser headers to shared HTML handlers and their redirects."""
    if isinstance(result, BrowserRedirect):
        return _redirect(result.path, result.cookie)
    if isinstance(result, WriteResponse):
        return result.status, result.body, (*result.response_headers("html"), (b"referrer-policy", b"same-origin"))
    if workspace and result.format == "html":
        nav = b"<main>" + workspace.workspace_nav().encode()
        result = replace(result, content=result.content.replace(b"<main>", nav, 1))
    return _document(result)


def workspace_session(host, headers, credential, dashboard, schedules, agile_mode, file_mode, time_mode, query_writes,
                      issue_actions, project_links, roadmap, project_files, wiki_mode, wiki_admin_enabled, content_files,
                      search, *, user_directory=False, imports=frozenset(), attachment_mode="off",
                      attachment_edits=frozenset(), git_hosts=False, factor_admin=False, repository_fetch=None):
    return BrowserSession(host, _cookie(headers, credential), dashboard, schedules, agile_mode != "off",
                          file_mode, time_mode, query_writes, issue_actions, project_links, roadmap, project_files, wiki_mode,
                          wiki_admin_enabled, content_files, search, user_directory=user_directory, imports=imports,
                          attachment_mode=attachment_mode, attachment_edits=attachment_edits, git_hosts=git_hosts,
                          factor_admin=factor_admin, repository_fetch=repository_fetch)


def browser_wiki_request(database, session, route, method, query, headers, body, language, thumbnails,
                         issues, writable, files):
    origin = "https://" + session.host.decode("ascii")
    if route.re is WIKI_ADMIN_PATH:
        result = wiki_admin(database, session, route, method, query, headers, body, files)
    elif route.re is WIKI_EDITOR_PATH:
        result = wiki_editor(database, route, method, None, query, headers, body, language, host=session.host,
                             files=files, thumbnails=thumbnails, downloads=files is not None,
                             issue_links=issues, session=session)
        if isinstance(result, WriteResponse):
            return result.status, result.body, result.response_headers("json")
    else:
        if route.re is WIKI_HISTORY_PATH:
            result = read_wiki_history(database, route, query, False, origin, thumbnails, language, session=session)
            if isinstance(result, bytes):
                result = WikiDocument(result, "html", None)
        else:
            result = read_wiki_view(database, route, query, False, origin, thumbnails, language, session=session,
                                    editor_enabled=writable, issue_links=issues, files=files)
        if isinstance(result, WikiDocument) and not result.filename:
            # Strict cookies need a same-origin initiator for links and inline images.
            # Keep the opaque sandbox on downloaded HTML, and disable scripts on both.
            policy = result.policy.replace(b"; sandbox", b"; sandbox allow-same-origin")
            nav = b"<main>" + session.workspace_nav().encode()
            result = replace(result, content=result.content.replace(b"<main>", nav, 1), policy=policy)
    if isinstance(result, WikiRedirect):
        return _redirect(result.location.decode("ascii"))
    return _document(result)


def browser_issue_request(database, session, route, query, headers, language, agile_mode, writes, method, body,
                          files, thumbnails, *, navigation=None, repository_enabled=False, gantt_preferences=False, relation_mode="off",
                          watcher_mode="off", reaction_mode="off", journal_edits=False):
    host = session.host
    downloads = session.issue_files != "off"
    wiki_enabled = session.wiki_mode != "off"
    if not downloads and not session.wiki_mode.endswith("+files"):
        thumbnails = "none"
    storage = files if session.issue_files == "read+write" else None
    args = (database, route, query, False, "https://" + host.decode("ascii"), thumbnails, language)
    try:
        if route.re is AGILE and session.agile:
            doc = agile_page(database, route, method, None, query, headers, body, host=host,
                             writable=agile_mode == "edit", editor="update" in writes, session=session)
            if isinstance(doc, WriteResponse):
                return doc.status, doc.body, doc.response_headers("html")
        elif route.re in (ISSUE_EDITOR_PATH, ISSUE_NEW_PATH):
            doc = issue_editor(database, route, method, None, query, headers, body, language,
                               host=host, files=storage, downloads=downloads, thumbnails=thumbnails,
                               allow_time=session.time_writable,
                               wiki_enabled=wiki_enabled, creating=route.re is ISSUE_NEW_PATH, session=session)
            if isinstance(doc, WriteResponse):
                if navigation and route.re is ISSUE_EDITOR_PATH and route["id"] and method == "POST" and doc.status == 204:
                    navigation.edited(session, int(route["id"]))
                return doc.status, doc.body, doc.response_headers("json")
        elif route.re is REPORT_PATH:
            doc = read_issue_report(*args, credential=None, session=session)
        elif route.re is ISSUE_LIST_PATH:
            doc = read_issue_list(*args, credential=None, session=session, creation_enabled="create" in writes,
                                  navigation=navigation if method == "GET" else None,
                                  bulk_enabled="update" in writes, delete_enabled="delete" in session.issue_actions,
                                  downloads=downloads, queries_enabled=True, query_writes=session.query_writes)
        elif route.re is JOURNAL_DIFF:
            doc = journal_diff(database, session, route, query, language)
        elif route.re is QUOTE_FORM and "update" in writes:
            return browser_response(quote_request(database, session, route, method, query, headers, body, language))
        elif route.re is JOURNAL_FORM and journal_edits:
            return browser_response(journal_request(database, session, route, method, headers, body))
        elif route.re is REACTION_FORM and reaction_mode == "edit":
            return browser_response(reaction_request(database, session, route, method, query, headers, body))
        elif route.re is WATCHER_FORM and watcher_mode == "edit":
            return browser_response(watcher_request(database, session, route, method, query, headers, body))
        elif route.re is RELATION_FORM and relation_mode == "edit":
            return browser_response(relation_request(database, session, route, method, query, headers, body, language))
        elif route.re is ISSUE_VIEW_PATH:
            doc = read_issue_view(*args, credential=None, session=session,
                                  navigation=navigation, remember=method == "GET",
                                  wiki_enabled=wiki_enabled, files=files,
                                  relation_mode=relation_mode, watcher_mode=watcher_mode, journal_edits=journal_edits,
                                  reaction_mode=reaction_mode,
                                  repository_enabled=repository_enabled,
                                  time_enabled=session.time_mode != "off", time_writable=session.time_writable,
                                  editor_enabled="update" in writes, creation_enabled="create" in writes)
        elif session.schedules and gantt_preferences and route.re is GANTT_SAVE:
            doc = save_gantt(database, route, method, None, query, headers, body, host=host,
                             queries_enabled=True, session=session)
            if isinstance(doc, WriteResponse):
                return doc.status, doc.body, doc.response_headers("html")
        elif session.schedules and route.re in (GANTT_PATH, CALENDAR_PATH):
            options = dict(credential=None, session=session, queries_enabled=True, query_writes=session.query_writes)
            if route.re is GANTT_PATH:
                doc = read_gantt(*args, preferences_enabled=gantt_preferences, **options)
            else:
                doc = read_calendar(*args, roadmap_enabled=session.roadmap, **options)
        else:
            raise ProjectUnavailable
    except BrowserRedirect as redirect:
        if method == "POST" and route.re in (ISSUE_EDITOR_PATH, ISSUE_NEW_PATH):
            return 401, b"", []
        return _redirect(redirect.path, redirect.cookie)
    return _document(doc)


def _finish_login(db, host, user, policy, now):
    target = "/my/password" if password_due(user, policy, now) else "/my/account"
    return _redirect(target, new_session(db, host, user, now, login=True))


def _verify_factor(db, host, secret, policy, now, fields, attempts, authenticator):
    row = pending(db, host, secret, now, consume=fields is not None)
    if not row:
        return _redirect("/login", b"" if secret.startswith(b"t") else None)
    user = local_user(db, policy, uid=row["user_id"], allow_totp=True)
    if not user or user["twofa_scheme"] != "totp":
        return _redirect("/login", b"")
    if fields is None:
        return _document(_form(VERIFY, csrf(secret, host, VERIFY)))
    if "cancel" in fields:
        return _redirect("/login", b"")
    if attempts.limited(user["login"]):
        return _document(page([_start("Sign in", FORM_STYLE), '<a href="/login">Try again later</a>'], 429), b"")
    if authenticator.verify(db, user, fields["twofa_code"], now):
        return _finish_login(db, host, user, policy, now)
    attempts.failed(user["login"])
    attempt = int(secret[1:2])
    if attempt >= 3:
        return _redirect("/login", b"")
    replacement = start_challenge(db, host, user["id"], row["created_on"], attempt + 1)
    return _document(_form(VERIFY, csrf(replacement, host, VERIFY), status=401,
                           errors=["Check your code and try again."]), replacement)


def browser_request(database, host, path, method, credential, headers, body, language, attempts, address_route,
                    personal, dashboard_mode, issue_links, time_links, project_links, user_admin=False, group_admin=False,
                    role_admin=False, workflow_admin=False, field_admin=False, *, manage_emails=False, authenticator=None,
                    registration=False, self_delete=False, site_admin=False):
    secret = _cookie(headers, credential)
    post = method == "POST"
    if path == "/login" and not post and not authenticator and secret.startswith((b"st.", b"t")):
        secret = b""
    operation = WriteOperation.BROWSER_SESSION
    retry = path
    if personal:
        fields = None
        if post:
            if dashboard_mode != "edit":
                raise ProjectUnavailable
            fields = dashboard_fields(headers, host, body)
            check_token(secret, fields.pop("authenticity_token", ""), csrf(secret, host, path))
            operation = WriteOperation.BROWSER_DASHBOARD
    elif address_route:
        uid = identifier(address_route["uid"])
        aid = identifier(address_route["id"]) if address_route["id"] else None
        retry = f"/users/{uid}/email_addresses"

        def form_token(action, change, revision):
            return csrf(secret, host, form_action(action, change.name, revision))

        change, fields = None, {}
        if post:
            change, fields, password = _email_fields(headers, host, body, path, aid, secret, form_token)
            operation = EMAIL_GRANTS[change]
    else:
        fields = _fields(headers, host, body, path, secret) if post else None
        if post:
            operation = OPERATIONS[path]
            password = fields.get("password")
    with browser_snapshot(database, operation) as db:
        now = datetime.now(UTC)
        if path == "/logout" and post:
            end_session(db, host, secret)
            return _redirect("/login", b"")
        policy = settings(db)
        if path in (CONFIRM, VERIFY):
            return _verify_factor(db, host, secret, policy, now, fields, attempts, authenticator)
        manage = bool(authenticator and authenticator.manage and policy.get("twofa", "1") != "0")
        restricted = manage and secret.startswith((b"e.", b"q"))
        user = session_user(db, host, secret, policy, now)
        if restricted and (path == "/my/password" or path == "/login" and not post):
            proof = pending(db, host, secret, now, consume=False, enrollment=True)
            if proof:
                subject = local_user(db, policy, uid=proof["user_id"], enrolling=True)
                if subject:
                    if password_due(subject, policy, now):
                        if not secret.startswith(b"e."):
                            return _redirect("/login", b"")
                        if path == "/login":
                            return _redirect("/my/password")
                        user = subject
                    else:
                        return _redirect(SELECT if secret.startswith(b"e.") else ACTIVATE + "/confirm")
        if path == "/login":
            links = account_policy(db) if registration else None
            if user:
                return _redirect("/my/password" if password_due(user, policy, now) else "/my/account")
            if not post:
                if pending(db, host, secret, now, consume=False):
                    return _redirect(CONFIRM)
                challenge = secret if secret.startswith(b"p") else b"p" + secrets.token_hex(32).encode()
                return _document(_form(path, csrf(challenge, host, path), links=links), challenge)
            if not secret.startswith(b"p"):
                raise ProjectUnavailable
            login = fields["username"].strip()
            if not 1 <= len(login) <= 255:
                raise InvalidProjectQuery
            user = local_user(db, policy, login=login, allow_totp=authenticator is not None, enrolling=manage)
            status = attempts.verify(login, fields["password"], user)
            if status != 200:
                message = "Try again later." if status == 429 else "Unable to sign in."
                return _document(_form(path, csrf(secret, host, path), status=status, errors=[message], links=links))
            if user["twofa_scheme"] == "totp":
                return _redirect(CONFIRM, start_challenge(db, host, user["id"], _stamp(now)))
            if manage and enrollment_required(db, policy, user):
                target = "/my/password" if password_due(user, policy, now) else SELECT
                return _redirect(target, start_challenge(db, host, user["id"], _stamp(now), stage="e"))
            return _finish_login(db, host, user, policy, now)
        if not user:
            return _redirect("/login", b"" if secret.startswith(b"s") else None)
        token = csrf(secret, host, path)
        if path == "/logout":
            return _document(_form(path, token))
        due = password_due(user, policy, now)
        if due and path != "/my/password":
            return _redirect("/my/password")
        if personal:
            enabled = DASHBOARD_FEATURES | {"issue_links"} if issue_links else DASHBOARD_FEATURES
            if project_links:
                enabled = enabled | {"directory", "project_links"}
            if time_links:
                enabled = enabled | {"time_links"}
            if dashboard_mode == "edit":
                enabled = enabled | {"preferences"}
            result = personal_page(db, Caller(user, None), personal, fields, language, enabled,
                                   form_token=partial(csrf, secret, host))
            return _redirect("/my/page") if result.status == 302 else _document(result)
        api = policy.get("rest_api_enabled") == "1"
        if path == "/my/api_key" and not api:
            raise ProjectUnavailable
        if post:
            status = attempts.verify(user["login"], password, user)
            if status != 200:
                message = "Try again later." if status == 429 else "Check your current password."
                return _document(page([_start("Verification failed", FORM_STYLE), f'<p role="alert">{message}</p>',
                                       f'<a href="{retry}">Try again</a>'], status))
        if address_route:
            result = address_page(db, Caller(user, None), uid, aid, change, fields, language,
                                  admin_enabled=manage_emails, form_token=form_token)
            if result.status != 302:
                return _document(result)
            # Removing another user's address revokes only the subject's logins.
            renew = change is WriteOperation.DELETE_EMAIL and uid == user["id"]
            replacement = new_session(db, host, user, now) if renew else None
            return _redirect(retry, replacement)
        if path == "/my/account":
            browser = BrowserForm(token, api, issue_links, time_links=time_links, project_links=project_links,
                                  user_admin=user_admin and bool(user["admin"]), group_admin=group_admin and bool(user["admin"]),
                                  role_admin=role_admin and bool(user["admin"]),
                                  workflow_admin=workflow_admin and bool(user["admin"]),
                                  site_admin=site_admin and bool(user["admin"]),
                                  self_delete=self_delete and can_remove_self(db, user),
                                  field_admin=field_admin and bool(user["admin"]), factor_management=manage)
            return _account(db, user, fields, browser, language, host, now, dashboard_mode != "off")
        if not post:
            return _document(_form(path, token, due=due))
        if path == "/my/password":
            failure = _change_password(db, user, fields, token, language, now)
            if failure:
                return _document(failure)
            if restricted:
                return _redirect(SELECT, start_challenge(db, host, user["id"], _stamp(now), stage="e"))
            return _redirect("/my/account", new_session(db, host, user, now))
        document = _key(db, path, user["id"], fields["intent"], now)
        replacement = rotate_session(db, host, secret, user["id"]) if fields["intent"] == "reset" else None
        return _document(document, replacement)
