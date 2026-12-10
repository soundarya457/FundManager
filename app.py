"""Personal Fund Manager - Flask app (routes)."""
import hmac
import os
import re
import secrets
from datetime import datetime, timedelta

from flask import (Flask, Response, flash, g, jsonify, redirect, render_template, request,
                   send_file, session, url_for)
from markupsafe import Markup

import envfile
envfile.load_env()                       # settings in the .env file (SMS keys, DOC_PLACE ...) before anything reads them

import auth
import database
import documents
import importer
from categories import clean_name, similar_categories
from exporter import export_bytes
from ids import txn_number
from money import indian_grouping

def _load_secret_key():
    """The key that signs login cookies. Use the SECRET_KEY environment variable, or let the app
    create a random one the first time it runs and keep it in secret.key (never commit that file)."""
    env = os.environ.get("SECRET_KEY", "").strip()
    if env:
        return env
    path = os.path.join(database.BASE_DIR, "secret.key")
    try:
        with open(path, encoding="utf-8") as f:
            key = f.read().strip()
        if key:
            return key
    except OSError:
        pass
    key = secrets.token_hex(32)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(key)
        os.chmod(path, 0o600)
    except OSError:
        pass                                  # read-only folder: sessions last until the app restarts
    return key


app = Flask(__name__)
app.secret_key = _load_secret_key()
auth.configure(app.secret_key)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("FUND_HTTPS") == "1",   # set FUND_HTTPS=1 when served over https
    PERMANENT_SESSION_LIFETIME=timedelta(days=14),
    CSRF_ENABLED=True,
)
# Printed after "Place:" on receipts and vouchers. Leave empty to write it by hand.
app.config["DOCUMENT_PLACE"] = os.environ.get("DOC_PLACE", "")
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024     # import files up to 5 MB

AMOUNT_RE = re.compile(r"^\d{1,10}(\.\d{1,2})?$")  # positive number, max 2 decimals
DB_FORMAT = "%Y-%m-%d %H:%M"      # how dates are stored in SQLite (sortable)
UI_DATE = "%d-%m-%Y"              # how dates are shown and typed (dd-mm-yyyy)


# ---------------------------------------------------------------- Filters
@app.template_filter("inr")
def inr(value):
    """Format a number as Indian rupees with lakh/crore grouping: 1234567.5 -> ₹12,34,567.50"""
    value = float(value)
    return f"{'-' if value < 0 else ''}₹{indian_grouping(value)}"


@app.template_filter("dmy")
def dmy(value):
    """'2026-11-13 14:30' -> '13-11-2026 14:30'"""
    return datetime.strptime(value, DB_FORMAT).strftime(f"{UI_DATE} %H:%M")


@app.template_filter("txn_no")
def txn_no(row):
    """PV-00012 for expenses (payment vouchers), TXN-00005 for income."""
    return txn_number(row["type"], row["id"])


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


def csrf_input():
    return Markup('<input type="hidden" name="csrf_token" value="%s">') % csrf_token()


@app.context_processor
def inject_globals():
    return {"payment_types": database.PAYMENT_TYPES, "user": g.get("user"), "csrf_input": csrf_input}


# Pages that can be opened without being logged in
PUBLIC_ENDPOINTS = {"auth.login", "auth.signup", "auth.guest", "auth.forgot", "auth.forgot_verify",
                    "auth.forgot_resend", "auth.forgot_reset", "static"}


@app.before_request
def load_user_and_guard():
    """1) find who is logged in, 2) send visitors to the login page, 3) check the CSRF token."""
    g.user = None
    uid = session.get("uid")
    if uid:
        conn = database.get_db()
        try:
            user = auth.get_user(conn, uid)
        finally:
            conn.close()
        if (user and user["session_version"] == session.get("sv") and not auth.guest_expired(user)):
            g.user = user
        else:
            session.pop("uid", None)
            session.pop("sv", None)

    endpoint = request.endpoint
    if endpoint is None:
        return None                                   # unknown URL -> normal 404
    if g.user is None and endpoint not in PUBLIC_ENDPOINTS:
        if request.method == "GET":
            return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))
        flash("Please log in to continue.", "error")
        return redirect(url_for("auth.login"))

    if request.method == "POST" and app.config.get("CSRF_ENABLED", True):
        sent = request.form.get("csrf_token", "")
        if not sent or not hmac.compare_digest(sent, session.get("csrf", "")):
            return render_template(
                "error.html", title="Please try again",
                message="This page expired or the request could not be verified. "
                        "Go back, refresh the page and try again."), 400
    return None


