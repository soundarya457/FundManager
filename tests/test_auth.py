"""Accounts, guest mode, per-user data, CSRF, rate limiting and the OTP password reset."""
import os
import re
import sys
import urllib.error
from io import BytesIO

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as app_module
import auth
import auth_views
import database
import mailer
from app import app

EMAIL = "asha@gmail.com"
EMAIL2 = "ravi@gmail.com"


# ----------------------------------------------------------------- helpers
@pytest.fixture()
def anon(tmp_path, monkeypatch):
    """A visitor who is not logged in. CSRF protection is ON (as in real use)."""
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "auth.db"))
    monkeypatch.setattr(auth, "HASH_METHOD", "pbkdf2:sha256:1000")
    database.init_db()
    app.config.update(TESTING=True, CSRF_ENABLED=True)
    return app.test_client()


@pytest.fixture()
def clock(monkeypatch):
    """Control time: clock.advance(seconds)."""
    class Clock:
        t = 1_800_000_000.0
        def advance(self, seconds):
            self.t += seconds
    c = Clock()
    monkeypatch.setattr(auth, "now", lambda: c.t)
    return c


@pytest.fixture()
def texts(monkeypatch):
    """Capture the emails instead of sending them."""
    sent = []
    monkeypatch.setenv("MAIL_PROVIDER", "smtp")           # pretend a real provider is set up
    monkeypatch.setattr(mailer, "send_email", lambda to, subject, body: sent.append((to, body)))
    return sent


def token(client, page="/login"):
    html = client.get(page).get_data(as_text=True)
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


def post(client, path, data=None, page="/login", **kw):
    data = dict(data or {})
    data["csrf_token"] = token(client, page)
    return client.post(path, data=data, **kw)


def signup(client, name="Asha Rao", email="asha@gmail.com", password="secret123", confirm=None, **kw):
    return post(client, "/signup", {"name": name, "email": email, "password": password,
                                    "confirm": password if confirm is None else confirm},
                page="/signup", **kw)


def login(client, email="asha@gmail.com", password="secret123", **kw):
    return post(client, "/login", {"email": email, "password": password}, **kw)


def new_user(email=EMAIL, name="User", password="secret123"):
    conn = database.get_db()
    uid = auth.create_user(conn, name, email, password)
    conn.commit()
    conn.close()
    return uid


def session_client(user_id, sv=1):
    c = app.test_client()
    with c.session_transaction() as s:
        s["uid"], s["sv"] = user_id, sv
    return c


def add_tx(client, amount="100", ttype="Expense", category="Food", desc="", payment="Cash"):
    app.config["CSRF_ENABLED"] = False
    return client.post("/", data={"amount": amount, "type": ttype, "category": category, "description": desc,
                                  "date": "01-11-2026", "time": "10:30", "payment_type": payment},
                       follow_redirects=True)


def rows(table, where="1=1"):
    conn = database.get_db()
    out = [dict(r) for r in conn.execute(f"SELECT * FROM {table} WHERE {where}")]
    conn.close()
    return out


# ============================================================ login required
PROTECTED_GET = ["/", "/history", "/import", "/export", "/import/sample.csv", "/api/categories?q=f",
                 "/transactions/1/edit", "/transactions/1/document"]


@pytest.mark.parametrize("path", PROTECTED_GET)
def test_visitors_are_sent_to_the_login_page(anon, path):
    res = anon.get(path)
    assert res.status_code == 302 and "/login" in res.headers["Location"]


def test_login_remembers_the_page_you_wanted(anon):
    res = anon.get("/history?year=2026")
    assert "next=/history?year%3D2026" in res.headers["Location"] or "next=%2Fhistory%3Fyear%3D2026" in res.headers["Location"]
    new_user()
    res = post(anon, "/login", {"email": "ASHA@Gmail.com", "password": "secret123", "next": "/history?year=2026"})
    assert res.headers["Location"].endswith("/history?year=2026")


@pytest.mark.parametrize("bad_next", ["https://evil.example", "//evil.example", "/\\evil.example", "evil", "javascript:alert(1)"])
def test_next_parameter_never_leaves_the_site(anon, bad_next):
    new_user()
    res = post(anon, "/login", {"email": EMAIL, "password": "secret123", "next": bad_next})
    assert res.status_code == 302 and res.headers["Location"].endswith("/")
    assert "evil" not in res.headers["Location"]


def test_post_to_protected_page_without_login_goes_to_login(anon):
    res = anon.post("/transactions/1/delete", data={}, follow_redirects=True)
    assert "Please log in" in res.get_data(as_text=True)


def test_login_signup_forgot_pages_are_public(anon):
    for path in ("/login", "/signup", "/forgot"):
        assert anon.get(path).status_code == 200


def test_logged_in_user_is_sent_away_from_the_login_page(anon):
    new_user()
    c = session_client(1)
    assert c.get("/login").status_code == 302 and c.get("/signup").status_code == 302


def test_unknown_urls_are_a_plain_404(anon):
    assert anon.get("/no/such/page").status_code == 404


# ===================================================================== CSRF
def test_post_without_csrf_token_is_refused(anon):
    new_user()
    res = anon.post("/login", data={"email": EMAIL, "password": "secret123"})
    assert res.status_code == 400 and "could not be verified" in res.get_data(as_text=True)


