# Freight Hold Assistant - "Why is my container held?"

**Capstone 2 - Selat Bestari Logistics (fictional), Port Klang.** Author: `Wan Nurshafiqah Nabila binti Wan Masri`

An AI-assisted tool on top of a display-only legacy job system. It explains **why a sea-freight
shipment (import or export) is held, delayed or charged demurrage & detention**, with a timeline,
evidence and a D&D split by cause and party. It answers from the company's **current procedures and
closed cases** with page-level citations. Customer **Telegram** messages become tickets with a
**drafted reply that a person approves**. Personal data is masked before anything is stored,
indexed or sent to a model.

> Demo video (3 min): **`<drag the .mp4 into this README on GitHub; it becomes a playable video here>`**

## What it does

| | |
|---|---|
| Shipment answers | Most likely cause, open/resolved, responsible party (POL-01 v2), timeline, evidence ids pointing to the e-mail / tracker row / document / SE16 field; "not enough evidence" and conflict notes when true |
| D&D | Days over free time, amount per container with tier breakdown (TAR-01 v3), split by cause and party (POL-01 s.2), check against billed lines; **all arithmetic in code** |
| Documents | Text PDFs, scans with OCR (4-way rotation), 13 bundles split, document-to-job linking, mismatch check (consignee/exporter, weight >1%, packages, quantity) |
| Procedures & cases | Meaning-based search (local embeddings + keyword fusion), current versions only, citations "SOP-IMP-07 v3 s.4.2, p.2" with links that open the PDF at that page, cases shown as history and flagged BAD_PRACTICE/INCOMPLETE, "No matching procedure or case." |
| Tickets | Telegram -> ticket (exactly once) -> draft with sources **or** manual hand-over with a reason -> approve / edit / reject -> sent once. Approver, time and edit diff recorded |
| Roles | Operations executive, Supervisor, Admin, enforced on the server |
| Notifications | Pending count + pop-up after sign-in and while working; e-mail reminder after `REVIEW_REMINDER_MINUTES`, once per ticket, survives restarts, link only |
| Staff chatbot | Read-only: procedures/cases with citations, ticket status within your role, quick shipment summary |
| Privacy | Local privacy gateway (text, OCR, images, messages), encrypted token vault, staff-only re-identification, leak test = 0 leaks |

## Results (details in [docs/EVALUATION.md](docs/EVALUATION.md))

Cause 67/68 on held-out jobs (17/17 hard, 7/7 "not enough evidence"); D&D 58/58 jobs equal to billed and
39/39 carrier invoices; RAG hit@3 82% vs 73% keyword, 0 superseded; message routing 20/20; leak test 0 leaks
in 3,831 texts; 31/31 role/approval/reminder checks; 300 messages in 6 s with no loss or duplicates.

## How to run

Requirements: Python 3.11+, Tesseract OCR and Poppler (for scans), the course folder `Capstone2_student`.

```bash
git clone https://github.com/ShafiqahNabila/capstone2-freight-hold-assistant && cd capstone2-freight-hold-assistant
pip install -r requirements.txt
#  Windows: install Tesseract (UB Mannheim build) and Poppler, add both to PATH
python scripts/make_keys.py                 # creates .env with fresh secrets (never commit .env)
#  edit .env: DATA_DIR=<path to Capstone2_student>, TELEGRAM_BOT_TOKEN=..., DEMO_PASSWORD=..., LLM_* (optional)
python -m fha.ingest.build                  # clean + link + OCR + mask -> var/app.db  (first run ~10 min for OCR)
python -m fha.rag.index                     # procedures + closed cases index
python -m scripts.seed_users                # ops.aina, ops.ben, sup.chandra, admin.dev
```

