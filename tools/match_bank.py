#!/usr/bin/env python3
"""Match bank transactions to the bookkeeping rules.

    python tools/match_bank.py ingest/statement.pdf --ledger ingest/2026.se
    python tools/match_bank.py ingest/statement.csv --ledger ingest/2026.se --check

Every transaction becomes a ledger candidate, classified by the rules alone:
    matched  one rule fits
    likely   a rule fits, but a person should confirm it
    unknown  no rule fits
What is already in the ledger is shown next to it, but does not affect the class.

The candidates are written to a JSON file in out/ and then listed.
--check instead tests bank.toml against what was actually booked.
Nothing is changed in the ledger.
"""
import argparse
import json
import re
from collections import Counter
from datetime import date, timedelta
from itertools import combinations
from pathlib import Path

import settings
from bank import read_bank
from sie import read_sie

BANK_ACCOUNT = "1930"
BOOKED_DAYS = 5     # bank date and voucher date may differ this much
AMOUNT_DAYS = 100   # how far a payment may be from the voucher giving its amount
# Which voucher row gives the amount for each amount_from
AMOUNT_ROW = {
    "agi": "1630",
    "vat_return": "2650",
    "preliminary_tax_charge": "1630",
    "year_end_receivable": "1510",
}


def load(name):
    return settings.toml(name)


def days(a, b):
    return abs((a - b).days)


def kr(x):
    return f"{x / 100:.2f}"


def classify(voucher, entries):
    """Entry id for a booked voucher: by text, with the accounts deciding between several."""
    hits = [e for e in entries if re.search(e["match"], voucher.text, re.I)]
    for e in hits:
        opt = set(e.get("optional", []))
        if (voucher.debit() - opt == set(e["debit"]) - opt
                and voucher.credit() - opt == set(e["credit"]) - opt):
            return e["id"]
    return hits[0]["id"] if hits else None


def find_booked(transactions, vouchers):
    """Pair transactions with vouchers on 1930. Returns {transaction index: [vouchers]}."""
    open_rows = [(v, x) for v in vouchers
                 # a voucher that nets to zero on the bank account never reached the bank
                 if (x := sum(a for acc, a in v.rows if acc == BANK_ACCOUNT))]
    found = {}
    pairs = sorted((days(t.date, v.date), i, j)
                   for i, t in enumerate(transactions)
                   for j, (v, x) in enumerate(open_rows)
                   if x == t.amount and days(t.date, v.date) <= BOOKED_DAYS)
    used = set()
    for _, i, j in pairs:
        if i not in found and j not in used:
            found[i] = [open_rows[j][0]]
            used.add(j)
    # One payment can cover several vouchers, such as an invoice less a credit note
    for i, t in enumerate(transactions):
        if i in found:
            continue
        near = [j for j, (v, _) in enumerate(open_rows)
                if j not in used and days(t.date, v.date) <= BOOKED_DAYS]
        hits = [c for n in (2, 3) for c in combinations(near, n)
                if sum(open_rows[j][1] for j in c) == t.amount]
        if len(hits) == 1:
            found[i] = [open_rows[j][0] for j in hits[0]]
            used.update(hits[0])
    return found


def known_amounts(ledgers, entries):
    """{amount_from: [(date, öre)]} taken from the ledger, so no amounts live in the rules."""
    known = {k: [] for k in AMOUNT_ROW}
    for vouchers, opening in ledgers:
        for v in vouchers:
            kind = classify(v, entries)
            if kind in AMOUNT_ROW:
                known[kind].append((v.date, abs(sum(x for a, x in v.rows if a == AMOUNT_ROW[kind]))))
        # VAT for the last quarter of the previous year is in the opening balance
        if vouchers and opening.get("2650"):
            known["vat_return"].append((min(v.date for v in vouchers).replace(month=1, day=1) - timedelta(1),
                                        abs(opening["2650"])))
    return known