def test_post_with_wrong_csrf_token_is_refused(anon):
    new_user()
    anon.get("/login")
    res = anon.post("/login", data={"email": EMAIL, "password": "secret123", "csrf_token": "forged"})
    assert res.status_code == 400


def test_token_from_another_session_is_refused(anon):
    new_user()
    other = app.test_client()
    stolen = token(other)
    anon.get("/login")
    assert anon.post("/login", data={"email": EMAIL, "password": "secret123", "csrf_token": stolen}).status_code == 400


def test_logged_in_actions_need_the_csrf_token_too(anon):
    uid = new_user()
    c = session_client(uid)
    add_tx(c)
    app.config["CSRF_ENABLED"] = True
    assert c.post("/transactions/1/delete", data={}).status_code == 400          # forged cross-site request
    assert len(rows("transactions")) == 1                                        # nothing was deleted
    res = post(c, "/transactions/1/delete", page="/history", follow_redirects=True)
    assert res.status_code == 200 and rows("transactions") == []


def test_every_form_on_every_page_carries_a_token(anon):
    uid = new_user()
    c = session_client(uid)
    add_tx(c)
    for page in ("/", "/history", "/import", "/transactions/1/edit"):
        html = c.get(page).get_data(as_text=True)
        forms = len(re.findall(r"<form[^>]*method=\"post\"", html))
        assert forms >= 1 and html.count('name="csrf_token"') >= forms, page
    for page in ("/login", "/signup", "/forgot"):
        html = anon.get(page).get_data(as_text=True)
        assert html.count('name="csrf_token"') >= len(re.findall(r"<form[^>]*method=\"post\"", html)), page


def test_logging_in_gives_a_fresh_session_and_token(anon):
    new_user()
    before = token(anon)
    login(anon)
    assert token(anon, "/") != before


# =================================================================== signup
def test_signup_creates_an_account_and_logs_in(anon):
    res = signup(anon, follow_redirects=True)
    html = res.get_data(as_text=True)
    assert "Account created. Welcome, Asha Rao." in html and "Asha Rao" in html
    user = rows("users")[0]
    assert user["email"] == "asha@gmail.com" and user["name"] == "Asha Rao" and user["is_guest"] == 0
    assert anon.get("/").status_code == 200                                        # logged in
    names = {r["name"] for r in rows("categories", f"user_id = {user['id']}")}
    assert names == set(database.DEFAULT_CATEGORIES)                               # starter categories


def test_password_is_stored_hashed_and_salted(anon):
    signup(anon, email="asha@gmail.com", password="correct horse 1")
    new_user(EMAIL2, password="correct horse 1")
    hashes = [u["password_hash"] for u in rows("users")]
    assert all("correct horse 1" not in h and h.startswith("pbkdf2:") for h in hashes)
    assert hashes[0] != hashes[1]                                                  # different salts


@pytest.mark.parametrize("kwargs, message", [
    (dict(name="A"), "Enter your name"),
    (dict(name="<script>x</script>"), "not allowed"),
    (dict(name="x" * 61), "60 characters or fewer"),
    (dict(email="12345"), "valid email address"),
    (dict(email="asha@gmail"), "valid email address"),
    (dict(email="a b@gmail.com"), "valid email address"),
    (dict(password="short1"), "at least 8 characters"),
    (dict(password="a" * 129), "128 characters or fewer"),
    (dict(password="11111111"), "stronger password"),
    (dict(password="asha@gmail.com"), "must not be your email address"),
    (dict(password="password123", confirm="different123"), "do not match"),
])
def test_signup_validation(anon, kwargs, message):
    html = signup(anon, follow_redirects=True, **kwargs).get_data(as_text=True)
    assert message in html
    assert rows("users") == []


def test_email_address_can_only_be_used_once(anon):
    signup(anon)
    anon.post("/logout", data={"csrf_token": token(anon, "/")})
    html = signup(anon, name="Someone Else", email=" Asha@GMAIL.com ", follow_redirects=True).get_data(as_text=True)
    assert "already exists" in html and len(rows("users")) == 1


@pytest.mark.parametrize("typed", ["asha@gmail.com", " ASHA@Gmail.COM ", "asha@googlemail.com"])
def test_email_spellings_all_mean_the_same_account(anon, typed):
    signup(anon, email=typed)
    assert rows("users")[0]["email"] == "asha@gmail.com"


# ==================================================================== login
def test_login_with_correct_details(anon):
    new_user()
    res = login(anon, follow_redirects=True)
    assert "Welcome back, User." in res.get_data(as_text=True)
    assert anon.get("/").status_code == 200


@pytest.mark.parametrize("email, password", [(EMAIL, "wrong-password"), ("nobody@gmail.com", "secret123")])
def test_wrong_password_and_unknown_email_get_the_same_message(anon, email, password):
    new_user()
    html = login(anon, email=email, password=password, follow_redirects=True).get_data(as_text=True)
    assert "Incorrect email or password." in html
    assert anon.get("/").status_code == 302


