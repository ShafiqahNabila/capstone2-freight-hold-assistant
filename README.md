# Freight Hold Assistant

Explains to freight operations staff and their customers why a sea-freight shipment at Port Klang is held, delayed or charged demurrage and detention (D&D), with evidence, and drafts Telegram replies that a person approves.

- Author: Wan Nurshafiqah Nabila binti Wan Masri
- Capstone 2 - Selat Bestari Logistics Sdn Bhd (fictional). All data is fictional but treated as real personal data.

## Problem

Customers (consignees, exporters) and sales staff ask *"why is my container held?"* and *"why was I charged D&D, whose fault is it?"*.
Today an operations executive answers each question by hand: the display-only job system, the customs portal, permit status,
shipping-line e-mails, scanned PDFs and an Excel tracker, one by one, then the procedures from memory. One answer takes
about 37 minutes (47 with a D&D calculation), and the answers are often wrong because the evidence is scattered, references in
e-mails are sometimes wrong, and tracker remarks contradict the e-mails.

## What it does

- **Built and working**
  - Cleans the legacy exports, Excel tracker, 575 e-mails and 474 PDFs (text, scans with OCR incl. rotated pages, 13 bundles split, 9 ID cards withheld) and links them by container, B/L and job number, flagging wrong references.
  - For any job, B/L or container: most likely cause (open/resolved), responsible party, timeline, evidence ids, "not enough evidence" and conflict notes, D&D days and amount per container split by cause and party (all arithmetic in code), document mismatch check.
  - Search by meaning over the **current** procedures and 180 closed cases, with citations (document, version, section, page) whose links open the PDF at that page; closed cases shown as history and flagged when incomplete or bad practice.
  - Telegram (or the course simulator) -> ticket -> drafted reply with its sources, or manual hand-over with a reason -> approve / edit / reject by a person -> sent once. Approver, time and edits recorded.
  - Three roles checked on the server; pending-draft pop-up after sign-in; one e-mail reminder per ticket after `REVIEW_REMINDER_MINUTES` that survives restarts; read-only staff chatbot; supervisor dashboard (response times, common causes).
  - Privacy gateway for structured fields, free text, OCR text, images and customer messages; encrypted token vault; staff-only re-identification; leak test = 0 leaks.
  - AI harness: versioned prompts, JSON output checked by a guard, retries, timeout, circuit breaker, template fallback, cache, tracing.
- **Designed only**
  - Customer self-verification by one-time code (today an admin links chats after a call-back).
  - DPO tools: breach register screen, data-subject request portal.
  - Model-assisted e-mail classification for new phrasings; production hosting, Postgres, SSO.

The tool never reads the legacy database. It uses only what a real user has: the exports, the documents and the company files.

## Demo video

<paste the https://github.com/user-attachments/... link here, on its own line>

## Architecture

Sources on the left; everything right of the **privacy gateway** contains masked data only. New parts: everything except the legacy system and the raw files. Longer version: [docs/DESIGN.md](docs/DESIGN.md).

```mermaid
flowchart LR
  subgraph RAW["Raw zone - local only, never in Git, never to a model"]
    EXP["exports: job list, containers, charges, SE16 tables, REF files"]
    XL["Ops_Tracker.xlsx"]
    EML["575 e-mails"]
    DOC["474 PDFs: text, scans, bundles, ID cards"]
    CF["company_files: procedures, closed cases, Telegram contacts"]
  end
  subgraph GW["PRIVACY GATEWAY - local code"]
    OCR["Tesseract OCR, rotation fix"]
    MASK["mask: remove IC/bank/plate, tokenise names, phones, e-mails, addresses"]
    IMG["image redaction: ID cards, signatures, handwriting"]
    VAULT[("encrypted vault: token to real value")]
  end
  subgraph NEW["New system - masked data only"]
    ENG["rules + code: linking, cause, timeline, D&D, mismatches"]
    IDX["search index: current procedures + masked cases"]
    AGT["agent: injection check, identity, evidence, retrieval"]
    TK["tickets, outbox, audit log, traces"]
    WEB["staff web app: review, approve, chatbot"]
  end
  LLM["AI model (optional): masked facts in, checked JSON out"]
  TG["Telegram / simulator"]
  SMTP["test mailbox"]
  RAW --> OCR --> MASK --> ENG
  MASK --- VAULT
  CF --> MASK --> IDX
  TG -->|message| AGT
  ENG --> AGT
  IDX --> AGT
  AGT -->|masked facts| LLM -->|checked draft| AGT
  AGT --> TK --> WEB
  WEB -->|approved only| TG
  TK -->|reminder, link only| SMTP
```

