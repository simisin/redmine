# SPDX-License-Identifier: GPL-2.0-or-later
"""Redmine registration and password recovery links shared by the browser and mail worker."""

import hashlib
import hmac
import json
import re
import secrets
from datetime import timedelta
from email.utils import make_msgid

from python_core_auth import _utc
from python_core_project_mail import mail_settings
from python_core_projects import ProjectUnavailable

REGISTER = "/account/register"
RESEND = "/account/activation_email"
ACTIVATE = "/account/activate"
LOST = "/account/lost_password"
LINKS = {"register": ACTIVATE, "recovery": LOST}
TOKEN_PATTERN = re.compile("[a-zA-Z0-9]{40}")


def account_policy(db):
    rows = db.execute("""
        SELECT name,value FROM settings WHERE name IN
          ('lost_password','self_registration','show_custom_fields_on_registration','force_default_language_for_loggedin')
    """).fetchall()
    policy = dict(rows)
    if len(policy) != len(rows) or any(value not in (("0", "1", "2", "3") if key == "self_registration"
                                                    else ("0", "1")) for key, value in rows):
        raise ValueError("Invalid account registration policy")
    return {"lost_password": "1", "self_registration": "2", "show_custom_fields_on_registration": "1",
            "force_default_language_for_loggedin": "0", **policy}


def enabled(path, policy):
    if path == LOST:
        return policy["lost_password"] == "1"
    if path == REGISTER:
        return policy["self_registration"] != "0"
    return policy["self_registration"] == "1"


def require_mail_origin(db, host):
    origin = mail_settings(db)[1]
    if origin.lower() != "https://" + host.decode("ascii"):
        raise ValueError("Configure a matching HTTPS account mail origin")
    return origin


def _binding(value, *parts):
    return hmac.new(value.encode("ascii"), json.dumps(parts).encode("ascii"), hashlib.sha256).hexdigest()


def issue_link(db, host, uid, login, address, action, stamp):
    origin = require_mail_origin(db, host)
    value = secrets.token_hex(20)
    db.execute("DELETE FROM tokens WHERE action=? AND user_id=?", (action, uid))
    db.execute("""INSERT INTO tokens(user_id,action,value,created_on,updated_on)
                  VALUES(?,?,?,?,?)""", (uid, action, value, stamp, stamp))
    # A queued delivery must never pick up a later token for the same account.
    binding = _binding(value, "mail", action, uid, login, address["id"], address["address"], origin)
    db.execute("""INSERT INTO python_user_notifications(
                      kind,actor_login,subject_login,user_id,address_id,address,message_id,event_address)
                  VALUES(?,?,?,?,?,?,?,?)""",
               (action, login, login, uid, address["id"], address["address"], make_msgid(domain="redmine.local"), binding))


def _current(db, action, now, *, uid=None, value=None):
    column = "user_id" if uid else "value"
    rows = db.execute(f"""
        SELECT t.id,t.action,t.value,t.created_on,t.user_id,u.login,u.status,u.auth_source_id,u.hashed_password,u.salt
        FROM tokens t JOIN users u ON u.id=t.user_id AND u.type='User'
        WHERE t.action=? AND t.{column}=? LIMIT 2
    """, (action, uid or value)).fetchall()
    if len(rows) != 1:
        return None
    row = rows[0]
    if (row["action"] != action or not TOKEN_PATTERN.fullmatch(row["value"] or "")
            or value and not hmac.compare_digest(row["value"], value)
            or row["auth_source_id"] is not None or row["status"] != (2 if action == "register" else 1)
            or not row["created_on"] or not now - timedelta(days=1) <= _utc(row["created_on"]) <= now):
        return None
    if value and db.execute("SELECT 1 FROM tokens WHERE action=? AND user_id=? AND id<>? LIMIT 1",
                            (action, row["user_id"], row["id"])).fetchone():
        return None
    return row


def delivery_link(db, job, origin, now):
    action = job["kind"]
    if not origin.startswith("https://") or not enabled(LINKS[action], account_policy(db)):
        return None
    row = _current(db, action, now, uid=job["user_id"])
    if not row or row["login"] != job["subject_login"]:
        return None
    expected = _binding(row["value"], "mail", action, row["user_id"], row["login"],
                        job["address_id"], job["address"], origin)
    if not hmac.compare_digest(expected, job["event_address"] or ""):
        return None
    return origin + LINKS[action] + "?token=" + row["value"]


def _proof(row, host, deadline):
    digest = _binding(row["value"], "confirm", row["action"], row["user_id"], row["login"], row["hashed_password"],
                      row["salt"], host.decode("ascii"), deadline)
    return f'{row["user_id"]}.{deadline}.{digest}'


def link_proof(db, host, action, query, now):
    match = re.fullmatch(rb"token=([A-Za-z0-9]{40})", query)
    if not match:
        raise ProjectUnavailable
    row = _current(db, action, now, value=match[1].decode("ascii"))
    if not row:
        raise ProjectUnavailable
    return _proof(row, host, int(now.timestamp()) + 900)


def check_proof(db, host, action, proof, now):
    match = re.fullmatch(r"([1-9][0-9]{0,18})[.]([0-9]{10})[.][a-f0-9]{64}", proof)
    if not match or int(match[1]) >= 2**63 or not now.timestamp() < int(match[2]) <= now.timestamp() + 900:
        raise ProjectUnavailable
    row = _current(db, action, now, uid=int(match[1]))
    if not row or not hmac.compare_digest(_proof(row, host, int(match[2])), proof):
        raise ProjectUnavailable
    return row
