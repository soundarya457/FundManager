"""Category helpers shared by the web pages and the importer."""
import difflib
import os


def clean_name(text):
    """Trim and collapse repeated spaces: '  Eating   out ' -> 'Eating out'."""
    return " ".join((text or "").split())


def similar_categories(conn, name, user_id, limit=5):
    """Existing categories of this user that look like `name` but are not the same word.

    'Fod' -> Food, 'Shoping' -> Shopping, 'Bill' -> Bills.
    Similar = one contains the other (3+ letters), they share the first 5+ letters,
    or the spelling is very close.
    """
    key = name.lower()
    found = []
    for row in conn.execute("SELECT name FROM categories WHERE user_id = ?", (user_id,)):
        other = row["name"].lower()
        if other == key:
            continue
        ratio = difflib.SequenceMatcher(None, key, other).ratio()
        contains = len(key) >= 3 and len(other) >= 3 and (key in other or other in key)
        same_start = len(os.path.commonprefix([key, other])) >= 5     # Salaries / Salary
        if contains or same_start or ratio >= 0.8:
            found.append((0 if contains else 1, -ratio, row["name"]))
    found.sort()
    return [n for _, _, n in found[:limit]]