def test_invalid_email_format_is_explained(anon):
    html = login(anon, email="abc", follow_redirects=True).get_data(as_text=True)
    assert "valid email address" in html


def test_login_is_locked_after_five_failures_even_for_the_right_password(anon, clock):
    new_user()
    for _ in range(5):
        login(anon, password="nope-nope-1")
    html = login(anon, password="secret123", follow_redirects=True).get_data(as_text=True)
    assert "Too many failed attempts" in html and anon.get("/").status_code == 302
    clock.advance(16 * 60)                                                         # the lock wears off
    assert "Welcome back" in login(anon, follow_redirects=True).get_data(as_text=True)


def test_failed_logins_of_one_email_do_not_lock_another(anon):
    new_user()
    new_user(EMAIL2)
    for _ in range(5):
        login(anon, email=EMAIL, password="nope-nope-1")
    assert "Welcome back" in login(anon, email=EMAIL2, follow_redirects=True).get_data(as_text=True)


def test_a_successful_login_resets_the_failure_count(anon):
    new_user()
    for _ in range(4):
        login(anon, password="nope-nope-1")
    login(anon)
    anon.post("/logout", data={"csrf_token": token(anon, "/")})
    for _ in range(4):
        login(anon, password="nope-nope-1")
    assert "Welcome back" in login(anon, follow_redirects=True).get_data(as_text=True)


def test_logout_ends_the_session(anon):
    new_user()
    login(anon)
    res = post(anon, "/logout", page="/", follow_redirects=True)
    assert "You have been logged out." in res.get_data(as_text=True)
    assert anon.get("/").status_code == 302


def test_logout_needs_post_and_token(anon):
    new_user()
    login(anon)
    assert anon.get("/logout").status_code == 405
    assert anon.post("/logout", data={}).status_code == 400
    assert anon.get("/").status_code == 200                                        # still logged in


def test_session_cookie_is_httponly_and_samesite(anon):
    new_user()
    res = login(anon)
    cookie = res.headers.get("Set-Cookie", "")
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie


def test_deleted_account_is_logged_out_immediately(anon):
    uid = new_user()
    c = session_client(uid)
    assert c.get("/").status_code == 200
    conn = database.get_db()
    conn.execute("DELETE FROM users WHERE id = ?", (uid,))
    conn.commit()
    conn.close()
    assert c.get("/").status_code == 302


# ================================================================ guest mode
def start_guest(client):
    return post(client, "/guest", follow_redirects=True)


def test_guest_mode_opens_the_app_without_an_account(anon):
    html = start_guest(anon).get_data(as_text=True)
    assert "guest mode" in html.lower() and "Exit guest mode" in html and "Create an account" in html
    guest = rows("users")[0]
    assert guest["is_guest"] == 1 and guest["email"] is None and guest["password_hash"] is None
    assert anon.get("/history").status_code == 200


def test_guest_can_add_edit_export_and_print(anon):
    start_guest(anon)
    add_tx(anon, "250", "Income", "Salary", "pay")
    assert len(rows("transactions")) == 1
    app.config["CSRF_ENABLED"] = True
    assert anon.get("/transactions/1/document").status_code == 200
    assert anon.get("/export").status_code == 200
    assert "pay" in anon.get("/history").get_data(as_text=True)


def test_guest_data_is_deleted_when_the_guest_exits(anon):
    start_guest(anon)
    add_tx(anon)
    assert len(rows("transactions")) == 1
    post(anon, "/logout", page="/")
    assert rows("users") == [] and rows("transactions") == [] and rows("categories") == []


def test_guest_workspace_expires_after_24_hours(anon, clock, monkeypatch):
    start_guest(anon)
    conn = database.get_db()
    conn.execute("UPDATE users SET created_at = '2000-01-01 00:00:00'")             # pretend it is old
    conn.commit()
    conn.close()
    assert anon.get("/").status_code == 302                                         # session no longer valid
    database.init_db()                                                              # and startup cleans it away
    assert rows("users") == [] and rows("transactions") == []


def test_expired_guests_are_cleaned_when_a_new_guest_starts(anon):
    start_guest(anon)
    conn = database.get_db()
    conn.execute("UPDATE users SET created_at = '2000-01-01 00:00:00'")
    conn.commit()
    conn.close()
    other = app.test_client()
    start_guest(other)
    assert len(rows("users")) == 1                                                  # the old guest is gone


def test_a_guest_cannot_log_in_and_has_no_password(anon):
    start_guest(anon)
    other = app.test_client()
    html = login(other, email="", password="", follow_redirects=True).get_data(as_text=True)
    assert "valid email address" in html


def test_guest_who_signs_up_keeps_their_records(anon):
    start_guest(anon)
    add_tx(anon, "75", "Expense", "Pet Care", "dog food")
    app.config["CSRF_ENABLED"] = True
    html = signup(anon, name="Guest Turned User", follow_redirects=True).get_data(as_text=True)
    assert "Account created" in html and "dog food" in anon.get("/history").get_data(as_text=True)
    users = rows("users")
    assert len(users) == 1 and users[0]["is_guest"] == 0 and users[0]["email"] == "asha@gmail.com"
    other = app.test_client()
    assert "Welcome back" in login(other, follow_redirects=True).get_data(as_text=True)


