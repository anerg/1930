#!/usr/bin/env python3
"""Vouchers for what never passes the bank: tax account charges and interest, and the car lease accrual.

    python tools/offbank.py "ingest/Bokförda transaktioner ....csv" --ledger ingest/2025.se --ledger ingest/2026.se

Reads the tax account export from Skatteverket (Skattekonto > Bokförda transaktioner > CSV).
[[tax]] in bank.toml says what each text is. Run directly, it compares the export with the ledger.
prepare.py uses the same functions, so these vouchers are approved and imported with the rest.
"""
import argparse
import csv
import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import settings
from match_bank import BOOKED_DAYS, classify, days, kr
from settings import folder
from sie import read_sie
from split import load_entries

TAX_ACCOUNT = "1630"
DEPOSIT = re.compile(r"^Inbetalning bokförd (\d\d)(\d\d)(\d\d)$")
BALANCE = re.compile(r"^(Ingående|Utgående) saldo (\d{4}-\d\d-\d\d)$")


@dataclass
class TaxRow:
    date: date     # the day it counts: for a deposit, the day the bank paid it
    text: str
    amount: int    # öre, positive in our favour
    balance: int


def _ore(s):
    s = re.sub(r"\s", "", s).replace("\u2212", "-")
    if not re.fullmatch(r"-?\d+", s):
        raise SystemExit(f"Tax account: not a whole amount: {s}")
    return int(s) * 100


def org_number():
    return settings.load()["company"]["org_number"]


def is_tax_export(path):
    """True for a tax account CSV, whichever company it belongs to."""
    if path.suffix.lower() != ".csv":
        return False
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        return bool(re.match(r'"[^"]*";"\d{6}-\d{4}"', f.readline()))


def read_tax_account(path):
    """Return (rows, first day, last day). Stops if the balance does not add up or the company is another."""
    with open(path, encoding="utf-8-sig", newline="") as f:
        lines = [r for r in csv.reader(f, delimiter=";") if any(r)]
    if lines[0][1] != org_number():
        raise SystemExit(f"{path.name} belongs to {lines[0][0]}, {lines[0][1]}")
    rows, balance, ends = [], None, {}
    for day, text, amount, after in lines[1:]:
        if m := BALANCE.match(text):
            ends[m[1]] = date.fromisoformat(m[2])
            if balance is not None and balance != _ore(after):
                raise SystemExit(f"{path.name}: the closing balance does not add up")
            balance = _ore(after)
            continue
        if balance is None:
            raise SystemExit(f"{path.name}: no opening balance")
        balance += _ore(amount)
        if balance != _ore(after):
            raise SystemExit(f"{path.name}: the balance breaks at {day} {text}")
        paid = DEPOSIT.match(text)
        rows.append(TaxRow(date(2000 + int(paid[1]), int(paid[2]), int(paid[3])) if paid else date.fromisoformat(day),
                           text, _ore(amount), balance))
    if set(ends) != {"Ingående", "Utgående"}:
        raise SystemExit(f"{path.name}: opening or closing balance not found")
    return rows, ends["Ingående"], ends["Utgående"]


def tax_balance(path, day):
    """The balance on a day, with deposits counted from the day they left the bank."""
    rows, *_ = read_tax_account(path)
    return rows[0].balance - rows[0].amount + sum(r.amount for r in rows if r.date <= day) if rows else 0


def load_tax_rules():
    return settings.toml("bank.toml")["tax"]


def tax_rule(text, rules):
    return next((r for r in rules if re.search(r["text"], text, re.I)), None)


