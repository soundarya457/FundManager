# Personal Fund Manager

A lightweight personal finance tracker built with Python Flask + SQLite.

## Features
- Accounts: sign up with name, Gmail and password to log in or use guest mode(no account needed);
  forgot password - An one-time password (OTP) will be sent by email. Every user sees only their own records
- Add income or expense with amount (INR), description, category, date (dd-mm-yyyy) and time
- Category autocomplete (filters as you type), new categories register automatically
- Similar category check: typing e.g. "Fod" lists "Food" and asks whether to use the existing one or create the new one
- Income / Expense toggle 
- Payment type on every transaction: Cash, UPI, Credit Card, Debit Card, Bank Account
- Receipt (Income) and Payment Voucher (Expense) as PDF, one click from the History page, all details come from the saved transaction
- Warning box with Change or Proceed appears before a transaction with a similar new category is saved
- Unused categories are removed automatically when a transaction is deleted or moved, and at startup (the 5 built-in categories are always kept)
- Transaction history grouped month-wise(with totals per month), filterable by year, month, a
  searched date (dd-mm-yyyy, mm-yyyy or yyyy), type and category; six months per page; edit and delete
- Import Excel (.xlsx) and CSV files into the database (validation report, duplicates skipped)
- Numbers: expenses (payment vouchers) are PV-000XX, income is TXN-0000X
- Responsive layout: fills laptop screens, stacks into cards on phones
- One-click Excel export of the data ledger (one sheet: ID, date and time, type, amount in INR,
  category, description, payment type). It can be imported back into the app


## Setup
```bash
python -m venv venv
venv\Scripts\activate          # Windows
source venv/bin/activate       # Mac / Linux
pip install -r requirements.txt
python app.py
```
Open http://127.0.0.1:5000

## Run tests
```bash
pytest
```

## Project structure
```
app.py          Flask routes
database.py     SQLite connection + table creation
schema.sql      Table definitions
auth.py         accounts, passwords, OTP, rate limiting
auth_views.py   login, sign up, guest, forgot-password pages
mailer.py       sends the OTP email 
envfile.py      reads the optional .env settings file
wsgi.py         entry point for hosting (gunicorn / PythonAnywhere)
link_email.py   attaches an email to an old phone-number account
exporter.py     Excel export (data ledger)
importer.py     CSV / Excel import into the database
ids.py          PV- / TXN- numbering
categories.py   category helpers (cleaning, similar names)
documents.py    Receipt / Payment Voucher PDFs
money.py        Indian number grouping and amount in words
templates/      HTML pages (Jinja2); _transaction_form.html is shared by Add and Edit
static/         CSS and JavaScript
tests/          pytest tests
```
The database file `fund.db` is created automatically on first run.

## Importing data
Open **Import**, choose a `.csv` or `.xlsx` file (up to 5 MB, 20,000 rows) and click Import.
Valid rows are saved to the database; rows with problems are listed with their row number.
The same file can be imported again safely: rows already in the app are skipped.

| Column | Required | Notes |

| Date | Yes | dd-mm-yyyy (optionally with a time, 13-11-2026 14:30); dd/mm/yyyy, yyyy-mm-dd and Excel dates also work. No time means 00:00. |
| Type | Yes | Income or Expense |
| Amount | Yes | Positive number (commas, rupee sign and "Rs" are ignored) |
| Category | Yes | Up to 40 characters; new categories are created, "food" = "Food" |
| Description | No | Used on receipts and vouchers |
| Payment Type | No | Cash, UPI, Credit Card, Debit Card or Bank Account, anything else is left blank |

Column names are matched loosely and in any order. An ID column is ignored (new IDs are assigned).
If a workbook has a sheet called Ledger (the app's own export) that sheet is used, so
Export then Import works as a backup and restore. A sample file can be downloaded from the Import page.
Excel files are read for their values only; formulas are never run.

## Accounts, guest mode and password reset
Open the app and you land on the login page.
*Sign up - Name, Gmail / email address and password (at least 8 characters). You are logged in straight away. 
*Log in - Gmail and password. 
*Continue as guest - Try the app without an account. Guest records are temporary and are deleted when you click Exit guest mode. Signing up while in guest mode keeps your guest records.
*Forgot password - Enter your email address, receive a 6-digit OTP by email (valid 10 minutes), enter it, then choose a new password.
