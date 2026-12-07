# Privacy Design Note and DPIA

*Teaching exercise, not legal advice. Every company, person and number in the project data is fictional,
but the system treats it as real personal data. Legal sources are listed in section 14 and were checked
in December 2026.*

**Short version.** No personal data leaves the machine. Page images and raw text never go to a model.
Every text first passes a local privacy gateway; the model (if one is configured) receives only
masked, minimised facts. Re-identification is a staff-only, logged function. Replies to customers are
approved by a person and leave only through Telegram, to a verified chat.

## 1. Personal data map

| Source | Personal data found | Data subjects | Volume (this data set) |
|---|---|---|---|
| `SE16_PTYMST.txt` party master | contact name, mobile, e-mail, address; **NRIC** for sole proprietors; sole-proprietor company names contain a person's name | customer contacts, owners | 44 parties |
| `company_files/telegram_contacts.csv` | chat id, contact name, phone | customer contacts | 21 |
| `Ops_Tracker.xlsx` | staff names (PIC/handler), customer contact name + phone (AUG sheet), free-text remarks | staff, customer contacts | 5 sheets, ~100 rows |
| `emails/*.eml` | From/To display names and addresses, "Dear X", signature blocks (name, title, Tel, HP, e-mail), names inside forwarded text | staff, customers, carrier/terminal/haulier staff, suppliers | 575 e-mails, ~180 addresses |
| Text PDFs (B/L, invoice, packing list, K1/K2, permit, D/O) | notify-party "Attn" + phone, invoice contacts + phones, **bank account numbers**, D/O **driver name + IC + vehicle plate**, printed signer names, company registration numbers | contacts, drivers, signers | 258 files |
| Scanned PDFs (incl. 13 bundles) | all of the above **inside images**; handwritten notes ("pls call <name> <phone>"), **signatures**, stamps | as above | 195 files / 216 documents |
| ID card copies inside scans | **NRIC number, name, address, photo** | individuals | 9 pages |
| `closed_cases/*.pdf` | handler names, customer contact names, phones, e-mails in free text | staff, customers | 35 of 180 cases |
| Customer Telegram messages | whatever the customer types (names, phones, IC numbers) + chat id | customers | live |
| Our own system | staff usernames/e-mails, audit log (who did what), Telegram chat ids | staff, customers | live |

Not personal data (kept): container/B/L/job numbers, HS codes, amounts, dates, vessel names, company
names of *Sdn Bhd* companies. Sole-proprietor names (e.g. "<person> Enterprise") **are** treated as personal.

## 2. Privacy gateway (built: `src/fha/privacy/`)

| Layer | What | How | Code |
|---|---|---|---|
| Remove | NRIC/MyKad (12 digits, with/without dashes, OCR-tolerant O/l/I), passport, bank accounts (incl. OCR `A/C;`), vehicle plates | regex -> `[ID_REMOVED]`, `[BANK_REMOVED]`, `[VEHICLE_REMOVED]`; **never stored** anywhere | `gateway.py` |
| Tokenise | e-mail, phone (incl. OCR-damaged "O12-5S5 114}", double spaces, lost "+"), street addresses | stable pseudonyms `[PHONE_ab12cd34]` (HMAC with secret salt) | `gateway.py`, `vault.py` |
| Tokenise | person names | encrypted name lexicon (party contacts, staff, e-mail display names, Telegram contacts), whitespace-tolerant; context patterns (Dear/Attn/Signed/Driver/call ..., `bin/binti/a/l/a/p`) | `gateway.py` |
| Replace | customer company names | `[CUSTOMER_P1004]` - the model never needs the customer's name | `gateway.py` |
| Structured fields | party master, tracker contact columns, e-mail headers, signatures | dropped at parse time (signature block -> role + organisation only); party master never leaves the vault/raw zone | `ingest/emails.py`, `ingest/build.py` |
| OCR text | same rules on OCR output; OCR cache encrypted with the vault key | `ingest/ocr.py` |
| Images | **never sent to a model**. Redacted copies: ID card page fully blacked out; PII words boxed; signature band; large low-confidence words (handwriting) | `image_redact.py` (demo: `python -m fha.privacy.image_redact <scan.pdf>`) |
| ID cards | page classified as `ID_CARD`; its text is replaced by "[ID card copy - content withheld]" before storage | `ingest/build.py` |
| Customer messages | masked at intake; raw text kept only encrypted for the reviewer; the agent uses raw text only locally to find references | `worker/tickets.py` |
| Last line | `assert_clean()` before every model call and on every model answer: residual NRIC/phone/e-mail -> call **blocked**, prompt not logged | `llm/client.py` |

## 3. What the AI must never see, and the proof

Never: images (any page), ID card content, NRIC/passport, bank accounts, vehicle plates, phone numbers,
e-mail addresses, street addresses, person names, customer company names, the party master,
Telegram contact list, raw e-mails or documents.

