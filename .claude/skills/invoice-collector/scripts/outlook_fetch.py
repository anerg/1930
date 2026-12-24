"""Fetch invoices and receipts from the mailbox into collector/inbox/.

    outlook_fetch.py [days] [--dry-run]     (default 365 days)
    outlook_fetch.py --take N [N ...]       fetch mails from the review list
    outlook_fetch.py --skip N [N ...]       not for the books
    outlook_fetch.py --always N | --never N the same, for everything from that sender from now on
    outlook_fetch.py --announces SUPPLIER WHERE N
                                            the mail says there is an invoice, to be fetched from WHERE

Senders in senders.json are fetched: PDFs and photos, and for those marked "mail" the mail itself
when it looks like a receipt and has nothing attached. Other mails that look like a receipt or invoice are only listed, in
collector/review.tsv, for a person to decide. Mails that only announce an invoice ("announces" in
senders.json) are listed there too, and tools/flow.py checks that the invoice itself has arrived.

Read-only on the mailbox. Safe to run again: what is fetched or decided is remembered.
"""
import argparse
import base64
import csv
import datetime
import hashlib
import json
import os
import re
import sys

import requests

from graph_auth import GRAPH, STATE, get_token, settings
from mailpdf import mail_to_pdf

INBOX = os.path.join(STATE, "inbox")
LEDGER = os.path.join(STATE, "outlook_ledger.tsv")
REVIEW = os.path.join(STATE, "review.tsv")
FIELDS = ["n", "decision", "date", "sender", "subject", "attachments", "message_id", "supplier"]
WORDS = re.compile(r"kvitto|kvittens|receipt|invoice|faktura|orderbekräftelse|order confirmation", re.I)
ORDER = re.compile(r"\b(order|köp|beställning|betalning|payment|purchase)\b", re.I)  # only with something attached
REPLY = re.compile(r"^\s*(re|sv|aw)\s*:", re.I)
IMAGE_MIN = 100_000  # smaller pictures are logos and signatures; phones mark real photos as inline too


def load_senders():
    with open(settings.path("senders.json")) as f:
        return json.load(f)["senders"]


def sender_rule(address, senders):
    a = address.lower()
    for s in senders:
        m = s["match"].lower()
        if (m.startswith("*") and a.endswith(m[1:])) \
                or (m.endswith("*") and a.startswith(m[:-1])) or a == m:
            return s
    return None


def supplier_for(address, senders):
    return (sender_rule(address, senders) or {}).get("supplier")


def safe(name):
    return re.sub(r"[^A-Za-z0-9._åäöÅÄÖ-]+", "_", name).strip("_")


def wanted(a):
    """PDFs, and pictures large enough to be a photo of a receipt."""
    name, kind = (a.get("name") or "").lower(), a.get("contentType") or ""
    if name.endswith(".pdf") or kind == "application/pdf":
        return True
    return (kind.startswith("image/") or name.endswith((".jpg", ".jpeg", ".png", ".heic"))) and a["size"] >= IMAGE_MIN


def read_review():
    if not os.path.exists(REVIEW):
        return []
    with open(REVIEW, newline="") as f:
        return list(csv.DictReader(f, delimiter="\t"))