def match_rule(t, bank_rules, known):
    for r in bank_rules:
        if (t.amount > 0) != (r["direction"] == "in") or not re.search(r["text"], t.text, re.I):
            continue
        if src := r.get("amount_from"):
            dates = [d for d, x in known[src] if x == abs(t.amount) and days(t.date, d) <= AMOUNT_DAYS]
            if not dates:
                continue
            return r | {"amount_date": min(dates, key=lambda d: days(t.date, d))}
        return r
    return None


def reversal_hint(t, vouchers):
    """A voucher with the opposite bank amount, such as a cost later repaid."""
    for v in vouchers:
        if v.date <= t.date and sum(x for a, x in v.rows if a == BANK_ACCOUNT) == -t.amount:
            return f"Same amount as {v.id} ({v.text}), other direction"
    return ""


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("statement", type=Path)
    p.add_argument("--ledger", type=Path, action="append", default=[], help="SIE export, can be repeated")
    p.add_argument("--check", action="store_true", help="test bank.toml against booked vouchers")
    p.add_argument("--out", type=Path, help="JSON to write (default: out/candidates-<first>-<last>.json)")
    p.add_argument("--from", dest="start", type=date.fromisoformat, default=date.min, help="first date, YYYY-MM-DD")
    p.add_argument("--to", dest="end", type=date.fromisoformat, default=date.max, help="last date, YYYY-MM-DD")
    args = p.parse_args()
    if args.check and not args.ledger:
        p.error("--check needs --ledger")

    entries = load("rules.toml")["entry"]
    by_id = {e["id"]: e for e in entries}
    bank_rules = [r | {"text": settings.fill_pattern(r["text"])} for r in load("bank.toml")["bank"]]
    for r in bank_rules:
        if r["entry"] not in by_id:
            raise SystemExit(f"bank.toml: unknown entry {r['entry']}")
        if r.get("amount_from", "agi") not in AMOUNT_ROW:
            raise SystemExit(f"bank.toml: unknown amount_from {r['amount_from']}")

    transactions = [t for t in read_bank(args.statement) if args.start <= t.date <= args.end]
    if not transactions:
        raise SystemExit("No transactions in that period")
    ledgers = [read_sie(f) for f in args.ledger]
    vouchers = [v for vs, _ in ledgers for v in vs]
    known = known_amounts(ledgers, entries)
    booked = find_booked(transactions, vouchers)

    if args.check:
        return check(transactions, booked, bank_rules, known, by_id, ledgers)

    candidates = [candidate(t, booked.get(i, []), bank_rules, known, by_id, vouchers)
                  for i, t in enumerate(transactions)]
    first, last = transactions[0].date, transactions[-1].date
    counts = Counter(c["classification"] for c in candidates)
    settings.make_folders()
    out = args.out or settings.OUT / f"candidates-{first}-{last}.json"
    with open(out, "w", encoding="utf-8") as f:
        json.dump({
            "statement": args.statement.name,
            "ledgers": [f.name for f in args.ledger],
            "first_date": str(first),
            "last_date": str(last),
            "counts": {k: counts[k] for k in ("matched", "likely", "unknown")},
            "candidates": candidates,
        }, f, ensure_ascii=False, indent=2)
        f.write("\n")
    show(candidates)
    print(f"\n{len(candidates)} candidates: " + ", ".join(f"{counts[k]} {k}" for k in ("matched", "likely", "unknown"))
          + f"; {sum(bool(c['booked']) for c in candidates)} already booked")
    print(f"Written to {settings.pretty(out)}")


def candidate(t, booked, bank_rules, known, by_id, vouchers):
    """The ledger entry the rules suggest for a transaction, plus what is already booked."""
    rule = match_rule(t, bank_rules, known)
    note = (rule or {}).get("note", "")
    if t.amount > 0 and (hint := reversal_hint(t, vouchers)):
        rule, note = None, hint  # a repayment is not a sale, whatever the bank text says
    entry = by_id[rule["entry"]] if rule else {}
    return {
        "date": str(t.date),
        "bank_text": t.text,
        "amount": t.amount / 100,
        "classification": "unknown" if not rule else "matched" if rule["certain"] else "likely",
        "rule": entry.get("id"),
        # placeholders such as {invoice} are left for a person or a later script to fill in
        "description": (rule.get("description") or entry["description"]) if rule else None,
        "debit": entry.get("debit", []),
        "credit": entry.get("credit", []),
        "vat": entry.get("vat"),
        "source": entry.get("source"),
        "amount_date": str(rule["amount_date"]) if rule and "amount_date" in rule else None,
        "note": note or None,
        "box": (rule or {}).get("box"),
        "booked": [{"voucher": v.id, "date": str(v.date), "description": v.text,
                    "rule": classify(v, list(by_id.values()))} for v in booked],
    }


