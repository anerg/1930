"""Finds the settings and the private files.

Everything about a company is in its private folder. location.toml says where that is, unless the
environment variable BOOKKEEPING_HOME does. In it are
settings.toml, rules.toml, accounts.toml, bank.toml, senders.json, suppliers.json, and the folders
ingest/, out/ and collector/. A settings file that is not there is read from examples/ in the repo.
"""
import os
import re
import shutil
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"


def _private_folder():
    with open(ROOT / "location.toml", "rb") as f:
        where = os.environ.get("BOOKKEEPING_HOME") or tomllib.load(f)["private"]
    return (ROOT / Path(where).expanduser()).resolve()  # a relative path counts from the repo


HOME = _private_folder()
INGEST, OUT, COLLECTOR = HOME / "ingest", HOME / "out", HOME / "collector"
_warned = set()


def path(name):
    """The settings file called `name`: the private one, or else the example."""
    if (HOME / name).exists():
        return HOME / name
    if name not in _warned:
        _warned.add(name)
        print(f"NOTE: {pretty(HOME / name)} does not exist, using the example in the repo", file=sys.stderr)
    return EXAMPLES / name


def need_own_folder():
    """Stop before anything real is written among the examples, which are part of the repo."""
    if HOME == EXAMPLES:
        raise SystemExit("location.toml still points to the examples, which are part of the repo. Make a folder of your own first:\n"
                         "  mkdir -p ~/Documents/bookkeeping && cp -n examples/* ~/Documents/bookkeeping/\n"
                         "Then set  private = \"~/Documents/bookkeeping\"  in location.toml, and fill in settings.toml there.")


def private(name):
    """The private settings file, to write in. It starts as a copy of the example."""
    need_own_folder()
    if not (HOME / name).exists():
        HOME.mkdir(parents=True, exist_ok=True)
        shutil.copy(EXAMPLES / name, HOME / name)
    return HOME / name


def examples_used():
    return [p.name for p in sorted(EXAMPLES.iterdir()) if p.suffix in (".toml", ".json") and not (HOME / p.name).exists()]


def make_folders():
    need_own_folder()
    for f in (INGEST, OUT, COLLECTOR / "inbox"):
        f.mkdir(parents=True, exist_ok=True)


def pretty(p):
    """A path to show: with ~ for the home folder, and relative inside the repo."""
    p = Path(p)
    if p.is_relative_to(ROOT):
        return str(p.relative_to(ROOT))
    return f"~/{p.relative_to(Path.home())}" if p.is_relative_to(Path.home()) else str(p)


def toml(name):
    with open(path(name), "rb") as f:
        return tomllib.load(f)


def load():
    return toml("settings.toml")


def has_mailbox():
    """False without [outlook], or with the zeros from the example."""
    return bool(load().get("outlook", {}).get("tenant_id", "").strip("0-"))


def folder(name):
    """The folder called `name` under [paths] in settings.toml. It must exist."""
    need_own_folder()
    paths = load()["paths"]
    found = Path(paths["basedir"]).expanduser() / Path(paths[name]).expanduser()
    if not found.is_dir():
        raise SystemExit(f"Folder not found: {found}\nCheck basedir and {name} in {pretty(path('settings.toml'))}")
    return found


def fill_pattern(pattern):
    """A regex from bank.toml or suppliers.json with {bankgiro} filled in."""
    return pattern.replace("{bankgiro}", re.escape(load()["company"]["bankgiro"]))
