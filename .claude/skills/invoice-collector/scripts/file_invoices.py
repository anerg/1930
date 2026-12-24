"""File invoices and receipts, recognised by what is in them and never by their file name.

    file_invoices.py                        what is in collector/inbox/ and where it would go
    file_invoices.py --apply                file it
    file_invoices.py --source DIR [--since DATE]
                                            the same for another folder, such as ~/Downloads
    file_invoices.py --source DIR --apply [--only NAME ...]
                                            COPY the recognised ones (originals untouched)
    file_invoices.py [--source DIR] --file NAME --as DATE SUPPLIER NUMBER
                                            file one by hand: photos and suppliers without a rule
    file_invoices.py [--source DIR] --not-ours NAME ...
                                            not for the books: never ask about it again
    --json                                  the result as data

They go to <supplier_invoices>/<year>/<invoice date>_<supplier>_<invoice number>.pdf, where the
folder is set in settings.toml at the root of the repo.

Every PDF is read. FILE: a rule in suppliers.json knows the supplier. LOOKS LIKE: no rule, but it
is an invoice or receipt made out to the company, so a person has to say. The rest of a folder is
only counted. Deterministic: no model involved. Results are kept in collector/scan.json,
so that a file is read once.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import sys
from concurrent.futures import ProcessPoolExecutor

from graph_auth import ROOT, STATE
from pdftext import pdf_text

sys.path.append(os.path.join(ROOT, "..", "..", "..", "tools"))
import settings  # noqa: E402
from settings import folder  # noqa: E402

INBOX = os.path.join(STATE, "inbox")
NOT_INVOICE = os.path.join(STATE, "not-invoice")
LEDGER = os.path.join(STATE, "filed_ledger.tsv")
DEST = str(folder("supplier_invoices"))
FLAGS = re.I | re.M
SCAN = os.path.join(STATE, "scan.json")
NOT_OURS = os.path.join(STATE, "not_ours.tsv")
MONTHS = ("januari", "februari", "mars", "april", "maj", "juni", "juli", "augusti", "september", "oktober", "november", "december")
PHOTOS = (".jpg", ".jpeg", ".png", ".heic")
# An invoice or receipt, with something to pay, made out to the company
KIND = re.compile(r"\b(faktura|fakturanummer|fakturanr|invoice|kvitto|receipt)\b", re.I)
PAY = re.compile(r"att betala|summa|totalt?\b|amount (due|paid)|belopp|moms|\bvat\b", re.I)
COMPANY = settings.load()["company"]
US = re.compile(r"%s|\b%s\b" % (COMPANY["org_number"].replace("-", "-?"), re.escape(COMPANY["short"])), re.I)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_date(m, fmt):
    try:
        if fmt == "ymd":
            return datetime.date.fromisoformat(m.group(1))
        if fmt in ("dmy", "mdy"):
            a, b, y = (int(g) for g in m.groups()[:3])
            d, mo = (a, b) if fmt == "dmy" else (b, a)
            return datetime.date(y + 2000 if y < 100 else y, mo, d)
        if fmt == "swedish":
            d, month, y = m.group(1).split()
            return datetime.date(int(y), [x[:3] for x in MONTHS].index(month.lower()[:3]) + 1, int(d))
        return datetime.datetime.strptime(m.group(1), fmt).date()
    except ValueError:
        return None


def classify(text, rules):
    """Return (rule, date, number, problem)."""
    for rule in rules:
        if not all(re.search(p, text, FLAGS) for p in rule["match"]):
            continue
        if rule.get("action", "file") != "file":
            return rule, None, None, None
        number = None
        for p in rule.get("number", []):
            m = re.search(p, text, FLAGS)
            if m:
                number = "-".join(g for g in m.groups() if g)
                break
        date = None
        for d in rule.get("date", []):
            m = re.search(d["re"], text, FLAGS)
            if m:
                date = parse_date(m, d["fmt"])
                if date:
                    break
        problem = None
        if not number:
            problem = "matched %s but no invoice number found" % rule["supplier"]
        elif not date:
            problem = "matched %s but no invoice date found" % rule["supplier"]
        return rule, date, number, problem
    return None, None, None, "no supplier rule matches"


def load_rules():
    with open(settings.path("suppliers.json")) as f:
        rules = json.load(f)["rules"]
    return [r | {"match": [settings.fill_pattern(p) for p in r["match"]]} for r in rules]


def read_one(path):
    """What one file is, from its text."""
    found = {"sha": sha256(path), "kind": "other"}
    if path.lower().endswith(PHOTOS):
        return found | {"kind": "photo"}
    text = pdf_text(path).replace("\x00", " ")
    if not text.strip():
        return found | {"kind": "no text"}
    rule, date, number, problem = classify(text, load_rules())
    if rule and rule.get("action", "file") != "file":
        return found | {"kind": rule["action"], "supplier": rule["supplier"]}
    if rule and not problem:
        name = "%s_%s_%s%s.pdf" % (date.isoformat(), rule["supplier"], re.sub(r"[^A-Za-z0-9-]+", "", number), rule.get("suffix", ""))
        return found | {"kind": "file", "supplier": rule["supplier"], "date": date.isoformat(), "dest": "%d/%s" % (date.year, name)}
    first = " | ".join(re.sub(r"\s+", " ", x).strip()[:40] for x in text.splitlines() if re.search(r"[A-Za-zÅÄÖåäö]{3}", x))[:110]
    if rule or (KIND.search(text) and PAY.search(text) and US.search(text)):
        return found | {"kind": "looks like", "why": problem if rule else "an invoice to the company, supplier without a rule", "text": first}
    return found


def scan(source, photos):
    """{name: result} for the folder. Files are read once, until they or the rules change."""
    with open(settings.path("suppliers.json"), "rb") as f, open(os.path.abspath(__file__), "rb") as g:
        version = hashlib.sha256(f.read() + g.read() + settings.path("settings.toml").read_bytes()).hexdigest()
    cache = {}
    if os.path.exists(SCAN):
        with open(SCAN) as f:
            cache = json.load(f)
    if cache.get("version") != version:
        cache = {"version": version, "files": {}}
    result, todo = {}, []
    for name in sorted(os.listdir(source)):
        path = os.path.join(source, name)
        if name.startswith(".") or not os.path.isfile(path) or not name.lower().endswith((".pdf",) + (PHOTOS if photos else ())):
            continue
        st = os.stat(path)
        key = "%s|%d|%d" % (os.path.realpath(path), st.st_mtime, st.st_size)
        result[name] = {"key": key, "saved": datetime.date.fromtimestamp(st.st_mtime).isoformat()}
        if key not in cache["files"]:
            todo.append((key, path))
    if todo:
        with ProcessPoolExecutor(4) as pool:
            for (key, _), found in zip(todo, pool.map(read_one, [p for _, p in todo], chunksize=4)):
                cache["files"][key] = found
        os.makedirs(STATE, exist_ok=True)
        with open(SCAN, "w") as f:
            json.dump(cache, f)
    return {n: r | cache["files"][r.pop("key")] for n, r in result.items()}


def read_ledger(path):
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        return dict(line.split("\t")[:2] for line in f.read().splitlines()[1:])


def add_line(path, header, *values):
    new = not os.path.exists(path)
    with open(path, "a") as f:
        if new:
            f.write(header + "\n")
        f.write("\t".join(values) + "\n")


def now():
    return datetime.datetime.now().isoformat(timespec="seconds")


def file_one(path, dest, digest, move):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    (shutil.move if move else shutil.copy2)(path, dest)
    add_line(LEDGER, "sha256\tdest\tsource\tfiled_at", digest, dest, path, now())


def by_hand(source, name, day, supplier, number, move):
    path = os.path.join(source, os.path.basename(name))
    if not os.path.isfile(path):
        sys.exit("Not found: " + path)
    date = datetime.date.fromisoformat(day)
    dest = os.path.join(DEST, str(date.year), "%s_%s_%s%s" % (
        date, re.sub(r"[^a-z0-9-]+", "-", supplier.lower()), re.sub(r"[^A-Za-z0-9-]+", "", number), os.path.splitext(name)[1].lower()))
    digest = sha256(path)
    if os.path.exists(dest) and sha256(dest) != digest:
        sys.exit("Another file has that name already: " + dest)
    file_one(path, dest, digest, move)
    print("Filed: " + os.path.relpath(dest, DEST))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--source", default=INBOX, type=os.path.expanduser)
    p.add_argument("--since", default="", help="skip what is older: the invoice date, or when the file was saved")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--only", nargs="+", metavar="NAME")
    p.add_argument("--file", metavar="NAME")
    p.add_argument("--as", dest="named", nargs=3, metavar=("DATE", "SUPPLIER", "NUMBER"))
    p.add_argument("--not-ours", nargs="+", metavar="NAME")
    p.add_argument("--json", action="store_true")
    a = p.parse_args()
    settings.make_folders()
    inbox = os.path.realpath(a.source) == os.path.realpath(INBOX)
    if a.file:
        if not a.named:
            p.error("--file needs --as DATE SUPPLIER NUMBER")
        return by_hand(a.source, a.file, *a.named, move=inbox)
    if a.not_ours:
        for name in a.not_ours:
            path = os.path.join(a.source, name)
            add_line(NOT_OURS, "sha256\tname\tdecided_at", sha256(path), name, now())
            if inbox:
                os.makedirs(NOT_INVOICE, exist_ok=True)
                shutil.move(path, os.path.join(NOT_INVOICE, name))
            print("Not ours: " + name)
        return

    filed, not_ours, rows, seen = read_ledger(LEDGER), read_ledger(NOT_OURS), [], set()
    for name, r in scan(a.source, photos=inbox).items():
        if a.only and name not in a.only:
            continue
        kind, path = r["kind"], os.path.join(a.source, name)
        dest = os.path.join(DEST, r["dest"]) if kind == "file" else None
        if r["sha"] in not_ours:
            kind = "not ours"
        elif r["sha"] in filed or r["sha"] in seen or (dest and os.path.exists(dest) and (not inbox or sha256(dest) == r["sha"])):
            kind = "duplicate"  # the same file, or outside the inbox another copy of the same invoice
        elif r.get("date", r["saved"]) < a.since:
            kind = "older"
        elif inbox and kind == "other":
            kind = "unmatched"
        seen.add(r["sha"])
        rows.append({"name": name, "kind": kind, "dest": r.get("dest"), "saved": r["saved"], "text": r.get("text", ""), "why": r.get("why", "")})
        if not a.apply:
            continue
        if kind == "file":
            n = 2
            while os.path.exists(dest):  # only from the inbox: two different documents with one number
                dest = "%s_%d.pdf" % (os.path.join(DEST, r["dest"])[:-4], n)
                n += 1
            file_one(path, dest, r["sha"], move=inbox)
        elif inbox and kind == "duplicate":
            os.remove(path)
        elif inbox and kind == "not-invoice":
            os.makedirs(NOT_INVOICE, exist_ok=True)
            shutil.move(path, os.path.join(NOT_INVOICE, name))

    if a.json:
        return print(json.dumps(rows, ensure_ascii=False))
    for r in rows:
        if r["kind"] == "file":
            print("%s  %s  ->  %s" % ("FILED     " if a.apply else "FILE      ", r["name"], r["dest"]))
        elif r["kind"] == "looks like":
            print("LOOKS LIKE  %s  (saved %s; %s)\n            %s" % (r["name"], r["saved"], r["why"], r["text"]))
        elif r["kind"] == "photo":
            print("PHOTO       %s  (read it, then use --file and --as)" % r["name"])
        elif inbox:
            print("%-11s %s" % (r["kind"].upper(), r["name"]))
    counts = {}
    for r in rows:
        counts[r["kind"]] = counts.get(r["kind"], 0) + 1
    print("\n%s over %s: %s" % ("APPLIED" if a.apply else "DRY RUN", a.source, ", ".join("%d %s" % (v, k) for k, v in counts.items()) or "nothing"))


if __name__ == "__main__":
    main()