Start the course system (`system_start.bat` -> simulator on http://localhost:8082), then in two terminals:

```bash
python -m fha.web.app        # staff app  http://127.0.0.1:5000
python -m fha.worker.run     # Telegram poller, 2 agent workers, sender, reminders
```

As **admin.dev**: *Telegram links* -> verify & link the customer chats. As **ops.aina**: open *Pending review*.
Send messages as a customer at http://localhost:8082; reminder e-mails appear there too (SMTP 127.0.0.1:1026).
For the demo set `REVIEW_REMINDER_MINUTES=1`.

**Real Telegram bot:** create a bot with @BotFather, set `TELEGRAM_API_BASE=https://api.telegram.org`
and `TELEGRAM_BOT_TOKEN=<token>` in `.env`, restart the worker, message the bot from your account, and link
your chat id (shown on the ticket) to a customer as admin. Use made-up data only.

**Model:** default `LLM_PROVIDER=none` (templates, no data leaves the PC). For OpenAI set
`LLM_PROVIDER=openai_compatible`, `LLM_API_KEY`, `LLM_MODEL=gpt-4.1-mini`. Gemini: `LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai`, `LLM_MODEL=gemini-2.5-flash-lite`.

**Tests:** `python -m tests.mock_services` (stand-in simulator) then, with `TELEGRAM_API_BASE=http://127.0.0.1:8099 SMTP_PORT=1099`:
`python -m tests.test_web_flow`, `python -m tests.test_harness`, `python -m tests.load_test`, `python -m tests.leak_test`, `python -m eval.run_eval`.

## Documents

[Design + architecture diagram](docs/DESIGN.md) - [Privacy Design Note + DPIA](docs/PRIVACY_DESIGN_NOTE.md) -
[Security, load, harness](docs/SECURITY_LOAD_HARNESS.md) - [Evaluation](docs/EVALUATION.md) -
[Cost](docs/COST.md) - [Demo guide](docs/DEMO_GUIDE.md) - prompts in [`prompts/`](prompts) - masked run log in [`logs/`](logs/masked_run_log.txt).

## Assumptions (full list in [DESIGN.md s.4](docs/DESIGN.md))

Today = 20 Nov 2026. D&D days = end - start; import clock discharge -> empty return, export clock gate-out -> gate-in
(reproduces all carrier invoices). Hold days counted inside the D&D clock, causes in date order, rest "not explained".
Tracker remarks alone are weak evidence. "Complaints about money" = dispute/waiver/refund/legal wording.
Party per POL-01 v2. Superseded procedures never answer.

## Built vs only designed

Built: everything in "What it does", the tests and the evaluation. Designed only: DPO workflows
(breach register UI, data-subject request portal), a Telegram one-time-code self-verification flow,
model-assisted e-mail classification for new phrasings, production database/hosting.

## Risks and when not to trust the answer

Cause rules are tuned to the phrasing in this data set; a new kind of e-mail is "OTHER" until a rule is added
(safe: it leads to "not enough evidence", not to a wrong cause). Do not trust: tracker-only causes, "reference
conflict" notes, mismatches marked "from OCR", `LOW_OCR_QUALITY` documents, "not explained" D&D days,
congestion linked by terminal/date only. Name masking depends on a lexicon + patterns: an unknown name typed by a
customer might pass (residual risk R2 in the DPIA; the reviewer still sees everything before sending).

## Time saved (one "why is my container held?" / D&D question)

| Step | Before (min) | After (min) |
|---|---|---|
| Read message, find the job by container/B/L in the job system | 3 | 0 (automatic, ~3 ms measured) |
| Check status and container moves | 2 | 0 (automatic) |
| Search mailbox threads (carrier, customs, customer) | 8 | 0 (automatic, linked + conflicts flagged) |
| Check customs portal / permit status | 5 | 0 (SE16 fields shown) |
| Open scans/PDFs, compare documents | 6 | 0 (OCR + mismatch check) |
| Excel tracker, ask a colleague | 4 | 0 (remark shown, weak/conflict flagged) |
| Find the procedure | 4 | 0 (cited with page link) |
| *D&D only:* days, tiers, split by cause | *10* | *0 (code)* |
| Write the reply | 5 | 0 (draft) |
| **Review**: read draft, cause and timeline | 0 | 1.5 |
| **Review**: open 2-3 cited sources | 0 | 2 |
| **Review**: *D&D only* check the table | 0 | *1* |
| Edit and approve | 0 | 1 |
| **Total (hold / D&D)** | **37 / 47** | **4.5 / 5.5** |

Time saved: **32.5 min (88%)** per hold question, **41.5 min (88%)** per D&D question.
Assumptions: an experienced executive, all systems open, no phone calls. "After" system time measured on the
prototype (`eval/eval_output.txt`: 0.003 s/message with templates; add ~2-4 s with a cloud model).
**Reviewer minutes: `<replace with your own timing of 5 tickets during rehearsal>`**.

## Improvement plan (my view)

**Prototype - weak or missing, and next steps.**
1. *Cause rules are brittle to new wording.* Next: keep rules as the trusted core, add a model-assisted
   classifier on **masked** text that only *suggests* a label for staff to confirm; grow a labelled set from
   approved tickets.
2. *OCR on poor scans (43 unreadable).* Next: ask for 300 dpi scans at the source; try a local OCR model; never guess.
3. *Name masking uses a lexicon.* Next: add a local NER model (e.g. via Ollama) **as an extra layer** for free
   text, compared with the current gateway on the leak test (bonus item: local model for sensitive steps).
4. *Evaluation labelled by me.* Next: ops staff label 200 real tickets; track accuracy monthly on the supervisor view.
5. *SQLite and one PC.* Next: Postgres, proper hosting in Malaysia, SSO, backups, monitoring.

**The company's way of working - record causes properly, with less personal data.**
* When a job is set to `HLD`/`QRY`, make the system require a **reason code** (from the SOP list), a start date,
  who is responsible and the evidence reference; set an end date when released. Most of my engine then
  becomes a simple query, and D&D splits become exact.
* Put job/B/L/container numbers in every e-mail subject (template), use a shared mailbox with job tags.
* Take carrier status from EDI/API and customs/permit status from the portal instead of forwarded e-mails.
* Stop collecting what is not needed: no phone numbers in the Excel tracker, no IC copies by e-mail
  (secure upload with automatic deletion), driver IC only where the law requires it.
* Free-text tracker remarks replaced by the reason-code field.

**Plan.**

| Phase | What | Why first | Effort / cost | Who changes | Risks |
|---|---|---|---|---|---|
| 1 (month 1) | Pilot this tool read-only for 3 executives; reason-code field in the job system | cheapest, gives labelled data | 2-3 dev weeks; ~RM 5-10k; model cost < RM 10/month | ops team, IT | staff trust; over-reliance -> keep approval mandatory |
| 2 (months 2-3) | Live Telegram drafts with approval; DPO sign-off of DPIA/TIA; retention jobs | customer-facing value | 4 weeks; hosting ~RM 300/month | DPO, supervisors | wrong customer linking -> call-back verification |
| 3 (months 4-6) | Carrier/customs integrations, NER layer, monthly accuracy review | removes e-mail dependence | 2-3 months; vendor fees | IT, carriers | integration cost, carrier cooperation |

## Repository map

`fha/ingest` (legacy parsing, e-mails, documents, OCR, build) - `fha/privacy` (gateway, vault, image redaction) -
`fha/engine` (analysis, D&D) - `fha/rag` (index, search) - `fha/llm` (client, guard) - `fha/worker` (agent,
tickets, workers) - `fha/web` (Flask app, templates) - `fha/chatbot.py` - `prompts/` - `tests/` - `eval/` - `docs/` - `scripts/`.

No project data, personal data, `.env`, vault or index is in this repository (`.gitignore`, leak test).

Licence: MIT.