def test_guest_signup_with_a_taken_number_keeps_the_guest_session(anon):
    new_user()
    start_guest(anon)
    html = signup(anon, email=EMAIL, follow_redirects=True).get_data(as_text=True)
    assert "already exists" in html
    assert anon.get("/").status_code == 200 and len([u for u in rows("users") if u["is_guest"]]) == 1


def test_guest_page_does_not_offer_guest_mode_again(anon):
    start_guest(anon)
    html = anon.get("/signup").get_data(as_text=True)
    assert "Continue as guest" not in html and "guest records will be kept" in html


# ============================================================ data isolation
def test_each_user_sees_only_their_own_records(anon):
    a, b = new_user(EMAIL, "A"), new_user(EMAIL2, "B")
    ca, cb = session_client(a), session_client(b)
    add_tx(ca, "111", "Income", "Salary", "secret of A")
    add_tx(cb, "222", "Expense", "Food", "secret of B")
    ha, hb = ca.get("/history").get_data(as_text=True), cb.get("/history").get_data(as_text=True)
    assert "secret of A" in ha and "secret of B" not in ha
    assert "secret of B" in hb and "secret of A" not in hb
    assert "₹111.00" in ca.get("/").get_data(as_text=True) and "₹111.00" not in cb.get("/").get_data(as_text=True)


def test_other_users_records_cannot_be_opened_edited_deleted_or_printed(anon):
    a, b = new_user(EMAIL, "A"), new_user(EMAIL2, "B")
    ca, cb = session_client(a), session_client(b)
    add_tx(ca, "111", "Expense", "Food", "private")
    tx_id = rows("transactions")[0]["id"]
    app.config["CSRF_ENABLED"] = False
    assert "Transaction not found" in cb.get(f"/transactions/{tx_id}/edit", follow_redirects=True).get_data(as_text=True)
    cb.post(f"/transactions/{tx_id}/edit", data={"amount": "1", "type": "Expense", "category": "Food", "description": "hacked",
                                               "date": "01-11-2026", "time": "10:30", "payment_type": "Cash"})
    cb.post(f"/transactions/{tx_id}/delete")
    assert "Transaction not found" in cb.get(f"/transactions/{tx_id}/document", follow_redirects=True).get_data(as_text=True)
    row = rows("transactions")[0]
    assert row["description"] == "private" and row["amount"] == 111 and row["user_id"] == a   # untouched


def test_export_contains_only_the_users_own_ledger(anon):
    from openpyxl import load_workbook
    a, b = new_user(EMAIL, "A"), new_user(EMAIL2, "B")
    add_tx(session_client(a), "111", "Income", "Salary", "mine")
    add_tx(session_client(b), "222", "Expense", "Food", "theirs")
    ws = load_workbook(BytesIO(session_client(a).get("/export").data))["Ledger"]
    assert ws.max_row == 2 and ws["F2"].value == "mine"


def test_categories_are_private_to_each_user(anon):
    a, b = new_user(EMAIL, "A"), new_user(EMAIL2, "B")
    ca, cb = session_client(a), session_client(b)
    add_tx(ca, "10", "Expense", "Therapy", "private category")
    assert "Therapy" in ca.get("/api/categories?q=ther").get_json()["items"]
    assert cb.get("/api/categories?q=ther").get_json()["items"] == []
    assert "Therapy" not in cb.get("/history").get_data(as_text=True)


def test_same_category_name_can_exist_for_both_users(anon):
    a, b = new_user(EMAIL, "A"), new_user(EMAIL2, "B")
    add_tx(session_client(a), category="Pet Care")
    add_tx(session_client(b), category="Pet Care")
    assert len(rows("categories", "name = 'Pet Care'")) == 2


def test_similar_category_warning_only_looks_at_your_own_categories(anon):
    a, b = new_user(EMAIL, "A"), new_user(EMAIL2, "B")
    add_tx(session_client(a), category="Gardening")
    html = add_tx(session_client(b), category="Gardens").get_data(as_text=True)
    assert "similar category already exists" not in html and "Transaction saved." in html


def test_deleting_my_transaction_never_removes_another_users_category(anon):
    a, b = new_user(EMAIL, "A"), new_user(EMAIL2, "B")
    ca, cb = session_client(a), session_client(b)
    add_tx(ca, category="Pet Care")
    add_tx(cb, category="Pet Care")
    app.config["CSRF_ENABLED"] = False
    ca.post("/transactions/1/delete")
    assert len(rows("categories", "name = 'Pet Care'")) == 1
    assert rows("categories", "name = 'Pet Care'")[0]["user_id"] == b


def test_import_goes_to_the_importing_user_only_and_duplicates_are_per_user(anon):
    a, b = new_user(EMAIL, "A"), new_user(EMAIL2, "B")
    csv_text = "Date,Type,Amount,Category,Description\n13-11-2026,Income,5,Salary,shared row\n"
    app.config["CSRF_ENABLED"] = False
    for uid in (a, b):                                      # the same file for both: B's rows are not duplicates of A's
        res = session_client(uid).post("/import", data={"file": (BytesIO(csv_text.encode()), "x.csv"), "skip_duplicates": "1"},
                                       content_type="multipart/form-data")
        assert "1 transaction saved" in res.get_data(as_text=True)
    assert sorted(r["user_id"] for r in rows("transactions")) == sorted([a, b])


