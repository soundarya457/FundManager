import os
import re
import sys
from datetime import datetime
from io import BytesIO

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import auth
import database
from app import app, inr
from categories import similar_categories

EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF]")


USER_ID = 1


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """A logged-in user (id 1). CSRF checking is off here and tested separately."""
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(auth, "HASH_METHOD", "pbkdf2:sha256:1000")      # fast hashing in tests
    database.init_db()
    conn = database.get_db()
    auth.create_user(conn, "Test User", "+919876543210", "password123")
    conn.commit()
    conn.close()
    app.config.update(TESTING=True, CSRF_ENABLED=False)
    c = app.test_client()
    with c.session_transaction() as s:
        s["uid"], s["sv"] = USER_ID, 1
    return c


def add(client, amount="100", ttype="Expense", category="Food", desc="",
        date="01-11-2026", time="10:30", payment="Cash"):
    return client.post("/", data={"amount": amount, "type": ttype, "category": category,
                                  "description": desc, "date": date, "time": time,
                                  "payment_type": payment},
                       follow_redirects=True)


def count(table):
    conn = database.get_db()
    n = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    conn.close()
    return n


# ---------------- add / validation ----------------
def test_new_category_auto_registers(client):
    add(client, category="Pet Care")
    assert client.get("/api/categories?q=pet").get_json()["items"] == ["Pet Care"]


def test_category_is_case_insensitive(client):
    add(client, category="food")
    conn = database.get_db()
    n = conn.execute("SELECT COUNT(*) FROM categories WHERE name = 'Food'").fetchone()[0]
    conn.close()
    assert n == 1


@pytest.mark.parametrize("bad", ["abc", "-5", "0", "10.999", ""])
def test_invalid_amounts_rejected(client, bad):
    add(client, amount=bad)
    assert count("transactions") == 0


@pytest.mark.parametrize("bad_date", ["2026-11-01", "11/01/2026", "31-11-2026",
                                      "01-13-2026", "01-11-26", ""])
def test_dates_must_be_dd_mm_yyyy(client, bad_date):
    add(client, date=bad_date)
    assert count("transactions") == 0


def test_date_stored_sortable_and_shown_dd_mm_yyyy(client):
    add(client, date="13-11-2026", time="14:30")
    conn = database.get_db()
    stored = conn.execute("SELECT date_time FROM transactions").fetchone()[0]
    conn.close()
    assert stored == "2026-11-13 14:30"
    assert "13-11-2026 14:30" in client.get("/history").get_data(as_text=True)


# ---------------- pages / UI ----------------
def test_home_page_basics(client):
    add(client, amount="1500", category="Food")
    html = client.get("/").get_data(as_text=True)
    assert "Recent" not in html                      # no transaction list on home page
    assert "Amount (INR)" in html and "₹" in html
    assert "dd-mm-yyyy" in html
    assert 'id="theme-toggle"' in html and 'name="viewport"' in html


def test_no_emojis_anywhere_in_ui(client):
    add(client)
    pages = ["/", "/history", "/transactions/1/edit"]
    for p in pages:
        assert not EMOJI.search(client.get(p).get_data(as_text=True)), p
    for f in ("static/js/main.js", "static/css/style.css"):
        path = os.path.join(os.path.dirname(os.path.dirname(__file__)), f)
        assert not EMOJI.search(open(path, encoding="utf-8").read()), f


def test_categories_page_removed(client):
    assert client.get("/categories").status_code == 404
    html = client.get("/").get_data(as_text=True)
    assert ">Categories<" not in html


def test_inr_formatting():
    assert inr(999) == "₹999.00"
    assert inr(1234.5) == "₹1,234.50"
    assert inr(1234567.5) == "₹12,34,567.50"
    assert inr(100000) == "₹1,00,000.00"
    assert inr(-1500) == "-₹1,500.00"


def test_autocomplete_empty_query_returns_nothing(client):
    assert client.get("/api/categories?q=").get_json() == {"exact": False, "similar": [], "items": []}


def test_history_filter_by_category_and_type(client):
    add(client, category="Food", ttype="Expense")
    add(client, category="Salary", ttype="Income", amount="500")
    conn = database.get_db()
    food = conn.execute("SELECT id FROM categories WHERE name='Food'").fetchone()["id"]
    conn.close()
    html = client.get(f"/history?category={food}").get_data(as_text=True)
    assert html.count('data-label="ID"') == 1
    html = client.get("/history?type=Income").get_data(as_text=True)
    assert html.count('data-label="ID"') == 1


# ---------------- edit transaction ----------------
def test_edit_page_prefilled(client):
    add(client, amount="250.50", ttype="Income", category="Salary", desc="bonus",
        date="05-10-2026", time="09:15")
    html = client.get("/transactions/1/edit").get_data(as_text=True)
    assert 'value="250.50"' in html and 'value="05-10-2026"' in html
    assert 'value="09:15"' in html and 'value="Salary"' in html and "bonus" in html


def test_edit_updates_transaction_and_can_create_category(client):
    add(client, amount="100", category="Food", desc="lunch")
    res = client.post("/transactions/1/edit", data={
        "amount": "175.25", "type": "Income", "category": "Gifts",
        "description": "birthday", "date": "25-12-2026", "time": "18:45", "payment_type": "Cash"},
        follow_redirects=True)
    assert "Transaction updated." in res.get_data(as_text=True)
    conn = database.get_db()
    row = conn.execute("""SELECT t.*, c.name AS cat FROM transactions t
                          JOIN categories c ON c.id = t.category_id WHERE t.id = 1""").fetchone()
    conn.close()
    assert (row["amount"], row["type"], row["cat"], row["description"], row["date_time"]) == \
           (175.25, "Income", "Gifts", "birthday", "2026-12-25 18:45")
    assert count("transactions") == 1


def test_edit_with_invalid_data_changes_nothing(client):
    add(client, amount="100")
    client.post("/transactions/1/edit", data={
        "amount": "abc", "type": "Expense", "category": "Food",
        "description": "", "date": "01-11-2026", "time": "10:30", "payment_type": "Cash"})
    conn = database.get_db()
    amt = conn.execute("SELECT amount FROM transactions WHERE id = 1").fetchone()[0]
    conn.close()
    assert amt == 100


def test_edit_missing_transaction_redirects(client):
    res = client.get("/transactions/999/edit", follow_redirects=True)
    assert "Transaction not found." in res.get_data(as_text=True)


def test_history_has_edit_links_and_delete_works(client):
    add(client)
    assert "/transactions/1/edit" in client.get("/history").get_data(as_text=True)
    client.post("/transactions/1/delete")
    assert count("transactions") == 0


# ---------------- data design ----------------
def test_transactions_reference_category_by_id(client):
    """Renaming a category row in the database shows up in every transaction."""
    add(client, category="Food", desc="a")
    add(client, category="Food", desc="b")
    conn = database.get_db()
    conn.execute("UPDATE categories SET name = 'Groceries' WHERE name = 'Food'")
    conn.commit()
    conn.close()
    html = client.get("/history").get_data(as_text=True)
    assert html.count('data-label="Category">Groceries</td>') == 2


# ---------------- export ----------------
def test_export_structure_dates_and_inr(client):
    from openpyxl import load_workbook

    add(client, "50", "Income", "Salary", date="05-10-2026", time="09:00")
    add(client, "20.50", "Expense", "Food", "lunch", date="02-11-2026", time="13:00")
    res = client.get("/export")
    assert res.status_code == 200

    wb = load_workbook(BytesIO(res.data))
    assert wb.sheetnames == ["Ledger"]                       # ledger only, no report sheets
    ws = wb["Ledger"]
    assert [c.value for c in ws[1]] == ["Transaction ID", "Date & Time", "Type",
                                         "Amount (INR)", "Category", "Description", "Payment Type"]
    assert ws["A2"].value == "TXN-00001"
    assert ws["B2"].value == datetime(2026, 10, 5, 9, 0)
    assert ws["B2"].number_format == "dd-mm-yyyy hh:mm"
    assert "₹" in ws["D2"].number_format


