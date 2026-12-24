#!/usr/bin/env python3
"""Write an approved proposal as a SIE file for import into Spiris.

    python tools/ledger-candidate-to-si.py out/proposal-<period>.json --ledger ingest/2026.se --approve CODE

CODE is printed by prepare.py and only fits the proposal that was shown. Use a fresh SIE
export as --ledger: anything already booked stops the build, so nothing is imported twice.
"""
import argparse
import json
import tomllib
from datetime import date
from pathlib import Path

import settings
from match_bank import BANK_ACCOUNT, BOOKED_DAYS, days
from prepare import approval_code, kr, ore
from sie import read_sie


def quote(s):
    return '"' + str(s).replace('"', '\\"') + '"'


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("proposal", type=Path)
    p.add_argument("--ledger", type=Path, action="append", required=True, help="fresh SIE export")
    p.add_argument("--approve", required=True, metavar="CODE")
    p.add_argument("--leave-out-open", action="store_true", help="build without the open ones")
    args = p.parse_args()

    with open(args.proposal, encoding="utf-8") as f:
        proposal = json.load(f)
    with open(settings.path("rules.toml"), "rb") as f:
        rules = tomllib.load(f)
    with open(settings.path("accounts.toml"), "rb") as f:
        accounts = tomllib.load(f)
    items, errors = proposal["items"], []
    if approval_code(items) != args.approve:
        raise SystemExit("The code does not fit this proposal. Run prepare.py again and review it.")
    still_open = [i for i in items if i["status"] == "OPEN"]
    if still_open and not args.leave_out_open:
        errors += [f"open question: {i['id']}" for i in still_open]
    build = sorted((i for i in items if i["status"] in ("ready", "check")), key=lambda i: i["date"])
    if not build:
        raise SystemExit("Nothing to import")

    vouchers = [v for f in args.ledger for v in read_sie(f)[0]]
    years = {i["date"][:4] for i in build}
    if len(years) != 1:
        errors.append(f"more than one fiscal year: {sorted(years)}")
    if not years <= {str(v.date.year) for v in vouchers}:
        errors.append("the ledger does not cover the same year")
    # Compare counts, so that two equal payments close together are not mistaken for one
    for i in build:
        rows, when = {a: ore(x) for a, x in i["rows"].items()}, date.fromisoformat(i["date"])
        if sum(rows.values()):
            errors.append(f"does not balance: {i['id']}")
        account = i.get("account", BANK_ACCOUNT)  # vouchers that never pass the bank name their own
        if rows.get(account) != ore(i["amount"]):
            errors.append(f"the row on {account} differs from its source: {i['id']}")
        # "lines" are the same rows spelled out, when an account needs more than one
        total = {}
        for a, x in i.get("lines", i["rows"].items()):
            total[a] = total.get(a, 0) + ore(x)
        if {a: x for a, x in total.items() if x} != {a: x for a, x in rows.items() if x}:
            errors.append(f"lines and rows differ: {i['id']}")
        if unknown := set(rows) - set(accounts):
            errors.append(f"account not in accounts.toml {sorted(unknown)}: {i['id']}")
        for v in vouchers:
            if (v.text == i["description"] and days(v.date, when) <= BOOKED_DAYS
                    and sum(x for a, x in v.rows if a == account) == rows.get(account)):
                errors.append(f"already booked as {v.id}: {i['id']}")
    if errors:
        raise SystemExit("Not written:\n  " + "\n  ".join(errors))

    company, books, sie, year = settings.load()["company"], rules["books"], rules["sie"], years.pop()
    values = {
        "FLAGGA": sie["flagga"], "PROGRAM": '"bookkeeping" 1.0', "FORMAT": sie["format_code"],
        "GEN": f"{date.today():%Y%m%d}", "SIETYP": sie["sietyp"], "ORGNR": company["org_number"],
        "FNAMN": quote(company["name"]), "RAR": f"0 {year}0101 {year}1231",
        "KPTYP": books["chart"], "VALUTA": books["currency"],
    }
    lines = [f"#{k} {values[k]}" for k in sie["header"]]
    for i in build:
        lines += ["", f"#VER {quote(sie['import_voucher_series'])} {quote(sie['import_voucher_number'])} "
                      f"{i['date'].replace('-', '')} {quote(i['description'])}", "{"]
        lines += [f"#TRANS {a} {{}} {x}" for a, x in i.get("lines", i["rows"].items())] + ["}"]
    out = settings.OUT / f"import-{proposal['period']}{sie['import_file']}"
    with open(out, "w", encoding=sie["encoding"], newline="") as f:
        f.write("\r\n".join(lines) + "\r\n")

    written = read_sie(out)[0]  # read it back: what counts is what Spiris will see
    assert len(written) == len(build) and not any(sum(x for _, x in v.rows) for v in written)
    print(f"{len(build)} vouchers, {kr(sum(ore(i['rows'].get(BANK_ACCOUNT, 0)) for i in build))} on {BANK_ACCOUNT}")
    for v in written:
        print(f"  {v.date}  {v.text}")
    for status, text in (("spiris", "Register in Spiris"), ("OPEN", "Left out, still open"), ("skipped", "Skipped")):
        for i in items:
            if i["status"] == status:
                print(f"{text}: {i['id']}")
    print(f"Written to {settings.pretty(out)}")


if __name__ == "__main__":
    main()