def write_review(rows):
    with open(REVIEW, "w", newline="") as f:
        w = csv.DictWriter(f, FIELDS, restval="", delimiter="\t", lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


class Mailbox:
    def __init__(self, dry=False):
        self.dry, self.new, self.skipped = dry, 0, 0
        self.s = requests.Session()
        self.s.headers["Authorization"] = "Bearer " + get_token()
        os.makedirs(INBOX, exist_ok=True)
        self.ids, self.sums = set(), set()
        if os.path.exists(LEDGER):
            with open(LEDGER) as f:
                for line in f.read().splitlines()[1:]:
                    p = line.split("\t")
                    self.ids.add(p[0])
                    self.sums.add(p[1])
        else:
            with open(LEDGER, "w") as f:
                f.write("attachment_id\tsha256\tdate\tsender\tsubject\tfile\n")

    def get(self, url, **params):
        r = self.s.get(url if url.startswith("http") else GRAPH + url, params=params or None, timeout=120)
        if r.status_code != 200:
            sys.exit("Graph error %s: %s" % (r.status_code, r.text[:500]))
        return r

    def messages(self, **params):
        j = self.get("/me/messages", **{
            "$select": "id,internetMessageId,subject,from,receivedDateTime,isDraft",
            "$expand": "attachments($select=id,name,contentType,size)", "$top": "50", **params}).json()
        while True:
            yield from j["value"]
            if not j.get("@odata.nextLink"):
                return
            j = self.get(j["@odata.nextLink"]).json()

    def store(self, key, name, m, make):
        """Keep one file, unless it is known. `make` returns the bytes."""
        if key in self.ids:
            self.skipped += 1
            return
        if self.dry:
            print("would fetch", name)
            self.new += 1
            return
        data = make()
        digest = hashlib.sha256(data).hexdigest()
        if digest in self.sums:
            self.skipped += 1
            name = "(duplicate content)"
        else:
            if os.path.exists(os.path.join(INBOX, name)):
                stem, ext = os.path.splitext(name)
                name = "%s_%s%s" % (stem, digest[:6], ext)
            with open(os.path.join(INBOX, name), "wb") as f:
                f.write(data)
            self.new += 1
            print("fetched", name)
        self.ids.add(key)
        self.sums.add(digest)
        with open(LEDGER, "a") as f:
            f.write("\t".join([key, digest, m["receivedDateTime"][:10], address(m),
                               re.sub(r"\s", " ", m["subject"] or ""), name]) + "\n")

    def fetch(self, m, supplier, with_body):
        date = m["receivedDateTime"][:10]
        content = lambda a: self.get("/me/messages/%s/attachments/%s/$value" % (m["id"], a["id"])).content
        for a in filter(wanted, m["attachments"]):
            name = safe(a.get("name") or "attachment.pdf")
            if a.get("contentType") == "application/pdf" and not name.lower().endswith(".pdf"):
                name += ".pdf"
            self.store(a["id"], "%s_%s_%s" % (date, supplier, name), m, lambda a=a: content(a))
        if with_body:
            self.store(m["internetMessageId"] + "#mail", "%s_%s_mail_%s.pdf" % (date, supplier, safe(m["subject"] or "")[:60]),
                       m, lambda: self.mail_pdf(m))

    def mail_pdf(self, m):
        full = self.get("/me/messages/" + m["id"], **{"$select": "subject,from,receivedDateTime,body"}).json()
        inline = {}
        if "cid:" in full["body"]["content"]:
            for a in self.get("/me/messages/%s/attachments" % m["id"]).json()["value"]:
                if a.get("contentId") and a.get("contentBytes") and a["contentType"].startswith("image/"):
                    inline[a["contentId"]] = (a["contentType"], base64.b64decode(a["contentBytes"]))
        path = os.path.join(INBOX, ".mail.pdf")
        mail_to_pdf(full, inline, path)
        with open(path, "rb") as f:
            data = f.read()
        os.remove(path)
        return data


def address(m):
    return (m.get("from") or {}).get("emailAddress", {}).get("address", "")


def scan(days, dry):
    box, senders = Mailbox(dry), load_senders()
    me = box.get("/me", **{"$select": "mail,userPrincipalName"}).json()
    own = {(me.get("mail") or "").lower(), (me.get("userPrincipalName") or "").lower()}
    since = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)
    review = read_review()
    listed = {r["message_id"] for r in review}
    for m in box.messages(**{"$filter": "receivedDateTime ge " + since.strftime("%Y-%m-%dT%H:%M:%SZ"),
                             "$orderby": "receivedDateTime desc"}):
        a, subject = address(m), m["subject"] or ""
        files = [x for x in m["attachments"] if wanted(x)]
        rule = sender_rule(a, senders)
        if m.get("isDraft") or a.lower() in own or a.startswith("/O=") or (rule or {}).get("ignore"):
            continue  # own mail, and senders the person has said no to
        looks = WORDS.search(subject) or (files and ORDER.search(subject)) or any(WORDS.search(x.get("name") or "") for x in files)
        announced = rule and rule.get("announces") and looks and not (rule.get("supplier") and files)
        if rule and rule.get("supplier"):
            box.fetch(m, rule["supplier"], with_body=bool(rule.get("mail") and looks and not files))
        if (announced or not rule and looks and not (REPLY.match(subject) and not files)) and m["internetMessageId"] not in listed:
            review.append({"n": str(max([int(r["n"]) for r in review], default=0) + 1),
                           "decision": "announced" if announced else "", "supplier": rule["announces"] if announced else "",
                           "date": m["receivedDateTime"][:10], "sender": a, "subject": re.sub(r"\s", " ", subject),
                           "attachments": ", ".join(re.sub(r"\s", " ", x.get("name") or "?") for x in files),
                           "message_id": m["internetMessageId"]})
    if not dry:
        write_review(review)
    print("%s: %d new, %d already had" % ("DRY RUN" if dry else "Done", box.new, box.skipped))
    show([r for r in review if not r["decision"]])