def test_export_works_when_empty(client):
    assert client.get("/export").status_code == 200


# ---------------- Income first on the Add page ----------------
def test_income_listed_before_expense_on_add_page(client):
    html = client.get("/").get_data(as_text=True)
    assert html.index('value="Income"') < html.index('value="Expense"')
    assert 'id="t-exp" name="type" value="Expense" checked' in html   # default unchanged


# ---------------- similar category check ----------------
def names(conn_rows):
    return [r["name"] for r in conn_rows]


@pytest.mark.parametrize("typed, expected", [
    ("Fod", "Food"), ("Shoping", "Shopping"), ("Bill", "Bills"), ("Travle", "Travel"),
    ("Salaries", "Salary"),
    ("Groceries2", None),
])
def test_similar_categories(client, typed, expected):
    conn = database.get_db()
    found = similar_categories(conn, typed, USER_ID)
    conn.close()
    if expected:
        assert expected in found
    else:
        assert found == []


def test_similar_ignores_exact_and_unrelated(client):
    conn = database.get_db()
    assert similar_categories(conn, "food", USER_ID) == []        # exact (case-insensitive)
    assert similar_categories(conn, "Zebra", USER_ID) == []
    assert similar_categories(conn, "a", USER_ID) == []           # too short to compare
    conn.close()


def test_api_reports_similar_and_exact(client):
    data = client.get("/api/categories?q=Fod").get_json()
    assert data["exact"] is False and "Food" in data["similar"] and "Food" in data["items"]
    data = client.get("/api/categories?q=food").get_json()
    assert data["exact"] is True and data["similar"] == [] and data["items"] == ["Food"]
    data = client.get("/api/categories?q=fo").get_json()
    assert "Food" in data["items"]                        # partial text still lists matches


def test_similar_new_category_shows_warning_and_saves_nothing(client):
    html = add(client, category="Fod").get_data(as_text=True)
    assert "A similar category already exists" in html
    assert 'name="use_existing" value="Food"' in html
    assert 'name="action" value="change"' in html and 'name="action" value="proceed"' in html
    assert 'name="warned_category" value="Fod"' in html
    assert count("transactions") == 0
    assert 'value="Fod"' in html                          # typed values are kept


def test_warning_choice_use_existing(client):
    res = client.post("/", data={"amount": "100", "type": "Expense", "category": "Fod",
                                 "description": "", "date": "01-11-2026", "time": "10:30", "payment_type": "Cash",
                                 "action": "change", "use_existing": "Food",
                                 "warned_category": "Fod"}, follow_redirects=True)
    assert "Transaction saved." in res.get_data(as_text=True)
    conn = database.get_db()
    cat = conn.execute("""SELECT c.name FROM transactions t
                          JOIN categories c ON c.id = t.category_id""").fetchone()[0]
    n = conn.execute("SELECT COUNT(*) FROM categories WHERE name = 'Fod'").fetchone()[0]
    conn.close()
    assert cat == "Food" and n == 0


def test_warning_choice_create_new_anyway(client):
    res = client.post("/", data={"amount": "100", "type": "Expense", "category": "Fod",
                                 "description": "", "date": "01-11-2026", "time": "10:30", "payment_type": "Cash",
                                 "action": "proceed", "warned_category": "Fod"},
                       follow_redirects=True)
    assert "Transaction saved." in res.get_data(as_text=True)
    assert "Fod" in client.get("/api/categories?q=Fod").get_json()["items"]


def test_proceed_for_a_different_text_does_not_bypass(client):
    """Edit the category after the warning appeared -> it is checked again."""
    html = client.post("/", data={"amount": "100", "type": "Expense", "category": "Shoping",
                                  "description": "", "date": "01-11-2026", "time": "10:30", "payment_type": "Cash",
                                  "action": "proceed", "warned_category": "Fod"}).get_data(as_text=True)
    assert "A similar category already exists" in html and count("transactions") == 0


def test_exact_existing_category_saves_without_warning(client):
    html = add(client, category="food").get_data(as_text=True)
    assert "Transaction saved." in html and "similar category" not in html


def test_unrelated_new_category_saves_without_warning(client):
    html = add(client, category="Pet Care").get_data(as_text=True)
    assert "Transaction saved." in html


def test_edit_page_also_warns_about_similar_category(client):
    add(client, category="Food")
    html = client.post("/transactions/1/edit", data={
        "amount": "100", "type": "Expense", "category": "Shoping", "description": "",
        "date": "01-11-2026", "time": "10:30", "payment_type": "Cash"}).get_data(as_text=True)
    assert "A similar category already exists" in html
    conn = database.get_db()
    cat = conn.execute("""SELECT c.name FROM transactions t
                          JOIN categories c ON c.id = t.category_id WHERE t.id = 1""").fetchone()[0]
    conn.close()
    assert cat == "Food"                                  # unchanged until the user chooses
    res = client.post("/transactions/1/edit", data={
        "amount": "100", "type": "Expense", "category": "Shoping", "description": "",
        "date": "01-11-2026", "time": "10:30", "payment_type": "Cash", "action": "change",
        "use_existing": "Shopping", "warned_category": "Shoping"}, follow_redirects=True)
    assert "Transaction updated." in res.get_data(as_text=True)


def test_enter_key_default_button_is_plain_save(client):
    """The first submit button in the form must be the neutral one, not a warning choice."""
    html = add(client, category="Fod").get_data(as_text=True)
    form_html = html[html.index('class="tx-form"'):]            # the log out button in the header is separate
    first = form_html.index('type="submit"')
    assert 'class="sr-only"' in form_html[first:first + 80]


# ---------------- warning box wording ----------------
def test_warning_box_has_change_and_proceed_and_nothing_saved_yet(client):
    html = add(client, category="Fod").get_data(as_text=True)
    assert ">Change</button>" in html and ">Proceed</button>" in html
    assert "has not been saved yet" in html
    assert count("transactions") == 0


def test_warning_with_several_similar_categories_offers_a_picker(client):
    conn = database.get_db()
    conn.execute("INSERT INTO categories (user_id, name) VALUES (1, 'Food Court')")
    conn.commit()
    conn.close()
    html = add(client, category="Foo").get_data(as_text=True)
    assert '<select name="use_existing"' in html
    assert "Food Court" in html and ">Food</option>" in html


def test_change_without_valid_existing_choice_warns_again(client):
    html = client.post("/", data={"amount": "100", "type": "Expense", "category": "Fod",
                                  "description": "", "date": "01-11-2026", "time": "10:30", "payment_type": "Cash",
                                  "action": "change", "use_existing": "Nonexistent"}).get_data(as_text=True)
    assert "A similar category already exists" in html and count("transactions") == 0


# ---------------- delete removes data from the database ----------------
def cats():
    conn = database.get_db()
    out = [r[0] for r in conn.execute("SELECT name FROM categories ORDER BY name")]
    conn.close()
    return out


def test_delete_removes_row_from_database(client):
    add(client, category="Food")
    assert count("transactions") == 1
    client.post("/transactions/1/delete")
    assert count("transactions") == 0          # checked directly in SQLite


def test_delete_also_removes_category_that_is_now_unused(client):
    add(client, category="Pet Care")
    assert "Pet Care" in cats()
    res = client.post("/transactions/1/delete", follow_redirects=True)
    assert "Pet Care" not in cats()
    import html as htmllib
    assert 'Unused category "Pet Care" removed' in htmllib.unescape(res.get_data(as_text=True))


def test_delete_keeps_category_still_used_by_another_transaction(client):
    add(client, category="Pet Care")
    add(client, category="Pet Care", desc="second")
    client.post("/transactions/1/delete")
    assert "Pet Care" in cats() and count("transactions") == 1


def test_delete_keeps_the_built_in_default_categories(client):
    add(client, category="Food")
    client.post("/transactions/1/delete")
    assert {"Food", "Travel", "Salary", "Bills", "Shopping"} <= set(cats())


def test_delete_unknown_transaction_is_reported(client):
    res = client.post("/transactions/999/delete", follow_redirects=True)
    assert "Transaction not found." in res.get_data(as_text=True)


