#!/usr/bin/env python3
"""Deductible VAT on food and drink at a staff party (personalfest). Limits: [party] in rules.toml.

    python tools/party.py --total 1758 --people 3 --vat12 108 --vat25 150
    python tools/party.py --test

Copy the VAT amounts per rate from the receipt: 12% is food and alcohol-free drinks, 25% is
alcohol, 6% is take-away food. --tip is a tip included in the total. The rest is not deductible.

Above 300 kr excl. VAT per person there are two methods, and the higher result is used:
    proportional  300 kr per person, divided between food and alcohol as on the receipt
    flat          a fixed sum per person, only when there is both food and alcohol
Room hire, music and so on have their own limit and are not handled here.
"""
import argparse
from decimal import ROUND_HALF_UP, Decimal

import settings

RATES = {"vat6": Decimal("0.06"), "vat12": Decimal("0.12"), "vat25": Decimal("0.25")}


def load_limits():
    return settings.toml("rules.toml")["party"]


def party_vat(total, people, vat, tip=0, limits=None):
    """Return (deductible VAT, method). Amounts in öre; vat is {"vat12": öre, ...} from the receipt."""
    limits = limits or load_limits()
    vat = {k: x for k, x in vat.items() if x}
    if not isinstance(people, int) or people < 1:
        raise ValueError("people must be a whole number, at least 1")
    if set(vat) - set(RATES) or min([tip, *vat.values()]) < 0:
        raise ValueError("use vat6, vat12, vat25 and tip, with no negative amounts")
    net = {k: x / RATES[k] for k, x in vat.items()}
    if abs(sum(net.values()) + sum(vat.values()) + tip - total) > 100:
        raise ValueError(f"VAT and tip give a total of {(sum(net.values()) + sum(vat.values()) + tip) / 100:.2f}, "
                         f"not {total / 100:.2f}: check the receipt")
    if set(vat) == {"vat25"}:
        raise ValueError("only 25% VAT: food should have 12%, so check the receipt")
    base, cost = limits["vat_base"] * 100 * people, sum(net.values())
    if cost <= base:
        return sum(vat.values()), "all VAT, below the limit"
    exact = sum(base * n / cost * RATES[k] for k, n in net.items())
    best = int(exact.quantize(Decimal(1), ROUND_HALF_UP)), "proportional"
    flat = (limits["flat_food6"] if "vat6" in vat else limits["flat"]) * 100 * people
    if "vat25" in vat and sum(vat.values()) >= flat > best[0]:
        best = flat, "flat"
    return best


def test():
    limits = {"vat_base": 300, "flat": 46, "flat_food6": 33}
    for args, expected in [
        ((175800, 3, {"vat12": 10800, "vat25": 15000}), (15480, "proportional")),  # Skatteverket's example
        ((112000, 2, {"vat12": 12000}), (7200, "proportional")),       # food only: 36 kr each
        ((56000, 2, {"vat12": 6000}), (6000, "all VAT, below the limit")),
        ((237000, 2, {"vat12": 24000, "vat25": 2600}), (9200, "flat")),  # little alcohol: 46 kr each
        ((122000, 2, {"vat12": 12000}, 10000), (7200, "proportional")),  # with a tip
    ]:
        got = party_vat(*args, limits=limits)
        assert got == expected, (args, got, expected)
    for args in [(175800, 3, {"vat12": 10800}), (175800, 0, {"vat12": 10800, "vat25": 15000}), (12500, 1, {"vat25": 2500})]:
        try:
            party_vat(*args, limits=limits)
        except ValueError:
            continue
        raise AssertionError(f"should have been refused: {args}")
    print("ok")


def main():
    kr = lambda s: int((Decimal(s.replace(",", ".")) * 100).quantize(Decimal(1), ROUND_HALF_UP))
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--test", action="store_true", help="check the calculation against known examples")
    p.add_argument("--total", type=kr, help="amount paid, incl. VAT and tip")
    p.add_argument("--people", type=int)
    for k in RATES:
        p.add_argument(f"--{k}", type=kr, default=0)
    p.add_argument("--tip", type=kr, default=0)
    a = p.parse_args()
    if a.test:
        return test()
    if a.total is None or a.people is None:
        p.error("--total and --people are needed")
    try:
        vat, method = party_vat(a.total, a.people, {k: getattr(a, k) for k in RATES}, a.tip)
    except ValueError as e:
        raise SystemExit(str(e))
    print(f"2641 {vat / 100:.2f}   7632 {(a.total - vat) / 100:.2f}   ({method})")


if __name__ == "__main__":
    main()