Proof:
* `tests/leak_test.py` collects **every known** personal value from the raw sources (75 full names,
  1,157 phone strings, 180 e-mails, 37 IC numbers, 84 bank accounts) and searches 3,831 texts: all of
  app.db (events, documents, chunks, tickets, traces, cache, audit), **the exact payload the model would
  receive for every one of the 100 jobs**, the embedding vocabulary, logs, eval output and every file in
  the repository. Result: **0 leaks** (`eval/leak_test_result.json`).
* Building the leak test found and fixed 5 real leaks (see EVALUATION.md section 6): OCR double spaces
  inside a name and a phone, a phone that lost its "+", a bank account read as `A/C;`, a blocked prompt
  that was still logged, and a real phone number I had used as a test fixture.
* `tests/test_harness.py` shows a prompt containing a phone is blocked and the blocked text is not logged.

## 4. Data minimisation

The draft model gets (`agent.facts_for_model`): job/B/L/container numbers, direction, status, dates,
cause code + label, responsible party category, up to 8 evidence one-liners (masked), D&D numbers,
and up to 6 procedure excerpts. No customer name, no contact, no raw e-mail/document, no other job.
The chatbot model gets only retrieved masked chunks and the question. Closed-case header tables
(customer, handler) are not indexed at all.

## 5. Cross-border transfer and transfer impact assessment

**Default build: nothing leaves Malaysia.** `LLM_PROVIDER=none` uses templates; embeddings are computed
locally (LSA). With a cloud model (OpenAI / Gemini, servers outside Malaysia):

* **What leaves:** masked facts and masked procedure/case excerpts (sample in `logs/masked_run_log.txt`).
  Tokens such as `[CUSTOMER_P1004]`, `[PERSON_1a2b3c4d]` are pseudonyms; the key (vault + salt) stays in Malaysia.
* **Why it is allowed:** the payload is designed to contain no personal data, so in the normal case
  s.129 is not engaged. Because pseudonymised data can still be personal data if re-identification is
  possible, we treat it as a possible transfer and rely on s.129 as amended (from 1 April 2025): the
  provider's contractual safeguards (DPA with no-training / zero-retention options) and a TIA as
  described in the Commissioner's Cross Border Personal Data Transfer Guideline (29 April 2025).
* **Safeguards:** gateway + `assert_clean` (fail closed), minimised payload, API settings that disable
  training/retention, TLS, keys in `.env` only, per-call traces for audit, kill switch (`LLM_PROVIDER=none`).
* **Telegram is an overseas service.** Approved replies (shipment details for that customer only)
  are delivered through Telegram. Basis: the customer chose the channel and the transfer is needed to
  answer the customer's own request (contract-related condition in s.129); we send only what they asked
  for, never ID numbers or other people's data, and tell customers at linking time that Telegram is a
  foreign service. Customers who object can be answered by e-mail/phone (manual).

**Transfer impact assessment (summary)**

| Item | Assessment |
|---|---|
| Destination | US (OpenAI) or Google regions; Telegram (UAE/global) |
| Data | masked shipment facts (model); approved replies (Telegram) |
| Volume | ~30-60 model calls/day; replies only after approval |
| Recipient law / practice | not "substantially similar" by default -> rely on contract + minimisation |
| Re-identification risk | low: tokens are HMAC pseudonyms, salt and vault never leave; job/container numbers alone do not identify a person |
| Residual risk | free text a customer types (e.g. a name not in the lexicon) could pass the gateway; mitigated by context patterns, `assert_clean`, human review; **not zero**, see DPIA R2 |
| Review | every 12 months or when the provider, model or data changes |

## 6. Re-identification

Staff (ops/supervisor) can reveal a token on the ticket screen (`/reveal`), with a reason; every
reveal is in the audit log. The model never calls it. When a reply is approved, the only placeholder
allowed is the sender's own `[CUSTOMER_...]`, replaced by their company name; any other token blocks sending.

## 7. Access control

Server-side permission checks on every route (`@need(...)`), CSRF tokens, login throttling, session
timeout, role separation (admin cannot read or approve tickets; ops sees only own/unassigned tickets).
Customer case PDFs and procedure files are served only to signed-in staff, with whitelisted names.

## 8. Logs, retention, deletion

| Data | Where | Retention (assumption, DPO to confirm) |
|---|---|---|
| Raw files, vault, encrypted OCR cache | local disk, `var/` | as long as the job file is legally needed (customs records) |
| Masked operational store | `var/app.db` | rebuildable; 2 years |
| Model traces (masked), cache | `llm_traces`, `cache` | 30 days / 7 days |
| Raw customer message (encrypted) | `tickets.message_enc` | 90 days after closure |
| Sent reply payload | `outbox` | 7 days after sending |
| Audit log | `audit_log` | 2 years |

`python -m scripts.retention` applies the schedule; `--erase <token>` deletes a vault value (data-subject
erasure: masked records keep a token that can no longer be re-identified).

## 9. Breach response (short plan)

1. **Contain** (hour 0-4): set `LLM_PROVIDER=none`, revoke API key and bot token, rotate `VAULT_KEY`/`TOKEN_SALT`
   if the vault may be exposed, disable affected accounts.
