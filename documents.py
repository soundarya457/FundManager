"""Receipt / Payment Voucher PDFs.

The layout follows the supplied template (docex.pptx):
  Income  -> "Receipt"          Expense -> "Payment Voucher"
  top-right number, centred title, two centred lines, then Date / Place / Signature.
All details come from the saved transaction. Only the selected payment method is
printed (no list of other options, no blank brackets).
"""
import io
import os
from datetime import datetime

from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from ids import txn_number
from money import amount_in_words, indian_grouping

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FONT_DIR = os.path.join(BASE_DIR, "static", "fonts")
LOGO_PATH = os.path.join(BASE_DIR, "static", "img", "logo.png")
LOGO_MAX_W = 45 * mm         # the logo is scaled to fit this box (any shape: square, wide or tall)
LOGO_MAX_H = 34 * mm         # tall enough for the foundation name and tagline to stay readable
LOGO_TOP = 10 * mm           # distance from the top edge of the page

# ------------------------------------------------------------------ fonts
class Fonts:
    regular, bold, rupee = "Helvetica", "Helvetica-Bold", "Rs. "     # fallback if files are missing


_loaded = False


def _load_fonts():
    """Carlito (open licence) has the rupee symbol; Helvetica does not."""
    global _loaded
    if _loaded:
        return
    try:
        pdfmetrics.registerFont(TTFont("Carlito", os.path.join(FONT_DIR, "Carlito-Regular.ttf")))
        pdfmetrics.registerFont(TTFont("Carlito-Bold", os.path.join(FONT_DIR, "Carlito-Bold.ttf")))
        Fonts.regular, Fonts.bold, Fonts.rupee = "Carlito", "Carlito-Bold", "\u20b9"
    except Exception:
        pass
    _loaded = True


# ------------------------------------------------------------------ content
def document_fields(tx, place=""):
    """Everything printed on the document, taken from the saved transaction.

    tx keys: id, type, amount, date_time ('YYYY-MM-DD HH:MM'), payment_type,
             description, category
    """
    _load_fonts()
    is_income = tx["type"] == "Income"
    payment = tx.get("payment_type") or ""
    when = datetime.strptime(tx["date_time"], "%Y-%m-%d %H:%M").strftime("%d-%m-%Y")
    purpose = (tx.get("description") or "").strip() or (tx.get("category") or "").strip()

    # Only the selected payment method is printed (older entries saved before payment
    # types existed have none, and then the "through ..." part is simply left out).

    return {
        "title": "Receipt" if is_income else "Payment Voucher",
        "filename_label": "Receipt" if is_income else "Payment_Voucher",
        "number": txn_number(tx["type"], tx["id"]),
        "lead": "Received a sum of" if is_income else "Paid a sum of",
        "amount": f"{Fonts.rupee}{indian_grouping(tx['amount'])}",
        "words": amount_in_words(tx["amount"]),
        "purpose": purpose,
        "mode": payment,
        "dated": when,
        "date": when,
        "place": (place or "").strip(),
    }


# ------------------------------------------------------------ text layout
BLANK_WIDTH = 70 * mm


def _wrap(segments, width, size):
    """Split segments into wrapped lines of tokens.
    segments = [(text, kind)], kind: 't' plain, 'f' filled value (bold + underlined),
    'b' empty blank line. Returns (lines, token_width_function, space_width)."""
    reg, bold = Fonts.regular, Fonts.bold
    space = stringWidth(" ", reg, size)

    tokens = []                                   # (text, kind, segment index)
    for si, (text, kind) in enumerate(segments):
        if kind == "b":
            tokens.append(("", "b", si))
        else:
            tokens.extend((word, kind, si) for word in text.split())

    def tok_width(t):
        if t[1] == "b":
            return BLANK_WIDTH
        return stringWidth(t[0], bold if t[1] == "f" else reg, size)

    lines, cur = [[]], 0.0
    for t in tokens:
        w = tok_width(t)
        add = w if not lines[-1] else space + w
        if lines[-1] and cur + add > width:
            lines.append([])
            cur, add = 0.0, w
        lines[-1].append(t)
        cur += add
    return lines, tok_width, space


def _flow(c, segments, x, y, width, size, leading, align="left"):
    """Draw wrapped text. align='center' centres every line between x and x + width.
    Filled values are bold and underlined, like the template's underlined blanks.
    Returns the baseline y of the last line drawn."""
    reg, bold = Fonts.regular, Fonts.bold
    lines, tok_width, space = _wrap(segments, width, size)

    c.setLineWidth(0.6)
    for n, line in enumerate(lines):
        yy = y - n * leading
        start = x
        if align == "center":
            line_w = sum(tok_width(t) for t in line) + space * (len(line) - 1)
            start = x + (width - line_w) / 2
        cx, run_start, run_end, prev = start, None, None, None
        for k, t in enumerate(line):
            if k:
                cx += space
            w = tok_width(t)
            underlined = t[1] in ("f", "b")
            if underlined:
                if prev is not None and prev[1] in ("f", "b") and prev[2] == t[2]:
                    run_end = cx + w                       # continue the same underline
                else:
                    if run_start is not None:
                        c.line(run_start, yy - 1.6, run_end, yy - 1.6)
                    run_start, run_end = cx, cx + w
            else:
                if run_start is not None:
                    c.line(run_start, yy - 1.6, run_end, yy - 1.6)
                    run_start = None
            if t[1] != "b":
                c.setFont(bold if t[1] == "f" else reg, size)
                c.drawString(cx, yy, t[0])
            cx += w
            prev = t
        if run_start is not None:
            c.line(run_start, yy - 1.6, run_end, yy - 1.6)
    return y - (len(lines) - 1) * leading