def test_edit_that_moves_transaction_removes_the_old_unused_category(client):
    add(client, category="Pet Care")
    client.post("/transactions/1/edit", data={
        "amount": "100", "type": "Expense", "category": "Food", "description": "",
        "date": "01-11-2026", "time": "10:30", "payment_type": "Cash"})
    assert "Pet Care" not in cats()


def test_startup_cleanup_removes_leftover_categories(client):
    conn = database.get_db()
    conn.execute("INSERT INTO categories (user_id, name) VALUES (1, 'Fod'), (1, 'Shoping')")
    conn.commit()
    conn.close()
    add(client, category="Food")
    database.init_db()                          # what happens every time the app starts
    assert "Fod" not in cats() and "Shoping" not in cats()
    assert "Food" in cats()


# ======================= payment type =======================
import shutil
import subprocess

import documents
from money import amount_in_words, indian_grouping

PAYMENTS = ["Cash", "UPI", "Credit Card", "Debit Card", "Bank Account"]


def stored_payment(tx_id=1):
    conn = database.get_db()
    v = conn.execute("SELECT payment_type FROM transactions WHERE id = ?", (tx_id,)).fetchone()[0]
    conn.close()
    return v


def test_form_offers_the_five_payment_types(client):
    html = client.get("/").get_data(as_text=True)
    for p in PAYMENTS:
        assert f'<option value="{p}"' in html
    assert 'name="payment_type"' in html and "required" in html


@pytest.mark.parametrize("p", PAYMENTS)
def test_each_payment_type_is_saved(client, p):
    add(client, payment=p)
    assert stored_payment() == p


@pytest.mark.parametrize("bad", ["", "Cheque", "cash", "Bitcoin"])
def test_missing_or_unknown_payment_type_rejected(client, bad):
    res = add(client, payment=bad)
    assert count("transactions") == 0
    assert "Choose a payment type." in res.get_data(as_text=True)


def test_payment_type_shown_in_history_and_prefilled_in_edit(client):
    add(client, payment="Credit Card")
    assert "Credit Card" in client.get("/history").get_data(as_text=True)
    html = client.get("/transactions/1/edit").get_data(as_text=True)
    assert '<option value="Credit Card" selected>' in html


def test_edit_can_change_payment_type(client):
    add(client, payment="Cash")
    client.post("/transactions/1/edit", data={
        "amount": "100", "type": "Expense", "category": "Food", "description": "",
        "date": "01-11-2026", "time": "10:30", "payment_type": "UPI"})
    assert stored_payment() == "UPI"


def test_database_check_constraint_blocks_bad_values(client):
    add(client)
    conn = database.get_db()
    with pytest.raises(Exception):
        conn.execute("UPDATE transactions SET payment_type = 'Bitcoin' WHERE id = 1")
    conn.close()


OLD_SCHEMA = """
    CREATE TABLE categories (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE COLLATE NOCASE);
    CREATE TABLE transactions (id INTEGER PRIMARY KEY AUTOINCREMENT, date_time TEXT NOT NULL,
        type TEXT NOT NULL CHECK (type IN ('Income','Expense')), amount REAL NOT NULL CHECK (amount > 0),
        category_id INTEGER NOT NULL, description TEXT NOT NULL DEFAULT '',
        FOREIGN KEY (category_id) REFERENCES categories(id));
    INSERT INTO categories (name) VALUES ('Food'), ('Rent');
    INSERT INTO transactions (date_time, type, amount, category_id, description)
        VALUES ('2026-10-01 10:00', 'Expense', 75, 1, 'old entry'), ('2026-10-02 10:00', 'Expense', 9000, 2, 'old rent');
"""


def make_old_db(tmp_path, monkeypatch):
    import sqlite3
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.executescript(OLD_SCHEMA)
    conn.commit()
    conn.close()
    monkeypatch.setattr(database, "DB_PATH", path)
    monkeypatch.setattr(auth, "HASH_METHOD", "pbkdf2:sha256:1000")
    database.init_db()
    app.config.update(TESTING=True, CSRF_ENABLED=False)


def login_as(user_id):
    c = app.test_client()
    with c.session_transaction() as s:
        s["uid"], s["sv"] = user_id, 1
    return c


def test_old_database_is_upgraded_and_the_first_account_takes_over_the_records(tmp_path, monkeypatch):
    make_old_db(tmp_path, monkeypatch)
    conn = database.get_db()
    assert conn.execute("SELECT COUNT(*) FROM transactions WHERE user_id IS NULL").fetchone()[0] == 2   # no owner yet
    assert stored_payment() is None                                   # old rows keep an empty payment type
    uid = auth.create_user(conn, "Owner", "+919876543210", "password123")
    conn.commit()
    conn.close()
    c = login_as(uid)
    html = c.get("/history").get_data(as_text=True)
    assert "old entry" in html and "old rent" in html                  # claimed by the first account
    assert c.get("/transactions/1/document").status_code == 200        # still printable
    add(c, payment="UPI")                                              # new rows work
    assert stored_payment(3) == "UPI"
    assert {"Food", "Rent", "Travel", "Salary", "Bills", "Shopping"} <= set(
        r[0] for r in database.get_db().execute("SELECT name FROM categories WHERE user_id = ?", (uid,)))


def test_second_account_does_not_get_the_old_records(tmp_path, monkeypatch):
    make_old_db(tmp_path, monkeypatch)
    conn = database.get_db()
    first = auth.create_user(conn, "Owner", "+919876543210", "password123")
    second = auth.create_user(conn, "Other", "+919812345678", "password123")
    conn.commit()
    conn.close()
    assert "old entry" in login_as(first).get("/history").get_data(as_text=True)
    assert "old entry" not in login_as(second).get("/history").get_data(as_text=True)


def test_guest_who_signs_up_first_merges_with_the_old_records(tmp_path, monkeypatch):
    make_old_db(tmp_path, monkeypatch)
    conn = database.get_db()
    guest = auth.create_guest(conn)                                    # guest already has default categories (Food ...)
    conn.execute("""INSERT INTO transactions (user_id, date_time, type, amount, category_id, description)
                    VALUES (?, '2026-11-01 10:00', 'Expense', 5, (SELECT id FROM categories WHERE user_id = ? AND name = 'Food'), 'guest entry')""",
                 (guest, guest))
    auth.upgrade_guest(conn, guest, "Owner", "+919876543210", "password123")
    conn.commit()
    names = [r[0] for r in conn.execute("SELECT name FROM categories WHERE user_id = ? ORDER BY name", (guest,))]
    conn.close()
    assert names.count("Food") == 1                                    # same-named categories merged, no duplicate
    html = login_as(guest).get("/history").get_data(as_text=True)
    assert "old entry" in html and "guest entry" in html


def test_export_ledger_has_payment_type_column(client):
    from openpyxl import load_workbook
    add(client, payment="Debit Card")
    ws = load_workbook(BytesIO(client.get("/export").data))["Ledger"]
    assert ws["G1"].value == "Payment Type" and ws["G2"].value == "Debit Card"


# ======================= description guidance =======================
def test_description_hint_explains_what_to_enter(client):
    html = client.get("/").get_data(as_text=True)                     # default type: Expense
    assert "Payment Voucher" in html and "who you paid" in html
    assert 'data-income="Appears on the Receipt' in html
    assert "who paid you" in html


def test_description_hint_matches_income_on_edit_page(client):
    add(client, ttype="Income", category="Salary")
    html = client.get("/transactions/1/edit").get_data(as_text=True)
    assert "(printed on the Receipt)" in html


# ======================= money helpers =======================
@pytest.mark.parametrize("value, words", [
    (1, "One"), (21, "Twenty One"), (100, "One Hundred"), (1500, "One Thousand Five Hundred"),
    (100000, "One Lakh"), (10000000, "One Crore"), (0.5, "Fifty Paise"), (0.01, "One Paise"),
    (1200.5, "One Thousand Two Hundred and Fifty Paise"),
    (1234567.89, "Twelve Lakh Thirty Four Thousand Five Hundred Sixty Seven and Eighty Nine Paise"),
    (9999999999.99, "Nine Hundred Ninety Nine Crore Ninety Nine Lakh Ninety Nine Thousand "
                    "Nine Hundred Ninety Nine and Ninety Nine Paise"),
])
def test_amount_in_words(value, words):
    assert amount_in_words(value) == words