def unbooked(rows, vouchers):
    """Rows with no voucher of the same amount on 1630 near the same date. AGI is one voucher for several rows."""
    rules = load_tax_rules()
    agi = {}
    for r in rows:
        if (rule := tax_rule(r.text, rules)) and rule["entry"] == "agi":
            agi.setdefault(r.date, []).append(r)
    singles = [r for r in rows if not any(r in group for group in agi.values())]
    wanted = [([r], r.amount, r.date) for r in singles] + [(g, sum(r.amount for r in g), d) for d, g in agi.items()]
    # Every row counts, since "Slutlig skatt" is one voucher with several rows on 1630
    open_rows = [(v, x) for v in vouchers for a, x in v.rows if a == TAX_ACCOUNT]
    open_rows += [(v, total) for v in vouchers
                  if len(own := [x for a, x in v.rows if a == TAX_ACCOUNT]) > 1 and (total := sum(own))]
    pairs = sorted((days(d, v.date), i, j) for i, (_, x, d) in enumerate(wanted)
                   for j, (v, y) in enumerate(open_rows) if x == y and days(d, v.date) <= BOOKED_DAYS)
    found, used = set(), set()
    for _, i, j in pairs:
        if i not in found and j not in used:
            found.add(i)
            used.add(j)
    left = [r for i, (group, _, _) in enumerate(wanted) if i not in found for r in group]
    # Final tax is booked either row by row or, by tax_items below, as the difference
    for d in {r.date for r in left}:
        group = [r for r in left if r.date == d and is_final_tax(r, rules)]
        total = sum(r.amount for r in group)
        if len(group) > 1 and any(j not in used and x == total and days(d, v.date) <= BOOKED_DAYS
                                  for j, (v, x) in enumerate(open_rows)):
            left = [r for r in left if r not in group]
    return left


def is_final_tax(r, rules):
    return (tax_rule(r.text, rules) or {}).get("entry") == "final_tax"


def read_decision(path):
    """Income year, income tax and special payroll tax in a Slutskattebesked, or None if it is something else."""
    import pdfplumber
    with pdfplumber.open(path) as pdf:
        text = "\n".join(p.extract_text() or "" for p in pdf.pages[:1])
    number = lambda label: sum(_ore(x) for x in re.findall(rf"^{label}[^\d\n]* (\d[\d ]*)$", text, re.M))
    year = re.search(r"Räkenskapsår (\d{4})-", text)
    if not year or org_number() not in text:
        return None
    d = {"file": path.name, "year": int(year[1]), "tax": number("Statlig inkomstskatt"),
         "special": number("Särskild löneskatt"), "total": number("Summa slutlig skatt")}
    if d["tax"] + d["special"] != d["total"]:
        raise SystemExit(f"{path.name}: there is more than income tax and special payroll tax in it, so the rule does not cover it")
    return d


def find_decision(total, day):
    """The decision for this final tax. It is made the year after the income year, and charged up to a year later."""
    for path in sorted(folder("tax_decisions").rglob("Slutskattebesked*.pdf")):
        d = read_decision(path)
        if d and d["total"] == total and d["year"] in (day.year - 1, day.year - 2):
            return d
    return None


def booked_tax(vouchers, entries, year):
    """(income tax, special payroll tax) booked as debts for an income year."""
    its = [v for v in vouchers if v.date.year == year]
    return (-sum(x for v in its if classify(v, list(entries.values())) == "year_result" for a, x in v.rows if a == "2510"),
            -sum(x for v in its for a, x in v.rows if a == "2514" and x < 0))


