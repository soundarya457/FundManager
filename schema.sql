-- Accounts. Guests are temporary rows (is_guest = 1, no phone, no password).
CREATE TABLE IF NOT EXISTS users (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL,
    phone           TEXT    UNIQUE,                 -- legacy (older versions logged in by phone); no longer used
    email           TEXT    COLLATE NOCASE,         -- login name and OTP address (NULL for guests); unique, see database.py
    password_hash   TEXT,                           -- NULL for guests
    is_guest        INTEGER NOT NULL DEFAULT 0,
    session_version INTEGER NOT NULL DEFAULT 1,     -- bumped on password change: logs out old sessions
    created_at      TEXT    NOT NULL                -- UTC 'YYYY-MM-DD HH:MM:SS'
);

-- One-time passwords for "forgot password" (only a keyed hash of the OTP is stored).
CREATE TABLE IF NOT EXISTS password_resets (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    otp_hash   TEXT    NOT NULL,
    expires_at REAL    NOT NULL,
    attempts   INTEGER NOT NULL DEFAULT 0,
    used       INTEGER NOT NULL DEFAULT 0,
    created_at REAL    NOT NULL
);

-- Simple rate limiting (failed logins, OTP requests).
CREATE TABLE IF NOT EXISTS auth_events (
    key TEXT NOT NULL,
    ts  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_auth_events ON auth_events(key, ts);

-- Every user has their own categories.
-- COLLATE NOCASE makes "Food" and "food" the same category.
CREATE TABLE IF NOT EXISTS categories (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
    name    TEXT NOT NULL COLLATE NOCASE,
    UNIQUE (user_id, name)
);

-- Every transaction belongs to one user and points to a category by its ID, not its name.
-- So renaming a category updates all history automatically (the "cascade").
CREATE TABLE IF NOT EXISTS transactions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER REFERENCES users(id) ON DELETE CASCADE,
    date_time    TEXT    NOT NULL,                       -- 'YYYY-MM-DD HH:MM'
    type         TEXT    NOT NULL CHECK (type IN ('Income', 'Expense')),
    amount       REAL    NOT NULL CHECK (amount > 0),
    category_id  INTEGER NOT NULL,
    description  TEXT    NOT NULL DEFAULT '',
    payment_type TEXT    CHECK (payment_type IN ('Cash', 'UPI', 'Credit Card', 'Debit Card', 'Bank Account')),
    FOREIGN KEY (category_id) REFERENCES categories(id)
);

CREATE INDEX IF NOT EXISTS idx_tx_date ON transactions(date_time);
CREATE INDEX IF NOT EXISTS idx_tx_cat  ON transactions(category_id);
