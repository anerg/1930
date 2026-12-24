#!/usr/bin/env python3
"""Fill in ledger candidates and show everything for one review.

    python tools/prepare.py out/candidates-<first>-<last>.json --ledger ingest/2026.se

1. Copies accounts, amounts and text from the last voucher with the same rule and amount.
   Otherwise it calculates them from `split` in rules.toml.
2. Looks for invoices and receipts in the supplier invoice folder (settings.toml).
3. Applies your answers from ingest/answers-<period>.toml. New questions are added to that
   file; what is already there is never changed.
4. Adds what never passes the bank: lease accrual, and with --tax-account the charges and
   interest in the export from Skatteverket (see offbank.py).
5. Lists everything, with a code that approves exactly what was shown.

Status:  ready   nothing to decide
         check   complete, but look at it: approving accepts it as shown
         OPEN    something is missing: answer it in the answers file
         spiris  created in Spiris, never imported

--check instead rebuilds vouchers that are already booked and compares them.
"""
import argparse
import hashlib
import json
import re
import tomllib
from collections import Counter
from datetime import date
from pathlib import Path

import settings
from documents import find_document, find_vat, read_documents
from match_bank import BANK_ACCOUNT, accounts_differ, classify
from offbank import DEPOSIT, accrual_items, quarter_days, read_tax_account, tax_ids, tax_items
from party import RATES, load_limits, party_vat
from settings import folder
from sie import read_sie
from split import load_entries, split

ROUNDING, INPUT_VAT = "3740", "2641"


def kr(x):
    return f"{x / 100:.2f}"


def ore(s):
    s = str(s).replace(" ", "").replace(",", ".")
    if not re.fullmatch(r"-?\d+(\.\d{1,2})?", s):
        raise SystemExit(f"Not an amount: {s}")
    return round(float(s) * 100)


def quarter(d):
    return f"{d.year}-Q{(d.month + 2) // 3}"


