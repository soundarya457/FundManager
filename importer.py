"""Import transactions from a CSV or Excel (.xlsx) file into the database.

* Column names are matched loosely (see COLUMN_ALIASES), so the app's own export,
  the sample CSV, and most hand-made sheets work.
* Valid rows are saved; invalid rows are reported with their row number and reason.
* Rows already in the app are skipped (optional), so importing the same file twice is safe.
* The file is read in memory only; nothing is written to disk.
"""
import csv
import io
import re
from collections import Counter
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import database
from categories import clean_name, similar_categories

MAX_ROWS = 20000
MAX_ERRORS_SHOWN = 50

COLUMN_ALIASES = {
    "date": {"date", "datetime", "dateandtime", "dated", "transactiondate", "txndate"},
    "time": {"time"},
    "type": {"type", "transactiontype", "txntype"},
    "amount": {"amount", "amountinr", "amountrs", "amountinrs", "value"},
    "category": {"category"},
    "description": {"description", "desc", "narration", "notes", "note", "details",
                    "particulars", "remarks"},
    "payment": {"paymenttype", "payment", "paymentmethod", "paymentmode", "mode"},
    "id": {"transactionid", "id", "txnid", "txnno", "no"},      # ignored: new ids are assigned
}
REQUIRED = ["date", "type", "amount", "category"]
FIELD_LABELS = {"date": "Date", "type": "Type", "amount": "Amount", "category": "Category"}

PAYMENT_ALIASES = {
    "cash": "Cash", "upi": "UPI",
    "creditcard": "Credit Card", "credit": "Credit Card", "cc": "Credit Card",
    "debitcard": "Debit Card", "debit": "Debit Card", "dc": "Debit Card",
    "bankaccount": "Bank Account", "bank": "Bank Account", "banktransfer": "Bank Account",
}

DATE_FORMATS = [
    "%d-%m-%Y %H:%M", "%d-%m-%Y %H:%M:%S", "%d-%m-%Y",
    "%d/%m/%Y %H:%M", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y",
    "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d",
    "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S",
]
DB_FORMAT = "%Y-%m-%d %H:%M"


class ImportProblem(Exception):
    """The whole file cannot be imported (wrong type, no header, missing columns ...)."""


class ImportResult:
    def __init__(self):
        self.rows_read = 0
        self.imported = 0
        self.duplicates = 0
        self.errors = []            # [(row number, message)]
        self.warnings = []          # [message]
        self.new_categories = []    # [(name, [similar existing names])]

    @property
    def error_count(self):
        return len(self.errors)


# ------------------------------------------------------------------ reading
def _norm(header):
    return re.sub(r"[^a-z0-9]", "", str(header or "").lower())


def _read_csv(data):
    for enc in ("utf-8-sig", "cp1252"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ImportProblem("The file could not be read as text. Save it as CSV (UTF-8) and try again.")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return list(csv.reader(io.StringIO(text), dialect))


def _read_xlsx(data):
    from openpyxl import load_workbook
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise ImportProblem("This does not look like a valid .xlsx file. "
                            "Open it in Excel and save it as .xlsx or .csv, then try again.")
    try:
        ws = wb["Ledger"] if "Ledger" in wb.sheetnames else wb.worksheets[0]
        return [list(r) for r in ws.iter_rows(values_only=True)]
    finally:
        wb.close()


def read_table(filename, data):
    name = (filename or "").lower()
    if name.endswith(".csv"):
        return _read_csv(data)
    if name.endswith(".xlsx") or name.endswith(".xlsm"):
        return _read_xlsx(data)
    if name.endswith(".xls"):
        raise ImportProblem("Old .xls files are not supported. Save the file as .xlsx or .csv and try again.")
    raise ImportProblem("Please choose a .csv or .xlsx file.")


# ------------------------------------------------------------------ parsing
def _blank(v):
    return v is None or str(v).strip() == ""


def parse_date(value, time_value=None):
    """Returns a datetime or None. Accepts Excel dates, dd-mm-yyyy, dd/mm/yyyy, yyyy-mm-dd."""
    if isinstance(value, datetime):
        dt = value.replace(second=0, microsecond=0)
    elif isinstance(value, date):
        dt = datetime.combine(value, time(0, 0))
    elif isinstance(value, (int, float)) and 20000 < value < 80000:       # Excel serial number
        from openpyxl.utils.datetime import from_excel
        dt = from_excel(value).replace(second=0, microsecond=0)
    else:
        text = " ".join(str(value or "").split())
        dt = None
        for fmt in DATE_FORMATS:
            try:
                dt = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        if dt is None:
            return None
        dt = dt.replace(second=0)
    # separate time column, only when the date itself carried no time
    if time_value is not None and not _blank(time_value) and dt.hour == 0 and dt.minute == 0:
        if isinstance(time_value, datetime):
            t = time_value.time()
        elif isinstance(time_value, time):
            t = time_value
        else:
            t = None
            for fmt in ("%H:%M", "%H:%M:%S"):
                try:
                    t = datetime.strptime(str(time_value).strip(), fmt).time()
                    break
                except ValueError:
                    continue
            if t is None:
                return None
        dt = dt.replace(hour=t.hour, minute=t.minute)
    return dt


def parse_amount(value):
    """Returns a float rounded to 2 places, or None when invalid. Must be > 0."""
    try:
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float, Decimal)):
            d = Decimal(str(value))
        else:
            text = re.sub(r"(?i)(inr|rs\.?|\u20b9|,|\s)", "", str(value or ""))
            d = Decimal(text)
        d = d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return None
    if not d.is_finite() or d <= 0 or d >= Decimal(10) ** 10:
        return None
    return float(d)