def show(candidates):
    print(f"{'DATE':10}  {'BANK TEXT':24} {'AMOUNT':>10}  {'CLASS':8} {'RULE':28} {'DEBIT / CREDIT':26} BOOKED AS")
    for c in candidates:
        accounts = f"{' '.join(c['debit'])} / {' '.join(c['credit'])}" if c["rule"] else "-"
        booked = " + ".join(b["voucher"].split("/")[0] for b in c["booked"]) or "-"
        actual = [b["rule"] for b in c["booked"]]
        if actual and c["rule"] not in actual:
            booked += " " + " + ".join(a or "?" for a in actual)
        print(f"{c['date']}  {c['bank_text'][:24]:24} {c['amount']:10.2f}  {c['classification']:8} "
              f"{c['rule'] or '-':28} {accounts:26} {booked}")


def accounts_differ(entry, voucher):
    """Accounts where the booked voucher departs from the entry, optional ones aside."""
    opt = set(entry.get("optional", []))
    return sorted(((voucher.debit() ^ set(entry["debit"])) | (voucher.credit() ^ set(entry["credit"]))) - opt)


def check(transactions, booked, bank_rules, known, by_id, ledgers):
    entries = list(by_id.values())
    result = Counter()
    for i, t in enumerate(transactions):
        rule = match_rule(t, bank_rules, known)
        guess = rule["entry"] if rule else "-"
        if i not in booked:
            result["not in ledger"] += 1
            print(f"not in ledger  {t.date} {t.text} {kr(t.amount)}: rule {guess}")
            continue
        actual = {classify(v, entries): v for v in booked[i]}
        if not rule:
            kind = "no rule"
        elif guess not in actual:
            kind = "WRONG"
        elif diff := accounts_differ(by_id[guess], actual[guess]):
            kind = "WRONG accounts"
            print(f"  accounts that differ: {', '.join(diff)}")
        else:
            kind = "right"
        if rule and not rule["certain"]:
            kind += " (likely)"
        result[kind] += 1
        if not kind.startswith("right"):
            print(f"{kind:14} {t.date} {t.text} {kr(t.amount)}: rule {guess}, booked as "
                  + ", ".join(f"{e} {v.id} ({v.text})" for e, v in actual.items()))

    # The other direction: bank vouchers in the period with no transaction behind them
    first, last = transactions[0].date, transactions[-1].date
    used = {v.id for vs in booked.values() for v in vs}
    left = [(v, x) for vs, _ in ledgers for v in vs
            if first <= v.date <= last and v.id not in used
            and (x := sum(a for acc, a in v.rows if acc == BANK_ACCOUNT))]
    for v, x in left:
        print(f"not in bank    {v.date} {v.id} {v.text} {kr(x)}")
    if left:
        print(f"  they add up to {kr(sum(x for _, x in left))}")

    # Balance on the last day, from the ledger covering that year
    for vs, opening in ledgers:
        if any(v.date.year == last.year for v in vs):
            balance = opening.get(BANK_ACCOUNT, 0) + sum(
                a for v in vs if v.date <= last for acc, a in v.rows if acc == BANK_ACCOUNT)
            print(f"\nBalance {last}: bank {kr(transactions[-1].balance)}, ledger {kr(balance)}")
    print(f"{len(transactions)} transactions: " + ", ".join(f"{n} {k}" for k, n in result.most_common()))


if __name__ == "__main__":
    main()