def describe(template, c, placeholders):
    """Fill {placeholders} that follow from the transaction. Others are left as they are."""
    when = date.fromisoformat(c["date"])
    values = {"car": placeholders["car"], "salary_month": placeholders["salary_month"][when.month - 2]}
    if c["amount_date"] and c["rule"] == "vat_payment":
        d = date.fromisoformat(c["amount_date"])
        values |= {"year": d.year, "quarter": (d.month + 2) // 3}
    return re.sub(r"\{(\w+)\}", lambda m: str(values.get(m[1], m[0])), template)


def previous(entry, amount, before, history):
    """The latest earlier voucher with the same rule and bank amount, booked by the book."""
    hits = [v for rule, v in history if rule == entry["id"] and v.date < before
            and sum(x for a, x in v.rows if a == BANK_ACCOUNT) == amount and not accounts_differ(entry, v)]
    return max(hits, key=lambda v: v.date, default=None)


def unusual(entry, amount, before, history):
    """True if no earlier payment under this rule was within 10% of the amount."""
    earlier = [sum(x for a, x in v.rows if a == BANK_ACCOUNT)
               for rule, v in history if rule == entry["id"] and v.date < before]
    return not any(abs(x - amount) <= abs(amount) * 0.1 for x in earlier)


def rows_with_vat(entry, amount, total, vat, rounding=0):
    """Rows when the VAT to deduct is known. `total` is the bill, with its rounding, and `amount` what was paid."""
    cost = next(a for a in entry["debit"] if a != INPUT_VAT)
    rows = {cost: total - rounding - vat, INPUT_VAT: vat, ROUNDING: abs(amount) - total + rounding, BANK_ACCOUNT: amount}
    return {a: x for a, x in rows.items() if x}


def reverse_charge(entry, when):
    """The VAT treatment if VAT has to be calculated on this purchase from abroad, else None."""
    with open(settings.path("rules.toml"), "rb") as f:
        treatment = tomllib.load(f)["vat_treatment"]["reverse_charge"]
    return treatment if entry["vat"] == "reverse_charge" and str(when) >= treatment["start"] else None


def party_rows(entry, amount, answer):
    """Rows for a staff party, from party = { people, vat12, vat25, tip } in the answers file."""
    if unknown := set(answer) - {"people", "tip", *RATES}:
        raise ValueError(f"unknown field {sorted(unknown)}")
    vat, method = party_vat(abs(amount), answer.get("people"), {k: ore(answer[k]) for k in RATES if k in answer},
                            ore(answer.get("tip", 0)))
    return rows_with_vat(entry, amount, abs(amount), vat), f"party.py: {method}"


def fill(c, entries, history, documents, answer, placeholders):
    amount, when = round(c["amount"] * 100), date.fromisoformat(c["date"])
    item = {"id": c["id"], "date": c["date"], "bank_text": c["bank_text"], "amount": kr(amount),
            "rule": None, "description": None, "rows": {}, "basis": None, "document": None, "why": []}
    why = item["why"]
    found = find_document(when, c["bank_text"], amount, documents)
    doc, total, strong = found or (None, None, False)
    if doc:
        item["document"] = doc.path.name
        item["document_text"] = doc.snippet()

    rule = answer.get("rule") or c["rule"]
    if rule == "skip":
        return item | {"status": "skipped", "why": ["you chose to skip it"]}
    if not rule:
        why.append(c["note"] or "no rule fits: what was this?")
        return item | {"status": "OPEN"}
    if rule not in entries:
        raise SystemExit(f"Answer for {c['id']}: unknown rule {rule}")
    entry = entries[rule]
    item["rule"] = rule
    if entry["source"] == "spiris":
        return item | {"status": "spiris", "why": ["register it in Spiris"]}

    prev = previous(entry, amount, when, history)
    template = (c["description"] if rule == c["rule"] else None) or entry["description"]
    text = describe(template, c, placeholders)
    if prev and "{" not in text and template == entry["description"] and "{" not in template:
        text = prev.text  # the wording used last time, such as "Bil, däckhotell och byte"
    item["description"] = answer.get("description") or text

    has_vat = INPUT_VAT in entry["debit"]
    doc_vat = find_vat(doc, total) if strong else None
    if answer.get("party") and rule != "staff_party":
        raise SystemExit(f"Answer for {c['id']}: party only goes with rule = \"staff_party\"")
    if answer.get("rows"):
        rows, basis = {a: ore(x) for a, x in answer["rows"].items()}, "your answer"
    elif answer.get("party"):
        try:
            rows, basis = party_rows(entry, amount, answer["party"])
        except ValueError as e:
            raise SystemExit(f"Answer for {c['id']}: {e}")
        earlier = [v.id for r, v in history if r == rule and v.date.year == when.year and v.date < when]
        if len(earlier) >= load_limits()["per_year"]:
            why.append(f"already {len(earlier)} staff parties this year ({', '.join(earlier)}): no VAT deduction for more")
    elif answer.get("vat"):
        if not has_vat:
            raise SystemExit(f"Answer for {c['id']}: {rule} has no VAT row, leave vat empty")
        rows, basis = rows_with_vat(entry, amount, abs(amount), ore(answer["vat"])), "your answer"
    elif has_vat and doc_vat and amount < 0:
        vat, rounding = doc_vat
        half = entry["vat"] == "car_half"  # the other half of the VAT, and the rounding, stay in the cost
        rows = rows_with_vat(entry, amount, total, round(vat / 2) if half else vat, 0 if half else rounding)
        basis = "document"
    elif prev:
        rows, basis = Counter(), f"same as {prev.id}"
        for a, x in prev.rows:
            rows[a] += x
    elif rows := split(entry, amount):
        basis = "calculated VAT" if has_vat else "fixed"
    else:
        rows, basis = {BANK_ACCOUNT: amount}, None
        why.append("staff party: answer with party = { people, vat12, vat25, tip }" if rule == "staff_party"
                   else "VAT must come from the receipt" if has_vat else "amounts per account are missing")
    if (treatment := reverse_charge(entry, when)) and basis and not answer.get("rows"):
        # On the whole amount, also when the seller has charged VAT by mistake
        vat = round(abs(amount) * treatment["rate"]) * (1 if amount < 0 else -1)
        item["box"] = str(answer.get("box") or c.get("box") or "")
        if item["box"] not in treatment["boxes"]:
            why.append("purchase from abroad: answer with box = " + ", ".join(f'"{k}" ({v["what"]})' for k, v in treatment["boxes"].items()))
            return item | {"status": "OPEN"}
        rows = {treatment["boxes"][item["box"]]["account"]: -amount, treatment["input"]: vat, treatment["output"]: -vat, BANK_ACCOUNT: amount}
    item["rows"] = {a: kr(x) for a, x in rows.items()}
    item["basis"] = basis

    if "{" in item["description"]:
        why.append("the description is incomplete")
    if sum(rows.values()):
        if basis:
            why.append("the rows do not balance")
        return item | {"status": "OPEN"}
    if rows.get(BANK_ACCOUNT) != amount:
        why.append("the bank row differs from the statement")
        return item | {"status": "OPEN"}
    if "{" in item["description"]:
        return item | {"status": "OPEN"}
    if basis == "calculated VAT":
        why.append("new amount: VAT is calculated, compare with the receipt")
    # Amounts taken from the ledger, such as VAT payments, are right even when they are new
    if basis == "fixed" and not c["amount_date"] and not answer and unusual(entry, amount, when, history):
        why.append("unusual amount for this rule")
    if not has_vat and doc_vat and not answer:
        why.append("the document shows VAT, this rule has none")
    if rule == c["rule"] and c["classification"] == "likely" and not answer.get("rule"):
        why.append(c["note"] or "uncertain rule")
    # An answer to "what was this?" counts when the person has seen the booking and said if it is a habit
    if answer.get("rule") and rule != c["rule"] and (left := not_agreed(answer, item["rows"])):
        return item | {"status": "OPEN", "why": [left]}
    return item | {"status": "check" if why else "ready"}


def not_agreed(answer, rows):
    """What is left before an answer counts, or None. A permanent rule has to be in bank.toml, and then it is what
    match_bank.py suggests, so this is not asked."""
    booking = "  ".join(f"{a} {x}" for a, x in rows.items())
    if answer.get("next_time") == "once":
        return None
    if answer.get("next_time") == "rule":
        return f"the rule for next time is not in bank.toml yet, or gives something else than {answer['rule']}"
    if answer.get("next_time"):
        raise SystemExit(f"Answer for {answer['id']}: next_time is \"once\" or \"rule\"")
    return f"would be booked as {booking}. Is that right, and is it a one-off or the rule from now on?"


def read_answers(path, ids):
    if not path.exists():
        return {}
    with open(path, "rb") as f:
        answers = {a["id"]: a for a in tomllib.load(f).get("answer", [])}
    if stray := set(answers) - ids:
        raise SystemExit(f"{path.name}: no such transaction: {sorted(stray)}")
    return answers


def add_questions(path, items, answers):
    """Append questions that are not in the file yet."""
    new = [i for i in items if i["status"] in ("OPEN", "check") and i["id"] not in answers]
    if not new:
        return 0
    q = lambda s: json.dumps(s, ensure_ascii=False)  # valid as a TOML string
    with open(path, "a", encoding="utf-8") as f:
        if f.tell() == 0:
            f.write("# Your answers. Leave a field empty to keep what the review shows.\n"
                    "# rule: an id from rules.toml, or \"skip\". vat: the VAT to deduct, from the receipt.\n"
                    "# next_time: \"once\" for a one-off, \"rule\" when it is to be booked like this from now on\n"
                    "# Staff party (rule staff_party): party = { people = 2, vat12 = \"60.00\", vat25 = \"25.00\", tip = \"0.00\" }\n"
                    "# Purchase from abroad: box = \"21\", see reverse_charge in rules.toml\n"
                    "# For full control: rows = { \"5400\" = \"80.00\", \"2641\" = \"20.00\", \"1930\" = \"-100.00\" }\n")
        for i in new:
            f.write(f"\n# {i['status']}: {'; '.join(i['why'])}\n"
                    + (f"# document: {i['document']}: {i['document_text']}\n" if i["document"] else "")
                    + f"[[answer]]\nid = {q(i['id'])}\nrule = \"\"\nnext_time = \"\"\nvat = \"\"\ndescription = \"\"\n")
    return len(new)


def show(items):
    order = {"OPEN": 0, "check": 1, "ready": 2, "spiris": 3, "skipped": 4}
    for i in sorted(items, key=lambda i: (order[i["status"]], i["date"])):
        rows = "  ".join(f"{a} {x}" for a, x in i["rows"].items() if a != i.get("account", BANK_ACCOUNT))
        print(f"{i['status']:7} {i['date']}  {i['bank_text'][:24]:24} {i['amount']:>11}  "
              f"{(i['description'] or '-')[:34]:34} {rows}{'  [' + i['basis'] + ']' if i['basis'] else ''}")
        for a, x in i.get("lines", []):
            print(f"{'':20}  {a} {'debit ' if float(x) > 0 else 'credit'} {x.lstrip('-'):>12}")
        if i["why"]:
            print(f"{'':20}> {'; '.join(i['why'])}")
        if i["document"]:
            print(f"{'':20}> document: {i['document']}: {i['document_text'][:90]}")


def approval_code(items):
    return hashlib.sha256(json.dumps(items, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:6]


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("candidates", type=Path)
    p.add_argument("--ledger", type=Path, action="append", required=True, help="SIE export, can be repeated")
    p.add_argument("--tax-account", type=Path, help="tax account export (CSV) from Skatteverket")
    p.add_argument("--check", action="store_true", help="rebuild booked vouchers and compare")
    args = p.parse_args()

    entries = load_entries()
    with open(settings.path("rules.toml"), "rb") as f:
        placeholders = tomllib.load(f)["placeholders"] | settings.load()["placeholders"]
    with open(args.candidates, encoding="utf-8") as f:
        candidates = json.load(f)["candidates"]
    seen = Counter()
    for c in candidates:
        c["id"] = f"{c['date']} {c['bank_text']} {c['amount']:.2f}"
        seen[c["id"]] += 1
        if seen[c["id"]] > 1:
            c["id"] += f" #{seen[c['id']]}"
    vouchers = {v.id: v for f in args.ledger for v in read_sie(f)[0]}
    history = [(classify(v, list(entries.values())), v) for v in vouchers.values()]
    dates = sorted(date.fromisoformat(c["date"]) for c in candidates)
    quarters = sorted({quarter(d) for d in dates})
    period = quarters[0] if len(quarters) == 1 else f"{quarters[0]}-to-{quarters[-1]}"
    documents, unreadable = read_documents(folder("supplier_invoices"), dates[0], dates[-1])

    if args.check:
        return check(candidates, entries, history, documents, placeholders, vouchers)

    path = settings.INGEST / f"answers-{period}.toml"
    first, last = quarter_days(dates[0], dates[-1])
    tax_rows = read_tax_account(args.tax_account)[0] if args.tax_account else []
    tax_rows = [r for r in tax_rows if first <= r.date <= last]
    answers = read_answers(path, {c["id"] for c in candidates} | tax_ids(tax_rows))
    todo = [c for c in candidates if not c["booked"]]
    deposits = {(str(r.date), r.amount) for r in tax_rows if DEPOSIT.match(r.text)}
    for c in todo:  # an unknown payment that Skatteverket has received on the tax account
        if not c["rule"] and c["bank_text"].startswith("SKATTEVERKET") and (c["date"], round(-c["amount"] * 100)) in deposits:
            c.update(rule="tax_account_deposit", description=entries["tax_account_deposit"]["description"], classification="likely",
                     note="Received on the tax account, but it matches no known tax or VAT amount: what was it for?")
    items = [fill(c, entries, history, documents, answers.get(c["id"], {}), placeholders) for c in todo]
    items += tax_items(tax_rows, list(vouchers.values()), entries, answers)
    items += accrual_items(vouchers.values(), entries, first, last, placeholders["car"])
    code = approval_code(items)
    out = settings.OUT / f"proposal-{period}.json"
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"period": period, "items": items}, f, ensure_ascii=False, indent=2)
        f.write("\n")
    show(items)
    counts = Counter(i["status"] for i in items)
    print(f"\n{len(candidates)} bank transactions, {len(candidates) - len(todo)} already booked. {len(items)} to handle, "
          f"{len(items) - len(todo)} of them not on the bank: "
          + ", ".join(f"{n} {s}" for s, n in counts.items()))
    matched = {i["document"] for i in items}
    print(f"Documents: {len(documents)} read, " + ", ".join(
        [f"{len(unreadable)} unreadable"] + [f"{len(documents) - len({d.path.name for d in documents} & matched)} without a transaction"]))
    for d in documents:
        if d.path.name not in matched:
            print(f"  no transaction: {d.path.name}: {d.snippet()[:90]}")
    for u in unreadable:
        print(f"  unreadable (scan or photo?): {u.name}")
    if n := add_questions(path, items, answers):
        print(f"{n} questions added")
    print(f"Answers:  {settings.pretty(path)}\nProposal: {settings.pretty(out)}")
    print(f"To approve all of the above:\n  .venv/bin/python tools/ledger-candidate-to-si.py {settings.pretty(out)} "
          + " ".join(f"--ledger {settings.pretty(l)}" for l in args.ledger) + f" --approve {code}"
          + (" --leave-out-open" if counts["OPEN"] else ""))


def check(candidates, entries, history, documents, placeholders, vouchers):
    result = Counter()
    for c in (c for c in candidates if c["booked"]):
        i = fill(c, entries, history, documents, {}, placeholders)
        if i["status"] in ("OPEN", "spiris"):
            result[i["status"]] += 1
            continue
        booked = Counter()
        for b in c["booked"]:
            for a, x in vouchers[b["voucher"]].rows:
                booked[a] += x
        rows = {a: ore(x) for a, x in i["rows"].items()}
        same = rows == {a: x for a, x in booked.items() if x}
        close = not same and all(abs(booked[a] - rows.get(a, 0)) <= 100 for a in set(booked) | set(rows))
        kind = f"{i['status']}: " + ("same amounts" if same else "within 1 kr" if close else "DIFFERENT")
        result[kind] += 1
        if not same:
            print(f"{kind:22} {c['id']} [{i['basis']}] {c['booked'][0]['voucher']}")
        text = c["booked"][0]["description"]
        if i["description"] != text:
            result["(other wording)"] += 1
            print(f"{'other wording':22} {c['id']}: {i['description']!r}, booked {text!r}")
    print("\n" + ", ".join(f"{n} {k}" for k, n in sorted(result.items())))


if __name__ == "__main__":
    main()
