"""SQLite helpers: connection, table creation, upgrades of older databases."""
import os
import sqlite3
from datetime import datetime, timedelta, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("FUND_DB", os.path.join(BASE_DIR, "fund.db"))
SCHEMA_PATH = os.path.join(BASE_DIR, "schema.sql")

DEFAULT_CATEGORIES = ["Food", "Travel", "Salary", "Bills", "Shopping"]
PAYMENT_TYPES = ["Cash", "UPI", "Credit Card", "Debit Card", "Bank Account"]
GUEST_LIFETIME_HOURS = 24


def get_db():
    """Open a connection. Rows behave like dicts (row['name'])."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def utc_now_text():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def ensure_default_categories(conn, user_id):
    """Give a user the five starter categories (existing ones are left alone)."""
    for name in DEFAULT_CATEGORIES:
        conn.execute("INSERT OR IGNORE INTO categories (user_id, name) VALUES (?, ?)", (user_id, name))


def prune_unused_categories(conn, user_id=None):
    """Delete categories that no transaction uses (the built-in defaults are kept).

    Called after a transaction is deleted or moved to another category (for that user),
    and once at startup for everyone. Returns the names that were removed.
    The caller commits.
    """
    marks = ",".join("?" * len(DEFAULT_CATEGORIES))
    sql = f"""SELECT id, name FROM categories
              WHERE id NOT IN (SELECT DISTINCT category_id FROM transactions)
                AND name NOT IN ({marks})"""          # NOCASE: 'food' counts as 'Food'
    params = list(DEFAULT_CATEGORIES)
    if user_id is not None:
        sql += " AND user_id = ?"
        params.append(user_id)
    rows = conn.execute(sql, params).fetchall()
    for r in rows:
        conn.execute("DELETE FROM categories WHERE id = ?", (r["id"],))
    return [r["name"] for r in rows]


def purge_expired_guests(conn):
    """Guest workspaces are temporary: delete the ones older than GUEST_LIFETIME_HOURS
    together with their records (ON DELETE CASCADE)."""
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=GUEST_LIFETIME_HOURS)).strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("DELETE FROM users WHERE is_guest = 1 AND created_at < ?", (cutoff,))


def _columns(conn, table):
    return [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]


def _migrate(conn):
    """Upgrade databases created by earlier versions of the app."""
    # payment type (added with receipts / vouchers)
    if "payment_type" not in _columns(conn, "transactions"):
        marks = ", ".join(f"'{p}'" for p in PAYMENT_TYPES)
        conn.execute(f"ALTER TABLE transactions ADD COLUMN payment_type TEXT CHECK (payment_type IN ({marks}))")

    # accounts: records and categories now belong to a user
    if "user_id" not in _columns(conn, "categories"):
        conn.commit()
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.executescript("""
            CREATE TABLE categories_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
                name TEXT NOT NULL COLLATE NOCASE,
                UNIQUE (user_id, name)
            );
            INSERT INTO categories_new (id, name) SELECT id, name FROM categories;
            DROP TABLE categories;
            ALTER TABLE categories_new RENAME TO categories;
        """)
        conn.execute("PRAGMA foreign_keys = ON")
    if "user_id" not in _columns(conn, "transactions"):
        conn.execute("ALTER TABLE transactions ADD COLUMN user_id INTEGER REFERENCES users(id) ON DELETE CASCADE")
    # Older records have no owner yet: the first account created takes them over (see auth.py)

    # accounts log in by email address (earlier versions used a phone number)
    if "email" not in _columns(conn, "users"):
        conn.execute("ALTER TABLE users ADD COLUMN email TEXT COLLATE NOCASE")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email ON users(email)")

    conn.execute("CREATE INDEX IF NOT EXISTS idx_tx_user_date ON transactions(user_id, date_time)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cat_user ON categories(user_id)")


def init_db(seed=True):
    """Create tables if missing, upgrade older databases, and tidy up leftovers."""
    conn = get_db()
    with open(SCHEMA_PATH, encoding="utf-8") as f:
        conn.executescript(f.read())
    _migrate(conn)
    purge_expired_guests(conn)
    prune_unused_categories(conn)
    conn.execute("DELETE FROM auth_events WHERE ts < strftime('%s','now') - 86400")
    conn.commit()
    conn.close()