def parse_type(value):
    v = str(value or "").strip().lower()
    return {"income": "Income", "expense": "Expense"}.get(v)


def parse_payment(value):
    """Returns (payment type or None, recognised flag)."""
    if _blank(value):
        return None, True
    key = re.sub(r"[^a-z]", "", str(value).lower())
    mapped = PAYMENT_ALIASES.get(key)
    return mapped, mapped is not None


def map_headers(header_row):
    index = {}
    for col, h in enumerate(header_row):
        n = _norm(h)
        for field, names in COLUMN_ALIASES.items():
            if n in names and field not in index:
                index[field] = col
    missing = [FIELD_LABELS[f] for f in REQUIRED if f not in index]
    if missing:
        raise ImportProblem(
            "Missing required column(s): " + ", ".join(missing) +
            ". The first row must contain the column names (Date, Type, Amount, Category, "
            "and optionally Description, Payment Type).")
    return index


# ------------------------------------------------------------------- import
def import_file(conn, filename, data, user_id, skip_duplicates=True):
    """Parse the file and save valid rows for this user. Commits on success. Returns an ImportResult."""
    table = read_table(filename, data)

    # header = first non-empty row
    start = next((i for i, r in enumerate(table) if any(not _blank(c) for c in r)), None)
    if start is None:
        raise ImportProblem("The file is empty.")
    cols = map_headers(table[start])
    body = table[start + 1:]
    if len(body) > MAX_ROWS:
        raise ImportProblem(f"Too many rows ({len(body):,}). Import at most {MAX_ROWS:,} rows at a time.")

    def cell(row, field):
        i = cols.get(field)
        return row[i] if i is not None and i < len(row) else None

    result = ImportResult()

    # what is already in the app (as a multiset, so repeated identical rows are respected)
    existing = Counter()
    if skip_duplicates:
        for r in conn.execute(
                """SELECT t.date_time, t.type, t.amount, c.name, t.description
                   FROM transactions t JOIN categories c ON c.id = t.category_id
                   WHERE t.user_id = ?""", (user_id,)):
            existing[(r["date_time"], r["type"], round(r["amount"], 2), r["name"].lower(),
                      (r["description"] or "").strip())] += 1

    cat_ids = {r["name"].lower(): r["id"] for r in conn.execute(
        "SELECT id, name FROM categories WHERE user_id = ?", (user_id,))}
    unknown_payment = Counter()
    long_desc = 0

    try:
        for offset, row in enumerate(body):
            row_no = start + 2 + offset                 # 1-based row number as shown in Excel
            if all(_blank(c) for c in row):
                continue
            result.rows_read += 1
            problems = []

            dt = parse_date(cell(row, "date"), cell(row, "time"))
            if dt is None:
                problems.append("date is not valid (use dd-mm-yyyy, dd/mm/yyyy or yyyy-mm-dd)")
            ttype = parse_type(cell(row, "type"))
            if ttype is None:
                problems.append("type must be Income or Expense")
            amount = parse_amount(cell(row, "amount"))
            if amount is None:
                problems.append("amount must be a positive number")
            category = clean_name(str(cell(row, "category") or ""))
            if not category:
                problems.append("category is empty")
            elif len(category) > 40:
                problems.append("category is longer than 40 characters")
            if problems:
                result.errors.append((row_no, "; ".join(problems)))
                continue

            description = str(cell(row, "description") or "").strip()
            if len(description) > 200:
                description, long_desc = description[:200], long_desc + 1
            payment, recognised = parse_payment(cell(row, "payment"))
            if not recognised:
                unknown_payment[str(cell(row, "payment")).strip()] += 1

            date_time = dt.strftime(DB_FORMAT)
            key = (date_time, ttype, amount, category.lower(), description)
            if skip_duplicates and existing[key] > 0:
                existing[key] -= 1
                result.duplicates += 1
                continue

            cat_id = cat_ids.get(category.lower())
            if cat_id is None:
                similar = similar_categories(conn, category, user_id)
                cat_id = conn.execute("INSERT INTO categories (user_id, name) VALUES (?, ?)",
                                      (user_id, category)).lastrowid
                cat_ids[category.lower()] = cat_id
                result.new_categories.append((category, similar))
            conn.execute(
                """INSERT INTO transactions
                       (user_id, date_time, type, amount, category_id, description, payment_type)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (user_id, date_time, ttype, amount, cat_id, description, payment))
            result.imported += 1
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    if unknown_payment:
        shown = ", ".join(f'"{k}"' for k in list(unknown_payment)[:5])
        result.warnings.append(
            f"{sum(unknown_payment.values())} row(s) had a payment type that is not one of "
            f"{', '.join(database.PAYMENT_TYPES)} ({shown}); it was left blank.")
    if long_desc:
        result.warnings.append(f"{long_desc} description(s) were longer than 200 characters and were shortened.")
    return result


def sample_csv():
    """A small example file, downloadable from the Import page."""
    return (
        "Date,Type,Amount,Category,Description,Payment Type\r\n"
        "13-11-2026 14:30,Income,1200.50,Tuition,Ravi Kumar - October tuition fee - UPI ref 4021,UPI\r\n"
        "12-11-2026 16:40,Expense,2499,Shopping,Sports Hub - running shoes - Bill 118,Debit Card\r\n"
        "10-11-2026,Expense,350,Food,Office lunch,Cash\r\n"
    )
