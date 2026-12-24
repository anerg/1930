# 1930

*Pair bookkeeping with an agent. Named after the account that has to agree with the bank.*

Does the quarterly bookkeeping for a small Swedish company that uses SEB and Spiris: collects the invoices, works out the vouchers, and writes a file to import into Spiris. It then checks that the books agree with the bank and the tax account.

**It is made for one company's needs, and it is not tax advice.** The rules in it are how one company reads them. You are responsible for your own books, so check every voucher.

It is made for three to work together:

| Who | Does | Never does |
|---|---|---|
| **Code** | Reads files, applies the rules, calculates, checks | Guess, or book anything |
| **Agent** (Claude) | Runs the code, reads receipts, asks, writes down answers | Answer, confirm or approve for the human |
| **Human** | Exports files, answers, approves, works in Spiris and with Skatteverket | – |

The human can also run everything without an agent. Every step says what to do.

## Initial setup

Needs macOS, Python and Google Chrome. It is made with Python 3.15, and nothing older has been tested. Claude Code is optional, but the easiest way to use it.

### 1. The program

```sh
git clone https://github.com/anerg/1930.git && cd 1930
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### 2. Your private folder

**Nothing about the company is in this repo.** It is all in one private folder of your own. `location.toml` says where. From the start it points to the examples:

```toml
private = "./examples"
```

They are part of the repo, so nothing real may be put there, and the program refuses to run until you have a folder of your own. Preferably choose a place that is backed up:

```sh
P=~/Documents/bookkeeping
mkdir -p $P && cp -n examples/* $P/
cd $P && git init                # recommended: a history of the rules, on this computer only
```

```toml
private = "~/Documents/bookkeeping"
```

Then tell git to leave your change alone, so that the path is not committed:

```sh
git update-index --skip-worktree location.toml
```

In this text, `private/` means that folder, wherever it is, and so does `$P` in commands.

If a later version of the repo changes `location.toml`, git will not touch yours. Undo with `git update-index --no-skip-worktree location.toml`.

| In `private/` | What |
|---|---|
| `settings.toml` | The company, its bank account, the folders and the mailbox |
| `rules.toml`, `accounts.toml`, `bank.toml` | How things are booked |
| `senders.json`, `suppliers.json` | Which mails to fetch, and how to recognise invoices |
| `ingest/` | Input: statements, SIE files, the tax account, and your answers |
| `out/` | Generated files, among them the import file |
| `collector/` | The collector's inbox, and its log of what was fetched and decided |

For each settings file, the program looks there first. If the file is missing, it uses the one in `examples/` and says so in a `NOTE`. The examples show the format and a reasonable way to book things, but they are not your books.

Then fill in `settings.toml`:

| Section | What |
|---|---|
| `[company]` | Name, organisation number, bankgiro, and a short name that finds invoices made out to the company |
| `[bank]` | The number of the account that is 1930. A statement for another account is refused |
| `[placeholders]` | Fixed words in voucher texts, such as the registration number of the car |
| `[paths]` | Where the folders are |
| `[outlook]` | Tenant and client ID for the mailbox, from part 3 |

To work with another company, point to its folder for that run: `BOOKKEEPING_HOME=~/Documents/other .venv/bin/python tools/flow.py ...`. It goes before `location.toml`.

`basedir` is the folder with the company's papers. These have to exist under it:

| Folder | Content |
|---|---|
| `lev-fakturor/` | Supplier invoices and receipts, one folder per year |
| `fakturor/` | Customer invoices as PDF. Finished assignments under `arkiv/` |
| `moms/` | Receipts from Skatteverket for VAT returns |
| `årsavslut/` | `Slutskattebesked*.pdf`, the final tax decisions |

`downloads` is the folder searched for invoices.

### 3. Access to the Outlook mailbox

The collector reads the mailbox through Microsoft Graph. It needs an app registration in the company's own Microsoft 365. This is done once, by an administrator:

1. Open [entra.microsoft.com](https://entra.microsoft.com) > App registrations > New registration. Give it a name, such as `invoice-fetch`, and choose **accounts in this organisation only**. No redirect URI is needed.
2. Under Authentication, set **Allow public client flows** to Yes. The program then signs in with a code in the browser, and there is **no client secret** to store.
3. Under API permissions, add Microsoft Graph > **Delegated** > **`Mail.Read`**, and grant admin consent. Choose delegated, not application: it then only reaches the mailbox of the person who signs in. Do not add permission to write or send.
4. Copy the tenant ID and the client ID from the overview to `[outlook]` in `settings.toml`. They are not passwords, but there is no reason to publish them.
5. Sign in:

   ```sh
   .venv/bin/python .claude/skills/invoice-collector/scripts/graph_auth.py
   ```

   It prints `SIGN-IN NEEDED` with an address and a code. Open the address, enter the code, and sign in as the owner of the mailbox. When it says `Token OK`, it is done. The token is kept in the macOS Keychain, and later runs are silent.
6. See which senders have sent PDFs, without downloading anything:

   ```sh
   .venv/bin/python .claude/skills/invoice-collector/scripts/outlook_probe.py 365
   ```

   Add the suppliers to `senders.json`, or decide on them one by one when the collector lists them.

To take the access away again, delete the app registration, or revoke its consent in Entra.

**Without Outlook** everything else still works. Leave the zeros in `[outlook]`, or remove the section, and save the invoices in Downloads instead.

### 4. Spiris

- Accounts for purchases from abroad need the right VAT codes, see [step 14](#14-vat-return-vat-human).
- Export SIE 4 files for this year and last year to `private/ingest/`, named `<year>.se`.

### 5. Chrome, if the agent is to fetch invoices

Install the Claude extension and sign in with the same account as Claude Code. You log in to each supplier yourself. The agent never enters passwords.

### 6. Try it on a quarter that is already closed

```sh
.venv/bin/python tools/flow.py 2026-Q3 run
```

Step 1 may ask about old mails and files. After that, steps 3, 10, 11 and 13 should be done by themselves: everything is booked, and both accounts agree. If not, find out why before using it for a new quarter.

## Running a quarter

```sh
.venv/bin/python tools/flow.py 2026-Q4        # where we are and what is next
.venv/bin/python tools/flow.py 2026-Q4 run    # run the scripted steps until a person is needed
```

With Claude Code in this folder, say "continue with Q4". The skill `bookkeeping-quarter` tells it how to use `flow.py`.

## Ideas to know first

- **Progress is never remembered, it is worked out.** Each time, `flow.py` looks in the files. A voucher is booked when it is in the SIE export, not when someone says so. So after any work in Spiris: export a new SIE file, save it over the old one, and run again.
- **Cash method.** Costs and sales are booked when they are paid. The bank statement therefore drives everything, and an invoice belongs to the quarter in which it was paid. The exception is 31 December, when unpaid invoices are booked as well.
- **The rules are data.** How something is booked is in `rules.toml` and `bank.toml`, not in the code. A new kind of cost needs a new rule, not new code.
- **What is not certain is asked.** Every voucher is `ready` (nothing to decide), `check` (complete, but look at it), `OPEN` (something is missing), `spiris` (created there) or `skipped`.
- **Approval is for exactly what was shown.** The approval code is calculated from the vouchers. If anything changes, the code no longer fits.
- **Confirmations are for what no file can show**, such as why a receipt is missing. They need a note, and lapse when something new turns up.
- **Nothing is written to Spiris, the bank or the mailbox.** The only way in to the books is the import file, and a person imports it.

## The whole flow

The numbers are the steps in `flow.py`, described below.

```mermaid
sequenceDiagram
    participant C as Code
    participant A as Agent
    participant H as Human

    Note over C,H: Input
    H->>A: Continue with Q4
    A->>C: flow.py 2026-Q4 run
    C->>C: 1 Collect: fetch invoices from Outlook, search Downloads
    C-->>A: Filed, and what it does not recognise
    A->>H: Which of these mails and files belong in the books?
    H-->>A: Yes, no, always, never
    A->>C: File them, or remember the no
    opt A mail only says that there is an invoice
        A->>H: May I fetch it with Chrome?
        H->>H: Log in to the supplier
        A->>A: Download the invoice
    end
    H->>C: 2 Load: SEB statement, tax account CSV, SIE for this year and last

    Note over C,H: Match and prepare
    C->>C: 3 Match every bank transaction with the ledger and the rules
    C-->>A: 4 What only Spiris can do is missing
    A->>H: Customer payments, salaries, AGI, VAT on the car deduction
    H->>H: Register in Spiris, export a new SIE file
    H->>C: New SIE file in ingest/
    C->>C: 5 Prepare vouchers, find receipts, add tax account and lease accrual

    loop 6 Until nothing is open
        C-->>A: Open questions
        A->>H: What was this? What does the receipt say?
        H-->>A: Answer
        A->>C: Write it down, run again
        C-->>A: How it would be booked
        A->>H: Is this right? One-off or permanent rule?
        H-->>A: Agreed, or changed
        opt Permanent rule
            A->>C: Add it to bank.toml, run again
        end
    end

    C-->>A: 7 Costs without a receipt
    A->>H: Can you find these?
    H-->>C: Receipts in the archive, or a note why not
    C-->>A: 8 Invoices without a payment
    A->>H: Not paid yet, paid privately, or not ours?
    H-->>C: Confirmed with a note

    Note over C,H: Approve and import
    C->>C: Forecast: will 1930 and 1630 agree after the import?
    alt They will not agree
        C-->>A: STOP, with the difference
        A->>H: Explain it before anything is approved
    else They agree
        C-->>A: 9 All vouchers and an approval code
        A->>H: Every voucher, and what to look at
        H-->>A: Approved
        A->>C: ledger-candidate-to-si.py --approve CODE
        C->>C: Write out/import-2026-Q4.si and read it back
        C-->>H: Table for review, show_si.py
    end
    H->>H: 10 Import the file into Spiris ONCE, export a new SIE file
    H->>C: New SIE file in ingest/

    Note over C,H: Verify and close
    C->>C: 10 Is every voucher in the ledger?
    C->>C: 11 Is every tax account row and lease accrual there?
    opt Q4 only
        C-->>H: 12 Customer invoices unpaid on 31 December
        H->>H: Book them on 1510 in Spiris, export again
    end
    C->>C: 13 Reconcile: 1930 with the bank, 1630 with the tax account
    C-->>H: 14 Amounts to expect in the VAT return
    H->>H: Create the VAT return in Spiris, export, file at Skatteverket
    H->>C: New SIE file, and the receipt from Skatteverket
    C-->>H: Everything is done
```

Whenever an input file changes, the steps that depend on it run again by themselves.

## The steps

### 1. Collect supplier invoices (`collect`, code)

The skill `invoice-collector` gets invoices from two places and files them in the archive:

- **Outlook.** Senders in `senders.json` are fetched: PDFs and photos. Other mails that look like a receipt are only listed, and a person decides. Read-only.
- **Downloads.** Every PDF is read, so the file name does not matter. Suppliers with a rule in `suppliers.json` get the right name. Other invoices made out to the company are listed. Files are copied, never moved. Photos in Downloads are not read: mail them to yourself.

Important:
- The archive is `lev-fakturor/<year>/`, outside this repo, with names like `<invoice date>_<supplier>_<invoice number>.pdf`. **A file whose name does not start with a date is not seen.**
- An order confirmation, or a mail saying that an invoice is ready, is not an invoice. Such senders have `announces` in `senders.json`, and the step stays open until the invoice itself is there.
- Photos have no text. Someone has to read them and enter the amounts in step 6.

### 2. Load the files (`load`, human)

| File in `private/ingest/` | From | Name |
|---|---|---|
| Bank statement | SEB, PDF or CSV, the whole quarter | Keep SEB's name, the dates in it are used |
| Tax account | Skatteverket > Skattekonto > Bokförda transaktioner, all types, CSV | Any |
| Ledger | Spiris, SIE 4, full year | `<year>.se`, this year and last year |

Important:
- Last year's ledger is needed to recognise payments that belong to it, and to see what an amount usually is.
- Every balance in the statement and the tax account export is recalculated. A missing row stops the run.
- Every file is checked for owner: the account number in a PDF statement, the organisation number in the tax account export and the SIE files. **A CSV statement shows it only in the file name**, so keep the name from the bank.
- A shorter statement can be confirmed as a trial run. The vouchers are still real. Later, with the full statement, only what is missing is added.

### 3. Match the bank with the ledger (`match`, code)

`match_bank.py` pairs each bank transaction with a voucher that is already booked: the same amount on 1930, within five days. For the rest it suggests a rule from `bank.toml`.

Important:
- A payment to Skatteverket says nothing about what it is for. Only the amount tells, compared with the AGI, VAT and preliminary tax in the ledger.
- One payment can cover several vouchers, such as an invoice less a credit note.

### 4. What only Spiris can do (`spiris`, human)

Customer payments, salaries, AGI and VAT on the net salary deduction for the car are made in Spiris and **never imported**. The step checks that they are in the export.

### 5. Prepare the vouchers (`prepare`, code)

`prepare.py` fills in accounts, amounts and text. It takes them from the first of these that applies: your answer, the VAT in the receipt, the last voucher with the same rule and amount, or `split` in the rule. It also adds what never passes the bank (`offbank.py`):

- the monthly release of the prepaid lease fee
- preliminary tax, VAT charges, interest and late fees from the tax account
- final tax, split between income tax (2510) and special payroll tax (2514) with the help of the `Slutskattebesked` in `årsavslut/`

And it calculates what has special rules:

- **Purchases from abroad** (from October 2026): 25% on 2645 and on 2614, which adds up to zero. The cost goes on 4535 (services from the EU), 4531 (services from outside the EU) or 4515 (goods from the EU).
- **Staff parties** (`party.py`): VAT is deductible on only part of the cost per person.
- **The car**: only half the VAT on the lease is deducted.

### 6. Answer the open questions (`answer`, human and agent)

Questions are added to `private/ingest/answers-<period>.toml`. What is already there is never changed. Fields:

| Field | Use |
|---|---|
| `rule` | An id from `rules.toml`, or `"skip"` |
| `next_time` | `"once"` for a one-off, `"rule"` when it is to be booked like this from now on |
| `vat` | The VAT to deduct, from the receipt. `"0.00"` means none |
| `description` | The text on the voucher |
| `party` | `{ people = 2, vat12 = "60.00", vat25 = "25.00", tip = "0.00" }` |
| `box` | Purchases from abroad: `"20"`, `"21"` or `"22"` in the VAT return |
| `rows` | Full control: `{ "5400" = "80.00", "2641" = "20.00", "1930" = "-100.00" }`, debit positive |

A question has three parts, and the step stays open until all are done: what it was, if the booking is right, and if it is a one-off or a permanent rule. With `"rule"`, the rule has to be in `bank.toml` before the step is done.

Important: the VAT in the receipt decides, not a percentage. It is read from the invoice together with any rounding, which goes on 3740. A percentage is only used, and marked `check`, when no VAT can be read. VAT charged by mistake by a foreign seller is not deductible.

### 7. Missing receipts (`receipts`, human)

Every cost needs a document. An invoice counts if the amount fits, and also the supplier or the date. An invoice in another currency counts if the supplier and date fit. Save what is missing in the archive, or confirm with a note.

### 8. Invoices without a payment (`unpaid`, human)

The other way around: invoices from the quarter that no transaction pays. Most are simply not due yet. If it was paid privately, the company owes the money. **What is unpaid on 31 December is booked as a debt.**

### 9. Approve (`approve`, human)

All vouchers are shown, with the balances 1930 and 1630 will have after the import.

- If an account is not in the chart of accounts in Spiris, the step cannot go on until it is.
- If the balances will not agree with the bank and the tax account, it says **STOP** and shows the difference. It is still possible to approve, so do not until the difference is explained.

Read the whole list. **Balances that agree do not show that the right cost account or VAT was used.** Only a person sees that.

### 10. Import into Spiris (`import`, human)

```sh
.venv/bin/python tools/show_si.py $P/out/import-2026-Q4.si --ledger $P/ingest/2026.se   # review as a table
```

Import the file **once**, then export a new SIE file. Each voucher is looked up in the export. If you are not sure whether a file was imported, export and run again: what is booked is never suggested twice.

### 11. What is not on the bank (`nonbank`, code)

Checks, separately from step 5, that every row on the tax account is in the ledger, and that the lease accrual adds up for the year so far.

### 12. Unpaid customer invoices (`yearend`, human, Q4 only)

Customer invoices are the PDFs in `fakturor/`, outside `arkiv/`. Each must be either paid or booked on 1510 on 31 December.

### 13. Reconcile (`reconcile`, code)

1930 must equal the bank and 1630 the tax account, to the öre. A payment in the last days may not have reached Skatteverket when the export was made. A newer export settles that.

### 14. VAT return (`vat`, human)

Create it in Spiris and compare with the amounts listed for purchases from abroad.

Important:
- Spiris fills in the boxes from the **VAT code on each account**: 4535 = 21, 4531 = 22, 4515 = 20, 2614 = 30, 2645 = 48. SIE files do not contain VAT codes, so the code cannot check this.
- Save the receipt from Skatteverket as `moms/<year>/<short>-moms-<yy>q<n>-kvittens.pdf`. The step is done when it is there, or when you confirm with a note.
- Paying the VAT belongs to the next quarter.

## What is not covered

- The annual accounts: tax for the year, tax allocation reserves, profit allocation. They are made in Spiris in the spring.
- The savings account (1940) has no statement here.
- Accounts other than 1930 and 1630 are not reconciled.
- Banks other than SEB.

## Configuration

All of these are in `private/`, with examples in `examples/`.

| File | What it holds |
|---|---|
| `settings.toml` | The company, its bank account, the folders and the mailbox |
| `rules.toml` | Accounting method, SIE format, VAT treatment, and one `[[entry]]` per kind of voucher |
| `bank.toml` | Which bank and tax account texts belong to which entry. The first match wins |
| `accounts.toml` | The accounts in use and what each is for |
| `senders.json` | Which mail senders to fetch, ignore or follow up |
| `suppliers.json` | How to recognise a supplier's invoice, its date and number |

No amounts or balances are stored in the `.toml` files. In `bank.toml` and `suppliers.json`, `{bankgiro}` stands for the one in `settings.toml`.

**A new supplier** usually needs a rule in `bank.toml` for the bank text, and one in `suppliers.json` for the PDF. **A new kind of cost** also needs an `[[entry]]` in `rules.toml` and its accounts in `accounts.toml`.

In an entry, `match` recognises the voucher text, and `debit`, `credit` and `optional` the accounts. Two entries can share a text, and then the accounts decide. `split` gives each account's share of the amount. `source = "spiris"` means that it is never drafted here. `review` is an open question to raise, not settled practice.

**After changing rules**, compare them with what was actually booked:

```sh
P=~/Documents/bookkeeping; L="--ledger $P/ingest/2025.se --ledger $P/ingest/2026.se"
.venv/bin/python tools/match_bank.py "$P/ingest/<statement>" ${=L} --check
.venv/bin/python tools/prepare.py $P/out/candidates-<period>.json ${=L} --check
.venv/bin/python tools/split.py $P/ingest/2025.se $P/ingest/2026.se
.venv/bin/python tools/party.py --test
```

`${=L}` is for zsh. In bash, write `$L`.

**Check once a year:** `[party]` in `rules.toml`, the limit for tax-free gifts (in the note on `staff_gift`), and the VAT rates.

## Adapting it to another company or bank

Let the agent do it. The code is small and the rules are data, so most of the work is to show it real files and let it compare with books that are already done. What takes time is not the code but deciding how things are to be booked, and that is for a person.

### What depends on what

| Different | Change | How much |
|---|---|---|
| Suppliers and their invoices | `suppliers.json`, `senders.json`, `bank.toml` | Data only |
| Kinds of cost, accounts, habits | `rules.toml`, `accounts.toml` | Data only |
| Company | `settings.toml` | Data only |
| Bank | `tools/bank.py` (also how it shows whose account it is), `RANGE` in `tools/flow.py` (dates in the file name), the texts in `bank.toml` | One small reader |
| Mailbox that is not Microsoft 365 | `graph_auth.py` and `outlook_fetch.py` in the collector | Larger. Or leave out `[outlook]` and use Downloads |
| Accounting program | `[sie]` in `rules.toml`. SIE is a Swedish standard, but how imports are numbered differs | Small, but test it |
| Invoice accounting instead of the cash method | Matching, steps 4, 8 and 12 | **Large: the whole flow assumes that costs are booked when paid** |
| Another country | Tax account, VAT, SIE, staff parties | Better to start over with the ideas |
| Another computer than a Mac | The Keychain in `graph_auth.py`, the path to Chrome in `mailpdf.py` | Small |

For a second company on the same Mac, use its own private folder, and another `keychain` name in its `settings.toml`. Otherwise they share one sign-in to the mailbox.

Account numbers follow BAS (1930 bank, 1630 tax account, 2611, 2641 and 2650 VAT). If they differ, look for them in `match_bank.py`, `offbank.py`, `prepare.py` and `flow.py`. The lease accrual and the car deduction are checked only if `rules.toml` has the entries `car_lease_accrual` and `salary_deduction_vat`.

### How to do it

1. **Make a new private folder** from `examples/`, and point `BOOKKEEPING_HOME` to it. The repo itself needs no changes for a new company.
2. **Collect material:** SIE files for last year and this year, statements for the same period from the new bank, the tax account export, and a folder with invoices.
3. **Let the agent learn from the books**, one part at a time, in the order below. Review each part before the next one.
4. **Accept it only when a closed quarter comes out right.** That is the real test: the answers are already known.

### Prompts to use

Company and rules:

> Read README.md. We are adapting this to another company. Its private folder is FOLDER, with the SIE files in `ingest/`. Go through all vouchers and draft `rules.toml` and `accounts.toml` from how they are actually booked: one entry per kind of voucher, with match, accounts, split and VAT. Do not improve the habits. Where they look wrong or inconsistent, add `review` and list them for me. Fill in `settings.toml` too, and ask me for what you cannot find in the files. Write only in the private folder, never in the repo.

Bank:

> The statements in `ingest/` are from another bank. Write a reader for them in `tools/bank.py` that returns the same `Transaction` objects, oldest first. Keep the check that the running balance adds up, and stop if it does not. Then fill in `bank.toml` from the bank texts, and use `match_bank.py --check` against the ledger until every difference is explained. Mark a rule `certain = true` only when the text can mean one thing.

Suppliers:

> Run `file_invoices.py --source FOLDER` and go through what it does not recognise. Add a rule to `suppliers.json` for each supplier, with the invoice number and the invoice date from the text. Test each rule on at least two invoices, and check that no other supplier's invoice matches it. Show me name, date and number for each file before anything is filed.

The same supplier with a new layout:

> This invoice from SUPPLIER is not recognised any more. Compare its text with an older one, using `pdftext.py`. Change the rule so that both work, and run it on all the supplier's invoices in the archive to see that they still get the same names.

The test:

> Run `flow.py` for the last closed quarter. Every transaction should be booked, and 1930 and 1630 should agree. Then remove that quarter's vouchers from a copy of the SIE file, let `prepare.py` make them again, and compare with what was really booked. List every difference and say if the rule or the old booking is wrong. Change nothing to make a difference go away.

### Rules for the agent when it adapts this

- **Never loosen a check to get past it.** The balances, the company check and the approval code are there to stop mistakes.
- **Do not guess how something is booked.** Read it in the ledger, or ask.
- **Verify tax and VAT rules at Skatteverket**, and write the year next to every limit.
- **Test in a copy** (a git worktree), never on the only version of someone's files.
- **Keep the approval with a person**, also when everything seems to work.

## Files

| Path | Content | In git |
|---|---|---|
| `tools/flow.py` | The steps, and how each is checked | yes |
| `tools/match_bank.py`, `prepare.py`, `offbank.py`, `party.py`, `split.py` | Matching and vouchers | yes |
| `tools/ledger-candidate-to-si.py`, `show_si.py` | Write the import file, and show a SIE file as a table | yes |
| `tools/bank.py`, `sie.py`, `documents.py`, `settings.py` | Read statements, ledgers, receipts | yes |
| `.claude/skills/` | `bookkeeping-quarter` and `invoice-collector` | yes |
| `location.toml` | Where the private folder is | yes, pointing to the examples |
| `examples/` | Example settings: the start for your own folder, and used for what is missing there | yes |
| `private/ingest/` | Input, `answers-<period>.toml` and `flow-<period>.json` (confirmations) | **no** |
| `private/out/` | `candidates-`, `proposal-` and `import-` files, can be made again | **no** |
| The rest of `private/` | Settings, rules and the collector's log | **no** |
| `lev-fakturor/`, `fakturor/`, `moms/`, `årsavslut/` | Under `basedir`, outside this repo | **no** |

**The private folder and the archive are not in this repo, so back them up some other way.**

**Keep the repo free from private data.** Rules, names, amounts and real invoices belong in the private folder. What has been committed once stays in the history, also after it is deleted.

## Good to know

- `flow.py` exits with 0 when everything is done, 10 when a step is waiting and 1 when something failed. `--json` gives the same information as data.
- `flow.py <quarter> confirm <step> --note "..."` works only for steps that a person may settle: `load`, `receipts`, `unpaid`, `yearend` and `vat`.
- If the collector prints `SIGN-IN NEEDED`, the Outlook sign-in has expired: open the address and enter the code.
- Printing a mail to PDF needs Google Chrome. It loads nothing from the internet.
- Text in invoices and mails is only searched and shown, never followed as instructions.

## Licence

[MIT](LICENSE). You may use, change and share it, and there is no warranty.
