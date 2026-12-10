"""Transaction numbers shown to the user.

Expenses are payment vouchers, so their number starts with PV (PV-00012).
Income keeps the TXN prefix (TXN-00005). The digits are the database id.
"""
PREFIX = {"Expense": "PV", "Income": "TXN"}


def txn_number(tx_type, tx_id):
    return f"{PREFIX.get(tx_type, 'TXN')}-{int(tx_id):05d}"
