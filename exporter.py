"""Excel export: the data ledger only (one sheet, one row per transaction).

- Dates are real date/time cells shown as dd-mm-yyyy hh:mm.
- Amounts are in INR.
- The sheet is named "Ledger", which is also what the importer looks for, so an
  exported file can be imported back.
"""
import io
from datetime import datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

import database
from ids import txn_number

FONT = "Arial"
HEAD_FONT = Font(name=FONT, bold=True, color="FFFFFF")
HEAD_FILL = PatternFill("solid", fgColor="4F46E5")
BODY_FONT = Font(name=FONT)
MONEY = '"\u20b9" #,##0.00'
DATETIME_FMT = "dd-mm-yyyy hh:mm"

HEADERS = ["Transaction ID", "Date & Time", "Type", "Amount (INR)", "Category", "Description", "Payment Type"]
WIDTHS = [16, 20, 10, 16, 20, 40, 16]


def build_workbook(user_id):
    conn = database.get_db()
    ledger = conn.execute(
        """SELECT t.id, t.date_time, t.type, t.amount, c.name AS category, t.description,
                  t.payment_type
           FROM transactions t JOIN categories c ON c.id = t.category_id
           WHERE t.user_id = ?
           ORDER BY t.date_time, t.id""",
        (user_id,),
    ).fetchall()
    conn.close()

    wb = Workbook()
    ws = wb.active
    ws.title = "Ledger"

    ws.append(HEADERS)
    for cell in ws[1]:
        cell.font = HEAD_FONT
        cell.fill = HEAD_FILL
        cell.alignment = Alignment(horizontal="center", wrap_text=True)

    for r in ledger:
        ws.append([
            txn_number(r["type"], r["id"]),
            datetime.strptime(r["date_time"], "%Y-%m-%d %H:%M"),
            r["type"],
            round(r["amount"], 2),
            r["category"],
            r["description"],
            r["payment_type"] or "",
        ])

    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.font = BODY_FONT
            if cell.column == 4:
                cell.number_format = MONEY
            elif cell.column == 2:
                cell.number_format = DATETIME_FMT
            # imported text such as "=1+1" must stay plain text, never become a formula
            if cell.column >= 5 and isinstance(cell.value, str) and cell.value[:1] in ("=", "+", "-", "@"):
                cell.data_type = "s"

    for i, w in enumerate(WIDTHS, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    return wb


def export_bytes(user_id):
    buf = io.BytesIO()
    build_workbook(user_id).save(buf)
    buf.seek(0)
    return buf
