"""Read SEB statements (CSV or PDF). Amounts are integers in öre."""
import csv
import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import settings

MONEY = r"-?\d{1,3}(?: \d{3})*,\d\d"
PDF_ROW = re.compile(rf"^(\d{{4}}-\d\d-\d\d) \d{{4}}-\d\d-\d\d (.+?) ({MONEY}) ({MONEY})$")
PDF_OPENING = re.compile(rf"^Ingående saldo .*?({MONEY})$")
PDF_CLOSING = re.compile(rf"^Utgående saldo .*?({MONEY})$")


@dataclass
class Transaction:
    date: date
    text: str
    amount: int
    balance: int


def ore(s):
    sign = -1 if s.strip().startswith("-") else 1
    kr, dec = re.sub(r"[\s-]", "", s).split(",")
    return sign * (int(kr) * 100 + int(dec))


def _csv(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = [
            Transaction(date.fromisoformat(r["Bokförd"]), r["Text"].strip(),
                        ore(r["Insättningar"] or r["Uttag"]), ore(r["Bokfört saldo"]))
            for r in csv.DictReader(f, delimiter=";")
        ]
    return rows[::-1], None, None  # the file is newest first


def _pdf(path):
    try:
        import pdfplumber
    except ImportError:
        raise SystemExit("PDF statements need pdfplumber: pip install -r requirements.txt")
    rows, opening, closing = [], None, None
    with pdfplumber.open(path) as pdf:
        for line in (l for p in pdf.pages for l in (p.extract_text() or "").splitlines()):
            line = re.sub(r"\s+", " ", line).strip()
            if m := PDF_ROW.match(line):
                rows.append(Transaction(date.fromisoformat(m[1]), m[2], ore(m[3]), ore(m[4])))
            elif m := PDF_OPENING.match(line):
                opening = ore(m[1])
            elif m := PDF_CLOSING.match(line):
                closing = ore(m[1])
    if opening is None or closing is None:
        raise SystemExit(f"{path}: opening or closing balance not found")
    return rows, opening, closing


def check_owner(path):
    """Stop if the statement is for another account. A CSV only says whose it is in its file name."""
    s = settings.load()
    name = s["company"]["name"]
    if path.suffix.lower() == ".pdf":
        import pdfplumber
        with pdfplumber.open(path) as pdf:
            text = pdf.pages[0].extract_text() or ""
        squeeze = lambda x: re.sub(r"\s", "", x)
        if squeeze(s["bank"]["account"]) not in squeeze(text):
            holder = re.search(r"Kontohavare.*\n(.+)", text)
            raise SystemExit(f"{path.name} is not for our account {s['bank']['account']}"
                             + (f", but for: {holder[1]}" if holder else ""))
    elif name.lower() not in unicodedata.normalize("NFC", path.name).lower():
        raise SystemExit(f"{path.name} does not say that it is for {name}. A CSV shows it only in the file name, "
                         "so keep the name it got from the bank")


def read_bank(path):
    """Return transactions, oldest first. Stops if the running balance does not add up."""
    check_owner(Path(path))
    rows, opening, closing = (_pdf if Path(path).suffix.lower() == ".pdf" else _csv)(path)
    if not rows:
        raise SystemExit(f"{path}: no transactions found")
    balance = rows[0].balance - rows[0].amount if opening is None else opening
    for t in rows:
        balance += t.amount
        if balance != t.balance:
            raise SystemExit(f"{path}: balance breaks at {t.date} {t.text}; a row is missing or misread")
    if closing is not None and balance != closing:
        raise SystemExit(f"{path}: closing balance does not match")
    return rows