def test_indian_grouping_matches_inr_filter():
    for v in (5, 999, 1234.5, 100000, 1234567.5):
        assert inr(v) == "₹" + indian_grouping(v)


# ======================= receipt / payment voucher =======================
def tx_row(**kw):
    base = dict(id=5, type="Income", amount=1200.5, date_time="2026-11-13 14:30",
                payment_type="UPI", description="Ravi Kumar, tuition fee", category="Fees")
    base.update(kw)
    return base


def test_income_gets_receipt_and_expense_gets_payment_voucher():
    assert documents.document_fields(tx_row(type="Income"))["title"] == "Receipt"
    assert documents.document_fields(tx_row(type="Expense"))["title"] == "Payment Voucher"
    assert documents.document_fields(tx_row(type="Income"))["lead"] == "Received a sum of"
    assert documents.document_fields(tx_row(type="Expense"))["lead"] == "Paid a sum of"


def test_document_fields_come_from_the_transaction():
    f = documents.document_fields(tx_row(), place="Chennai")
    assert f["number"] == "TXN-00005"
    assert f["words"] == "One Thousand Two Hundred and Fifty Paise"
    assert f["amount"].endswith("1,200.50")
    assert f["purpose"] == "Ravi Kumar, tuition fee"
    assert f["dated"] == f["date"] == "13-11-2026"
    assert f["place"] == "Chennai"


@pytest.mark.parametrize("payment", ["Cash", "UPI", "Credit Card", "Debit Card", "Bank Account"])
def test_document_shows_only_the_selected_payment_method(payment):
    assert documents.document_fields(tx_row(payment_type=payment))["mode"] == payment


def test_document_without_payment_type_has_no_mode():
    assert documents.document_fields(tx_row(payment_type=None))["mode"] == ""


def test_empty_description_falls_back_to_category():
    assert documents.document_fields(tx_row(description="", category="Salary"))["purpose"] == "Salary"


def test_document_route_returns_pdf_with_right_name(client):
    add(client, ttype="Income", category="Salary", payment="UPI", amount="1200.50")
    add(client, ttype="Expense", category="Food", payment="Cash", amount="300")
    r1 = client.get("/transactions/1/document")
    assert r1.status_code == 200 and r1.mimetype == "application/pdf"
    assert r1.data.startswith(b"%PDF") and len(r1.data) > 2000
    assert "inline" in r1.headers["Content-Disposition"]
    assert "Receipt_TXN-00001.pdf" in r1.headers["Content-Disposition"]
    r2 = client.get("/transactions/2/document?download=1")
    assert "attachment" in r2.headers["Content-Disposition"]
    assert "Payment_Voucher_PV-00002.pdf" in r2.headers["Content-Disposition"]


def test_document_for_unknown_transaction_redirects(client):
    res = client.get("/transactions/999/document", follow_redirects=True)
    assert "Transaction not found." in res.get_data(as_text=True)


def test_history_links_receipt_for_income_and_voucher_for_expense(client):
    add(client, ttype="Income", category="Salary", amount="500")
    add(client, ttype="Expense", category="Food", amount="50")
    html = client.get("/history").get_data(as_text=True)
    assert 'href="/transactions/1/document"' in html and ">Receipt</a>" in html
    assert 'href="/transactions/2/document"' in html and ">Payment Voucher</a>" in html
    assert 'target="_blank"' in html


def pdf_text(client, tx_id, tmp_path):
    pdf = tmp_path / f"t{tx_id}.pdf"
    pdf.write_bytes(client.get(f"/transactions/{tx_id}/document").data)
    return subprocess.run(["pdftotext", "-layout", str(pdf), "-"], capture_output=True, text=True).stdout


@pytest.mark.skipif(shutil.which("pdftotext") is None, reason="pdftotext not installed")
def test_pdf_text_contains_the_saved_details(client, tmp_path):
    add(client, ttype="Expense", category="Food", payment="Credit Card", amount="1234567.89",
        desc="Sri Balaji Stores, groceries", date="02-11-2026", time="09:05")
    text = pdf_text(client, 1, tmp_path)
    for needle in ("Payment Voucher", "PV-00001", "Paid a sum of", "12,34,567.89",
                   "Twelve Lakh Thirty Four Thousand", "Sri Balaji Stores, groceries",
                   "through Credit Card dated 02-11-2026", "Signature"):
        assert needle in text, needle
    assert "Received a sum of" not in text


@pytest.mark.skipif(shutil.which("pdftotext") is None, reason="pdftotext not installed")
@pytest.mark.parametrize("payment", PAYMENTS)
def test_pdf_prints_only_the_selected_payment_method(client, tmp_path, payment):
    add(client, ttype="Income", category="Salary", payment=payment, desc="Ravi Kumar, fee")
    text = pdf_text(client, 1, tmp_path)
    assert f"through {payment} dated" in text
    for other in set(PAYMENTS) - {payment}:
        assert other not in text, other                   # other payment types are not listed
    for removed in ("Cheque", "RTGS", "NEFT", "Others", "(", ")", "/ Cheque"):
        assert removed not in text.replace("/ Rupees", ""), removed


@pytest.mark.skipif(shutil.which("pdftotext") is None, reason="pdftotext not installed")
def test_pdf_for_old_entry_without_payment_type_has_no_through_or_blanks(client, tmp_path):
    add(client, desc="old entry")
    conn = database.get_db()
    conn.execute("UPDATE transactions SET payment_type = NULL")
    conn.commit()
    conn.close()
    text = pdf_text(client, 1, tmp_path)
    assert "towards old entry dated 01-11-2026" in text and "through" not in text
    assert "dated 01-11-2026" in text and "Cheque" not in text and "Others" not in text


# ============================================================================
# PV numbering for payment vouchers
# ============================================================================
import ids


def test_expense_numbers_start_with_pv_and_income_with_txn():
    assert ids.txn_number("Expense", 12) == "PV-00012"
    assert ids.txn_number("Income", 5) == "TXN-00005"


def test_history_shows_pv_for_expenses_and_txn_for_income(client):
    add(client, ttype="Income", category="Salary", amount="500")     # id 1
    add(client, ttype="Expense", category="Food", amount="50")       # id 2
    html = client.get("/history").get_data(as_text=True)
    assert ">TXN-00001<" in html and ">PV-00002<" in html
    assert ">TXN-00002<" not in html and ">PV-00001<" not in html


def test_voucher_pdf_number_and_edit_title_use_pv(client):
    add(client, ttype="Expense", category="Food")
    assert documents.document_fields(dict(
        id=1, type="Expense", amount=100, date_time="2026-11-01 10:30", payment_type="Cash",
        description="x", category="Food"))["number"] == "PV-00001"
    assert "PV-00001" in client.get("/transactions/1/edit").get_data(as_text=True)


def test_export_ledger_ids_follow_pv_numbering(client):
    from openpyxl import load_workbook
    add(client, ttype="Income", category="Salary", amount="500")
    add(client, ttype="Expense", category="Food", amount="50")
    ws = load_workbook(BytesIO(client.get("/export").data))["Ledger"]
    assert [ws["A2"].value, ws["A3"].value] == ["TXN-00001", "PV-00002"]


# ============================================================================
# History: year / month / date filters and month-wise groups
# ============================================================================
def seed_history(client):
    add(client, "100", "Income", "Salary", "Oct pay", "01-10-2025", "09:00")
    add(client, "40", "Expense", "Food", "Oct lunch", "05-10-2025", "13:00")
    add(client, "200", "Income", "Salary", "Nov pay", "01-11-2026", "09:00")
    add(client, "60", "Expense", "Food", "Nov dinner", "13-11-2026", "20:00")
    add(client, "25", "Expense", "Travel", "Nov metro", "13-11-2026", "08:30")
    add(client, "75", "Expense", "Bills", "Dec bill", "02-12-2026", "10:00")