def _find_logo():
    """logo.png (or logo.jpg / logo.jpeg next to it). None if there is no logo file."""
    base, _ = os.path.splitext(LOGO_PATH)
    for ext in (".png", ".jpg", ".jpeg"):
        if os.path.exists(base + ext):
            return base + ext
    return None


def logo_box(page_h, left):
    """(path, x, y, width, height) of the logo on the page, or None.
    Scaled to fit LOGO_MAX_W x LOGO_MAX_H keeping its proportions, and anchored to the
    top-left corner at the left margin, so any logo shape lines up the same way."""
    path = _find_logo()
    if path is None:
        return None
    iw, ih = ImageReader(path).getSize()
    scale = min(LOGO_MAX_W / iw, LOGO_MAX_H / ih)
    w, h = iw * scale, ih * scale
    return path, left, page_h - LOGO_TOP - h, w, h


def _draw_logo(c, left, page_h):
    box = logo_box(page_h, left)
    if box:
        path, x, y, w, h = box
        c.drawImage(path, x, y, width=w, height=h, mask="auto")


LINE_LEN = 60 * mm      # length of the Place and Signature lines


def signature_row_geometry(left, right, y, size):
    """Bottom row: 'Place: ____' on the left and 'Signature: ____' on the right.
    Each is a label with its line right next to it (no rule above the word).
    The left block starts at the left margin and the right block ends at the right
    margin, so the row is symmetrical."""
    reg = Fonts.regular
    place_x = left + stringWidth("Place: ", reg, size)
    sig_line_x1 = right - LINE_LEN
    return {
        "place_line": (place_x, y - 1.6, place_x + LINE_LEN, y - 1.6),
        "signature_label": "Signature:",
        "signature_label_x": sig_line_x1 - stringWidth("Signature: ", reg, size),
        "signature_line": (sig_line_x1, y - 1.6, right, y - 1.6),
    }


# ------------------------------------------------------------------- build
TITLE_SIZE = 22
TITLE_TO_BODY = 25 * mm       # title baseline -> first line
BODY_TO_DATE = 20 * mm        # last body line -> Date
DATE_TO_PLACE = 8 * mm
MIN_TITLE_TOP = 53 * mm       # the title never starts higher than this (logo / number stay clear)


def build_pdf(tx, place=""):
    """Return a BytesIO holding the Receipt / Payment Voucher PDF for one transaction.

    The text block is centred: every paragraph line is centred horizontally, and the
    whole block (title to Place / Signature row) is centred vertically on the page.
    """
    f = document_fields(tx, place)
    reg, bold = Fonts.regular, Fonts.bold
    page_w, page_h = landscape(A4)
    left, right = 25 * mm, page_w - 25 * mm
    width = right - left
    size, leading, para_gap = 13, 8.5 * mm, 13 * mm

    # paragraph 1: Received / Paid a sum of <amount> / Rupees <in words> only,
    para1 = [(f["lead"], "t"), (f["amount"], "f"), ("/ Rupees", "t"), (f["words"], "f"), ("only,", "t")]
    # paragraph 2: towards <description> through <selected payment method> dated <date>
    # (one sentence; only the selected method is printed, no other options and no blanks)
    para2 = [("towards", "t"), (f["purpose"], "f") if f["purpose"] else ("", "b")]
    if f["mode"]:
        para2 += [("through", "t"), (f["mode"], "f")]
    para2 += [("dated", "t"), (f["dated"], "f")]

    # measure first, so the whole block can be centred vertically
    n1 = len(_wrap(para1, width, size)[0])
    n2 = len(_wrap(para2, width, size)[0])
    below_title = (TITLE_TO_BODY + (n1 - 1) * leading + para_gap + (n2 - 1) * leading
                   + BODY_TO_DATE + DATE_TO_PLACE)
    title_y = min(page_h / 2 + below_title / 2 - 2 * mm, page_h - MIN_TITLE_TOP)

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(page_w, page_h))
    c.setTitle(f"{f['title']} {f['number']}")
    c.setAuthor("Personal Fund Manager")
    c.setSubject(f["title"])

    # logo (top-left corner) and number (top-right corner)
    _draw_logo(c, left, page_h)
    c.setFont(reg, size)
    c.drawRightString(right, page_h - 28 * mm, f"No: {f['number']}")

    # title (centred, underlined)
    c.setFont(reg, TITLE_SIZE)
    c.drawCentredString(page_w / 2, title_y, f["title"])
    tw = stringWidth(f["title"], reg, TITLE_SIZE)
    c.setLineWidth(0.8)
    c.line(page_w / 2 - tw / 2, title_y - 1.8 * mm, page_w / 2 + tw / 2, title_y - 1.8 * mm)

    # the two paragraphs, centred
    c.setFont(reg, size)
    y = _flow(c, para1, left, title_y - TITLE_TO_BODY, width, size, leading, align="center")
    y = _flow(c, para2, left, y - para_gap, width, size, leading, align="center")

    # Date, then the Place / Signature row
    y -= BODY_TO_DATE
    c.setFont(reg, size)
    c.drawString(left, y, "Date:")
    c.setFont(bold, size)
    c.drawString(left + stringWidth("Date: ", reg, size), y, f["date"])

    y -= DATE_TO_PLACE
    g = signature_row_geometry(left, right, y, size)
    c.setFont(reg, size)
    c.drawString(left, y, "Place:")
    c.setLineWidth(0.6)
    if f["place"]:
        c.setFont(bold, size)
        c.drawString(g["place_line"][0], y, f["place"])
    else:
        c.line(*g["place_line"])                         # left blank to write by hand
    c.setFont(reg, size)
    c.drawString(g["signature_label_x"], y, g["signature_label"])
    c.line(*g["signature_line"])                         # sign on the line, right next to the label

    c.showPage()
    c.save()
    buf.seek(0)
    return buf
