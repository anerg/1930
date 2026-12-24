#!/usr/bin/env python3
"""1930: take a quarter from invoices to VAT return, one step at a time.

    python tools/flow.py 2026-Q4            show where we are and what is next
    python tools/flow.py 2026-Q4 run        run the scripted steps until a person is needed
    python tools/flow.py 2026-Q4 confirm receipts --note "Microsoft: no receipt available"

Progress is worked out from the files every time, never remembered: a step is done when the
bank statement, the SIE export or the archive shows it. So after doing something in Spiris,
export a new SIE file, and run this again.

What no file can show is confirmed by a person, with a note. A confirmation holds only for
what was shown: if something new turns up, the step opens again.

For an agent running this: do what NEXT says. "you" is the person who owns the books. Ask
them, and only pass on confirmations and approvals they have given for exactly what was shown.

Exit code: 0 everything is done, 10 a step is waiting, 1 something failed.
--json gives the same information as data.
"""
import argparse
import csv
import json
import re
import subprocess
import sys
import tomllib
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import settings
from bank import check_owner, read_bank
from documents import DAYS_AFTER, DAYS_BEFORE, find_document, read_documents
from match_bank import BANK_ACCOUNT, classify
from offbank import TAX_ACCOUNT, is_tax_export, lease_months, read_tax_account, tax_balance, unbooked
from prepare import approval_code, kr, ore, reverse_charge, show
from settings import COLLECTOR, INGEST, OUT, ROOT, folder, pretty
from sie import read_sie
from split import load_entries

ANNOUNCED_DAYS = 21  # a mail about an invoice comes close to the invoice date
SKILL = ROOT / ".claude" / "skills" / "invoice-collector"
RANGE = re.compile(r"(\d{4}-\d\d-\d\d) [-–] (\d{4}-\d\d-\d\d)")  # in SEB file names
VAT_SETTLEMENT, CAR_DEDUCTION = "2650", "7690"


@dataclass
class Result:
    done: bool
    found: list = field(default_factory=list)  # what was checked, or what is missing
    how: str = ""                              # what to do, when not done
    can_confirm: bool = False                  # a person may settle it with a note
    waiting: bool = False                      # an earlier step has to come first


def waiting(what):
    return Result(False, [f"needs {what}"], waiting=True)