def descs(html):
    import re as _re
    return _re.findall(r'data-label="Description" class="desc">([^<]*)<', html)


def test_history_groups_records_month_wise_newest_first(client):
    seed_history(client)
    html = client.get("/history").get_data(as_text=True)
    heads = re.findall(r"<h3>([A-Za-z]+ \d{4})</h3>", html)
    assert heads == ["December 2026", "November 2026", "October 2025"]
    # records sit under their own month
    nov = html[html.index('id="month-2026-11"'):html.index('id="month-2025-10"')]
    assert "Nov dinner" in nov and "Nov metro" in nov and "Dec bill" not in nov and "Oct pay" not in nov


def test_month_groups_show_their_own_totals(client):
    seed_history(client)
    html = client.get("/history").get_data(as_text=True)
    nov = html[html.index('id="month-2026-11"'):html.index('id="month-2025-10"')]
    assert "3 entries" in nov
    assert "₹200.00" in nov and "₹85.00" in nov and "₹115.00" in nov       # income, expenses, net
    assert "6</strong> transactions" in html


def test_filter_by_year(client):
    seed_history(client)
    html = client.get("/history?year=2025").get_data(as_text=True)
    assert sorted(descs(html)) == ["Oct lunch", "Oct pay"]
    assert "2 transactions found" in html.replace("<strong>2</strong> transactions found", "2 transactions found")


def test_filter_by_month_across_years_and_with_year(client):
    seed_history(client)
    assert sorted(descs(client.get("/history?month=10").get_data(as_text=True))) == ["Oct lunch", "Oct pay"]
    html = client.get("/history?year=2026&month=11").get_data(as_text=True)
    assert sorted(descs(html)) == ["Nov dinner", "Nov metro", "Nov pay"]
    assert descs(client.get("/history?year=2025&month=11").get_data(as_text=True)) == []


@pytest.mark.parametrize("q, expected", [
    ("13-11-2026", ["Nov dinner", "Nov metro"]),            # a single day
    ("13/11/2026", ["Nov dinner", "Nov metro"]),            # slashes work too
    ("1-11-2026", ["Nov pay"]),                             # no leading zero
    ("11-2026", ["Nov dinner", "Nov metro", "Nov pay"]),    # a month
    ("2025", ["Oct lunch", "Oct pay"]),                     # a year
    ("20-11-2026", []),                                     # valid date, nothing on it
])
def test_search_by_date(client, q, expected):
    seed_history(client)
    assert sorted(descs(client.get(f"/history?q={q}").get_data(as_text=True))) == expected


@pytest.mark.parametrize("bad", ["31-11-2026", "13-13-2026", "hello", "13-11", "99"])
def test_invalid_date_search_shows_message_and_ignores_filter(client, bad):
    seed_history(client)
    html = client.get(f"/history?q={bad}").get_data(as_text=True)
    assert "Search a date as dd-mm-yyyy, mm-yyyy or yyyy" in html
    assert len(descs(html)) == 6


def test_filters_combine(client):
    seed_history(client)
    html = client.get("/history?year=2026&month=11&type=Expense").get_data(as_text=True)
    assert sorted(descs(html)) == ["Nov dinner", "Nov metro"]
    conn = database.get_db()
    food = conn.execute("SELECT id FROM categories WHERE name='Food'").fetchone()["id"]
    conn.close()
    html = client.get(f"/history?year=2026&month=11&category={food}&q=13-11-2026").get_data(as_text=True)
    assert descs(html) == ["Nov dinner"]


def test_filter_controls_list_only_years_that_have_data(client):
    seed_history(client)
    html = client.get("/history?year=2026&month=11").get_data(as_text=True)
    assert '<option value="2026" selected>' in html and '<option value="2025" >' in html
    assert '<option value="2024"' not in html
    assert '<option value="11" selected>November</option>' in html
    assert 'value=""' in html and "Search date" in html


def test_junk_filter_values_are_ignored_safely(client):
    seed_history(client)
    html = client.get("/history?year=abc&month=13&type=Other&category=x").get_data(as_text=True)
    assert len(descs(html)) == 6
    html = client.get("/history?year=2026'%20OR%201=1--").get_data(as_text=True)
    assert len(descs(html)) == 6                       # treated as no year filter, no SQL injection


def test_history_empty_states(client):
    assert "No transactions yet" in client.get("/history").get_data(as_text=True)
    seed_history(client)
    assert "No transactions match these filters" in client.get("/history?year=2020").get_data(as_text=True)


# ============================================================================
# Import (CSV and Excel)
# ============================================================================
import importer


def upload(client, name, content, skip=True):
    data = {"file": (BytesIO(content if isinstance(content, bytes) else content.encode("utf-8")), name)}
    if skip:
        data["skip_duplicates"] = "1"
    return client.post("/import", data=data, content_type="multipart/form-data")


def stored_rows():
    conn = database.get_db()
    rows = conn.execute("""SELECT t.date_time, t.type, t.amount, c.name AS category, t.description,
                                  t.payment_type
                           FROM transactions t JOIN categories c ON c.id = t.category_id
                           ORDER BY t.date_time, t.id""").fetchall()
    conn.close()
    return [tuple(r) for r in rows]


def make_xlsx(rows, headers=("Date", "Type", "Amount", "Category", "Description", "Payment Type"),
              sheet_title=None):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    if sheet_title:
        ws.title = sheet_title
    ws.append(list(headers))
    for r in rows:
        ws.append(list(r))
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


CSV_BASIC = (
    "Date,Type,Amount,Category,Description,Payment Type\n"
    "13-11-2026 14:30,Income,1200.50,Tuition,Ravi - fee,UPI\n"
    "12-11-2026 16:40,Expense,2499,Shopping,Shoes,Debit Card\n"
    "10-11-2026,Expense,350,Food,Lunch,Cash\n"
)


def test_import_page_and_nav_link(client):
    html = client.get("/import").get_data(as_text=True)
    assert "Import Transactions" in html and 'type="file"' in html and ">Import</a>" in html
    assert "Download a sample CSV" in html


def test_import_csv_saves_rows_to_the_database(client):
    html = upload(client, "data.csv", CSV_BASIC).get_data(as_text=True)
    assert "3 transactions saved to the database" in html
    assert stored_rows() == [
        ("2026-11-10 00:00", "Expense", 350.0, "Food", "Lunch", "Cash"),
        ("2026-11-12 16:40", "Expense", 2499.0, "Shopping", "Shoes", "Debit Card"),
        ("2026-11-13 14:30", "Income", 1200.5, "Tuition", "Ravi - fee", "UPI"),
    ]
    assert "Tuition" in client.get("/api/categories?q=tuition").get_json()["items"]    # new category created


def test_imported_rows_show_up_in_history_with_pv_and_receipt_links(client):
    upload(client, "data.csv", CSV_BASIC)
    html = client.get("/history").get_data(as_text=True)
    assert "Ravi - fee" in html and ">PV-" in html and ">TXN-" in html
    assert client.get("/transactions/1/document").status_code == 200          # documents work for imports


def test_import_xlsx_with_excel_dates_and_numbers(client):
    xlsx = make_xlsx([
        (datetime(2026, 11, 13, 14, 30), "Income", 1200.5, "Tuition", "Ravi - fee", "UPI"),
        (datetime(2026, 11, 12), "expense", "2,499.00", "Shopping", "Shoes", "debit card"),
    ])
    html = upload(client, "data.xlsx", xlsx).get_data(as_text=True)
    assert "2 transactions saved" in html
    assert stored_rows() == [
        ("2026-11-12 00:00", "Expense", 2499.0, "Shopping", "Shoes", "Debit Card"),
        ("2026-11-13 14:30", "Income", 1200.5, "Tuition", "Ravi - fee", "UPI"),
    ]


