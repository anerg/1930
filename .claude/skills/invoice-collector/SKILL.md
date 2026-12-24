---
name: invoice-collector
description: Collect the company's supplier invoices (leverantörsfakturor) from Outlook mail and Downloads and file them into lev-fakturor/<year>/, where tools/prepare.py finds them. Use when the user asks to fetch, collect, download or file supplier invoices, or to check which invoices are missing.
---

# Invoice collector

Deterministic scripts do the work; only use judgment for PDFs the scripts report as UNMATCHED.

Run everything from the root of the repo with its Python: `.venv/bin/python .claude/skills/invoice-collector/scripts/<script>`. Set up `.venv` as in the README. `senders.json`, `suppliers.json` and `collector/` (inbox and log) are in the private folder that `location.toml` points to, never in the repo.

The archive folder is `supplier_invoices` under `basedir` in `settings.toml`. It is the only place invoices are kept: never copy them into the repo.

## Normal run

1. `scripts/outlook_fetch.py [days]` — downloads PDFs and photos from allowlisted senders (`senders.json`) into `collector/inbox/`, and prints a mail to PDF when the mail itself is the receipt. Other mails that look like a receipt are only listed. Read-only on the mailbox. Default 365 days; safe to re-run (ledger in `collector/outlook_ledger.tsv`).
2. `scripts/file_invoices.py` — dry run: shows where each staged PDF would go.
3. `scripts/file_invoices.py --apply` — moves them to `lev-fakturor/<year>/<invoice date>_<supplier>_<invoice number>.pdf`. Duplicates (by checksum) are skipped; non-invoices go to `collector/not-invoice/`.

4. Show the user the list of mails to decide, and pass on their answers: `outlook_fetch.py --take N` (this one), `--skip N` (not for the books), `--always N` or `--never N` (that sender from now on). Never decide for them.
   A mail that only says an invoice exists, or confirms an order, is no invoice. Use `--announces SUPPLIER WHERE N`: from then on `tools/flow.py` checks that the invoice itself is in the archive or Downloads, and otherwise suggests fetching it with Claude in Chrome.
5. For a photo or a one-off receipt left in `collector/inbox/`: read it, then `file_invoices.py --file NAME --as DATE SUPPLIER NUMBER`. Set aside what is no receipt, such as a mail that only says an invoice is ready, with `--not-ours NAME`.

Report to the user: what was filed, what was a duplicate, and every UNMATCHED file.

## Other sources

- Downloads: `scripts/file_invoices.py --source ~/Downloads --since DATE` reads every PDF there, whatever it is called. FILE means a rule knows the supplier, LOOKS LIKE that it is an invoice or receipt to the company from a supplier without a rule. Ask the user, then add `--apply` (it copies, originals stay), file one by hand with `--file NAME --as DATE SUPPLIER NUMBER`, or `--not-ours NAME` so it is not asked about again. `tools/flow.py` does this search in its first step.
- Supplier web portals: with the user logged in in Chrome, download only the invoices they ask for, then file them with `--source`. OpenAI: chatgpt.com > Settings > Billing. LinkedIn: linkedin.com/manage/purchases-payments/transactions. Microsoft: admin.microsoft.com > Billing > Bills & payments (should come by mail from January 2027).
- Otherwise: Prefer getting the supplier to email the PDF (Microsoft 365 is already set to attach invoice PDFs), then add the sender to `senders.json`.

## When something is UNMATCHED

- Read the PDF text: `scripts/pdftext.py <file>`.
- If it is a supplier invoice to the company, add a rule to `suppliers.json` (format documented at the top of that file) and re-run the dry run. Do not rename or file by hand; fix the rule so the next one works.
- If a new sender should be fetched, add it to `senders.json`. `scripts/outlook_probe.py [days]` lists all senders of PDF attachments without downloading.
- If unsure whether a document belongs to the company, ask the user.

## Facts

- Forwards from the user's own private address are company invoices and are always included (sender is on the allowlist; the real supplier is read from the PDF).
- The company's own outgoing invoices (Faktura/Kreditfaktura NN) are ignored here; they live in `fakturor/<customer folder>/` under `basedir`.
- Sign-in: Microsoft Graph, delegated `Mail.Read`, app `invoice-fetch` in the company's tenant (`[outlook]` in `settings.toml`). Token is in the macOS Keychain. If a script prints `SIGN-IN NEEDED`, run it in the background, relay the URL and code to the user, and wait.
