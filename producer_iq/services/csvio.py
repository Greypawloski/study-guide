"""Safe CSV import/export.

Export: cells beginning with = + - @ tab or CR are prefixed with an apostrophe so spreadsheet
apps never evaluate them as formulas (CSV/formula injection).
Import: size and row limits, UTF-8 (BOM tolerant), header auto-mapping, validation per row.
"""
import csv
import io
import re
from datetime import date, datetime
from decimal import Decimal

DANGEROUS = ("=", "+", "-", "@", "\t", "\r")
MAX_IMPORT_ROWS = 10000


def safe_cell(v):
    if v is None:
        return ""
    if isinstance(v, (int, float, Decimal)):
        return str(v)
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    s = str(v)
    if s.startswith(DANGEROUS):
        return "'" + s
    return s


def to_csv(header, rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([safe_cell(h) for h in header])
    for r in rows:
        w.writerow([safe_cell(c) for c in r])
    return buf.getvalue()


def norm_phone(p):
    digits = re.sub(r"\D", "", p or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits or None


def norm_email(e):
    e = (e or "").strip().lower()
    return e or None


IMPORT_FIELDS = {
    "first_name": ["first name", "first", "firstname", "fname", "given name"],
    "last_name": ["last name", "last", "lastname", "lname", "surname"],
    "full_name": ["name", "full name", "fullname"],
    "phone": ["phone", "phone number", "mobile", "cell", "telephone", "primary phone"],
    "email": ["email", "e-mail", "email address"],
    "city": ["city", "town"],
    "state": ["state", "st"],
    "zip": ["zip", "zip code", "zipcode", "postal code", "postal"],
    "county": ["county"],
    "age": ["age"],
    "acquired_date": ["date", "lead date", "acquired", "acquired date", "received", "date received"],
    "cost": ["cost", "lead cost", "price", "cost per lead"],
    "source": ["source", "lead source"],
    "vendor": ["vendor", "lead vendor"],
    "campaign": ["campaign", "campaign name", "campaign id"],
    "category": ["category", "lead type", "type", "product"],
    "method": ["method", "acquisition method", "lead method"],
    "notes": ["notes", "comments", "note"],
    "solicitation_round": ["round", "mailer round", "solicitation round"],
    "mortgage_amount": ["mortgage amount", "loan amount", "original mortgage"],
    "lender": [],
    "origination_date": ["origination date", "loan date", "mortgage date"],
    "mailer_date": ["mail date", "mailer date", "drop date"],
    "response_date": ["response date"],
}


def auto_map(headers):
    mapping = {}
    for h in headers:
        key = (h or "").strip().lower().replace("_", " ")
        for field, aliases in IMPORT_FIELDS.items():
            if key == field.replace("_", " ") or key in aliases:
                mapping[h] = field
                break
    return mapping


def read_csv(file_bytes: bytes):
    text = file_bytes.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    headers = reader.fieldnames or []
    rows = []
    for i, r in enumerate(reader):
        if i >= MAX_IMPORT_ROWS:
            raise ValueError(f"Too many rows (limit {MAX_IMPORT_ROWS}).")
        rows.append({k: (v or "").strip() for k, v in r.items() if k is not None})
    return headers, rows


def parse_date(s):
    s = (s or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unrecognized date '{s}'")


def strip_formula(s):
    """Imported text that looks like a formula is stored with the leading symbol escaped."""
    s = (s or "").strip()
    if s.startswith(("=", "+", "@")) and not re.fullmatch(r"\+?[\d\s().-]+", s):
        return "'" + s
    return s