What the model receives (when one is configured): job/B/L/container numbers, dates, the cause code, the responsible party category, up to 8 masked evidence lines, D&D figures and up to 6 procedure excerpts. Never names, contacts, ID numbers, images or raw e-mails/documents.

## How to run

1. **Prerequisites:** Windows 10/11 (or Linux/macOS), Python 3.11+, Git, Docker Desktop (course system), [Tesseract OCR](https://github.com/UB-Mannheim/tesseract/wiki), [Poppler](https://github.com/oschwartz10612/poppler-windows/releases).
2. **Install**
   ```
   git clone https://github.com/ShafiqahNabila/capstone2-freight-hold-assistant
   cd capstone2-freight-hold-assistant
   python -m venv .venv
   .venv\Scripts\activate            (macOS/Linux: source .venv/bin/activate)
   pip install -r requirements.txt
   pip install -e .
   ```
3. **Settings:** `python scripts/make_keys.py` copies `.env.example` to `.env` and fills the three secrets. Then edit `.env`: `DATA_DIR`, `DEMO_PASSWORD`, and on Windows `TESSERACT_CMD` / `POPPLER_PATH`. Optional: `LLM_PROVIDER=openai_compatible` + `LLM_API_KEY` (OpenAI or Gemini). Never commit `.env`.
4. **Data:** put the course folder `Capstone2_student` (with `exports/` and `company_files/`) **next to** this folder, or point `DATA_DIR` at it. Nothing from it is copied into the repository. Then build the masked store and the index (first run ~10 min for OCR):
   ```
   python -m fha.ingest.build
   python -m fha.rag.index
   ```
5. **Users:** `python -m scripts.seed_users` creates `admin.dev` (admin), `ops.aina`, `ops.ben` (operations) and `sup.chandra` (supervisor) with the password you set in `DEMO_PASSWORD` (no default password in code). The admin can add, change and deactivate users under *Users*.
6. **Start:** run the course system (`system_start.bat`; simulator and test mailbox at http://localhost:8082), then in two terminals:
   ```
   python -m fha.web.app          -> open http://127.0.0.1:5000
   python -m fha.worker.run       (Telegram poller, agent workers, sender, reminders)
   ```
   As `admin.dev`, open *Telegram links* and verify & link the customer chats. Send a message in the simulator; sign in as `ops.aina` or `sup.chandra` to review it.
   Real bot: set `TELEGRAM_API_BASE=https://api.telegram.org` and your BotFather token in `.env`.

Tests: start `python -m tests.mock_services`, then with `TELEGRAM_API_BASE=http://127.0.0.1:8099` and `SMTP_PORT=1099`:
`python -m tests.test_web_flow`, `python -m tests.test_harness`, `python -m tests.load_test`, `python -m tests.leak_test`, `python -m eval.run_eval`.

## Example

Customer (Telegram): *"IM260097 is stuck. What do we need to do now and what documents do you need from us?"*

**Most likely cause:** document mismatch (B/L vs invoice / packing list), **open** since 2026-11-18. Responsible: shipper (billed to consignee, recoverable from shipper), per POL-01 v2 s.3. Procedure: SOP-IMP-07 v3.

| Date | Event | Evidence |
| --- | --- | --- |
| 2026-11-07 | Shipment advice | E1 `20261107_0517.eml` |
| 2026-11-13 | Pre-alert, ETA 18 Nov | E2 `20261113_0546.eml` |
| 2026-11-17 | K1 declaration submitted, not yet approved | E9 `SE16_CUSREF.txt` |
| 2026-11-18 | Discrepancy B/L vs invoice (internal e-mail) | E3 `20261118_0560.eml` |
| - | Document check: consignee name differs (B/L "... Industries Sdn Bhd" vs invoice, K1, packing list) | E7 `BL_TJMR26374111`, `INV_SI-26-8669`, `K1_IM260097`, `PL_SI-26-8669` |
| - | Document check: gross weight differs (B/L 358.5 kg vs packing list 313.3 kg, >1%) | E8 |
| 2026-11-19 | Container discharged; free time until 2026-11-26 (6 days left), no D&D yet | E10 `LEGACY_CONTAINER_LIST.csv` |
| 2026-11-20 | Pre-alert "ETA 25 Nov" - **reference conflict**: names another vessel, probably another shipment, not used | E5 `20261120_0571.eml` |

**Drafted reply (pending approval):**
> Hello, regarding your shipment IM260097 (B/L TJMR26374111, container TZWU1549775):
> Current status: The shipping documents do not match each other, so the declaration cannot go through until a corrected document is received (since 2026-11-18).
> Difference found: consignee differs - B/L: ...Industries Sdn Bhd; invoice, K1, packing list: ...Sdn Bhd. Difference found: gross weight (kg) differs - B/L: 358.5; packing list: 313.3. A corrected document has been requested.
> What we need from you: Shipper's written amendment request for the B/L; Amended commercial invoice and packing list.
> We will update you as soon as the authority / carrier confirms release. We cannot confirm a release date before they do.

**Sources shown to the reviewer:** SOP-IMP-07 v3 s.4.1, s.4.2, p.2; s.5.1, s.6.1, p.3 (links open the page); closed cases CC-2025-089, CC-2025-132, CC-2025-035 as history only.

## Roles

| Role | Can see and do | Cannot |
| --- | --- | --- |
| Operations executive | Own and unassigned tickets; evidence, timeline, D&D, citations; approve / edit / reject; manual replies; shipment lookup; staff chatbot; re-identify a token (logged) | Other executives' tickets; admin screens; dashboard |
| Supervisor | Everything above for **all** tickets; overdue list; reassign; who approved what; dashboard of response times and common causes | Admin screens |
| Admin | Users and roles; verify and link Telegram chats to customers; upload new procedure versions (re-index); audit log | See ticket content; approve or send replies |

Every check is on the server (`@need(permission)` in [src/fha/web/app.py](src/fha/web/app.py)); a direct request returns 403/404. Tested in `tests/test_web_flow.py` (31/31).

## Procedures, cases and citations

- Only versions marked *Current* in `PROCEDURE_REGISTER.csv` (or uploaded by the admin) are indexed; superseded ones are never searched. Chunks follow numbered sections, table rows are separate chunks, and each keeps its page number.
- Closed cases are masked **before** chunking and embedding; the case header table (customer, handler) is not indexed. Cases with "outcome not recorded" are flagged INCOMPLETE; cases with a supervisor's "do not repeat" note, promised waivers or data incidents are flagged BAD_PRACTICE.
- Search by meaning: local embeddings (LSA) with a Malay/English synonym layer, fused with keyword scores; an off-topic gate answers "No matching procedure or case."
- Compared on 25 of my own questions (2 Malay, 3 off-topic): semantic hit@3 **82%** vs keyword **73%**, MRR 0.72 vs 0.68, both 3/3 "no match", **0** superseded results. Details: [docs/EVALUATION.md](docs/EVALUATION.md).

## Privacy and PDPA

- Masked before anything is stored, indexed, logged or sent: names, phones, e-mails, addresses become stable tokens; IC/passport numbers, bank accounts and vehicle plates are removed; customer names become `[CUSTOMER_Pxxxx]`; ID-card pages are withheld; page images are never sent to a model (redacted copies only, for staff).
- The AI never sees images, ID data, contacts, names, raw e-mails or documents. Default setting: no model, nothing leaves the PC. With a cloud model, only masked facts leave Malaysia; Telegram (overseas) carries only the approved reply to the customer's own linked chat. Transfer impact assessment in the note.
- **Leak test: 0 leaks** of 75 known names, 1,157 phone strings, 180 e-mails, 37 IC numbers and 84 bank accounts across 3,807 texts (database, every model payload, embedding vocabulary, logs, repository). It found and I fixed 5 real leaks during the build.
- Retention script, staff-only logged re-identification, breach plan, DPIA.

See [Privacy Design Note and DPIA](docs/PRIVACY_DESIGN_NOTE.md).

## Security, load and AI harness

- **Security:** hashed passwords, lockout, CSRF, server-side roles, secrets only in `.env`, prompt-injection gate (customer messages) and rules instead of a model for e-mails/documents, output guard, safe uploads (PDF magic bytes, size limit), whitelisted file links, audit log of who asked, approved and sent.
- **Load:** exactly-once intake (Telegram `update_id` key), leased queue with several workers, unique outbox per ticket (no double send), rate limits, cache. Load test: 300 messages in ~6 s, 0 lost, 0 duplicates; with the model down, every ticket still got a template draft or a manual hand-over.
- **Harness:** versioned prompts in [prompts/](prompts), JSON output validated (ids, numbers, promises, privacy, other shipments), one guided retry then template, timeout, circuit breaker, traces with prompt version, tokens and cost. 9/9 harness tests.

Details: [docs/SECURITY_LOAD_HARNESS.md](docs/SECURITY_LOAD_HARNESS.md). Masked run log: [logs/masked_run_log.txt](logs/masked_run_log.txt).

## Time saved

| Step | Before (minutes) | After (minutes) |
| --- | --- | --- |
| Read message, find the job by container/B/L in the job system | 3 | 0 (automatic) |
| Check status and container moves | 2 | 0 (automatic) |
| Search mailbox threads (carrier, customs, customer) | 8 | 0 (linked, conflicts flagged) |
| Check customs portal / permit status | 5 | 0 (SE16 fields shown) |
| Open scans/PDFs, compare documents | 6 | 0 (OCR + mismatch check) |
| Excel tracker, ask a colleague | 4 | 0 (remark shown, weak/conflict flagged) |
| Find the procedure | 4 | 0 (cited with page link) |
| *D&D only:* days, tiers, split by cause | *10* | *0 (code)* |
| Write the reply | 5 | 0 (draft) |
| System: build the evidence and the draft (measured, gpt-6-luna) | 0 | 0.1 (6.4 s) |
| Person: read draft, check cause/timeline/D&D and sources, edit, approve (**measured**) | 0 | hold 1.7 / D&D 1.5 |
| **Total (hold / D&D)** | **37 / 47** | **1.8 / 1.6** |

Time saved: **35.2 minutes (95%)** per hold question, **45.4 minutes (97%)** per D&D question.

**How "after" was measured (8 Dec 2026):** 4 real customer messages sent to my own Telegram bot; for each ticket a stopwatch ran from opening the ticket to pressing *Approve and send*:

| Ticket | Question | Review time |
| --- | --- | --- |
| #11 | Import hold (IM260097, document mismatch) | 2 min 52 s |
| #15 | Closed export (EX260029, missed cut-off) | 28 s |
| #13 | D&D (EX260048) | 1 min 25 s |
| #14 | D&D in Malay, by B/L number (TJMR26860023) | 1 min 40 s |

Averages: hold 1.7 min (#11, #15), D&D 1.5 min (#13, #14), all four 1.6 min (range 28 s to 2 min 52 s).
One more ticket (#12) went to a person because the model was not sure; writing that manual reply took 54 s, but I used
a prepared example text, so it is not a fair measure of a manual reply and is left out of the averages.

**Assumptions and limits:** "before" minutes are estimates of the manual steps for an experienced executive with all
systems open and no phone calls; "after" is measured by me, who knows the tool well, on a small sample (4 tickets), so
a new user will be slower at first. The 28-second review was a short, simple answer; a careful check of the cited sources
takes longer, as #11 shows. Even at the slowest measured review (2.9 min) the saving is about 92%.

## Cost estimate

- Model: OpenAI **gpt-6-luna**, $0.10 / $0.50 per 1M input / output tokens (OpenAI pricing page, checked 8 Dec 2026); sources in [docs/COST.md](docs/COST.md).
- **Measured** (`python -m scripts.cost_report`): drafts 1,196 tokens in / 731 out (incl. reasoning tokens), **$0.000485 per draft**, 6.4 s; chatbot 672 in / 85 out, **$0.000110 per answer**, 2.8 s.
- My first estimate ($0.000185 per draft) was 62% too low: denser tokens than characters / 4 and hidden reasoning tokens. The corrected method is within 1% (drafts) and 5% (chatbot) of the measured cost.
- Per day at 60 customer messages (45% reach the model) + 80 chatbot questions: **~$0.024** (~$0.52 per month).
- Kept low by: code does facts and arithmetic, manual cases skip the model, cache, minimised payload, template fallback; next: low reasoning effort and prompt caching.

## Evaluation

Held-out test sets (jobs and messages I did not use while building): 68 jobs (17 hard, 8 with no cause), 25 RAG questions, 20 new customer messages.

| Measure | Result |
| --- | --- |
| Primary cause | 67/68 (two-cause tolerant 68/68); hard cases 17/17; "not enough evidence" 7/7, 0 invented |
| Evidence cited / party / timeline order | 100% / 99% / 100% |
| D&D vs billed lines / carrier invoices | 58/58 jobs / 39/39 invoices; splits add up 97/97 |
| Mismatches (truth = staff discrepancy e-mails) | recall 4/5, precision 4/7 |
| RAG semantic vs keyword | hit@3 82% vs 73%; superseded 0 |
| Draft vs manual routing | 20/20; 0 details to unlinked or wrong customers |
| Made-up answers | 0 guard findings in drafts; hallucinating model output rejected |
| Privacy leaks | 0 |

Main errors and changes: 18 mismatch alarms cut to 9 (OCR-tolerant name compare, export fields, quantity self-check); semantic search hit@1 45% -> 64% (stemming, Malay synonyms, table-row chunks, fusion); tracker contradictions now checked against SE16 fields; two-cause jobs ranked by D&D days; 5 privacy leaks fixed. Full report: [docs/EVALUATION.md](docs/EVALUATION.md).

## Assumptions, risks and limits

- **Assumptions:** today = 20 Nov 2026; D&D days = end - start, minus free days (reproduces every carrier invoice); import clock discharge -> empty return, export clock gate-out -> gate-in; hold days counted inside the D&D clock, causes in date order, rest "not explained by the evidence"; tracker remarks alone are weak evidence; party per POL-01 v2; "complaints about money" = dispute, waiver, refund or legal wording. Full list: [docs/DESIGN.md](docs/DESIGN.md) s.4.
- **Risks:** cause rules are tuned to the wording in this data (new wording -> "not enough evidence", not a wrong cause); a name typed by a customer that the lexicon does not know might pass the gateway (DPIA R2; the reviewer still checks every reply); 43 scans are too poor to read and are flagged; SQLite on one PC.
- **Do not trust the answer when:** the cause comes from a tracker remark only; a note says "conflicting evidence" or "reference conflict"; a mismatch is marked "from OCR"; a document is `LOW_OCR_QUALITY`; D&D days are "not explained by the evidence"; congestion is linked "by terminal and date only"; the question is about events after the last export (20 Nov 2026).

## Improvement plan

**Weaknesses of my prototype and next steps.**
1. *Cause rules are brittle to new wording.* Keep rules as the trusted core; add a model-assisted classifier on **masked** text that only suggests a label for staff to confirm; grow a labelled set from approved tickets.
2. *Poor scans (43 unreadable).* Ask for 300 dpi scans at the source; try a local OCR model; never guess.
3. *Name masking relies on a lexicon.* Add a local named-entity model (e.g. through Ollama) as an extra layer for free text, compared with the current gateway on the leak test.
4. *Evaluation labelled by me.* Have operations staff label 200 real tickets; review accuracy monthly on the supervisor dashboard.
5. *One PC and SQLite.* Postgres, hosting in Malaysia, single sign-on, backups, monitoring.

**Changes to the company's way of working.**
- When a job is set to `HLD` or `QRY`, the job system should require a **reason code** from the SOP list, a start date, the responsible party and the evidence reference, and an end date on release. Most of my engine then becomes a simple query, and D&D splits become exact.
- Job, B/L and container numbers in every e-mail subject (templates); a shared mailbox tagged by job.
- Carrier status by EDI/API and customs/permit status from the portal instead of forwarded e-mails.
- Collect less personal data: no phone numbers in the Excel tracker, no IC copies by e-mail (secure upload with automatic deletion), driver IC only where the law requires it.

**What comes first, effort, cost, who changes, risks.**

| Phase | What | Why first | Effort / cost | Who has to change | Risks |
| --- | --- | --- | --- | --- | --- |
| 1 (month 1) | Pilot read-only with 3 executives; reason-code field in the job system | Cheapest; creates labelled data | 2-3 developer weeks, ~RM 5-10k; model < RM 10/month | Operations team, IT | Over-reliance; keep approval mandatory |
| 2 (months 2-3) | Live Telegram drafts with approval; DPO sign-off of DPIA and TIA; retention jobs | Customer-facing value | ~4 weeks; hosting ~RM 300/month | DPO, supervisors | Wrong chat linking; call-back verification |
| 3 (months 4-6) | Carrier and customs integrations; named-entity layer; monthly accuracy review | Removes dependence on e-mails | 2-3 months; vendor fees | IT, carriers | Integration cost, carrier cooperation |

## AI assistance

- **Tool used:** Claude (Anthropic), as a coding and writing assistant through its web/agent workspace.
- **What for:** exploring the course data, writing and testing the code (ingestion, privacy gateway, engine, search, web app, workers), the tests and evaluation scripts, and drafting the documents. I reviewed the design decisions, ran the system on my own PC, recorded the demo and measured the review times myself.
- **Project data:** to build and test the prototype, the course data zip (fictional, treated as real personal data) was uploaded to the assistant's isolated cloud workspace during development. No model API in the finished system receives personal data, and no data, vault, index or unmasked output is in this repository. Handling of this development use is noted in the [Privacy Design Note](docs/PRIVACY_DESIGN_NOTE.md) section 15.

## Repository layout

```
src/fha/        ingest (exports, e-mails, documents, OCR) · privacy (gateway, vault, image redaction) · engine (cause, D&D)
                rag (index, search) · llm (client, guard) · worker (agent, tickets, workers) · web (Flask app) · chatbot.py
prompts/        versioned prompts            tests/   web flow, harness, load, leak tests + mock services
eval/           test sets, runner, results   docs/    design, privacy + DPIA, security/load/harness, evaluation, cost, demo guide
scripts/        keys, users, retention, cost report         logs/    masked run log only
```

Licence: [MIT](LICENSE).
