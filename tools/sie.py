"""Minimal SIE 4 reader. Amounts are integers in öre."""
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|\{[^}]*\}|\S+')


@dataclass
class Voucher:
    number: str
    date: date
    text: str
    rows: list = field(default_factory=list)  # (account, amount in öre)

    @property
    def id(self):
        return f"A{self.number}/{self.date.year}"

    def debit(self):
        return {a for a, x in self.rows if x > 0}

    def credit(self):
        return {a for a, x in self.rows if x < 0}


def _tokens(line):
    return [t[1:-1].replace('\\"', '"') if t[0] == '"' else t for t in TOKEN.findall(line)]


def _date(s):
    return date(int(s[:4]), int(s[4:6]), int(s[6:8]))


def read_sie(path):
    """Return (vouchers, opening balances {account: öre})."""
    vouchers, opening = [], {}
    with open(path, encoding="cp437") as f:
        for line in f:
            t = _tokens(line)
            if not t:
                continue
            if t[0] == "#VER":
                vouchers.append(Voucher(t[2], _date(t[3]), t[4]))
            elif t[0] == "#TRANS":
                vouchers[-1].rows.append((t[1], int(Decimal(t[3]) * 100)))
            elif t[0] == "#IB" and t[1] == "0":
                opening[t[2]] = int(Decimal(t[3]) * 100)
    return vouchers, opening