def show(rows):
    if rows:
        print("\nTo decide, not fetched (--take, --skip, --always or --never):")
    for r in sorted(rows, key=lambda r: r["date"], reverse=True):
        print("%4s  %s  %-38s %s%s" % (r["n"], r["date"], r["sender"][:38], r["subject"][:70],
                                       "  [%s]" % r["attachments"] if r["attachments"] else ""))


def announce(supplier, where, n):
    review = read_review()
    row = next((r for r in review if r["n"] == n), None) or sys.exit("Not in the review list: " + n)
    add_sender({"match": row["sender"], "announces": supplier, "where": where})
    for r in review:
        if r["sender"] == row["sender"] and not r["decision"]:
            r.update(decision="announced", supplier=supplier)
    write_review(review)
    show([r for r in review if not r["decision"]])


def add_sender(entry):
    with open(settings.private("senders.json")) as f:
        text = f.read()
    if sender_rule(entry["match"], json.loads(text)["senders"]):
        return
    end = text.rindex("\n  ]")
    text = text[:end] + ",\n    " + json.dumps(entry, ensure_ascii=False) + text[end:]
    json.loads(text)
    with open(settings.private("senders.json"), "w") as f:
        f.write(text)


def decide(take, skip, always, never):
    review = read_review()
    by_n = {r["n"]: r for r in review}
    if unknown := [n for n in take + skip + always + never if n not in by_n]:
        sys.exit("Not in the review list: " + ", ".join(unknown))
    box = Mailbox() if take or always else None
    for n in take + always:
        r = by_n[n]
        found = list(box.messages(**{"$filter": "internetMessageId eq '%s'" % r["message_id"].replace("'", "''")}))
        if not found:
            sys.exit("%s is no longer in the mailbox: %s" % (n, r["subject"]))
        name = r["sender"].split("@")[-1].split(".")[-2] if "." in r["sender"].split("@")[-1] else "mail"
        box.fetch(found[0], safe(name), with_body=True)
        r["decision"] = "take"
    for n in skip + never:
        by_n[n]["decision"] = "skip"
    if always or never:
        for n in always + never:
            sender = by_n[n]["sender"]
            add_sender({"match": sender, "supplier": safe(sender.split("@")[-1].split(".")[-2]),
                     **({} if by_n[n]["attachments"] else {"mail": True})} if n in always \
                else {"match": sender, "ignore": True})
        # Settle what is already listed from a sender that is now ignored
        gone = {by_n[n]["sender"] for n in never}
        for r in review:
            if r["sender"] in gone and not r["decision"]:
                r["decision"] = "skip"
    write_review(review)
    show([r for r in review if not r["decision"]])


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("days", nargs="?", type=int, default=365)
    p.add_argument("--dry-run", action="store_true")
    for k in ("take", "skip", "always", "never"):
        p.add_argument("--" + k, nargs="+", default=[], metavar="N")
    p.add_argument("--announces", nargs=3, metavar=("SUPPLIER", "WHERE", "N"))
    a = p.parse_args()
    if a.announces:
        announce(*a.announces)
    elif a.take or a.skip or a.always or a.never:
        decide(a.take, a.skip, a.always, a.never)
    else:
        scan(a.days, a.dry_run)


if __name__ == "__main__":
    main()
