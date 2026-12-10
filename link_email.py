"""Attach an email address to an account created with the old phone-number login.

    python link_email.py 9876543210 you@gmail.com

After this the person logs in (and resets the password) with that email address.
"""
import sys

import auth
import database


def main(argv):
    if len(argv) != 3:
        print(__doc__)
        return 1
    digits = "".join(ch for ch in argv[1] if ch.isdigit())[-10:]
    email = auth.normalize_email(argv[2])
    if len(digits) != 10 or email is None:
        print("Give a 10-digit phone number and a valid email address.")
        return 1
    database.init_db()
    conn = database.get_db()
    try:
        user = conn.execute("SELECT id, name FROM users WHERE phone LIKE ?", ("%" + digits,)).fetchone()
        if user is None:
            print("No account found with that phone number.")
            return 1
        if auth.get_user_by_email(conn, email):
            print("That email address is already used by another account.")
            return 1
        conn.execute("UPDATE users SET email = ? WHERE id = ?", (email, user["id"]))
        conn.commit()
        print(f"Done: {user['name']} can now log in with {email}.")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