# ---------------------------------------------------------------- Helpers
def get_or_create_category(conn, user_id, name):
    """Return the category id; register a brand-new name automatically (for this user)."""
    row = conn.execute("SELECT id FROM categories WHERE user_id = ? AND name = ?", (user_id, name)).fetchone()
    if row:
        return row["id"]
    return conn.execute("INSERT INTO categories (user_id, name) VALUES (?, ?)", (user_id, name)).lastrowid


def resolve_category(conn, user_id, form, category):
    """Decide what to do with the typed category.

    Returns (category_name, similar). When `similar` is not empty the caller must
    show the warning box first (nothing is saved yet). The box posts one of:
      action=change   -> use the existing category picked in `use_existing`
      action=proceed  -> keep the typed text as a new category (`warned_category`
                         must still match what is typed, so edited text is re-checked)
    """
    action = form.get("action", "")
    if action == "change":
        chosen = clean_name(form.get("use_existing"))
        row = conn.execute("SELECT name FROM categories WHERE user_id = ? AND name = ?",
                           (user_id, chosen)).fetchone()
        if row:
            return row["name"], []
    # Exact match (case-insensitive) -> just use it
    exact = conn.execute("SELECT name FROM categories WHERE user_id = ? AND name = ?",
                         (user_id, category)).fetchone()
    if exact:
        return exact["name"], []
    if action == "proceed" and clean_name(form.get("warned_category")).lower() == category.lower():
        return category, []
    return category, similar_categories(conn, category, user_id)


def validate_transaction(form):
    """Shared by the Add and Edit pages. Returns (errors, cleaned_values)."""
    errors = []
    amount_raw = form.get("amount", "").strip()
    ttype = form.get("type", "")
    category = clean_name(form.get("category"))
    description = form.get("description", "").strip()
    payment_type = form.get("payment_type", "")
    date_raw = form.get("date", "").strip()
    time_raw = form.get("time", "").strip()

    if not AMOUNT_RE.match(amount_raw) or float(amount_raw) <= 0:
        errors.append("Amount must be a positive number with up to 2 decimals.")
    if ttype not in ("Income", "Expense"):
        errors.append("Choose Income or Expense.")
    if payment_type not in database.PAYMENT_TYPES:
        errors.append("Choose a payment type.")
    if not category:
        errors.append("Category is required.")
    elif len(category) > 40:
        errors.append("Category must be 40 characters or fewer.")
    if len(description) > 200:
        errors.append("Description must be 200 characters or fewer.")

    date_time = None
    try:
        date_time = datetime.strptime(f"{date_raw} {time_raw}", f"{UI_DATE} %H:%M")
    except ValueError:
        errors.append("Enter a valid date as dd-mm-yyyy and a time.")

    cleaned = {
        "amount": round(float(amount_raw), 2) if not errors else None,
        "type": ttype,
        "category": category,
        "description": description,
        "payment_type": payment_type,
        "date_time": date_time.strftime(DB_FORMAT) if date_time else None,
    }
    return errors, cleaned


def now_form():
    now = datetime.now()
    return {"type": "Expense", "date": now.strftime(UI_DATE), "time": now.strftime("%H:%M")}


