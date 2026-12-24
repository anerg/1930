#!/usr/bin/env python3
"""Show a SIE file as a compact table, one line per voucher, with totals per account.

    python tools/show_si.py out/import-2026-Q4.si
    python tools/show_si.py out/import-2026-Q4.si --ledger ingest/2026.se   # and balances before and after

Only reads. The balances are only right if the file is not in the ledger yet.
"""
import argparse
import sys
import tomllib
from collections import defaultdict
from pathlib import Path

import settings
from sie import read_sie


def kr(x):
    whole, dec = divmod(abs(x), 100)
    return f"{'-' if x < 0 else ''}{whole:,}".replace(",", " ") + f",{dec:02}"


def cut(s, n):
    return s if len(s) <= n else s[:n - 1] + "…"


def table(head, rows, right=()):
    """Print rows under a heading, each column as wide as its contents."""
    width = [max(len(r[i]) for r in [head, *rows]) for i in range(len(head))]
    line = lambda r: "  ".join(c.rjust(w) if i in right else c.ljust(w) for i, (c, w) in enumerate(zip(r, width))).rstrip()
    bold, plain = ("\033[1m", "\033[0m") if sys.stdout.isatty() else ("", "")
    print(bold + line(head) + plain)
    print("  ".join("─" * w for w in width))
    for r in rows:
        print(line(r))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("file", type=Path)
    p.add_argument("--ledger", type=Path, help="SIE export for the year, to show balances before and after")
    a = p.parse_args()
    vouchers, _ = read_sie(a.file)
    if not vouchers:
        raise SystemExit("No vouchers in the file")
    with open(settings.path("accounts.toml"), "rb") as f:
        names = {k: v["name"] for k, v in tomllib.load(f).items()}

    vouchers.sort(key=lambda v: v.date)
    years = {v.date.year for v in vouchers}
    side = lambda v, sign: "  ".join(f"{acc} {kr(abs(x))}" for acc, x in v.rows if x * sign > 0)
    table(["#", "Date", "Text", "Debit", "Credit"],
          [[str(n), str(v.date) if len(years) > 1 else f"{v.date:%m-%d}", cut(v.text, 34), side(v, 1), side(v, -1)]
           for n, v in enumerate(vouchers, 1)], right=(0,))

    debit, credit = defaultdict(int), defaultdict(int)
    for v in vouchers:
        for acc, x in v.rows:
            (debit if x > 0 else credit)[acc] += abs(x)
    head, before = ["Account", "Name", "Debit", "Credit", "Net"], None
    if a.ledger:
        booked, opening = read_sie(a.ledger)
        if {v.date.year for v in booked} != years:
            raise SystemExit("The ledger is for another year")
        before = defaultdict(int, opening)
        for v in booked:
            for acc, x in v.rows:
                before[acc] += x
        head += ["Before", "After"]
    rows = []
    for acc in sorted(debit.keys() | credit.keys()):
        net = debit[acc] - credit[acc]
        rows.append([acc, cut(names.get(acc, "?"), 38), *(kr(x) if x else "" for x in (debit[acc], credit[acc])), kr(net)]
                    + ([kr(before[acc]), kr(before[acc] + net)] if a.ledger else []))
    print()
    table(head, rows, right=range(2, len(head)))

    off = [v for v in vouchers if sum(x for _, x in v.rows)]
    print(f"\n{len(vouchers)} vouchers, {vouchers[0].date} to {vouchers[-1].date}, turnover {kr(sum(debit.values()))}. "
          + ("All balance." if not off else "DO NOT BALANCE: " + ", ".join(f"{v.date} {v.text}" for v in off)))
    if off:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
