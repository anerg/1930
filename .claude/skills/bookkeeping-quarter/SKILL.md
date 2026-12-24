---
name: bookkeeping-quarter
description: Do the company's bookkeeping for a quarter, step by step with the user, from supplier invoices to the VAT return. Use when the user wants to start, continue or check the bookkeeping, the books, a quarter (Q1-Q4) or the VAT return (moms).
---

# Bookkeeping for a quarter

`tools/flow.py` knows the steps and checks them. Run it from the root of the repo:

1. `.venv/bin/python tools/flow.py <year>-Q<n> run` runs the scripted steps and stops at the first one that needs a person.
2. Do what it says under NEXT. "Agent" is you, "You" is the user. Tell the user in plain words what is needed.
3. When the user has done their part, run it again. It looks for the result in the files. If the step is still open, show what is missing.

## Rules

- Only the user can confirm, approve or answer. Use `confirm`, and the approval command, only after they have said yes to exactly what was shown. Write the note in their words.
- Before an approval, show every voucher, not a summary of them.
- Never guess what a purchase was, or a VAT amount. Ask, or read it in the document.
- Input, answers, rules and settings are in the private folder that `location.toml` points to. Never copy anything from there into the repo.
- Never edit files in its `ingest/` other than the answers file. The SIE exports and statements are the user's.
- When a rule is missing or wrong, change it in the private folder, and commit it there. The files in `examples/` are only examples.
- An `.si` file is imported into Spiris once. If unsure whether it was, get a new SIE export and run again.
- A step that seems wrong is a bug in `flow.py` or a rule in `rules.toml`: say so, do not work around it.