def test_import_uses_the_ledger_sheet_when_present(client):
    from openpyxl import Workbook
    wb = Workbook()
    summary = wb.active
    summary.title = "Summary"
    summary.append(["nothing", "useful"])
    ledger = wb.create_sheet("Ledger")
    ledger.append(["Date", "Type", "Amount", "Category"])
    ledger.append(["01-11-2026", "Income", 10, "Salary"])
    buf = BytesIO()
    wb.save(buf)
    assert "1 transaction saved" in upload(client, "book.xlsx", buf.getvalue()).get_data(as_text=True)


def test_headers_are_matched_loosely_and_id_column_is_ignored(client):
    csv_text = ("Transaction ID;Date & Time;Type;Amount (INR);CATEGORY;Narration;Mode\n"
                "PV-00099;13-11-2026 09:15;Expense;\u20b91,200.50;Food;Dinner;UPI\n")
    html = upload(client, "odd.csv", csv_text).get_data(as_text=True)         # semicolon separated
    assert "1 transaction saved" in html
    assert stored_rows() == [("2026-11-13 09:15", "Expense", 1200.5, "Food", "Dinner", "UPI")]
    assert ">PV-00001<" in client.get("/history").get_data(as_text=True)      # new id, not PV-00099


def test_separate_time_column_and_utf8_bom(client):
    content = ("\ufeffDate,Time,Type,Amount,Category\n"
               "13-11-2026,14:30,Income,50,Salary\n").encode("utf-8")
    upload(client, "bom.csv", content)
    assert stored_rows()[0][0] == "2026-11-13 14:30"


def test_cp1252_csv_is_readable(client):
    content = "Date,Type,Amount,Category,Description\n13-11-2026,Expense,50,Food,Caf\u00e9\n".encode("cp1252")
    upload(client, "latin.csv", content)
    assert stored_rows()[0][4] == "Caf\u00e9"


@pytest.mark.parametrize("date_text, stored", [
    ("13-11-2026", "2026-11-13 00:00"), ("13/11/2026 07:05", "2026-11-13 07:05"),
    ("2026-11-13", "2026-11-13 00:00"), ("2026-11-13 22:10:45", "2026-11-13 22:10"),
])
def test_accepted_date_formats(client, date_text, stored):
    upload(client, "d.csv", f"Date,Type,Amount,Category\n{date_text},Income,5,Salary\n")
    assert stored_rows()[0][0] == stored


def test_bad_rows_are_reported_and_good_rows_still_saved(client):
    content = ("Date,Type,Amount,Category,Description\n"
               "13-11-2026,Income,100,Salary,ok\n"
               "31-11-2026,Income,100,Salary,bad date\n"
               "13-11-2026,Transfer,100,Salary,bad type\n"
               "13-11-2026,Income,-5,Salary,negative\n"
               "13-11-2026,Income,abc,Salary,bad amount\n"
               "13-11-2026,Income,100,,no category\n"
               f"13-11-2026,Income,100,{'x' * 41},long category\n")
    html = upload(client, "mixed.csv", content).get_data(as_text=True)
    assert len(stored_rows()) == 1 and stored_rows()[0][4] == "ok"
    assert "Rows that were not imported" in html
    for msg in ("date is not valid", "type must be Income or Expense", "amount must be a positive number",
                "category is empty", "longer than 40 characters"):
        assert msg in html, msg
    assert ">3<" in html and ">8<" in html                     # error row numbers as in the sheet


def test_unknown_payment_type_is_left_blank_with_a_warning(client):
    html = upload(client, "p.csv", "Date,Type,Amount,Category,Payment Type\n"
                                   "13-11-2026,Income,5,Salary,Cheque\n").get_data(as_text=True)
    assert stored_rows()[0][5] is None
    assert "not one of Cash, UPI, Credit Card, Debit Card, Bank Account" in html


def test_payment_type_aliases(client):
    rows = "".join(f"13-11-2026 10:0{i},Income,5,Salary,{p}\n" for i, p in
                   enumerate(["cash", "UPI", "Credit", "CC", "debit", "bank transfer"]))
    upload(client, "a.csv", "Date,Type,Amount,Category,Payment Type\n" + rows)
    assert [r[5] for r in stored_rows()] == ["Cash", "UPI", "Credit Card", "Credit Card", "Debit Card", "Bank Account"]


def test_categories_match_case_insensitively_and_new_ones_are_listed(client):
    html = upload(client, "c.csv", "Date,Type,Amount,Category\n13-11-2026,Expense,5,food\n"
                                   "13-11-2026,Expense,6,Foods\n").get_data(as_text=True)
    names = [r[3] for r in stored_rows()]
    assert names == ["Food", "Foods"]                      # 'food' reused Food; 'Foods' is new
    assert "New categories created" in html and "looks similar to Food" in html


def test_reimporting_the_same_file_skips_duplicates(client):
    upload(client, "data.csv", CSV_BASIC)
    html = upload(client, "data.csv", CSV_BASIC).get_data(as_text=True)
    assert len(stored_rows()) == 3
    assert "Nothing new to import" in html and "Duplicates skipped" in html


def test_repeated_identical_rows_in_one_file_are_all_kept_then_skipped_on_reimport(client):
    twice = "Date,Type,Amount,Category,Description\n13-11-2026 10:00,Expense,20,Food,tea\n13-11-2026 10:00,Expense,20,Food,tea\n"
    upload(client, "t.csv", twice)
    assert len(stored_rows()) == 2
    upload(client, "t.csv", twice)
    assert len(stored_rows()) == 2
    three = twice + "13-11-2026 10:00,Expense,20,Food,tea\n"
    upload(client, "t3.csv", three)
    assert len(stored_rows()) == 3                         # only the extra third copy is new


def test_duplicate_skipping_can_be_turned_off(client):
    upload(client, "data.csv", CSV_BASIC)
    upload(client, "data.csv", CSV_BASIC, skip=False)
    assert len(stored_rows()) == 6


def test_export_then_import_round_trip(client):
    add(client, "1200.50", "Income", "Tuition", "Ravi - fee", "13-11-2026", "14:30", "UPI")
    add(client, "2499", "Expense", "Shopping", "Shoes, Bill 118", "12-11-2026", "16:40", "Debit Card")
    before = stored_rows()
    exported = client.get("/export").data
    conn = database.get_db()
    conn.execute("DELETE FROM transactions")
    conn.commit()
    conn.close()
    html = upload(client, "fund_report.xlsx", exported).get_data(as_text=True)
    assert "2 transactions saved" in html
    assert stored_rows() == before
    assert "Nothing new to import" in upload(client, "fund_report.xlsx", exported).get_data(as_text=True)


@pytest.mark.parametrize("name, content, message", [
    ("empty.csv", "", "The file is empty."),
    ("nohdr.csv", "foo,bar\n1,2\n", "Missing required column(s): Date, Type, Amount, Category"),
    ("part.csv", "Date,Type\n13-11-2026,Income\n", "Missing required column(s): Amount, Category"),
    ("old.xls", "x", "Old .xls files are not supported"),
    ("notes.txt", "x", "Please choose a .csv or .xlsx file."),
    ("fake.xlsx", "this is not a zip file", "does not look like a valid .xlsx"),
])
def test_unusable_files_give_a_clear_message_and_save_nothing(client, name, content, message):
    html = upload(client, name, content).get_data(as_text=True)
    assert message in html
    assert count("transactions") == 0


def test_import_without_choosing_a_file(client):
    html = client.post("/import", data={}, content_type="multipart/form-data").get_data(as_text=True)
    assert "Choose a .csv or .xlsx file first." in html


def test_too_many_rows_is_refused(client, monkeypatch):
    monkeypatch.setattr(importer, "MAX_ROWS", 2)
    rows = "".join("13-11-2026,Income,5,Salary\n" for _ in range(3))
    html = upload(client, "big.csv", "Date,Type,Amount,Category\n" + rows).get_data(as_text=True)
    assert "Too many rows" in html and count("transactions") == 0


def test_oversized_upload_is_rejected(client):
    big = b"x" * (5 * 1024 * 1024 + 10)
    res = upload(client, "huge.csv", big)
    assert res.status_code == 302 and "/import" in res.headers["Location"]
    assert "too large" in client.get("/import").get_data(as_text=True)