def test_startup_cleanup_keeps_every_users_default_categories(anon):
    new_user(EMAIL, "A")
    new_user(EMAIL2, "B")
    database.init_db()
    assert len(rows("categories")) == 10


def test_deleting_a_user_removes_their_data_only(anon):
    a, b = new_user(EMAIL, "A"), new_user(EMAIL2, "B")
    add_tx(session_client(a), category="Pet Care")
    add_tx(session_client(b), category="Pet Care")
    conn = database.get_db()
    auth.delete_user(conn, a)
    conn.commit()
    conn.close()
    assert [r["user_id"] for r in rows("transactions")] == [b]
    assert {r["user_id"] for r in rows("categories")} == {b}


# ============================================================ forgot password
def request_otp(client, texts, email="asha@gmail.com"):
    res = post(client, "/forgot", {"email": email}, page="/forgot", follow_redirects=True)
    return res.get_data(as_text=True), (re.search(r"\b(\d{6})\b", texts[-1][1]).group(1) if texts else None)


def verify(client, otp, **kw):
    return post(client, "/forgot/verify", {"otp": otp}, page="/forgot/verify", **kw)


def reset(client, password="brand-new-pass1", confirm=None, **kw):
    return post(client, "/forgot/reset", {"password": password, "confirm": password if confirm is None else confirm},
                page="/forgot/reset", **kw)


def test_full_password_reset_by_email_otp(anon, texts, clock):
    new_user(EMAIL, "Asha", "old-password-1")
    html, otp = request_otp(anon, texts)
    assert "6-digit OTP has been sent" in html and "Enter the OTP" in html
    assert texts[-1][0] == EMAIL and "OTP is " + otp in texts[-1][1] and "10 minutes" in texts[-1][1]

    res = verify(anon, otp)
    assert res.status_code == 302 and res.headers["Location"].endswith("/forgot/reset")
    res = reset(anon, follow_redirects=True)
    assert "Your password has been updated" in res.get_data(as_text=True)

    other = app.test_client()
    assert "Incorrect email or password." in login(other, password="old-password-1", follow_redirects=True).get_data(as_text=True)
    assert "Welcome back" in login(other, password="brand-new-pass1", follow_redirects=True).get_data(as_text=True)


def test_otp_is_six_digits_and_stored_only_as_a_hash(anon, texts):
    new_user()
    _, otp = request_otp(anon, texts)
    assert re.fullmatch(r"\d{6}", otp)
    row = rows("password_resets")[0]
    assert otp not in row["otp_hash"] and len(row["otp_hash"]) == 64


def test_unknown_email_gets_the_same_answer_and_no_email(anon, texts):
    html, _ = request_otp(anon, texts, email="nobody@gmail.com")
    assert "6-digit OTP has been sent" in html and "Enter the OTP" in html
    assert texts == [] and rows("password_resets") == []


def test_guest_accounts_do_not_exist_for_reset(anon, texts):
    start_guest(anon)
    other = app.test_client()
    html, _ = request_otp(other, texts)
    assert texts == []


def test_wrong_otp_is_refused(anon, texts):
    new_user()
    _, otp = request_otp(anon, texts)
    wrong = "000000" if otp != "000000" else "111111"
    html = verify(anon, wrong, follow_redirects=True).get_data(as_text=True)
    assert "incorrect or has expired" in html and "Enter the OTP" in html


def test_five_wrong_tries_cancel_the_otp_even_for_the_right_code(anon, texts):
    new_user()
    _, otp = request_otp(anon, texts)
    wrong = "000000" if otp != "000000" else "111111"
    for _ in range(5):
        verify(anon, wrong)
    html = verify(anon, otp, follow_redirects=True).get_data(as_text=True)
    assert "Too many wrong attempts" in html or "incorrect or has expired" in html
    assert anon.get("/forgot/reset").status_code == 302 and "/forgot" in anon.get("/forgot/reset").headers["Location"]


def test_otp_expires_after_ten_minutes(anon, texts, clock):
    new_user()
    _, otp = request_otp(anon, texts)
    clock.advance(10 * 60 + 1)
    assert "incorrect or has expired" in verify(anon, otp, follow_redirects=True).get_data(as_text=True)


def test_otp_works_just_before_it_expires(anon, texts, clock):
    new_user()
    _, otp = request_otp(anon, texts)
    clock.advance(9 * 60)
    assert verify(anon, otp).status_code == 302


def test_otp_cannot_be_used_twice(anon, texts):
    new_user()
    _, otp = request_otp(anon, texts)
    assert verify(anon, otp).headers["Location"].endswith("/forgot/reset")
    other = app.test_client()
    other.get("/forgot")
    with other.session_transaction() as s:
        s["otp_email"] = EMAIL
    assert "incorrect or has expired" in verify(other, otp, follow_redirects=True).get_data(as_text=True)