# ---------------------------------------------------------------- Add page
@app.route("/", methods=["GET", "POST"])
def index():
    uid = g.user["id"]
    conn = database.get_db()
    try:
        form = now_form()
        warning = None
        if request.method == "POST":
            form = request.form.to_dict()
            errors, data = validate_transaction(request.form)
            if errors:
                for e in errors:
                    flash(e, "error")
            else:
                name, similar = resolve_category(conn, uid, request.form, data["category"])
                if similar:
                    # Nothing is saved yet: ask the user first
                    warning = {"typed": data["category"], "similar": similar}
                else:
                    cat_id = get_or_create_category(conn, uid, name)
                    conn.execute(
                        """INSERT INTO transactions
                               (user_id, date_time, type, amount, category_id, description, payment_type)
                           VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        (uid, data["date_time"], data["type"], data["amount"], cat_id,
                         data["description"], data["payment_type"]),
                    )
                    conn.commit()
                    flash("Transaction saved.", "success")
                    return redirect(url_for("index"))

        totals = conn.execute(
            """SELECT COALESCE(SUM(CASE WHEN type='Income'  THEN amount END), 0) AS income,
                      COALESCE(SUM(CASE WHEN type='Expense' THEN amount END), 0) AS expense,
                      COUNT(CASE WHEN type='Income'  THEN 1 END) AS income_count,
                      COUNT(CASE WHEN type='Expense' THEN 1 END) AS expense_count
               FROM transactions WHERE user_id = ?""",
            (uid,),
        ).fetchone()
        return render_template("index.html", form=form, totals=totals, warning=warning)
    finally:
        conn.close()


# ----------------------------------------------------- Autocomplete endpoint
@app.route("/api/categories")
def api_categories():
    """Dropdown data: names containing the text, plus similar-looking ones.

    exact   -> the typed text already is an existing category
    similar -> existing categories that look like the typed text (for the warning note)
    items   -> everything to show in the dropdown
    """
    q = clean_name(request.args.get("q"))
    if not q:
        return jsonify({"exact": False, "similar": [], "items": []})
    uid = g.user["id"]
    conn = database.get_db()
    try:
        contains = [r["name"] for r in conn.execute(
            "SELECT name FROM categories WHERE user_id = ? AND name LIKE ? ORDER BY name LIMIT 8",
            (uid, f"%{q}%"))]
        exact = conn.execute("SELECT 1 FROM categories WHERE user_id = ? AND name = ?",
                             (uid, q)).fetchone() is not None
        similar = similar_categories(conn, q, uid)
    finally:
        conn.close()
    items = contains + [n for n in similar if n not in contains]
    return jsonify({"exact": exact, "similar": [] if exact else similar, "items": items[:8]})


# ----------------------------------------------------------------- History
MONTHS_PER_PAGE = 6          # History shows six months at a time (keeps the page light)
MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August",
               "September", "October", "November", "December"]


def parse_date_search(text):
    """'13-11-2026' (a day), '11-2026' (a month) or '2026' (a year) -> (SQL, value).
    Returns None when the text is not a valid date."""
    text = text.strip().replace("/", "-")
    m = re.fullmatch(r"(\d{1,2})-(\d{1,2})-(\d{4})", text)
    if m:
        try:
            day = datetime(int(m[3]), int(m[2]), int(m[1]))
        except ValueError:
            return None
        return "substr(t.date_time, 1, 10) = ?", day.strftime("%Y-%m-%d")
    m = re.fullmatch(r"(\d{1,2})-(\d{4})", text)
    if m and 1 <= int(m[1]) <= 12:
        return "substr(t.date_time, 1, 7) = ?", f"{m[2]}-{int(m[1]):02d}"
    if re.fullmatch(r"\d{4}", text):
        return "substr(t.date_time, 1, 4) = ?", text
    return None


@app.route("/history")
def history():
    cat_id = request.args.get("category", type=int)
    ttype = request.args.get("type", "")
    year = request.args.get("year", "").strip()
    month = request.args.get("month", "").strip()
    q = request.args.get("q", "").strip()

    sql = """SELECT t.id, t.date_time, t.type, t.amount, t.payment_type, c.name AS category,
                    t.description
             FROM transactions t JOIN categories c ON c.id = t.category_id WHERE t.user_id = ?"""
    uid = g.user["id"]
    params = [uid]
    if cat_id:
        sql += " AND t.category_id = ?"
        params.append(cat_id)
    if ttype in ("Income", "Expense"):
        sql += " AND t.type = ?"
        params.append(ttype)
    else:
        ttype = ""
    if re.fullmatch(r"\d{4}", year):
        sql += " AND substr(t.date_time, 1, 4) = ?"
        params.append(year)
    else:
        year = ""
    if re.fullmatch(r"(0[1-9]|1[0-2])", month):
        sql += " AND substr(t.date_time, 6, 2) = ?"
        params.append(month)
    else:
        month = ""
    if q:
        parsed = parse_date_search(q)
        if parsed:
            sql += f" AND {parsed[0]}"
            params.append(parsed[1])
        else:
            flash("Search a date as dd-mm-yyyy, mm-yyyy or yyyy (for example 13-11-2026).", "error")
    sql += " ORDER BY t.date_time DESC, t.id DESC"

    conn = database.get_db()
    rows = conn.execute(sql, params).fetchall()
    categories = conn.execute("SELECT id, name FROM categories WHERE user_id = ? ORDER BY name", (uid,)).fetchall()
    years = [r["y"] for r in conn.execute(
        "SELECT DISTINCT substr(date_time, 1, 4) AS y FROM transactions WHERE user_id = ? ORDER BY y DESC",
        (uid,))]
    conn.close()

    # Segregate by month (newest first): each group has its own totals
    groups = {}
    for r in rows:
        key = r["date_time"][:7]
        grp = groups.setdefault(key, {
            "key": key, "label": datetime.strptime(key, "%Y-%m").strftime("%B %Y"),
            "rows": [], "income": 0.0, "expense": 0.0})
        grp["rows"].append(r)
        grp["income" if r["type"] == "Income" else "expense"] += r["amount"]
    groups = list(groups.values())
    for grp in groups:
        grp["income"], grp["expense"] = round(grp["income"], 2), round(grp["expense"], 2)
    totals = {
        "count": len(rows),
        "income": round(sum(grp["income"] for grp in groups), 2),
        "expense": round(sum(grp["expense"] for grp in groups), 2),
    }

    # Totals above cover every match; only MONTHS_PER_PAGE months are drawn per page
    total_pages = max(1, -(-len(groups) // MONTHS_PER_PAGE))
    page = min(max(request.args.get("page", 1, type=int), 1), total_pages)
    groups = groups[(page - 1) * MONTHS_PER_PAGE: page * MONTHS_PER_PAGE]
    keep = {k: v for k, v in (("category", cat_id), ("type", ttype), ("year", year),
                              ("month", month), ("q", q)) if v}
    prev_url = url_for("history", **keep, page=page - 1) if page > 1 else None
    next_url = url_for("history", **keep, page=page + 1) if page < total_pages else None
    return render_template(
        "history.html", groups=groups, totals=totals, categories=categories, years=years,
        page=page, total_pages=total_pages, prev_url=prev_url, next_url=next_url,
        months=[(f"{i:02d}", n) for i, n in enumerate(MONTH_NAMES, start=1)],
        sel_cat=cat_id, sel_type=ttype, sel_year=year, sel_month=month, q=q,
        filtered=bool(cat_id or ttype or year or month or q))


@app.route("/transactions/<int:tx_id>/edit", methods=["GET", "POST"])
def edit_transaction(tx_id):
    uid = g.user["id"]
    conn = database.get_db()
    try:
        tx = conn.execute(
            """SELECT t.id, t.date_time, t.type, t.amount, t.description, t.payment_type,
                      c.name AS category
               FROM transactions t JOIN categories c ON c.id = t.category_id
               WHERE t.id = ? AND t.user_id = ?""",
            (tx_id, uid),
        ).fetchone()
        if tx is None:
            flash("Transaction not found.", "error")
            return redirect(url_for("history"))

        dt = datetime.strptime(tx["date_time"], DB_FORMAT)
        form = {
            "type": tx["type"],
            "amount": f"{tx['amount']:.2f}",
            "category": tx["category"],
            "description": tx["description"],
            "payment_type": tx["payment_type"] or "",
            "date": dt.strftime(UI_DATE),
            "time": dt.strftime("%H:%M"),
        }

        warning = None
        if request.method == "POST":
            form = request.form.to_dict()
            errors, data = validate_transaction(request.form)
            if errors:
                for e in errors:
                    flash(e, "error")
            else:
                name, similar = resolve_category(conn, uid, request.form, data["category"])
                if similar:
                    warning = {"typed": data["category"], "similar": similar}
                else:
                    cat_id = get_or_create_category(conn, uid, name)
                    conn.execute(
                        """UPDATE transactions
                           SET date_time = ?, type = ?, amount = ?, category_id = ?,
                               description = ?, payment_type = ?
                           WHERE id = ? AND user_id = ?""",
                        (data["date_time"], data["type"], data["amount"], cat_id,
                         data["description"], data["payment_type"], tx_id, uid),
                    )
                    database.prune_unused_categories(conn, uid)   # old category may now be unused
                    conn.commit()
                    flash("Transaction updated.", "success")
                    return redirect(url_for("history"))

        return render_template("edit.html", form=form, tx_id=tx_id,
                               tx_no=txn_number(tx["type"], tx["id"]), warning=warning)
    finally:
        conn.close()


@app.route("/transactions/<int:tx_id>/delete", methods=["POST"])
def delete_transaction(tx_id):
    """Remove the row from the database, then any category that is now unused."""
    uid = g.user["id"]
    conn = database.get_db()
    deleted = conn.execute("DELETE FROM transactions WHERE id = ? AND user_id = ?", (tx_id, uid)).rowcount
    removed = database.prune_unused_categories(conn, uid)
    conn.commit()
    conn.close()
    if not deleted:
        flash("Transaction not found.", "error")
    elif removed:
        flash(f'Transaction deleted. Unused category "{removed[0]}" removed.'
              if len(removed) == 1 else
              f"Transaction deleted. {len(removed)} unused categories removed.", "success")
    else:
        flash("Transaction deleted.", "success")
    return redirect(url_for("history"))


# --------------------------------------------------- Receipt / Payment Voucher
@app.route("/transactions/<int:tx_id>/document")
def transaction_document(tx_id):
    """PDF for one transaction: Receipt for Income, Payment Voucher for Expense."""
    conn = database.get_db()
    tx = conn.execute(
        """SELECT t.id, t.date_time, t.type, t.amount, t.payment_type, t.description,
                  c.name AS category
           FROM transactions t JOIN categories c ON c.id = t.category_id
           WHERE t.id = ? AND t.user_id = ?""",
        (tx_id, g.user["id"]),
    ).fetchone()
    conn.close()
    if tx is None:
        flash("Transaction not found.", "error")
        return redirect(url_for("history"))

    tx = dict(tx)
    fields = documents.document_fields(tx, app.config["DOCUMENT_PLACE"])
    pdf = documents.build_pdf(tx, app.config["DOCUMENT_PLACE"])
    return send_file(
        pdf,
        mimetype="application/pdf",
        as_attachment=request.args.get("download") == "1",   # opens in the browser by default
        download_name=f"{fields['filename_label']}_{fields['number']}.pdf",
    )


# ------------------------------------------------------------------ Import
@app.route("/import", methods=["GET", "POST"])
def import_data():
    result, filename = None, ""
    if request.method == "POST":
        upload = request.files.get("file")
        if upload is None or not upload.filename:
            flash("Choose a .csv or .xlsx file first.", "error")
        else:
            filename = upload.filename
            conn = database.get_db()
            try:
                result = importer.import_file(
                    conn, filename, upload.read(), g.user["id"],
                    skip_duplicates=request.form.get("skip_duplicates") == "1")
            except importer.ImportProblem as e:
                flash(str(e), "error")
            finally:
                conn.close()
    return render_template("import.html", result=result, filename=filename,
                           max_errors=importer.MAX_ERRORS_SHOWN)


@app.route("/import/sample.csv")
def import_sample():
    return Response(
        importer.sample_csv(), mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=fund_manager_import_sample.csv"})


@app.errorhandler(413)
def file_too_large(_error):
    flash("That file is too large. The limit is 5 MB.", "error")
    return redirect(url_for("import_data"))


# ------------------------------------------------------------------ Export
@app.route("/export")
def export():
    name = f"fund_ledger_{datetime.now().strftime('%d-%m-%Y')}.xlsx"
    return send_file(
        export_bytes(g.user["id"]),
        as_attachment=True,
        download_name=name,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


from auth_views import bp as auth_bp  # noqa: E402  (imported last: it needs `app` objects above)

app.register_blueprint(auth_bp)


if __name__ == "__main__":
    database.init_db()
    app.run(debug=True)
