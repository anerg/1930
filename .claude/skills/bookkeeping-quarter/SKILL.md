---
name: bookkeeping-quarter
description: Do the company's bookkeeping for a quarter, step by step with the user, from supplier invoices to the VAT return. Use when the user wants to start, continue or check the bookkeeping, the books, a quarter (Q1-Q4) or the VAT return (moms).
---

# Bookkeeping for a quarter

`tools/flow.py` knows the steps and checks them. Run it from the root of the repo:

1. `.venv/bin/python tools/flow.py <year>-Q<n> run` runs the scripted steps and stops at the first one that needs a person.
2. Do what it says under NEXT. "Agent" is you, "You" is the user. Tell the user in plain words what is needed.
3. When the user has done their part, run it again. It looks for the result in the files. If the step is still open, show what is missing.

## Step 6, the open questions

For each question, in this order. Several can be asked at once, but no part may be left out:

1. **What was it?** Suggest an answer if the document or an earlier quarter shows it, and say what the suggestion is based on.
2. **How it is booked.** Write the answer, run again, and show the accounts and amounts that the program gives, not your own. Let the user agree or change it.
3. **One-off or permanent rule?** Always ask. Recommend a rule only when the bank text can mean one thing and it will come back: not for payment providers such as Klarna, Billie or Riverty, where the text hides the seller. For a rule, show the text you want to add to `bank.toml` before adding it, set `certain = false` if it should still be looked at each time, and commit it in the private folder.

Write `next_time` only after the user has agreed to the booking.

## Rules

- Only the user can confirm, approve or answer. Use `confirm`, and the approval command, only after they have said yes to exactly what was shown. Write the note in their words.
- Before an approval, show every voucher, not a summary of them.
- Never guess what a purchase was, or a VAT amount. Ask, or read it in the document.
- Input, answers, rules and settings are in the private folder that `location.toml` points to. Never copy anything from there into the repo.
- Never edit files in its `ingest/` other than the answers file. The SIE exports and statements are the user's.
- When a rule is missing or wrong, change it in the private folder, and commit it there. The files in `examples/` are only examples.
- An `.si` file is imported into Spiris once. If unsure whether it was, get a new SIE export and run again.
- A step that seems wrong is a bug in `flow.py` or a rule in `rules.toml`: say so, do not work around it.
