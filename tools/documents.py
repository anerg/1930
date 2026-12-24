"""Find invoices and receipts that explain bank transactions.

Reads PDF and text files named <invoice date>_... in one archive folder. Photos and scans have no text:
they are reported as unreadable, and a photo is matched by the supplier in its file name.
Document text is only searched and shown, never acted on. Amounts are in öre.
"""
import email
import email.policy
import html
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

NUMBER = re.compile(r"(?<![\d.,])\d{1,3}(?:[ .,\u00a0]\d{3})+[.,]\d\d(?!\d)|(?<![\d.,])\d+[.,]\d\d(?![\d])")
DATE = re.compile(r"\b(20\d\d)-?([01]\d)-?([0-3]\d)\b")
VAT_WORD = re.compile(r"\b(moms|vat|mva)\b", re.I)
VAT_RATES = (0.25, 0.12, 0.06)
PHOTOS = (".jpg", ".jpeg", ".png", ".heic")
DAYS_BEFORE, DAYS_AFTER = 60, 10  # an invoice is dated before the payment, a receipt around it


@dataclass
class Document:
    path: Path
    text: str
    amounts: set
    issued: date  # from the file name

    def snippet(self):
        lines = [l.strip() for l in self.text.splitlines() if re.search(r"[A-Za-zÅÄÖåäö]{3}", l)]
        return " | ".join("".join(c for c in l if c.isprintable())[:50] for l in lines[:3])


def _amounts(text):
    text = DATE.sub("\n", text)  # or "2026-08-31 286,00" reads as 31 286,00
    return {int(re.sub(r"\D", "", m)) for m in NUMBER.findall(text)}


def _issued(path):
    """The invoice date that starts the file name, or None."""
    try:
        return date.fromisoformat(path.name[:10]) if path.name[10:11] == "_" else None
    except ValueError:
        return None


def _email(path):
    """Subject and body. The other headers name mail servers, not the seller."""
    message = email.message_from_bytes(path.read_bytes(), policy=email.policy.default)
    body = message.get_body(("plain", "html"))
    text = body.get_content() if body else ""
    if body and body.get_content_type() == "text/html":
        text = re.sub(r"(?s)<(style|script).*?</\1>|<[^>]+>", "\n", text)
    return f"{message['subject']}\n{html.unescape(text)}"


def read_documents(folder, first, last):
    """Return (documents, unreadable paths) that can belong to payments from first to last."""
    documents, unreadable = [], []
    for path in sorted(folder.rglob("*")):
        issued = _issued(path)
        if not path.is_file() or not issued:
            continue
        if not first - timedelta(DAYS_BEFORE) <= issued <= last + timedelta(DAYS_AFTER):
            continue
        text = ""
        try:
            if path.suffix.lower() == ".pdf":
                import pdfplumber
                with pdfplumber.open(path) as pdf:
                    text = "\n".join(p.extract_text() or "" for p in pdf.pages)
            elif path.suffix.lower() == ".eml":
                text = _email(path)
            elif path.suffix.lower() in (".txt", ".md"):
                text = path.read_text(encoding="utf-8", errors="replace")
        except Exception as e:  # one broken file must not stop the rest
            print(f"Could not read {path.name}: {type(e).__name__}")
        if not text.strip():
            unreadable.append(path)  # a photo can still be found by the supplier in its file name
        if text.strip() or path.suffix.lower() in PHOTOS:
            documents.append(Document(path, text, _amounts(text), issued))
    return documents, unreadable


def _plain(text):
    """Lower case without accents: the bank writes STANGS for Stångs."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))


def _words(bank_text):
    """Distinct words in a bank text. The bank cuts texts off, so they are used as prefixes."""
    return [w for w in re.findall(r"[a-z]{4,}", _plain(bank_text)) if w not in ("bank", "filial", "sverige")]


def find_document(when, bank_text, amount, documents):
    """Return (document, total, strong) or None. Strong = the amount plus a name or date fits.

    Equal invoices from different months: the latest one issued by the payment date wins.
    """
    amount, best = abs(amount), None
    for d in documents:
        # Bills are often paid in whole kronor, so allow for rounding
        total = next((x for x in sorted(d.amounts, key=lambda x: abs(x - amount))
                      if x == amount or (amount % 100 == 0 and abs(x - amount) <= 50)), None)
        text = _plain(d.path.stem + " " + d.text)
        name = any(re.search(r"\b" + re.escape(w), text) for w in _words(bank_text))
        near = -DAYS_AFTER <= (when - d.issued).days <= DAYS_BEFORE
        if total is not None:
            score = 4 + 2 * name + near + (total == amount)
        elif name and near:  # probably an invoice in another currency
            score = 2
        else:
            continue
        rank = (score, d.issued <= when, -abs((when - d.issued).days))
        if best is None or rank > best[0]:
            best = (rank, d, total, total is not None and (name or near))
    return best and best[1:]


def find_vat(document, total):
    """VAT stated in the document, if exactly one amount fits the total and a Swedish rate."""
    lines = document.text.splitlines()
    near = {x for i, l in enumerate(lines) if VAT_WORD.search(l) for x in _amounts(" \n ".join(lines[i:i + 2]))}
    hits = {x for x in near if (total - x) in document.amounts
            and any(abs(x - (total - x) * r) <= 100 for r in VAT_RATES)}
    return hits.pop() if len(hits) == 1 else None