def test_long_description_is_shortened_with_a_warning(client):
    html = upload(client, "l.csv", f"Date,Type,Amount,Category,Description\n13-11-2026,Income,5,Salary,{'y' * 250}\n").get_data(as_text=True)
    assert len(stored_rows()[0][4]) == 200 and "shortened" in html


def test_sample_csv_downloads_and_imports_cleanly(client):
    res = client.get("/import/sample.csv")
    assert res.status_code == 200 and res.mimetype == "text/csv"
    assert "attachment" in res.headers["Content-Disposition"]
    html = upload(client, "sample.csv", res.data).get_data(as_text=True)
    assert "3 transactions saved" in html and "Rows with errors" in html and "<strong>0</strong>" in html


def test_import_text_is_escaped_on_the_page(client):
    upload(client, "x.csv", 'Date,Type,Amount,Category,Description\n13-11-2026,Income,5,Salary,"<script>alert(1)</script>"\n')
    assert "<script>alert(1)</script>" not in client.get("/history").get_data(as_text=True)


def test_formula_like_text_stays_text_in_the_excel_export(client):
    from openpyxl import load_workbook
    upload(client, "f.csv", 'Date,Type,Amount,Category,Description\n13-11-2026,Income,5,Salary,"=1+1"\n')
    ws = load_workbook(BytesIO(client.get("/export").data))["Ledger"]
    assert ws["F2"].value == "=1+1" and ws["F2"].data_type == "s"


# ============================================================================
# History pages: six months at a time
# ============================================================================
def seed_many_months(client, n=8):
    for i in range(n):                                    # Jan .. Aug 2026, one entry each
        add(client, "10", "Expense", "Food", f"entry {i + 1}", f"05-{i + 1:02d}-2026", "10:00")


def test_history_shows_six_months_per_page_with_links(client):
    seed_many_months(client)
    p1 = client.get("/history").get_data(as_text=True)
    assert re.findall(r"<h3>([A-Za-z]+ \d{4})</h3>", p1) == [
        "August 2026", "July 2026", "June 2026", "May 2026", "April 2026", "March 2026"]
    assert "Page 1 of 2" in p1 and "Older months" in p1 and "Newer months" not in p1
    p2 = client.get("/history?page=2").get_data(as_text=True)
    assert re.findall(r"<h3>([A-Za-z]+ \d{4})</h3>", p2) == ["February 2026", "January 2026"]
    assert "Page 2 of 2" in p2 and "Newer months" in p2 and "Older months" not in p2


def test_totals_cover_all_pages_not_just_the_visible_one(client):
    seed_many_months(client)
    assert "<strong>8</strong> transactions" in client.get("/history?page=2").get_data(as_text=True)


def test_page_links_keep_the_filters(client):
    seed_many_months(client)
    html = client.get("/history?type=Expense&year=2026").get_data(as_text=True)
    link = re.search(r'href="([^"]*page=2[^"]*)"', html).group(1)
    assert "type=Expense" in link and "year=2026" in link


def test_bad_page_numbers_are_clamped(client):
    seed_many_months(client)
    assert "Page 2 of 2" in client.get("/history?page=99").get_data(as_text=True)
    assert "Page 1 of 2" in client.get("/history?page=0").get_data(as_text=True)
    assert "Page 1 of 2" in client.get("/history?page=abc").get_data(as_text=True)


def test_no_pager_when_six_months_or_fewer(client):
    seed_many_months(client, 6)
    html = client.get("/history").get_data(as_text=True)
    assert "Older months" not in html and 'class="pager"' not in html


# ============================================================================
# Export: data ledger only
# ============================================================================
def test_export_contains_only_the_ledger_sheet_and_no_formulas(client):
    from openpyxl import load_workbook
    add(client, "50", "Income", "Salary", date="05-10-2026", time="09:00")
    add(client, "20.50", "Expense", "Food", "lunch", date="02-11-2026", time="13:00")
    wb = load_workbook(BytesIO(client.get("/export").data))
    assert wb.sheetnames == ["Ledger"]
    ws = wb["Ledger"]
    assert ws.max_row == 3 and ws.max_column == 7
    assert not any(c.data_type == "f" for row in ws.iter_rows() for c in row)


def test_export_ledger_rows_are_oldest_first_with_all_columns(client):
    from openpyxl import load_workbook
    add(client, "20.50", "Expense", "Food", "lunch", date="02-11-2026", time="13:00", payment="UPI")
    add(client, "50", "Income", "Salary", "pay", date="05-10-2026", time="09:00", payment="Bank Account")
    ws = load_workbook(BytesIO(client.get("/export").data))["Ledger"]
    assert [c.value for c in ws[2]] == ["TXN-00002", datetime(2026, 10, 5, 9, 0), "Income", 50, "Salary", "pay", "Bank Account"]
    assert [c.value for c in ws[3]] == ["PV-00001", datetime(2026, 11, 2, 13, 0), "Expense", 20.5, "Food", "lunch", "UPI"]


def test_export_file_name_says_ledger(client):
    cd = client.get("/export").headers["Content-Disposition"]
    assert "fund_ledger_" in cd and ".xlsx" in cd and "fund_report" not in cd


# ============================================================================
# Dashboard: number of records next to each sum
# ============================================================================
def card(html, name):
    return re.search(rf'<div class="card {name}">(.*?)</div>', html, re.S).group(1)


def test_dashboard_shows_record_counts_with_the_sums(client):
    add(client, "100", "Income", "Salary")
    add(client, "200", "Income", "Salary")
    add(client, "30", "Expense", "Food")
    add(client, "40", "Expense", "Food")
    add(client, "50", "Expense", "Food")
    add(client, "60", "Expense", "Food")
    html = client.get("/").get_data(as_text=True)
    inc, exp, bal = card(html, "income"), card(html, "expense"), card(html, "balance")
    assert "₹300.00" in inc and "2 records" in inc
    assert "₹180.00" in exp and "4 records" in exp
    assert "₹120.00" in bal and "6 records in total" in bal


def test_dashboard_singular_and_empty_counts(client):
    html = client.get("/").get_data(as_text=True)
    assert "0 records" in card(html, "income") and "0 records" in card(html, "expense")
    add(client, "10", "Income", "Salary")
    html = client.get("/").get_data(as_text=True)
    assert "1 record<" in card(html, "income") and "0 records" in card(html, "expense")


def test_dashboard_counts_follow_edits_and_deletes(client):
    add(client, "10", "Expense", "Food")
    add(client, "20", "Expense", "Food")
    client.post("/transactions/1/delete")
    assert "1 record<" in card(client.get("/").get_data(as_text=True), "expense")
    client.post("/transactions/2/edit", data={
        "amount": "20", "type": "Income", "category": "Salary", "description": "",
        "date": "01-11-2026", "time": "10:30", "payment_type": "Cash"})
    html = client.get("/").get_data(as_text=True)
    assert "0 records" in card(html, "expense") and "1 record<" in card(html, "income")


# ============================================================================
# Logo on receipts and vouchers
# ============================================================================
def sample_tx(**kw):
    base = dict(id=5, type="Income", amount=1200.5, date_time="2026-11-13 14:30",
                payment_type="UPI", description="Ravi Kumar, tuition fee", category="Fees")
    base.update(kw)
    return base


def test_logo_file_is_part_of_the_project():
    assert os.path.exists(documents.LOGO_PATH)


def test_logo_is_embedded_in_receipts_and_vouchers():
    for kind in ("Income", "Expense"):
        pdf = documents.build_pdf(sample_tx(type=kind)).read()
        assert pdf.startswith(b"%PDF") and b"/Subtype /Image" in pdf, kind


def test_pdf_still_builds_if_the_logo_file_is_missing(monkeypatch):
    monkeypatch.setattr(documents, "LOGO_PATH", "/no/such/logo.png")
    pdf = documents.build_pdf(sample_tx()).read()
    assert pdf.startswith(b"%PDF") and b"/Subtype /Image" not in pdf


