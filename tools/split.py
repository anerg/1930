#!/usr/bin/env python3
"""Divide an amount over accounts, using `split` in rules.toml. Amounts are in öre.

    python tools/split.py ingest/2025.se ingest/2026.se

Run directly, it compares the splits with what was actually booked.
"""
import sys
import tomllib
from decimal import ROUND_HALF_UP, Decimal

import settings



def load_entries():
    """Entries by id. Fractions are read as Decimal, so 0.1 is exactly 0.1."""
    with open(settings.path("rules.toml"), "rb") as f:
        entries = {e["id"]: e for e in tomllib.load(f, parse_float=Decimal)["entry"]}
    for e in entries.values():
        if "split" in e:
            if sum(e["split"].values()) != 0:
                raise SystemExit(f"rules.toml: split in {e['id']} does not add up to zero")
            if extra := set(e["split"]) - set(e["debit"]) - set(e["credit"]):
                raise SystemExit(f"rules.toml: split in {e['id']} uses other accounts: {extra}")
    return entries


def split(entry, amount):
    """{account: öre}, debit positive. The first account takes the rounding remainder.

    Returns None if the entry has no split.
    """
    if "split" not in entry:
        return None
    first, *rest = entry["split"]
    rows = {a: int((Decimal(entry["split"][a]) * abs(amount)).quantize(Decimal(1), ROUND_HALF_UP)) for a in rest}
    return {first: -sum(rows.values()), **rows}


def check(paths):
    from collections import Counter, defaultdict

    from match_bank import classify
    from sie import read_sie

    entries = load_entries()
    result = defaultdict(Counter)
    for v in (v for p in paths for v in read_sie(p)[0]):
        entry = entries.get(classify(v, list(entries.values())))
        if not entry:
            print(f"no rule: {v.id} {v.text}")
            continue
        booked = Counter()
        for a, x in v.rows:
            booked[a] += x
        # The amount is what the -1 or 1 account got: normally the bank account
        base = next((a for a, s in entry.get("split", {}).items() if abs(s) == 1), None)
        if base is None:
            result[entry["id"]]["not tested" if "split" in entry else "no split"] += 1
            continue
        rows = split(entry, booked[base])
        if (rows[base] > 0) != (booked[base] > 0):  # a correction, booked the other way round
            rows = {a: -x for a, x in rows.items()}
        off = max(abs(booked[a] - rows.get(a, 0)) for a in (set(booked) | set(rows)) - {"3740"})
        kind = "exact" if off == 0 else "within 1 kr" if off <= 100 else "differs"
        result[entry["id"]][kind] += 1
        if kind == "differs":
            print(f"differs: {v.id} {v.text}: " + ", ".join(
                f"{a} booked {booked[a] / 100:.2f} split {rows.get(a, 0) / 100:.2f}"
                for a in sorted(set(booked) | set(rows)) if booked[a] != rows.get(a, 0)))
    print()
    for k, c in result.items():
        print(f"{k:28} " + ", ".join(f"{n} {x}" for x, n in c.most_common()))
    print("\nTotal: " + ", ".join(f"{n} {k}" for k, n in sum(result.values(), Counter()).most_common()))


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    check(sys.argv[1:])