class Quarter:
    def __init__(self, name):
        m = re.fullmatch(r"(\d{4})-Q([1-4])", name)
        if not m:
            raise SystemExit("Give the quarter as 2026-Q4")
        self.name, self.year, self.number = name, int(m[1]), int(m[2])
        self.months = [self.number * 3 - 2, self.number * 3 - 1, self.number * 3]
        self.first = date(self.year, self.months[0], 1)
        self.last = date(self.year, self.months[2], monthrange(self.year, self.months[2])[1])

        self.ledger = INGEST / f"{self.year}.se"
        self.ledgers = [p for p in (INGEST / f"{self.year - 1}.se", self.ledger) if p.exists()]
        self.candidates = OUT / f"candidates-{name}.json"
        self.proposal = OUT / f"proposal-{name}.json"
        self.import_file = OUT / f"import-{name}.si"
        self.answers = INGEST / f"answers-{name}.toml"
        self.log = INGEST / f"flow-{name}.json"
        self.state = json.loads(self.log.read_text(encoding="utf-8")) if self.log.exists() else {}
        self.entries = load_entries()
        self.company = settings.load()["company"]

        self.vouchers, self.opening, self.chart = [], {}, set()
        for p in self.ledgers:
            text = p.read_text(encoding="cp437")
            owner = re.search(r"^#ORGNR (\S+)", text, re.M)
            if not owner or owner[1] != self.company["org_number"]:
                raise SystemExit(f"{p.name} belongs to {owner[1] if owner else 'an unknown company'}, not to {self.company['name']}")
            vouchers, opening = read_sie(p)
            self.vouchers += vouchers
            if p == self.ledger:
                self.opening = opening
                self.chart = set(re.findall(r"^#KONTO (\d+)", text, re.M))

    def save(self):
        self.log.write_text(json.dumps(self.state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def statement(self):
        """(path, start, end) of the statement that covers most of the quarter, or None."""
        found = []
        for p in INGEST.iterdir():
            if p.suffix.lower() not in (".pdf", ".csv") or is_tax_export(p):
                continue
            check_owner(p)
            if m := RANGE.search(p.name):
                start, end = date.fromisoformat(m[1]), date.fromisoformat(m[2])
            else:
                rows = read_bank(p)
                start, end = rows[0].date, rows[-1].date
            if start <= self.last and end >= self.first:
                found.append((start <= self.first, min(end, self.last), p.suffix.lower() == ".pdf", p, start, end))
        return max(found)[3:] if found else None

    def tax_export(self):
        """(path, start, end) of the tax account export that covers most of the quarter, or None."""
        found = []
        for p in INGEST.iterdir():
            if is_tax_export(p):
                _, start, end = read_tax_account(p)
                if start <= self.last and end >= self.first:
                    found.append((start <= self.first, end, p, start, end))
        return max(found)[2:] if found else None

    def booked(self, rule, first=None, last=None):
        first, last = first or self.first, last or self.last
        return [v for v in self.vouchers if first <= v.date <= last
                and classify(v, list(self.entries.values())) == rule]

    def balance(self, account, day):
        return self.opening.get(account, 0) + sum(
            x for v in self.vouchers if v.date.year == self.year and v.date <= day for a, x in v.rows if a == account)

    def load(self, path, key):
        return json.loads(path.read_text(encoding="utf-8"))[key] if path.exists() else None


def row(v, account):
    return sum(x for a, x in v.rows if a == account)


def stale(output, *inputs):
    return not output.exists() or any(i.exists() and i.stat().st_mtime > output.stat().st_mtime for i in inputs)


def python(*args):
    print(f"\n$ {' '.join(str(a) for a in args)}", flush=True)
    if code := subprocess.run([sys.executable, *map(str, args)], cwd=ROOT).returncode:
        raise SystemExit(f"Stopped: {Path(args[0]).name} failed ({code})")


def ledger_args(q):
    return [a for p in q.ledgers for a in ("--ledger", p)]


def pretty_arg(a):
    return pretty(a) if isinstance(a, Path) else str(a)


def line(c):
    return f"{c['date']}  {c['bank_text']}  {c['amount']:.2f}"


# ---------- 1. Collect ----------
def collect_check(q):
    inbox = COLLECTOR / "inbox"
    left = sorted(p.name for p in inbox.iterdir() if not p.name.startswith(".")) if inbox.is_dir() else []
    if left:
        return Result(False, [f"not recognised: {n}" for n in left],
                      f"Agent: follow \"Normal run\" and \"When something is UNMATCHED\" in {SKILL.relative_to(ROOT)}/SKILL.md, then run again.")
    ran = q.state.get("collected", "")[:10]
    if ran < str(min(date.today(), q.last)):
        return Result(False, [f"last fetched: {ran or 'never'}"], "Scripted: use run.")
    since = str(q.first - timedelta(DAYS_BEFORE))
    script = SKILL.relative_to(ROOT) / "scripts" / "file_invoices.py"
    scan = subprocess.run([sys.executable, script, "--source", folder("downloads"), "--since", since, "--json"],
                          cwd=ROOT, capture_output=True, text=True)
    if scan.returncode:
        raise SystemExit(f"{script.name} failed:\n{scan.stderr[-800:]}")
    new = [r for r in json.loads(scan.stdout) if r["kind"] in ("file", "looks like")]
    if new:
        return Result(False, [f"in Downloads: {r['name']} " + (f"-> {r['dest']}" if r["kind"] == "file" else f"(saved {r['saved']}, no rule: {r['text'][:90]})")
                              for r in new],
                      "You: say which of these belong in the books.\n"
                      f"Agent: .venv/bin/python {script} --source {folder('downloads')} and\n"
                      f"  --since {since} --apply        copies all those with a -> to the archive (--only NAME ... for some of them)\n"
                      "  --file NAME --as DATE SUPPLIER NUMBER   for one without a rule, after reading it\n"
                      "  --not-ours NAME ...            for what does not belong: it is not asked about again")
    # Mails that look like a receipt, from someone the collector does not know
    review = COLLECTOR / "review.tsv"
    if review.exists():
        with open(review, newline="") as f:
            mails = [r for r in csv.DictReader(f, delimiter="\t") if since <= r["date"] <= str(q.last + timedelta(DAYS_AFTER))]
        rows = [r for r in mails if not r["decision"]]
        if rows:
            return Result(False, [f"{r['n']}: {r['date']} {r['sender']}: {r['subject']}" + (f" [{r['attachments']}]" if r["attachments"] else "")
                                  for r in rows],
                          "You: say which of these mails belong in the books.\n"
                          "Agent: pass it on with .claude/skills/invoice-collector/scripts/outlook_fetch.py --take, --skip, --always or "
                          "--never and the numbers, or --announces SUPPLIER WHERE N when it only says that there is an invoice. Then run again.")
        # Mails that only say there is an invoice: is the invoice itself here?
        issued = [(m[2], date.fromisoformat(m[1])) for p in folder("supplier_invoices").rglob("*")
                  if (m := re.match(r"(\d{4}-\d\d-\d\d)_([^_.]+)", p.name))]
        absent = [r for r in mails if r["decision"] == "announced" and not any(
            s == r["supplier"] and abs((d - date.fromisoformat(r["date"])).days) <= ANNOUNCED_DAYS for s, d in issued)]
        if absent:
            where = {s["announces"]: s["where"] for s in json.loads(settings.path("senders.json").read_text(encoding="utf-8"))["senders"] if "announces" in s}
            return Result(False, [f"{r['n']}: {r['date']} {r['supplier']}: {r['subject']}, but no invoice in the archive or Downloads "
                                  f"(get it at {where.get(r['supplier'], '?')})" for r in absent],
                          "Agent: suggest fetching them with Claude in Chrome, where the person logs in, and download only these. "
                          "They are then found in Downloads.\n"
                          "You: log in and say yes, or say which ones do not matter (outlook_fetch.py --skip N).")
    return Result(True, [f"fetched {ran}, Downloads searched, nothing left to file or decide"])


def collect_run(q):
    if settings.has_mailbox():
        python(SKILL / "scripts" / "outlook_fetch.py")
    else:
        print("No mailbox in settings.toml: only Downloads is searched")
    python(SKILL / "scripts" / "file_invoices.py", "--apply")
    q.state["collected"] = datetime.now().isoformat(timespec="seconds")
    q.save()


# ---------- 2. Load ----------
def load_check(q):
    missing, how = [], []
    for y in (q.year - 1, q.year):
        if INGEST / f"{y}.se" not in q.ledgers:
            missing.append(f"{pretty(INGEST / f'{y}.se')} is missing")
            how.append(f"You: export a full-year SIE 4 file for {y} from Spiris and save it as {pretty(INGEST / f'{y}.se')}.")
    s = q.statement()
    if not s or s[1] > q.first:
        missing.append(f"no bank statement from {q.first}")
    elif s[2] < q.last:
        missing.append(f"the statement ends {s[2]}, the quarter ends {q.last}: {s[0].name}")
    if missing and not (s and s[1] <= q.first and s[2] >= q.last):
        how.append(f"You: download the SEB statement for {q.first} - {q.last} to {pretty(INGEST)}, and keep the dates in the file name.")
    t, need = q.tax_export(), min(s[2], q.last) if s else q.last
    if not t or t[1] > q.first or t[2] < need:
        missing.append(f"the tax account export ends {t[2]}, needed to {need}" if t and t[1] <= q.first
                       else f"no tax account export from {q.first}")
        how.append(f"You: at Skatteverket, open Skattekonto > Bokförda transaktioner, choose all types from {q.first} or earlier, "
                   f"and save the CSV in {pretty(INGEST)}. It has to reach {need} or later.")
    if missing:
        # A trial run may use a shorter statement, but nothing works without the other files
        trial = bool(s and s[1] <= q.first and len(q.ledgers) == 2 and t and t[1] <= q.first and t[2] >= need)
        return Result(False, missing, "\n".join(how) + ("\nOr confirm that this is a trial run." if trial else ""), trial)
    return Result(True, [f"statement to {s[2]}", f"tax account to {t[2]}", *(p.name for p in q.ledgers)])


# ---------- 3. Match ----------
def match_check(q):
    s = q.statement()
    if not s or len(q.ledgers) < 2:
        return waiting("a statement and the ledgers")
    if stale(q.candidates, s[0], *q.ledgers, *map(settings.path, ("rules.toml", "bank.toml", "settings.toml")), ROOT / "tools" / "match_bank.py"):
        return Result(False, ["no result yet, or older than its input"], "Scripted: use run.")
    c = q.load(q.candidates, "candidates")
    return Result(True, [f"{len(c)} transactions, {sum(bool(x['booked']) for x in c)} already booked"])


def match_run(q):
    python("tools/match_bank.py", q.statement()[0], *ledger_args(q),
           "--from", q.first, "--to", q.last, "--out", q.candidates)


# ---------- 4. Spiris only ----------
def spiris_check(q):
    candidates = q.load(q.candidates, "candidates")
    if candidates is None:
        return waiting("the matching")
    missing = [f"not registered: {line(c)}" for c in candidates if c["source"] == "spiris" and not c["booked"]]
    until = min(date.today(), q.last)
    for m in (m for m in q.months if date(q.year, m, 25) <= until or q.last <= until):
        if not any(v.date.month == m for v in q.booked("salary")):
            missing.append(f"no salary voucher in {q.year}-{m:02}")
    for m in q.months:
        if date(q.year, m, 12) <= until and not any(v.date.month == m for v in q.booked("agi")):
            missing.append(f"no AGI voucher in {q.year}-{m:02}, for the salary the month before")
    # VAT on the car deduction: 20% of what the salaries in the quarter deducted
    if "salary_deduction_vat" in q.entries:
        since = date.fromisoformat(q.entries["salary_deduction_vat"]["start"] + "-01")
        want = round(-sum(row(v, CAR_DEDUCTION) for v in q.booked("salary") if v.date >= since) * 0.2)
        have = sum(row(v, CAR_DEDUCTION) for v in q.booked("salary_deduction_vat") if row(v, "2611"))
        if abs(want - have) > 100:
            missing.append(f"VAT on the car deduction: {kr(have)} booked, {kr(want)} expected (7690 / 2611), one voucher per salary")
    # An invoice already paid can be registered only once its PDF or number is known: show what is open
    if any(f"BG {q.company['bankgiro']}" in m for m in missing) and (still := unpaid(q)):
        missing.append(f"customer invoices without a payment: {', '.join(map(str, still))}")
    if missing:
        return Result(False, missing, "You: register these in Spiris, then save a new SIE export over "
                                      f"{pretty(INGEST / f'{q.year}.se')}. They are never imported.")
    return Result(True, ["customer payments, salaries, AGI and car VAT are registered"])


def unpaid(q):
    """Numbers of customer invoices (PDFs outside arkiv/) that no voucher mentions."""
    base = folder("customer_invoices")
    numbers = {int(m[1]) for p in base.rglob("*.pdf") if "arkiv" not in p.relative_to(base).parts
               and (m := re.search(r"faktura(\d+)\.pdf$", p.name, re.I))}
    seen = {int(n) for v in q.vouchers if re.search(r"^(Inbetalning från|Betalning från|Kundfaktura till|Kvittning) ", v.text)
            for n in re.findall(r"\b\d+\b", v.text.rsplit(",", 1)[-1])}
    return sorted(numbers - seen)


# ---------- 5. Prepare, 6. Answer ----------
def prepare_check(q):
    if not q.candidates.exists():
        return waiting("the matching")
    archive = folder("supplier_invoices")
    if stale(q.proposal, q.candidates, q.answers, settings.path("rules.toml"), ROOT / "tools" / "prepare.py",
             ROOT / "tools" / "documents.py", ROOT / "tools" / "party.py", ROOT / "tools" / "offbank.py",
             *([q.tax_export()[0]] if q.tax_export() else []), archive / str(q.year - 1), archive / str(q.year)):
        return Result(False, ["no proposal yet, or older than its input"], "Scripted: use run.")
    return Result(True, [f"{len(q.load(q.proposal, 'items'))} vouchers to handle"])


def prepare_run(q):
    python("tools/prepare.py", q.candidates, *ledger_args(q),
           *(["--tax-account", q.tax_export()[0]] if q.tax_export() else []))
    q.proposal.touch()  # it may have added questions to the answers file after writing the proposal


def answer_check(q):
    items = q.load(q.proposal, "items")
    if items is None:
        return waiting("the proposal")
    still = [f"{i['id']}: {'; '.join(i['why'])}" + (f" (document: {i['document']})" if i["document"] else "")
             for i in items if i["status"] == "OPEN"]
    if still:
        return Result(False, still, f"""Agent: write in {pretty(q.answers)}, one thing at a time:
  1. What was it? Ask, and write rule and what else is needed. VAT comes from the receipt.
     The rules are in rules.toml. If none fits, it needs a new one, or rule = "skip".
  2. Run again. Show the person the booking it gives, with accounts and amounts, and change it until they agree.
  3. Ask if it is a one-off or the rule from now on, and write next_time = "once" or "rule".
     For a rule: show them what you want to add to {pretty(settings.path('bank.toml'))}, add it, and run again.
You: say what it was, if the booking is right, and if it is to be booked like that from now on.""")
    return Result(True, ["no open questions"])


# ---------- 7. Receipts ----------
def answers_of(q):
    if not q.answers.exists():
        return {}
    return {a["id"]: a for a in tomllib.loads(q.answers.read_text(encoding="utf-8")).get("answer", [])}


def key(c):
    return f"{c['date']} {c['bank_text']} {c['amount']:.2f}"


def rule_of(c, answers, prepared):
    """The rule a transaction is booked by: the answer, the ledger, the suggestion or the proposal."""
    return (answers.get(key(c), {}).get("rule") or (c["booked"][0]["rule"] if c["booked"] else None)
            or c["rule"] or prepared.get(key(c)))


def receipts_check(q):
    candidates = q.load(q.candidates, "candidates")
    if candidates is None:
        return waiting("the matching")
    documents, unreadable = read_documents(folder("supplier_invoices"), q.first, q.last)
    answers = answers_of(q)
    prepared = {i["id"]: i["rule"] for i in q.load(q.proposal, "items") or []}
    missing = []
    for c in candidates:
        if c["amount"] > 0:
            continue
        entry = q.entries.get(rule_of(c, answers, prepared))
        # A receipt is needed for costs, not for salaries, taxes and transfers
        if entry and (entry["source"] == "spiris" or not any(a[0] in "4567" for a in entry["debit"])):
            continue
        found = find_document(date.fromisoformat(c["date"]), c["bank_text"], round(c["amount"] * 100), documents)
        if not found or not (found[2] or found[1] is None):
            missing.append(line(c))
    if missing:
        where = folder("supplier_invoices") / str(q.year)
        extra = f"\nFiles the scripts cannot read (scan or photo), so check by hand: {', '.join(p.name for p in unreadable)}" if unreadable else ""
        return Result(False, missing, f"You: save the receipts in {where} as <date>_<supplier>_<number>.pdf.\n"
                                      "Or confirm with a note saying why they are missing, or that they are there as photos." + extra, True)
    return Result(True, ["every cost has a document"])


# ---------- 8. Unpaid ----------
def unpaid_check(q):
    """Invoices from the quarter that no bank transaction pays."""
    candidates = q.load(q.candidates, "candidates")
    if candidates is None:
        return waiting("the matching")
    documents, _ = read_documents(folder("supplier_invoices"), q.first, q.last)
    paid = []
    for c in candidates:
        if c["amount"] < 0 and (f := find_document(date.fromisoformat(c["date"]), c["bank_text"], round(c["amount"] * 100), documents)):
            paid.append(f[0])

    def same(a, b):  # an invoice and its receipt, or two copies
        name = lambda d: re.sub(r"_(receipt|\d)$", "", d.path.stem[11:])
        return name(a) == name(b) and abs((a.issued - b.issued).days) <= 10

    left = [d for d in documents if q.first <= d.issued <= q.last and not any(same(d, p) for p in paid)]
    if left:
        year_end = q.number == 4
        return Result(False, [f"no payment found: {d.path.name}" for d in left],
                      "You: say for each if it is not paid yet, was paid some other way, or does not matter.\n"
                      "Not paid yet is fine, it is booked when it is paid" + (
                          ". But what is unpaid on 31 December is booked as a debt then: cost and 2641 / 2440." if year_end else ".")
                      + "\nPaid privately: the company owes you the money (cost and 2641 / 2893).\n"
                      "Agent: confirm with their answer as the note.", True)
    return Result(True, ["every invoice from the quarter has a payment"])


# ---------- Balances: used before the import, and in step 13 after it ----------
def balances(q, extra=()):
    """[(account, what it is compared with, day, their balance, ours)], with `extra` vouchers counted as booked.

    `extra` is [(date, [(account, öre), ...]), ...].
    """
    ours = lambda account, day: q.balance(account, day) + sum(x for d, rows in extra if d <= day for a, x in rows if a == account)
    found = []
    if s := q.statement():
        end = min(s[2], q.last)
        found.append((BANK_ACCOUNT, "bank", end, [t for t in read_bank(s[0]) if t.date <= end][-1].balance, ours(BANK_ACCOUNT, end)))
    if t := q.tax_export():
        end = min(t[2], q.last)
        found.append((TAX_ACCOUNT, "tax account", end, tax_balance(t[0], end), ours(TAX_ACCOUNT, end)))
    return found


def forecast(q, vouchers):
    """(everything agrees, lines) for how 1930 and 1630 will stand once `vouchers` are imported."""
    result = balances(q, vouchers)
    return all(theirs == ours for *_, theirs, ours in result), [
        f"after the import {a} on {day}: {kr(ours)}, " + (f"the same as the {name}" if theirs == ours
                                                          else f"but the {name} has {kr(theirs)}, DIFFERENCE {kr(ours - theirs)}")
        for a, name, day, theirs, ours in result]


# ---------- 9. Approve, 10. Import ----------
def to_import(q):
    items = q.load(q.proposal, "items")
    return None if items is None else [i for i in items if i["status"] in ("ready", "check")]


def approve_check(q):
    build = to_import(q)
    if build is None:
        return waiting("the proposal")
    if not build:
        return Result(True, ["nothing left to import"])
    if unknown := sorted({a for i in build for a in i["rows"]} - q.chart):
        return Result(False, [f"account {a} is not in the chart of accounts in {pretty(INGEST / f'{q.year}.se')}" for a in unknown],
                      "You: add it in Spiris, and save a new SIE export. An account that is not in use may be left out of the export.\n"
                      "Accounts for purchases from abroad need the right VAT code, see accounts.toml.")
    if not stale(q.import_file, q.proposal):
        return Result(True, [f"{pretty(q.import_file)} has been written"])
    items = q.load(q.proposal, "items")
    command = " ".join(map(str, [".venv/bin/python tools/ledger-candidate-to-si.py", pretty(q.proposal),
                                 *map(pretty_arg, ledger_args(q)), "--approve", approval_code(items)]))
    agrees, lines = forecast(q, [(date.fromisoformat(i["date"]), [(a, ore(x)) for a, x in i["rows"].items()]) for i in build])
    return Result(False, [f"{len(build)} vouchers to approve, {sum(i['status'] == 'check' for i in build)} of them to look at", *lines],
                  ("" if agrees else "STOP: the balances will not agree. Explain the difference before anything is approved: something is "
                   "missing, skipped or wrong.\n") + "Agent: show the list below to the person, all of it. Run the command only after they have approved it.\n"
                  f"You: approve, or change the answers.\n  {command}")


def import_check(q):
    candidates = q.load(q.candidates, "candidates")
    items = q.load(q.proposal, "items")
    if candidates is None or items is None:
        return waiting("the proposal")
    skipped = {i["id"] for i in items if i["status"] == "skipped"}
    left = [i["id"] for i in items if i["status"] not in ("spiris", "skipped")]
    if left:
        if stale(q.import_file, q.proposal):
            return waiting("the approval")
        # The file itself is what gets imported, so that is what is counted here
        agrees, lines = forecast(q, [(v.date, v.rows) for v in read_sie(q.import_file)[0]])
        return Result(False, lines + [f"not in the ledger: {x}" for x in left], ("" if agrees else
                      "STOP: do not import. The balances will not agree afterwards, so explain the difference first.\n") +
                      f"To review it as a table: .venv/bin/python tools/show_si.py {pretty(q.import_file)} --ledger {pretty(q.ledger)}\n"
                      f"You: import {pretty(q.import_file)} into Spiris ONCE, then save a new SIE export over {pretty(INGEST / f'{q.year}.se')}.\n"
                      "Then run again: every voucher is looked up in the new export.")
    return Result(True, ["everything in the proposal is in the ledger" + (f", {len(skipped)} skipped" if skipped else "")])


# ---------- 11. Not on the bank ----------
def nonbank_check(q):
    """What offbank.py should have put in the import, looked up on its own in the ledger."""
    t = q.tax_export()
    if q.ledger not in q.ledgers or not t:
        return waiting("the ledger and the tax account export")
    missing = []
    if lease := q.entries.get("car_lease_accrual"):
        monthly = min((row(v, "5615") for v in q.booked("car_lease_accrual", date(q.year - 1, 1, 1), q.last)), default=0)
        # Compared for the year so far, so that a later catch-up voucher counts
        due = lease_months(lease, q.year, min(q.last, date.today()))
        here = q.booked("car_lease_accrual", date(q.year, 1, 1))
        if (total := sum(row(v, "5615") for v in here)) != monthly * len(due):
            gone = [f"{q.year}-{m:02}-01" for m in due if m in q.months and not any(v.date.month == m for v in here)]
            missing.append(f"lease accrual this year: {kr(total)} booked, {len(due)} x {kr(monthly)} expected, "
                           f"difference {kr(monthly * len(due) - total)} (5615 / 1720)" + (f", missing {', '.join(gone)}" if gone else ""))
    rows = [x for x in read_tax_account(t[0])[0] if q.first <= x.date <= q.last]
    missing += [f"tax account: {x.date} {x.text} {kr(x.amount)}" for x in unbooked(rows, q.vouchers)]
    if missing:
        return Result(False, missing, "These are normally in the import from the step before, so do not book them by hand first.\n"
                                      "Agent: find out why they were left out, and suggest vouchers from rules.toml for what remains.\n"
                                      f"You: book those in Spiris, then save a new SIE export over {pretty(INGEST / f'{q.year}.se')}.")
    return Result(True, [f"lease accrual, and all {len(rows)} rows on the tax account"])


# ---------- 12. Year end ----------
def yearend_check(q):
    if q.number != 4:
        return Result(True, ["only in Q4"])
    if q.ledger not in q.ledgers:
        return waiting("the ledger")
    if date.today() < q.last:
        return Result(False, [f"the year ends {q.last}", f"unpaid now: {', '.join(map(str, unpaid(q))) or 'none'}"],
                      "Wait until the year has ended, or confirm that this is a trial run.", True)
    if left := unpaid(q):
        return Result(False, [f"invoice {n} is neither paid nor booked as a receivable" for n in left],
                      "You: book customer invoices unpaid on 31 December in Spiris (1510 / 3041, 2611), then save a new SIE export.")
    return Result(True, ["every customer invoice is paid or on 1510"])


# ---------- 13. Reconcile ----------
def reconcile_check(q):
    t = q.tax_export()
    if not q.statement() or not t or q.ledger not in q.ledgers:
        return waiting("a statement, the tax account export and the ledger")
    problems, how = [], []
    for account, name, day, theirs, ours in balances(q):
        if theirs == ours:
            continue
        problems.append(f"{account} on {day}: {name} {kr(theirs)}, ledger {kr(ours)}, difference {kr(ours - theirs)}")
        how.append("Agent: find the difference with tools/match_bank.py --check, which also lists vouchers that never reached the bank."
                   if account == BANK_ACCOUNT else
                   f"Agent: list the difference with tools/offbank.py \"{t[0]}\" {' '.join(map(pretty_arg, ledger_args(q)))}\n"
                   "A payment made in the last days may reach Skatteverket after the export: then a newer export settles it.")
    if problems:
        return Result(False, problems, "\n".join(how))
    return Result(True, ["1930 agrees with the bank and 1630 with the tax account"])


# ---------- 14. VAT ----------
def from_abroad(q):
    """{box: öre} for the quarter's purchases with reverse charge, and the VAT on them."""
    answers, boxes, vat = answers_of(q), {}, 0
    for c in q.load(q.candidates, "candidates") or []:
        entry = q.entries.get(rule_of(c, answers, {}))
        if entry and (t := reverse_charge(entry, date.fromisoformat(c["date"]))):
            box = str(answers.get(key(c), {}).get("box") or c.get("box") or "?")
            boxes[box] = boxes.get(box, 0) - round(c["amount"] * 100)
            vat += round(-c["amount"] * 100 * t["rate"])
    return boxes, vat


def vat_check(q):
    if q.ledger not in q.ledgers:
        return waiting("the ledger")
    returns = q.booked("vat_return", q.last, q.last)
    boxes, vat = from_abroad(q)
    booked = -sum(x for v in q.vouchers if q.first <= v.date <= q.last and v not in returns for a, x in v.rows if a == "2614")
    if booked != vat:
        return Result(False, [f"VAT on purchases from abroad: {kr(booked)} booked on 2614, {kr(vat)} expected"],
                      "Agent: find out which purchase differs. Each should have 2645 and 2614 in its voucher.")
    abroad = [f"box {b}: {kr(x)}" for b, x in sorted(boxes.items())] + ([f"in box 30, and again in box 48: {kr(vat)}"] if vat else [])
    left = {a: x for a in ("2611", "2614", "2641", "2645") if (x := q.balance(a, q.last))}
    if not returns or left:
        return Result(False, [f"no VAT return booked on {q.last}"] if not returns else []
                      + [f"{a} should be zero after the VAT return, but is {kr(x)}" for a, x in left.items()],
                      "You: create the VAT return in Spiris, check it, and save a new SIE export."
                      + ("\nPurchases from abroad have to be in it. Spiris fills in the boxes from the VAT codes on the accounts, so check that they match:\n  "
                         + "\n  ".join(abroad) if abroad else ""))
    name = f"{q.year % 100:02}q{q.number}"
    receipts = [p.name for p in folder("vat_returns").rglob("*.pdf") if name in p.name.lower() and "kvittens" in p.name.lower()]
    if not receipts:
        return Result(False, [f"booked: {kr(-row(returns[0], VAT_SETTLEMENT))} to pay", "no receipt from Skatteverket"],
                      f"You: file the return, and save the receipt as {folder('vat_returns')}/{q.year}/{q.company['short']}-moms-{name}-kvittens.pdf.\n"
                      "Or confirm with a note that it is filed. Pay by the due date; that payment belongs to the next quarter.", True)
    return Result(True, [f"booked and filed: {receipts[0]}"])


@dataclass
class Step:
    id: str
    title: str
    who: str
    check: object
    run: object = None


STEPS = [
    Step("collect", "Collect supplier invoices", "script", collect_check, collect_run),
    Step("load", "Load the bank statement and ledgers", "you", load_check),
    Step("match", "Match the bank with the ledger", "script", match_check, match_run),
    Step("spiris", "Register payments, salaries, AGI and car VAT", "you", spiris_check),
    Step("prepare", "Prepare vouchers", "script", prepare_check, prepare_run),
    Step("answer", "Answer the open questions", "you + agent", answer_check),
    Step("receipts", "Find missing receipts", "you", receipts_check),
    Step("unpaid", "Look at invoices without a payment", "you", unpaid_check),
    Step("approve", "Approve the vouchers", "you", approve_check),
    Step("import", "Import into Spiris", "you", import_check),
    Step("nonbank", "Check what is not on the bank", "script", nonbank_check),
    Step("yearend", "Book unpaid customer invoices", "you", yearend_check),
    Step("reconcile", "Reconcile bank and tax account", "script", reconcile_check),
    Step("vat", "File the VAT return", "you", vat_check),
]


def evaluate(q, step):
    """The step's result, with a person's confirmation taken into account."""
    r = step.check(q)
    c = q.state.get("confirmed", {}).get(step.id)
    if not r.done and r.can_confirm and c and set(r.found) <= set(c["shown"]):
        return Result(True, [f"confirmed {c['at'][:10]}: {c['note']}"])
    return r


def overview(q):
    return [(s, evaluate(q, s)) for s in STEPS]


def report(q, results):
    print(f"\n{q.name}")
    following = next((s for s, r in results if not r.done), None)
    for n, (s, r) in enumerate(results, 1):
        mark = "done" if r.done else "NEXT" if s is following else "wait" if r.waiting else "todo"
        extra = f" (+{len(r.found) - 1} more)" if len(r.found) > 1 else ""
        print(f" {n:2}  {mark}  {s.id:10} {s.title:45} {r.found[0][:80] if r.found else ''}{extra}")
    if not following:
        print("\nEverything is done.")
        return
    r = dict((s.id, r) for s, r in results)[following.id]
    print(f"\nNEXT: {following.id} - {following.title}  [{following.who}]")
    for f in r.found:
        print(f"  - {f}")
    print("\n" + r.how)
    if r.can_confirm:
        print(f"  .venv/bin/python tools/flow.py {q.name} confirm {following.id} --note \"...\"")
    if following.id == "approve" and "--approve" in r.how:
        print()
        show(q.load(q.proposal, "items"))


def as_json(q, results):
    following = next((s.id for s, r in results if not r.done), None)
    print(json.dumps({"quarter": q.name, "next": following, "steps": [
        {"id": s.id, "title": s.title, "who": s.who, "done": r.done, "waiting": r.waiting,
         "found": r.found, "how": r.how, "can_confirm": r.can_confirm} for s, r in results]}, ensure_ascii=False, indent=2))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("quarter", help="for example 2026-Q4")
    p.add_argument("action", nargs="?", choices=("status", "run", "confirm"), default="status")
    p.add_argument("step", nargs="?", choices=[s.id for s in STEPS], help="the step to confirm")
    p.add_argument("--note", help="why the step is settled, in the person's words")
    p.add_argument("--json", action="store_true")
    a = p.parse_args()
    settings.make_folders()
    q = Quarter(a.quarter)

    if a.action == "confirm":
        step = next((s for s in STEPS if s.id == a.step), None)
        if not step:
            p.error("say which step to confirm")
        r = step.check(q)
        if r.done:
            raise SystemExit(f"{step.id} is already done")
        if not r.can_confirm:
            raise SystemExit(f"{step.id} cannot be confirmed, it is checked in the files:\n  " + "\n  ".join(r.found) + f"\n{r.how}")
        if not (a.note or "").strip():
            p.error("--note is needed: say why the step is settled")
        q.state.setdefault("confirmed", {})[step.id] = {
            "note": a.note.strip(), "at": datetime.now().isoformat(timespec="seconds"), "shown": r.found}
        q.save()
    elif a.action == "run":
        ran = set()
        while step := next((s for s, r in overview(q) if not r.done), None):
            if not step.run or step.id in ran:
                break  # a person is needed, or the script did not settle it
            ran.add(step.id)
            step.run(q)
            q = Quarter(a.quarter)

    results = overview(q)
    if missing := settings.examples_used():
        print(f"NOTE: these are examples from the repo, not yours: {', '.join(missing)}. Copy them to {pretty(settings.HOME)} and change them.", file=sys.stderr)
    (as_json if a.json else report)(q, results)
    sys.exit(0 if all(r.done for _, r in results) else 10)


if __name__ == "__main__":
    main()
