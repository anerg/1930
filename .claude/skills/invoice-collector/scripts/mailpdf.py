"""Print a mail to PDF with Chrome. Nothing is loaded from the internet and no script in the mail runs."""
import base64
import html
import os
import re
import subprocess
import tempfile

CHROME = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
          "/Applications/Google Chrome Beta.app/Contents/MacOS/Google Chrome Beta")


def mail_to_pdf(message, inline, path):
    """Write the mail to `path`. `inline` is {content id: (type, bytes)} for pictures in the text."""
    chrome = next((c for c in CHROME if os.path.exists(c)), None)
    if not chrome:
        raise SystemExit("Google Chrome is needed to print a mail to PDF")
    body = message["body"]["content"]
    if message["body"]["contentType"] == "text":
        body = "<pre style='white-space:pre-wrap'>%s</pre>" % html.escape(body)
    body = re.sub(r"(?is)<script\b.*?</script>|<meta\b[^>]*>|<base\b[^>]*>", "", body)
    for cid, (kind, data) in inline.items():
        body = body.replace("cid:" + cid, "data:%s;base64,%s" % (kind, base64.b64encode(data).decode()))
    sender = message["from"]["emailAddress"]
    head = "".join("<div><b>%s:</b> %s</div>" % (k, html.escape(v)) for k, v in (
        ("Från", "%s <%s>" % (sender.get("name", ""), sender["address"])),
        ("Datum", message["receivedDateTime"].replace("T", " ").replace("Z", " UTC")),
        ("Ämne", message["subject"] or "")))
    policy = "default-src 'none'; img-src data:; style-src 'unsafe-inline'"
    page = ('<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="%s">'
            '<div style="font:12px sans-serif;border-bottom:1px solid;padding-bottom:8px;margin-bottom:12px">%s</div>%s'
            % (policy, head, body))
    with tempfile.TemporaryDirectory() as tmp:
        source = os.path.join(tmp, "mail.html")
        with open(source, "w", encoding="utf-8") as f:
            f.write(page)
        subprocess.run([chrome, "--headless", "--disable-gpu", "--no-first-run", "--user-data-dir=" + os.path.join(tmp, "profile"),
                        "--host-resolver-rules=MAP * ~NOTFOUND", "--no-pdf-header-footer", "--print-to-pdf=" + path, "file://" + source],
                       check=True, timeout=60, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not os.path.exists(path):
        raise SystemExit("Chrome did not write the PDF")
