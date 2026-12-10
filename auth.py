"""Accounts, passwords, guest workspaces, OTP password reset and rate limiting.

Security choices (kept simple on purpose):
* Passwords are stored only as salted PBKDF2 hashes (werkzeug).
* OTPs are 6 random digits, valid 10 minutes, stored only as a keyed hash (HMAC),
  allow 5 wrong tries, and every new OTP cancels the previous one.
* Failed logins and OTP requests are rate limited per email address.
* Changing the password logs out every other session of that account.
* Errors never reveal whether an email address has an account (login, forgot password).
"""
import hashlib
import hmac
import re
import secrets
import time

from werkzeug.security import check_password_hash, generate_password_hash

import database

HASH_METHOD = "pbkdf2:sha256:600000"

OTP_TTL = 10 * 60                 # seconds an OTP stays valid
OTP_MAX_WRONG = 5
OTP_REQUESTS_PER_HOUR = 3
OTP_RESEND_COOLDOWN = 60          # seconds
LOGIN_MAX_FAILS = 5
LOGIN_WINDOW = 15 * 60            # seconds
RESET_SESSION_TTL = 10 * 60       # time allowed to type the new password after the OTP is verified

PASSWORD_MIN = 8
PASSWORD_MAX = 128

_secret = b"unset"


def configure(secret_key):
    """Called once by the app with its secret key (used to key the OTP hashes)."""
    global _secret
    _secret = secret_key.encode() if isinstance(secret_key, str) else secret_key


def now():
    return time.time()


class Throttled(Exception):
    """Too many attempts. str(exception) is the message for the user."""


# ------------------------------------------------------------- validation
_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
    r"@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$")


def normalize_email(raw):
    """Lower-cased, trimmed email address, or None if it is not a valid address.
    googlemail.com is the same mailbox as gmail.com, so it is stored as gmail.com."""
    s = str(raw or "").strip().lower()
    if not s or len(s) > 254 or " " in s or s.count("@") != 1:
        return None
    local, domain = s.split("@")
    if len(local) > 64 or not _EMAIL_RE.match(s):
        return None
    if domain == "googlemail.com":
        s = f"{local}@gmail.com"
    return s


def mask_email(email):
    """asha.rao@gmail.com -> a***@gmail.com"""
    local, _, domain = email.partition("@")
    return f"{local[:1]}***@{domain}"


def clean_person_name(raw):
    name = " ".join(str(raw or "").split())
    if len(name) < 2:
        return None, "Enter your name (at least 2 characters)."
    if len(name) > 60:
        return None, "Name must be 60 characters or fewer."
    if any(ord(ch) < 32 for ch in name) or "<" in name or ">" in name:
        return None, "Name contains characters that are not allowed."
    return name, None


def check_password(password, confirm=None, email=None):
    """Returns an error message, or None when the password is acceptable."""
    if len(password) < PASSWORD_MIN:
        return f"Password must be at least {PASSWORD_MIN} characters."
    if len(password) > PASSWORD_MAX:
        return f"Password must be {PASSWORD_MAX} characters or fewer."
    if email and password.lower() in (email, email.split("@")[0]):
        return "Password must not be your email address."
    if password.isdigit() and len(set(password)) == 1:
        return "Choose a stronger password."
    if confirm is not None and password != confirm:
        return "The two passwords do not match."
    return None


def hash_password(password):
    return generate_password_hash(password, method=HASH_METHOD)


# ------------------------------------------------------------------ users
def get_user(conn, user_id):
    return conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()


def get_user_by_email(conn, email):
    return conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()


def _claim_legacy_data(conn, user_id):
    """Records saved before accounts existed have no owner. The first real account takes them."""
    legacy = conn.execute("SELECT id, name FROM categories WHERE user_id IS NULL").fetchall()
    for c in legacy:
        mine = conn.execute("SELECT id FROM categories WHERE user_id = ? AND name = ?",
                            (user_id, c["name"])).fetchone()
        if mine:
            conn.execute("UPDATE transactions SET category_id = ? WHERE category_id = ?", (mine["id"], c["id"]))
            conn.execute("DELETE FROM categories WHERE id = ?", (c["id"],))
        else:
            conn.execute("UPDATE categories SET user_id = ? WHERE id = ?", (user_id, c["id"]))
    conn.execute("UPDATE transactions SET user_id = ? WHERE user_id IS NULL", (user_id,))


def _real_user_count(conn):
    return conn.execute("SELECT COUNT(*) FROM users WHERE is_guest = 0").fetchone()[0]


def create_user(conn, name, email, password):
    """Create an account. Raises ValueError('email_taken') if the address is already registered."""
    if get_user_by_email(conn, email):
        raise ValueError("email_taken")
    user_id = conn.execute(
        "INSERT INTO users (name, email, password_hash, created_at) VALUES (?, ?, ?, ?)",
        (name, email, hash_password(password), database.utc_now_text())).lastrowid
    if _real_user_count(conn) == 1:
        _claim_legacy_data(conn, user_id)
    database.ensure_default_categories(conn, user_id)
    return user_id


def create_guest(conn):
    database.purge_expired_guests(conn)
    user_id = conn.execute(
        "INSERT INTO users (name, is_guest, created_at) VALUES ('Guest', 1, ?)",
        (database.utc_now_text(),)).lastrowid
    database.ensure_default_categories(conn, user_id)
    return user_id


def upgrade_guest(conn, user_id, name, email, password):
    """A guest signs up: keep their records and turn the workspace into a real account."""
    if get_user_by_email(conn, email):
        raise ValueError("email_taken")
    conn.execute(
        "UPDATE users SET name = ?, email = ?, password_hash = ?, is_guest = 0 WHERE id = ? AND is_guest = 1",
        (name, email, hash_password(password), user_id))
    if _real_user_count(conn) == 1:
        _claim_legacy_data(conn, user_id)
    return user_id