def final_tax_item(group, vouchers, entries, answer):
    """One voucher for a final tax decision:

        2510 debit   income tax                  \\ together the final tax
        2514 debit   special payroll tax         /
        2510 credit  preliminary tax paid for the year
        1630         the difference: debit when it comes back, credit when it has to be paid
    """
    entry = entries["final_tax"]
    decided, paid = -sum(r.amount for r in group if r.amount < 0), sum(r.amount for r in group if r.amount > 0)
    net, day = paid - decided, group[0].date
    result = f"{kr(net)} comes back, nothing to pay" if net > 0 else f"{kr(-net)} to pay" if net else "nothing to pay"
    item = {"id": f"{day} skattekonto: Slutlig skatt {kr(net)}", "date": str(day), "bank_text": "Slutlig skatt",
            "amount": kr(net), "account": TAX_ACCOUNT, "rule": "final_tax", "description": answer.get("description"),
            "rows": {}, "basis": None, "document": None,
            "why": [f"final tax {kr(decided)}, preliminary tax {kr(paid)}: {result}"], "status": "OPEN"}
    if answer.get("rule") == "skip":
        return item | {"status": "skipped", "why": ["you chose to skip it"]}
    if answer.get("rows") and answer.get("description"):
        return item | {"rows": dict(answer["rows"]), "basis": "your answer", "status": "check"}

    d = find_decision(decided, day)
    if d:
        year, tax, special, basis = d["year"], d["tax"], d["special"], d["file"]
        booked = booked_tax(vouchers, entries, year)
        if any(v.date.year == year for v in vouchers) and booked != (tax, special):
            item["why"].append(f"the books for {year} have {kr(booked[0])} income tax and {kr(booked[1])} special payroll tax, "
                               f"the decision has {kr(tax)} and {kr(special)}: the difference needs a correction")
    else:
        fits = [(y, *booked_tax(vouchers, entries, y)) for y in (day.year - 1, day.year - 2)]
        fits = [f for f in fits if f[1] and f[1] + f[2] == decided]
        if not fits:
            item["why"].append(f"save the Slutskattebesked in {folder('tax_decisions')}/<year>/, or answer with rows and description")
            return item
        year, tax, special = fits[0]
        basis = f"tax booked for {year}"
        item["why"].append("no Slutskattebesked found, but it equals the tax booked for the year")
    lines = [("2510", tax), ("2514", special), ("2510", -paid), (TAX_ACCOUNT, net)]
    rows = {}
    for a, x in lines:
        rows[a] = rows.get(a, 0) + x
    return item | {"description": item["description"] or entry["description"].replace("{income_year}", str(year)), "basis": basis,
                   "rows": {a: kr(x) for a, x in rows.items() if x}, "lines": [[a, kr(x)] for a, x in lines if x],
                   "status": "check"}


def tax_ids(rows):
    """Every id an answer can refer to."""
    rules = load_tax_rules()
    finals = {}
    for r in rows:
        if is_final_tax(r, rules):
            finals[r.date] = finals.get(r.date, 0) + r.amount
    return {tax_id(r) for r in rows} | {f"{d} skattekonto: Slutlig skatt {kr(x)}" for d, x in finals.items()}


def tax_id(r):
    return f"{r.date} skattekonto: {r.text} {kr(r.amount)}"


def tax_items(rows, vouchers, entries, answers):
    """Proposal items for tax account rows not in the ledger. Payments come from the bank, AGI from Spiris."""
    rules, items = load_tax_rules(), []
    left = unbooked(rows, vouchers)
    for d in sorted({r.date for r in left if is_final_tax(r, rules)}):
        group = [r for r in left if r.date == d and is_final_tax(r, rules)]
        net_id = f"{d} skattekonto: Slutlig skatt {kr(sum(r.amount for r in group))}"
        items.append(final_tax_item(group, vouchers, entries, answers.get(net_id, {})))
        left = [r for r in left if r not in group]
    for r in left:
        rule, answer = tax_rule(r.text, rules), answers.get(tax_id(r), {})
        if DEPOSIT.match(r.text):
            continue
        item = {"id": tax_id(r), "date": str(r.date), "bank_text": r.text, "amount": kr(r.amount), "account": TAX_ACCOUNT,
                "rule": None, "description": None, "rows": {}, "basis": None, "document": None, "why": [], "status": "OPEN"}
        items.append(item)
        chosen = answer.get("rule") or (rule or {}).get("entry")
        if chosen == "skip":
            item.update(status="skipped", why=["you chose to skip it"])
            continue
        if not chosen:
            item["why"].append("no rule fits this tax account text: what is it?")
            continue
        if chosen not in entries:
            raise SystemExit(f"Answer for {item['id']}: unknown rule {chosen}")
        entry = entries[chosen]
        item["rule"] = chosen
        if entry["source"] == "spiris":
            item.update(status="spiris", why=["register it in Spiris"])
            continue
        item["description"] = answer.get("description") or (rule or {}).get("description") or entry["description"]
        if answer.get("rows"):
            item["rows"], item["basis"] = dict(answer["rows"]), "your answer"
        elif TAX_ACCOUNT in entry.get("split", {}) and len(entry["split"]) == 2:
            other = next(a for a in entry["split"] if a != TAX_ACCOUNT)
            item["rows"], item["basis"] = {other: kr(-r.amount), TAX_ACCOUNT: kr(r.amount)}, "tax account"
        else:
            item["why"].append("amounts per account are missing: answer with rows")
            continue
        if "{" in item["description"]:
            item["why"].append("the description is incomplete")
            continue
        if rule and not rule["certain"] and not answer.get("rule"):
            item["why"].append(rule["note"])
        item["status"] = "check" if item["why"] else "ready"
    return items


