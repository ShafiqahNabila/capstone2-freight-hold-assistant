# Design document - Freight Hold Assistant

## 1. Users and who does what

| Who | Asks / does | Screen |
|---|---|---|
| **Customer** (consignee / exporter contact) | Sends a Telegram message: "why is my container held?", "why was I charged D&D?" | Telegram (or the course simulator) |
| **Operations executive** | Reviews the drafted reply with its evidence and citations; approves, edits, rejects or writes a manual reply | Pending review, Ticket, Shipment lookup, Staff chatbot |
| **Supervisor** | Everything ops can do, plus all tickets, overdue list, reassignment, who approved what, response times and common causes | + Supervisor dashboard |
| **Admin** | Users and roles, links Telegram chats to customers after verification, uploads new procedure versions, reads the audit log. **Cannot see ticket content or approve replies** (separation of duties). | Users, Telegram links, Procedures, Audit log |

No extra roles were added. Admin is deliberately kept away from customer content: the person who can
create accounts and link chats should not also be able to read and send replies (that would let one
person link a chat and send it someone else's shipment details).

## 2. Flow

```mermaid
flowchart LR
  subgraph RAW["Raw zone (local only, never in Git, never to a model)"]
    EXP["exports/ job list, containers, charges, SE16 tables, REF_*.csv"]
    XL["Ops_Tracker.xlsx"]
    EML["emails/ 575 .eml"]
    DOC["documents/ 474 PDFs (text + scans + bundles + ID cards)"]
    CF["company_files/ procedures, closed cases, Telegram contacts"]
  end
  subgraph GW["Privacy gateway (local code)"]
    OCR["Tesseract OCR, 4-way rotation, layout rebuild (encrypted cache)"]
    MASK["mask(): remove IC/bank/plate, tokenise names/phones/e-mails/addresses, customers -> [CUSTOMER_Pxxxx]"]
    IMG["image redaction: ID cards, signatures, handwriting"]
    VAULT[("vault.db encrypted token -> real value")]
  end
  subgraph MZ["Masked zone (var/app.db)"]
    EV["events, documents, tracker, customs, permits, containers, charges"]
    IDX["procedure + case chunks (current versions only) + local embeddings"]
    TK["tickets, outbox, audit log, traces"]
  end
  subgraph CODE["Deterministic engine (no AI)"]
    LINK["link by container > B/L > job no; conflict detection"]
    CAUSE["cause ranking + timeline + evidence ids"]
    DD["D&D calculator + split by cause/party (TAR-01 v3, POL-01 v2)"]
    MM["document mismatch check (SOP-IMP-07 v3)"]
  end
  subgraph AI["AI (optional, OpenAI-compatible)"]
    LLM["draft wording / staff answer wording - masked facts only - JSON schema - guard"]
  end
  TG["Telegram / simulator"] -->|update| INT["intake (exactly once)"] --> AG["agent: injection check, identity, refs, evidence, retrieval"]
  RAW --> OCR --> MASK --> MZ
  MASK --- VAULT
  MZ --> CODE --> AG
  IDX --> AG
  AG -->|masked facts| LLM -->|checked JSON| AG
  AG --> TK
  TK --> WEB["Staff web app: review, approve/edit/reject"]
  WEB -->|approved only| OUT["outbox (unique per ticket)"] --> TG
  TK --> REM["reminder worker -> SMTP (link only)"]
  WEB --> BOT["staff chatbot (read-only)"]
```

New parts are everything except the legacy system and the raw files. The **privacy boundary** is
the gateway: nothing on the right of it contains a name, phone, e-mail, address, IC or bank number.

## 3. Why AI vs plain code

| Task | Done by | Why |
|---|---|---|
| Cleaning legacy files, dates, amounts, container formats | Code | Exact and testable |
| Linking records (container, B/L, job) and detecting wrong references | Code | Must be explainable; the model would guess |
| Classifying e-mails and tracker remarks into causes | Code (rules) | ~20 fixed patterns in the data; rules are auditable and keep raw text away from a model |
| OCR of scans | Local Tesseract | Images contain IC numbers and signatures: they must not leave the machine |
| D&D arithmetic and split by cause | Code | Required by POL-01 s.2.4 and by the brief |
| Most likely cause, timeline, evidence | Code | Same answer every time, each step traceable to an evidence id |
| Search by meaning in procedures/cases | Local embeddings (LSA) + keyword fusion; optional API embeddings of masked chunks | Mixed English/Malay, paraphrased questions |
| Wording of the customer reply in the customer's language | Model (optional) **or** template | Natural language is where a model helps; it gets only masked facts and is checked by a guard |
| Deciding to send | **Person** | POL-02 s.2.1: every reply approved by staff |
| Linking a chat to a customer | **Person (admin)** after call-back verification | Identity cannot be inferred from a chat |

## 4. Data linking and assumptions

* **Keys.** Container number (normalised: 4 letters + 7 digits, ISO 6346 check digit validated),
  B/L number (`PLCN|ORCH|TJMR|MRDN` + 8 digits), job number (`IM26xxxx`/`EX26xxxx`).
* **Priority.** Container > B/L > job number in the text. If an e-mail's job number disagrees with
  its container/B/L, the e-mail is linked by the container and a **reference conflict** is shown
  (found in the data: e.g. a pre-alert titled with one job but describing another job's vessel).
  If an e-mail names a different vessel than the job, it is flagged as "reference may be wrong".
* **Advisories** (vessel delay notices) link by vessel + voyage; yard-congestion advisories link
  by terminal + discharge window and count as *weaker* evidence.
* **Documents.** B/L number, then containers, then job reference, then permit number (SE16_PRMMST),
  then invoice number via the packing list, then (last resort, flagged "check") the
  customer + overseas counterparty from the shipment-advice e-mail with the nearest ETA.
* **Customers.** Job-list names are truncated to 23 characters; they are matched to the party
  master by prefix. Telegram chats are linked to a party id by an admin.

**Assumptions (written down, not silent):**
1. "Today" is 20 Nov 2026 (`SCENARIO_TODAY`). Open D&D clocks run to today.
2. D&D days = end date - start date (calendar days), chargeable = days - free days. This reproduces
   every carrier D&D invoice e-mail (39/39) and every billed DEM/DET line (58/58 jobs).
3. Import clock: discharge -> empty return. Export clock: empty pick-up (gate-out) -> full gate-in.
4. POL-01 s.2.2 "days of the hold" = hold days that fall inside the D&D clock. Causes are applied
   in date order; leftover days are reported as **"not explained by the evidence"**, never guessed.
5. A hold ends at the customs approval date (customs causes), permit approval (permit causes),
   the date given in the e-mail (warehouse full until / earliest pickup / next sailing),
   advisory start + stated delay (congestion), D/O-ready e-mail (D/O hold), or gate-in (VGM/late docs).
6. For a closed job the "most likely cause" is the cause behind most chargeable days; for an open
   job it is the open cause with the strongest evidence.
7. An ops tracker remark alone is weak evidence. It is shown, but never named as the cause on its
   own, and contradictions with SE16 data or the HS/permit reference are reported.
8. Responsible party comes from POL-01 v2 s.3 (current version), per cause.
9. "Complaints about money" (POL-02 s.5.1) = dispute / waiver / refund / legal wording. A plain
   question about why D&D was charged gets a draft with the calculation.
10. Superseded procedure versions are never indexed for answers; closed cases are shown as
    history, flagged `BAD_PRACTICE` or `INCOMPLETE` where the record says so.

## 5. What is automated and what is human

Automated: intake, masking, linking, cause/timeline/evidence, D&D, mismatch check, retrieval,
draft, reminders, routing to manual. Human: approving/editing/rejecting every reply, writing
manual replies, linking chats, waivers (never offered by the system), and re-identification.