def test_new_otp_cancels_the_previous_one(anon, texts, clock):
    new_user()
    _, first = request_otp(anon, texts)
    clock.advance(61)
    post(anon, "/forgot/resend", page="/forgot/verify")
    second = re.search(r"\b(\d{6})\b", texts[-1][1]).group(1)
    assert len(texts) == 2
    if first != second:
        assert "incorrect or has expired" in verify(anon, first, follow_redirects=True).get_data(as_text=True)
    assert verify(anon, second).status_code == 302


def test_otp_requests_have_a_one_minute_cooldown(anon, texts, clock):
    new_user()
    request_otp(anon, texts)
    res = post(anon, "/forgot/resend", page="/forgot/verify", follow_redirects=True)
    assert "wait a minute" in res.get_data(as_text=True) and len(texts) == 1
    clock.advance(61)
    post(anon, "/forgot/resend", page="/forgot/verify")
    assert len(texts) == 2


def test_at_most_three_otps_per_hour_per_email(anon, texts, clock):
    new_user()
    for _ in range(3):
        request_otp(anon, texts)
        clock.advance(61)
    html = post(anon, "/forgot", {"email": EMAIL}, page="/forgot", follow_redirects=True).get_data(as_text=True)
    assert "Too many OTP requests" in html and len(texts) == 3
    clock.advance(3600)
    request_otp(anon, texts)
    assert len(texts) == 4


def test_rate_limit_message_is_the_same_for_unknown_emails(anon, texts, clock):
    for _ in range(3):
        request_otp(anon, texts, email="nobody@gmail.com")
        clock.advance(61)
    html = post(anon, "/forgot", {"email": "nobody@gmail.com"}, page="/forgot", follow_redirects=True).get_data(as_text=True)
    assert "Too many OTP requests" in html


def test_reset_page_cannot_be_opened_without_verifying_the_otp(anon, texts):
    new_user()
    assert anon.get("/forgot/reset").headers["Location"].endswith("/forgot")
    res = anon.post("/forgot/reset", data={"csrf_token": token(anon, "/forgot"), "password": "hacker-pass1", "confirm": "hacker-pass1"})
    assert res.status_code == 302 and "/forgot" in res.headers["Location"]
    assert "Welcome back" in login(app.test_client(), password="secret123", follow_redirects=True).get_data(as_text=True)


def test_verify_page_needs_a_started_reset(anon):
    assert anon.get("/forgot/verify").headers["Location"].endswith("/forgot")
    assert anon.post("/forgot/resend", data={"csrf_token": token(anon, "/forgot")}).headers["Location"].endswith("/forgot")


def test_reset_session_expires(anon, texts, clock):
    new_user()
    _, otp = request_otp(anon, texts)
    verify(anon, otp)
    tok = token(anon, "/forgot/reset")                         # the form was open while the session was valid
    clock.advance(11 * 60)
    res = anon.post("/forgot/reset", data={"csrf_token": tok, "password": "brand-new-pass1", "confirm": "brand-new-pass1"},
                    follow_redirects=True)
    assert "reset session has expired" in res.get_data(as_text=True)
    assert "Welcome back" in login(app.test_client(), password="secret123", follow_redirects=True).get_data(as_text=True)   # unchanged


@pytest.mark.parametrize("password, confirm, message", [
    ("short1", None, "at least 8 characters"),
    ("brand-new-pass1", "different-pass1", "do not match"),
    ("asha@gmail.com", None, "must not be your email address"),
])
def test_new_password_rules_apply_on_reset(anon, texts, password, confirm, message):
    new_user()
    _, otp = request_otp(anon, texts)
    verify(anon, otp)
    html = reset(anon, password, confirm, follow_redirects=True).get_data(as_text=True)
    assert message in html and "Set a new password" in html


def test_reset_logs_out_other_sessions_and_unlocks_the_account(anon, texts):
    uid = new_user(EMAIL, "Asha", "old-password-1")
    stolen_session = session_client(uid)                       # e.g. someone else is signed in
    assert stolen_session.get("/").status_code == 200
    for _ in range(5):
        login(app.test_client(), password="nope-nope-1")        # account is locked by failed attempts
    _, otp = request_otp(anon, texts)
    verify(anon, otp)
    reset(anon)
    assert stolen_session.get("/").status_code == 302           # old session no longer valid
    assert "Welcome back" in login(app.test_client(), password="brand-new-pass1", follow_redirects=True).get_data(as_text=True)


def test_reset_does_not_log_you_in_automatically(anon, texts):
    new_user()
    _, otp = request_otp(anon, texts)
    verify(anon, otp)
    reset(anon)
    assert anon.get("/").status_code == 302


def test_email_failure_is_reported_and_flow_does_not_continue(anon, monkeypatch):
    new_user()
    def boom(to, subject, body):
        raise mailer.MailError("provider down")
    monkeypatch.setattr(mailer, "send_email", boom)
    html = post(anon, "/forgot", {"email": EMAIL}, page="/forgot", follow_redirects=True).get_data(as_text=True)
    assert "could not send the email" in html and "Enter the OTP" not in html


def test_invalid_email_on_forgot_page(anon, texts):
    html = post(anon, "/forgot", {"email": "123"}, page="/forgot", follow_redirects=True).get_data(as_text=True)
    assert "email address you signed up with" in html and texts == []


