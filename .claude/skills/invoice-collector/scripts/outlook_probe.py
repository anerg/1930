"""Read-only probe: list mail with PDF attachments. Downloads nothing.

Usage: outlook_probe.py [days]   (default 365)

Writes collector/probe.tsv (one row per PDF attachment) and prints a summary
grouped by sender.
"""
import collections
import datetime
import os
import sys

import requests

from graph_auth import GRAPH, STATE, get_token


def main():
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 365
    since = (datetime.datetime.now(datetime.timezone.utc)
             - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    s = requests.Session()
    s.headers["Authorization"] = "Bearer " + get_token()

    folders = {}
    url = GRAPH + "/me/mailFolders?$top=100&$select=id,displayName"
    while url:
        r = s.get(url, timeout=60)
        r.raise_for_status()
        j = r.json()
        for f in j["value"]:
            folders[f["id"]] = f["displayName"]
        url = j.get("@odata.nextLink")

    url = GRAPH + "/me/messages"
    params = {
        "$filter": "receivedDateTime ge %s and hasAttachments eq true" % since,
        "$orderby": "receivedDateTime desc",
        "$select": "id,subject,from,receivedDateTime,parentFolderId",
        "$expand": "attachments($select=name,contentType,size)",
        "$top": "50",
    }
    rows = []
    n_msgs = 0
    while url:
        r = s.get(url, params=params, timeout=120)
        params = None
        if r.status_code != 200:
            sys.exit("Graph error %s: %s" % (r.status_code, r.text[:500]))
        j = r.json()
        for m in j["value"]:
            n_msgs += 1
            sender = (m.get("from") or {}).get("emailAddress", {})
            for a in m.get("attachments", []):
                name = a.get("name") or ""
                if not (name.lower().endswith(".pdf")
                        or a.get("contentType") == "application/pdf"):
                    continue
                rows.append((
                    m["receivedDateTime"][:10],
                    folders.get(m.get("parentFolderId"), "?"),
                    sender.get("address", "?"),
                    sender.get("name", "?"),
                    (m.get("subject") or "").replace("\t", " "),
                    name.replace("\t", " "),
                    str(a.get("size", "")),
                ))
        url = j.get("@odata.nextLink")

    out = os.path.join(STATE, "probe.tsv")
    with open(out, "w") as f:
        f.write("date\tfolder\tsender\tsender_name\tsubject\tattachment\tsize\n")
        for row in rows:
            f.write("\t".join(row) + "\n")

    print("Messages with attachments since %s: %d" % (since[:10], n_msgs))
    print("PDF attachments: %d  -> %s" % (len(rows), out))
    by = collections.defaultdict(list)
    for row in rows:
        by[(row[2], row[1])].append(row)
    print("\ncount  sender  [folder]  first..last  | example attachment | example subject")
    for (sender, folder), rs in sorted(by.items(), key=lambda kv: -len(kv[1])):
        print("%4d  %s  [%s]  %s..%s | %s | %s" % (
            len(rs), sender, folder, rs[-1][0], rs[0][0], rs[0][5][:50], rs[0][4][:60]))


if __name__ == "__main__":
    main()