def lease_months(entry, year, until):
    """Months this year up to `until` that the initial lease fee is spread over."""
    start = date.fromisoformat(entry["start"] + "-01")
    return [m for m in range(1, 13) if date(year, m, 1) <= until
            and 0 <= (year - start.year) * 12 + m - start.month < entry["months"]]


def accrual_items(vouchers, entries, first, last, car):
    """Proposal items for months in the period with no lease accrual."""
    if not (entry := entries.get("car_lease_accrual")):
        return []
    cost, prepaid = entry["debit"][0], entry["credit"][0]
    booked = [v for v in vouchers if classify(v, list(entries.values())) == entry["id"]]
    if not booked:
        return []
    monthly = min(x for v in booked for a, x in v.rows if a == cost)  # a catch-up voucher is larger
    until, items = min(last, date.today()), []
    for m in lease_months(entry, first.year, until):
        day = date(first.year, m, 1)
        if day < first or any((v.date.year, v.date.month) == (day.year, m) for v in booked):
            continue
        items.append({"id": f"{day} periodisering bil {kr(monthly)}", "date": str(day), "bank_text": "(periodisering)",
                      "amount": kr(-monthly), "account": prepaid, "rule": entry["id"],
                      "description": entry["description"].replace("{car}", car),
                      "rows": {cost: kr(monthly), prepaid: kr(-monthly)}, "basis": "same every month",
                      "document": None, "why": [], "status": "ready"})
    return items


def quarter_days(first, last):
    """First day of the quarter with `first`, and last day of the quarter with `last`."""
    a, b = (first.month - 1) // 3 * 3 + 1, (last.month - 1) // 3 * 3 + 3
    return date(first.year, a, 1), date(last.year, b, monthrange(last.year, b)[1])


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("export", type=Path)
    p.add_argument("--ledger", type=Path, action="append", required=True, help="SIE export, can be repeated")
    args = p.parse_args()
    rows, first, last = read_tax_account(args.export)
    ledgers = [read_sie(f) for f in args.ledger]
    vouchers = [v for vs, _ in ledgers for v in vs]
    left = unbooked(rows, vouchers)
    for r in left:
        rule = tax_rule(r.text, load_tax_rules())
        print(f"not in ledger  {r.date}  {r.text[:42]:42} {kr(r.amount):>12}  {(rule or {}).get('entry', '-')}")
    print(f"{len(rows)} rows {first} - {last}, {len(rows) - len(left)} in the ledger")
    for vs, opening in ledgers:
        if any(v.date.year == last.year for v in vs):
            books = opening.get(TAX_ACCOUNT, 0) + sum(x for v in vs if v.date <= last for a, x in v.rows if a == TAX_ACCOUNT)
            print(f"Balance {last}: tax account {kr(tax_balance(args.export, last))}, ledger {kr(books)}")


if __name__ == "__main__":
    main()