def test_document_route_still_serves_pdf_with_logo(client):
    add(client, ttype="Expense", category="Food")
    res = client.get("/transactions/1/document")
    assert res.status_code == 200 and b"/Subtype /Image" in res.data


# ============================================================================
# Receipt / voucher layout: centred text, signature line beside its label
# ============================================================================
def pdf_words(pdf_bytes, tmp_path):
    """(page width, page height, rows) from pdftotext -bbox; rows = {y: [(x0, x1, y0, y1, word)]}"""
    path = tmp_path / "layout.pdf"
    path.write_bytes(pdf_bytes)
    xml = subprocess.run(["pdftotext", "-bbox", str(path), "-"], capture_output=True, text=True).stdout
    w, h = map(float, re.search(r'<page width="([\d.]+)" height="([\d.]+)"', xml).groups())
    rows = {}
    for x0, y0, x1, y1, word in re.findall(
            r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">([^<]*)</word>', xml):
        rows.setdefault(round(float(y0)), []).append((float(x0), float(x1), float(y0), float(y1), word))
    return w, h, rows


def row_with(rows, word):
    return next(r for r in rows.values() if any(x[4] == word for x in r))


def centre_of(row):
    return (min(x[0] for x in row) + max(x[1] for x in row)) / 2


def test_signature_row_geometry_puts_the_line_beside_the_label():
    page_w, _ = documents.landscape(documents.A4)
    left, right = 25 * documents.mm, page_w - 25 * documents.mm
    y = 400.0
    g = documents.signature_row_geometry(left, right, y, 13)
    x1, ly, x2, _ = g["signature_line"]
    label_end = g["signature_label_x"] + documents.stringWidth(g["signature_label"], documents.Fonts.regular, 13)
    assert g["signature_label"] == "Signature:"
    assert abs(ly - (y - 1.6)) < 0.01                    # on the text line, not above it
    assert x1 > label_end and x2 == right                # starts after the label, ends at the right margin
    assert g["place_line"][1] == g["signature_line"][1]  # same row and same style as Place
    assert abs((g["place_line"][2] - g["place_line"][0]) - (x2 - x1)) < 0.01   # both lines equally long


@pytest.mark.skipif(shutil.which("pdftotext") is None, reason="pdftotext not installed")
def test_paragraphs_and_title_are_centred_on_the_page(tmp_path):
    pdf = documents.build_pdf(sample_tx(), place="Chennai").read()
    w, h, rows = pdf_words(pdf, tmp_path)
    for word in ("Receipt", "Received", "towards"):
        assert abs(centre_of(row_with(rows, word)) - w / 2) < 1.5, word


@pytest.mark.skipif(shutil.which("pdftotext") is None, reason="pdftotext not installed")
def test_every_wrapped_line_of_a_long_description_is_centred(tmp_path):
    long_desc = ("Sri Balaji Stores, office groceries and pantry supplies for the month of November "
                 "including tea, coffee, sugar, snacks and cleaning items, Bill 118, GST invoice attached")
    pdf = documents.build_pdf(sample_tx(type="Expense", description=long_desc)).read()
    w, h, rows = pdf_words(pdf, tmp_path)
    assert abs(centre_of(row_with(rows, "Sri")) - w / 2) < 1.5
    assert abs(centre_of(row_with(rows, "cleaning")) - w / 2) < 1.5      # second line


@pytest.mark.skipif(shutil.which("pdftotext") is None, reason="pdftotext not installed")
@pytest.mark.parametrize("desc", ["Short", "word " * 30])
def test_the_text_block_is_centred_vertically(tmp_path, desc):
    pdf = documents.build_pdf(sample_tx(description=desc.strip())).read()
    w, h, rows = pdf_words(pdf, tmp_path)
    top = row_with(rows, "Receipt")[0][2]
    place_row = row_with(rows, "Place:")
    bottom = max(x[3] for x in place_row)
    assert abs((top + bottom) / 2 - h / 2) < 8             # block centre is the page centre (points)


@pytest.mark.skipif(shutil.which("pdftotext") is None, reason="pdftotext not installed")
def test_place_and_signature_share_a_row_and_logo_and_number_stay_in_the_corners(tmp_path):
    pdf = documents.build_pdf(sample_tx(), place="Chennai").read()
    w, h, rows = pdf_words(pdf, tmp_path)
    row = row_with(rows, "Place:")
    assert any(x[4] == "Signature:" for x in row)           # label with a colon, same row as Place
    number = row_with(rows, "No:")
    assert max(x[1] for x in number) > w * 0.8              # number in the top-right corner
    assert number[0][3] < h * 0.2                           # ... near the top edge


@pytest.mark.skipif(shutil.which("pdftotext") is None, reason="pdftotext not installed")
def test_maximum_length_description_keeps_everything_on_the_page_and_clear_of_the_logo(tmp_path):
    desc = ("long text " * 20)[:200]                         # the longest description the app allows
    pdf = documents.build_pdf(sample_tx(type="Expense", description=desc)).read()
    w, h, rows = pdf_words(pdf, tmp_path)
    logo_bottom = documents.LOGO_TOP + documents.LOGO_MAX_H                                # points from top
    assert row_with(rows, "Payment")[0][2] > logo_bottom                 # title stays below the logo
    assert max(x[3] for x in row_with(rows, "Place:")) < h - 20          # Place / Signature stay on the page


# ============================================================================
# Logo placement works for any logo shape
# ============================================================================
def write_png(path, w, h, rgb=(200, 30, 30)):
    """Minimal solid-colour PNG (no image library needed)."""
    import struct
    import zlib
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
    def chunk(tag, data):
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


@pytest.mark.parametrize("w, h", [(140, 140), (600, 200), (200, 400), (1200, 200), (50, 400)])
def test_logo_fits_the_corner_box_whatever_its_shape(tmp_path, monkeypatch, w, h):
    logo = tmp_path / "logo.png"
    write_png(logo, w, h)
    monkeypatch.setattr(documents, "LOGO_PATH", str(logo))
    page_w, page_h = documents.landscape(documents.A4)
    left = 25 * documents.mm
    path, x, y, bw, bh = documents.logo_box(page_h, left)
    assert x == left                                                    # on the left margin
    assert abs((y + bh) - (page_h - documents.LOGO_TOP)) < 0.01         # top edge fixed, so corner-anchored
    assert bw <= documents.LOGO_MAX_W + 0.01 and bh <= documents.LOGO_MAX_H + 0.01
    assert abs(bw / bh - w / h) < 0.001                                 # proportions kept
    assert max(bw, bh) in (pytest.approx(documents.LOGO_MAX_W), pytest.approx(documents.LOGO_MAX_H))   # as large as allowed
    assert documents.build_pdf(sample_tx()).read().startswith(b"%PDF")


@pytest.mark.skipif(shutil.which("pdftotext") is None, reason="pdftotext not installed")
@pytest.mark.parametrize("w, h", [(600, 200), (200, 400)])
def test_other_logo_shapes_leave_the_text_layout_untouched(tmp_path, monkeypatch, w, h):
    base = documents.build_pdf(sample_tx(), place="Chennai").read()
    logo = tmp_path / "logo.png"
    write_png(logo, w, h)
    monkeypatch.setattr(documents, "LOGO_PATH", str(logo))
    other = documents.build_pdf(sample_tx(), place="Chennai").read()
    a = pdf_words(base, tmp_path)[2]
    b = pdf_words(other, tmp_path)[2]
    assert {y: [(x[0], x[1], x[4]) for x in r] for y, r in a.items()} == \
           {y: [(x[0], x[1], x[4]) for x in r] for y, r in b.items()}


def test_jpeg_logo_is_found_too(tmp_path, monkeypatch):
    png = tmp_path / "logo.png"
    write_png(png, 100, 100)
    monkeypatch.setattr(documents, "LOGO_PATH", str(tmp_path / "logo.png"))
    assert documents.logo_box(595, 70).__class__ is tuple
    png.rename(tmp_path / "logo.jpg")                       # only a .jpg present now
    assert documents._find_logo().endswith("logo.jpg")