2. **Assess** (by hour 24): what data, how many people, using the audit log and traces.
3. **Notify**: the DPO notifies the PDP Commissioner as soon as practicable and **within 72 hours** for a
   notifiable breach; notify affected individuals without unnecessary delay where significant harm is
   likely (per the Data Breach Notification Guideline). Keep a breach register.
4. **Recover and learn**: fix, add a leak-test case, record in the DPIA.

## 10. DPIA (summary)

| # | Risk | Likelihood | Impact | Controls built | Residual |
|---|---|---|---|---|---|
| R1 | IC number / ID card reaches a model or Git | Low | High | images never sent; ID pages withheld; NRIC removed; leak test; `.gitignore` | Low |
| R2 | A name the lexicon does not know (new contact typed by a customer) reaches the model | Medium | Medium | context patterns, customer token, `assert_clean`, minimised payload | Medium-Low |
| R3 | Shipment details sent to the wrong customer | Low | High | admin-verified links; owner check at draft **and** at approval; unlinked = no details | Low |
| R4 | Reply sent without approval / twice | Low | Medium | outbox only from approve(); unique ticket id; at-most-once sender | Low |
| R5 | Prompt injection via message/e-mail/document | Medium | Medium | rules classify e-mails (no model); injection -> manual; model output guarded; model has no tools | Low |
| R6 | Wrong cause told to a customer | Medium | Medium | evidence-only causes, "not enough evidence" path, human review, guard on numbers | Medium-Low |
| R7 | Staff misuse of re-identification | Low | Medium | role check, reason, audit log | Low |
| R8 | Stale / superseded procedure followed | Low | Medium | register-based current-only index | Low |
| R9 | Telegram as overseas processor | Certain | Low-Med | minimal content, customer's own data, notice at linking | Accepted |

## 11. Human review of AI output

Every reply is a proposal until a reviewer presses *Approve and send*; edits are stored as a diff;
the reviewer sees the evidence ids, document/e-mail references, procedure citations (with page links)
and closed cases labelled "history only". Manual hand-over has a reason and no draft.

## 12. Telegram

* Customers may receive: status, cause, dates, what to send, D&D figures **for their own shipment**.
  Never: other customers, staff/driver names, phones, ID numbers, promises of dates or waivers.
* A chat is linked by an admin after verifying the person through a known channel (call-back to the
  account contact on file); the verification note is stored in the audit log. Unlinked chats get no
  details, not even whether a job exists.
* Telegram is an overseas service (section 5).

## 13. Search index

Procedures contain no personal data; closed cases are masked **before** chunking and embedding; case
header tables are not indexed; chatbot answers quote masked chunks only. With API embeddings, only
masked chunks are sent (`embed()` runs `assert_clean` on every chunk).

## 14. Sources (checked December 2026)

* Personal Data Protection Act 2010 (Act 709), esp. s.5-12 (principles), s.129 (transfer).
* Personal Data Protection (Amendment) Act 2024 (Act A1727): in force in phases on 1 Jan, 1 Apr and 1 Jun 2025
  (processor security duty, new s.129, DPO, breach notification, portability).
  Baker McKenzie, "Malaysia: PDP (Amendment) Act 2024 to come into force" - https://insightplus.bakermckenzie.com/bm/data-technology/malaysia-personal-data-protection-amendment-act-2024-to-come-into-force
* PDP Commissioner, Guideline on Data Breach Notification and Guideline on the Appointment of DPO (25 Feb 2025);
  CMS summary of the 72-hour rule - https://cms.law/en/sgp/legal-updates/new-guidelines-on-mandatory-breach-notifications-under-malaysia-s-personal-data-protection-act-2010
* PDP Commissioner, Guideline on Cross Border Personal Data Transfer (29 Apr 2025), incl. transfer impact assessment -
  https://cms.law/en/int/legal-updates/malaysian-guidelines-on-cross-border-data-transfers ;
  Mayer Brown (25 Jul 2025) - https://www.mayerbrown.com/en/insights/publications/2025/07/from-legislative-reform-to-practical-guidance-key-amendments-to-malaysias-pdpa-and-the-launch-of-cross-border-transfer-guidelines
* Second tranche (DPIA, Privacy by Design, profiling/ADM guidelines) - Rajah & Tann, https://www.rajahtannasia.com/viewpoints/launch-of-personal-data-protection-guideline-for-cross-border-data-transfers/
* Official text: https://www.pdp.gov.my (check for updates before relying on this note).

## 15. Development use of an AI coding assistant

The prototype was built with an AI coding assistant (Claude, Anthropic). To build and test it, the course data zip
(fictional, but treated as real personal data) was uploaded to the assistant's isolated cloud workspace during
development, which is outside Malaysia. In a real project this would be a cross-border transfer of personal data and
would need the same safeguards as section 5 (a processing agreement, no training on the data, deletion after use, a
TIA) or, better, development on synthetic or masked data only. For this exercise it is disclosed here and in the
README; the finished system itself sends no personal data to any model, and the repository contains no project data.