def delete_user(conn, user_id):
    """Removes the user and everything they own (used when a guest exits)."""
    conn.execute("DELETE FROM users WHERE id = ?", (user_id,))


def guest_expired(user):
    if not user["is_guest"]:
        return False
    cutoff = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(now() - database.GUEST_LIFETIME_HOURS * 3600))
    return user["created_at"] < cutoff


# ---------------------------------------------------------- rate limiting
def _record(conn, key):
    conn.execute("INSERT INTO auth_events (key, ts) VALUES (?, ?)", (key, now()))


def _count(conn, key, window):
    return conn.execute("SELECT COUNT(*) FROM auth_events WHERE key = ? AND ts > ?",
                        (key, now() - window)).fetchone()[0]


def _last(conn, key):
    row = conn.execute("SELECT MAX(ts) FROM auth_events WHERE key = ?", (key,)).fetchone()
    return row[0]


def _clear(conn, key):
    conn.execute("DELETE FROM auth_events WHERE key = ?", (key,))


# ------------------------------------------------------------------ login
def authenticate(conn, email, password):
    """Returns the user row, or None for a wrong email / password.
    Raises Throttled after too many failed attempts."""
    key = f"login:{email}"
    if _count(conn, key, LOGIN_WINDOW) >= LOGIN_MAX_FAILS:
        raise Throttled("Too many failed attempts. Please try again in 15 minutes, or reset your password.")
    user = get_user_by_email(conn, email)
    # Always run a hash check so a missing account takes about as long as a wrong password
    stored = user["password_hash"] if user and user["password_hash"] else _dummy_hash()
    ok = check_password_hash(stored, password) and user is not None and not user["is_guest"]
    if not ok:
        _record(conn, key)
        return None
    _clear(conn, key)
    return user


_dummy = {}


def _dummy_hash():
    if HASH_METHOD not in _dummy:
        _dummy[HASH_METHOD] = hash_password(secrets.token_hex(8))
    return _dummy[HASH_METHOD]


# --------------------------------------------------------- forgot password
def _otp_hash(user_id, otp):
    return hmac.new(_secret, f"{user_id}:{otp}".encode(), hashlib.sha256).hexdigest()


def start_password_reset(conn, email):
    """Create an OTP for this email. Returns the OTP to send, or None if there is no
    account to send it to (the caller behaves the same either way).
    Raises Throttled when asked too often."""
    key = f"otp:{email}"
    last = _last(conn, key)
    if last is not None and now() - last < OTP_RESEND_COOLDOWN:
        raise Throttled("Please wait a minute before requesting another OTP.")
    if _count(conn, key, 3600) >= OTP_REQUESTS_PER_HOUR:
        raise Throttled("Too many OTP requests. Please try again in an hour.")
    _record(conn, key)

    user = get_user_by_email(conn, email)
    if user is None or user["is_guest"]:
        return None
    conn.execute("UPDATE password_resets SET used = 1 WHERE user_id = ? AND used = 0", (user["id"],))
    otp = f"{secrets.randbelow(10 ** 6):06d}"
    conn.execute(
        "INSERT INTO password_resets (user_id, otp_hash, expires_at, created_at) VALUES (?, ?, ?, ?)",
        (user["id"], _otp_hash(user["id"], otp), now() + OTP_TTL, now()))
    return otp


def undo_otp_request(conn, email):
    """The email could not be sent (provider problem, not the user's fault): give the request back so
    failed sends do not use up the 3-per-hour allowance or the one-minute wait."""
    key = f"otp:{email}"
    conn.execute("DELETE FROM auth_events WHERE rowid = (SELECT rowid FROM auth_events WHERE key = ? "
                 "ORDER BY ts DESC LIMIT 1)", (key,))
    user = get_user_by_email(conn, email)
    if user:
        conn.execute("UPDATE password_resets SET used = 1 WHERE user_id = ? AND used = 0", (user["id"],))


def verify_otp(conn, email, otp):
    """Returns (user_id, None) when correct, else (None, message)."""
    generic = "That OTP is incorrect or has expired."
    otp = re.sub(r"\D", "", str(otp or ""))
    user = get_user_by_email(conn, email)
    if user is None or len(otp) != 6:
        return None, generic
    row = conn.execute(
        "SELECT * FROM password_resets WHERE user_id = ? AND used = 0 ORDER BY id DESC LIMIT 1",
        (user["id"],)).fetchone()
    if row is None or row["expires_at"] < now():
        return None, generic
    if row["attempts"] >= OTP_MAX_WRONG:
        return None, "Too many wrong attempts. Please request a new OTP."
    if hmac.compare_digest(row["otp_hash"], _otp_hash(user["id"], otp)):
        conn.execute("UPDATE password_resets SET used = 1 WHERE id = ?", (row["id"],))
        return user["id"], None
    attempts = row["attempts"] + 1
    conn.execute("UPDATE password_resets SET attempts = ?, used = ? WHERE id = ?",
                 (attempts, 1 if attempts >= OTP_MAX_WRONG else 0, row["id"]))
    if attempts >= OTP_MAX_WRONG:
        return None, "Too many wrong attempts. Please request a new OTP."
    return None, generic


def set_new_password(conn, user_id, password):
    """Saves the new password and signs out every other session of this account."""
    conn.execute("UPDATE users SET password_hash = ?, session_version = session_version + 1 WHERE id = ?",
                 (hash_password(password), user_id))
    conn.execute("UPDATE password_resets SET used = 1 WHERE user_id = ?", (user_id,))
    email = conn.execute("SELECT email FROM users WHERE id = ?", (user_id,)).fetchone()[0]
    if email:
        _clear(conn, f"login:{email}")