def test_verify_page_shows_only_a_masked_email(anon, texts):
    new_user()
    request_otp(anon, texts)
    html = anon.get("/forgot/verify").get_data(as_text=True)
    assert "a***@gmail.com" in html and EMAIL not in html


# ============================================================ email addresses and the mail module
@pytest.mark.parametrize("raw, expected", [
    ("asha@gmail.com", "asha@gmail.com"), ("  Asha.Rao@Gmail.COM ", "asha.rao@gmail.com"),
    ("asha+fund@gmail.com", "asha+fund@gmail.com"), ("asha@googlemail.com", "asha@gmail.com"),
    ("a@b.co.in", "a@b.co.in"),
    ("", None), (None, None), ("asha", None), ("asha@", None), ("@gmail.com", None), ("asha@gmail", None),
    ("a b@gmail.com", None), ("a..b@gmail.com", None), (".a@gmail.com", None), ("a@@gmail.com", None),
    ("a@-gmail.com", None), ("x" * 65 + "@gmail.com", None), ("a@" + "b" * 250 + ".com", None),
])
def test_email_normalisation(raw, expected):
    assert auth.normalize_email(raw) == expected


def test_mask_email():
    assert auth.mask_email("asha.rao@gmail.com") == "a***@gmail.com"


def test_console_mail_provider_prints_and_sends_nothing(capsys, monkeypatch):
    monkeypatch.delenv("MAIL_PROVIDER", raising=False)
    for k in ("SMTP_USERNAME", "SMTP_PASSWORD", "BREVO_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    mailer.send_email("asha@gmail.com", "Subject here", "Your OTP is 123456")
    out = capsys.readouterr().out
    assert "asha@gmail.com" in out and "123456" in out and "nothing is really sent" in out


def test_unknown_mail_provider_is_an_error(monkeypatch):
    monkeypatch.setenv("MAIL_PROVIDER", "carrier-pigeon")
    with pytest.raises(mailer.MailError, match="Unknown MAIL_PROVIDER"):
        mailer.send_email("a@b.com", "s", "x")


def test_provider_is_picked_from_the_settings_that_are_present(monkeypatch):
    for k in ("MAIL_PROVIDER", "SMTP_USERNAME", "SMTP_PASSWORD", "BREVO_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    assert mailer.provider_name() == "console"
    monkeypatch.setenv("BREVO_API_KEY", "k")
    assert mailer.provider_name() == "brevo"
    monkeypatch.setenv("SMTP_USERNAME", "me@gmail.com")
    assert mailer.provider_name() == "brevo"                      # a username alone is not enough for SMTP
    monkeypatch.setenv("SMTP_PASSWORD", "pw")
    assert mailer.provider_name() == "smtp"


class FakeSMTP:
    """Stands in for smtplib.SMTP and records what the app does."""
    instances = []

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port, self.calls, self.sent, self.fail_login = host, port, [], None, False
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def ehlo(self):
        self.calls.append("ehlo")

    def starttls(self, context=None):
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append(("login", user, password))
        if self.fail_login:
            raise mailer.smtplib.SMTPAuthenticationError(535, b"bad credentials")

    def send_message(self, msg):
        self.sent = msg


def smtp_env(monkeypatch, **extra):
    FakeSMTP.instances = []
    for k in ("SMTP_HOST", "SMTP_PORT", "SMTP_FROM", "SMTP_STARTTLS", "MAIL_FROM"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("MAIL_PROVIDER", "smtp")
    monkeypatch.setenv("SMTP_USERNAME", "owner@gmail.com")
    monkeypatch.setenv("SMTP_PASSWORD", "abcd efgh ijkl mnop")      # Gmail shows App Passwords in groups
    for k, v in extra.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)


def test_gmail_smtp_uses_starttls_and_an_app_password(monkeypatch):
    smtp_env(monkeypatch)
    mailer.send_email("asha@gmail.com", "Your OTP", "Your OTP is 123456")
    server = FakeSMTP.instances[0]
    assert (server.host, server.port) == ("smtp.gmail.com", 587)
    assert "starttls" in server.calls and ("login", "owner@gmail.com", "abcdefghijklmnop") in server.calls
    assert server.calls.index("starttls") < server.calls.index(("login", "owner@gmail.com", "abcdefghijklmnop"))
    assert server.sent["To"] == "asha@gmail.com" and server.sent["Subject"] == "Your OTP"
    assert "owner@gmail.com" in server.sent["From"] and "123456" in server.sent.get_content()


def test_smtp_port_465_uses_ssl(monkeypatch):
    smtp_env(monkeypatch, SMTP_PORT="465")
    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", FakeSMTP)
    mailer.send_email("asha@gmail.com", "s", "x")
    assert FakeSMTP.instances[0].port == 465 and "starttls" not in FakeSMTP.instances[0].calls


def test_wrong_gmail_password_is_a_mail_error(monkeypatch):
    smtp_env(monkeypatch)
    monkeypatch.setattr(FakeSMTP, "login", lambda self, u, p: (_ for _ in ()).throw(
        mailer.smtplib.SMTPAuthenticationError(535, b"bad")))
    with pytest.raises(mailer.MailError, match="App Password"):
        mailer.send_email("asha@gmail.com", "s", "x")


def test_blocked_smtp_port_is_a_mail_error(monkeypatch):
    smtp_env(monkeypatch)
    def refuse(*a, **k):
        raise OSError("blocked")
    monkeypatch.setattr(mailer.smtplib, "SMTP", refuse)
    with pytest.raises(mailer.MailError, match="smtp.gmail.com:587"):
        mailer.send_email("asha@gmail.com", "s", "x")


def test_smtp_needs_its_settings(monkeypatch):
    monkeypatch.setenv("MAIL_PROVIDER", "smtp")
    monkeypatch.delenv("SMTP_USERNAME", raising=False)
    with pytest.raises(mailer.MailError, match="not configured"):
        mailer.send_email("a@b.com", "s", "x")


import http.server
import json as _json
import threading


class _FakeBrevo:
    """A local web server standing in for Brevo's API."""
    def __init__(self, status=201):
        outer = self
        outer.requests, outer.status = [], status

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
                outer.requests.append(({k.lower(): v for k, v in self.headers.items()}, body))
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"messageId": "<1@x>"}' if outer.status < 300 else b'{"message": "Key not found"}')

            def log_message(self, *a):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}/"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


