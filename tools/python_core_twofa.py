# SPDX-License-Identifier: GPL-2.0-or-later
"""Browser challenges for Redmine accounts already enrolled in TOTP."""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
from datetime import timedelta
from pathlib import Path

from python_core_auth import _utc

CONFIRM = "/account/twofa/confirm"
VERIFY = "/account/twofa"


def factor_cookie(uid, attempt=None):
    prefix = "st" if attempt is None else f"t{attempt}"
    return f"{prefix}.{uid}.{secrets.token_hex(32)}".encode("ascii")


def bound_verifier(db, secret, host):
    """Invalidate outstanding proofs when the account credentials change."""
    uid = int(secret.split(b".")[1])
    if uid > 2**63 - 1:
        return None
    row = db.execute("""SELECT login,hashed_password,salt,twofa_totp_key FROM users
                        WHERE id=? AND type='User' AND twofa_scheme='totp'""", (uid,)).fetchone()
    if not row or not row["twofa_totp_key"]:
        return None
    binding = json.dumps([host.decode("ascii"), *row], separators=(",", ":")).encode()
    return hmac.new(secret, binding, hashlib.sha256).hexdigest()[:40]


def challenge(db, host, uid, stamp, attempt=1):
    secret = factor_cookie(uid, attempt)
    verifier = bound_verifier(db, secret, host)
    if not verifier:
        raise ValueError("Missing registered factor")
    db.execute("DELETE FROM tokens WHERE user_id=? AND action='python_twofa'", (uid,))
    db.execute("""INSERT INTO tokens(user_id,action,value,created_on,updated_on)
                  VALUES(?,'python_twofa',?,?,?)""", (uid, verifier, stamp, stamp))
    return secret


def pending(db, host, secret, now, *, consume):
    if not secret.startswith(b"t"):
        return None
    verifier = bound_verifier(db, secret, host)
    if not verifier:
        return None
    rows = db.execute("""SELECT id,user_id,created_on,value FROM tokens
                         WHERE action='python_twofa' AND value=? LIMIT 2""", (verifier,)).fetchall()
    if len(rows) != 1:
        return None
    row = rows[0]
    if row["user_id"] != int(secret.split(b".")[1]) or not hmac.compare_digest(row["value"], verifier):
        return None
    if consume:
        result = db.execute("DELETE FROM tokens WHERE id=? AND action='python_twofa' AND value=?",
                            (row["id"], verifier))
        if result.rowcount != 1:
            return None
    if not now - timedelta(minutes=2) < _utc(row["created_on"]) <= now:
        return None
    return row


def _backup(db, user, code):
    from python_core_user_mail import enqueue_backup_use

    rows = db.execute("""SELECT id,value FROM tokens WHERE user_id=? AND action='twofa_backup_code'
                         AND value=? LIMIT 2""", (user["id"], code)).fetchall()
    if len(rows) != 1 or not hmac.compare_digest(rows[0]["value"].encode(), code.encode()):
        return False
    deleted = db.execute("""DELETE FROM tokens WHERE id=? AND user_id=? AND action='twofa_backup_code'
                            AND value=?""", (rows[0]["id"], user["id"], code))
    if deleted.rowcount != 1:
        return False
    enqueue_backup_use(db, user)
    return True


class Authenticator:
    def __init__(self):
        from cryptography.hazmat.primitives.twofactor.totp import TOTP

        self.totp = TOTP
        self.key = None
        filename = os.environ.get("REDMINE_PYTHON_CORE_TWOFA_KEY_FILE")
        if filename is not None:
            from git_host_ingress_gateway import read_private_key

            if not Path(filename).is_absolute():
                raise ValueError("Expected an absolute private two-factor key path")
            self.key = read_private_key(filename)
            if not re.fullmatch(rb"[a-f0-9]{32}", self.key):
                raise ValueError("Expected the derived Rails database cipher key")

    def _seed(self, stored):
        # Redmine::Ciphering stores the encrypted Base32 value and IV separately.
        if not isinstance(stored, str) or len(stored) > 255:
            return None
        if stored.startswith("aes-256-cbc:"):
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
            from cryptography.hazmat.primitives.padding import PKCS7

            if not self.key:
                return None
            data, iv = stored.removeprefix("aes-256-cbc:").split("--")
            cipher = Cipher(algorithms.AES(self.key), modes.CBC(base64.b64decode(iv, validate=True))).decryptor()
            padded = cipher.update(base64.b64decode(data, validate=True)) + cipher.finalize()
            unpad = PKCS7(128).unpadder()
            stored = (unpad.update(padded) + unpad.finalize()).decode("ascii")
        if not re.fullmatch("[A-Za-z2-7]{26,128}", stored):
            return None
        return base64.b32decode(stored + "=" * (-len(stored) % 8), casefold=True)

    def verify(self, db, user, submitted, now):
        from cryptography.hazmat.primitives.hashes import SHA1

        uid = user["id"]
        row = db.execute("""SELECT twofa_totp_key,twofa_totp_last_used_at FROM users
                            WHERE id=? AND twofa_scheme='totp'""", (uid,)).fetchone()
        if not row or len(submitted) > 128:
            return False
        try:
            seed = self._seed(row[0])
        except ValueError:
            return False
        if not seed:
            return False
        code = "".join(submitted.split())
        if re.fullmatch("[a-fA-F0-9]{12}", code):
            return _backup(db, user, code.lower())
        if not re.fullmatch("[0-9]{6}", code):
            return False
        # Match ROTP's six digits, default digest and 30 seconds of backward drift.
        otp = self.totp(seed, 6, SHA1(), 30)
        current = int(now.timestamp()) // 30 * 30
        matched = None
        for step in (current - 30, current):
            if hmac.compare_digest(otp.generate(step), code.encode()):
                matched = step
        if matched is None or row[1] is not None and matched <= row[1]:
            return False
        result = db.execute("""UPDATE users SET twofa_totp_last_used_at=? WHERE id=? AND twofa_scheme='totp'
                               AND (twofa_totp_last_used_at IS NULL OR twofa_totp_last_used_at<?)""",
                            (matched, uid, matched))
        return result.rowcount == 1