def test_brevo_sends_over_https_api(monkeypatch):
    api = _FakeBrevo()
    try:
        for k, v in {"MAIL_PROVIDER": "brevo", "BREVO_API_KEY": "KEY", "MAIL_FROM": "owner@gmail.com", "BREVO_URL": api.url}.items():
            monkeypatch.setenv(k, v)
        mailer.send_email("asha@gmail.com", "Your OTP", "Your OTP is 123456")
        headers, body = api.requests[0]
        data = _json.loads(body)
        assert headers["api-key"] == "KEY"
        assert data["sender"]["email"] == "owner@gmail.com" and data["to"] == [{"email": "asha@gmail.com"}]
        assert data["subject"] == "Your OTP" and "123456" in data["textContent"]
    finally:
        api.close()


def test_brevo_rejection_is_a_mail_error(monkeypatch):
    api = _FakeBrevo(status=401)
    try:
        for k, v in {"MAIL_PROVIDER": "brevo", "BREVO_API_KEY": "BAD", "MAIL_FROM": "o@gmail.com", "BREVO_URL": api.url}.items():
            monkeypatch.setenv(k, v)
        with pytest.raises(mailer.MailError, match="401"):
            mailer.send_email("asha@gmail.com", "s", "x")
    finally:
        api.close()


def test_console_provider_does_not_pretend_an_email_was_sent(anon, monkeypatch):
    monkeypatch.setenv("MAIL_PROVIDER", "console")
    html = post(anon, "/forgot", {"email": "asha@gmail.com"}, page="/forgot", follow_redirects=True).get_data(as_text=True)
    assert "no email was sent" in html and "has been sent" not in html


def test_failed_send_does_not_use_up_the_hourly_allowance(anon, monkeypatch, clock):
    monkeypatch.setenv("MAIL_PROVIDER", "smtp")
    new_user()

    def boom(to, subject, body):
        raise mailer.MailError("down")
    monkeypatch.setattr(mailer, "send_email", boom)
    for _ in range(4):                                     # more than the 3-per-hour limit
        html = post(anon, "/forgot", {"email": "asha@gmail.com"}, page="/forgot").get_data(as_text=True)
        assert "could not send the email" in html


def test_the_otp_email_text(anon, texts):
    new_user()
    request_otp(anon, texts)
    to, body = texts[-1]
    assert to == EMAIL and "10 minutes" in body and "ignore this email" in body


def test_login_and_signup_pages_ask_for_an_email_not_a_phone(anon):
    for page in ("/login", "/signup", "/forgot"):
        html = anon.get(page).get_data(as_text=True)
        assert 'type="email"' in html and 'name="email"' in html and "Phone" not in html


def test_old_phone_database_is_upgraded_with_an_email_column(tmp_path, monkeypatch):
    import sqlite3
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.executescript("CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, phone TEXT UNIQUE,"
                       " password_hash TEXT, is_guest INTEGER NOT NULL DEFAULT 0, session_version INTEGER NOT NULL DEFAULT 1,"
                       " created_at TEXT NOT NULL); INSERT INTO users (name, phone, created_at) VALUES ('Old', '+919876543210', '2026-01-01 00:00:00');")
    conn.commit()
    conn.close()
    monkeypatch.setattr(database, "DB_PATH", path)
    database.init_db()
    conn = database.get_db()
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(users)")]
    conn.close()
    assert "email" in cols


# ================================================================ secret key
def test_secret_key_comes_from_the_environment_if_set(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "from-env")
    assert app_module._load_secret_key() == "from-env"


def test_secret_key_is_generated_once_and_reused(tmp_path, monkeypatch):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.setattr(database, "BASE_DIR", str(tmp_path))
    first = app_module._load_secret_key()
    assert len(first) >= 32 and first != "dev-secret-change-me"
    assert (tmp_path / "secret.key").read_text().strip() == first
    assert app_module._load_secret_key() == first                                   # same key after a restart


