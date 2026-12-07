# Security, load management and AI harness

## Security

| Requirement | Built | Test |
|---|---|---|
| Sign-in | Werkzeug password hashes, 5-attempt lockout, 8h session, HttpOnly/SameSite cookie | `tests/test_web_flow.py` |
| Roles enforced on the server | `@need(permission)` on every route; ops sees only own/unassigned tickets (404 otherwise); admin gets 403 on tickets and approve even by direct POST | 8 checks in `test_web_flow.py` |
| CSRF | per-session token on every POST | "POST without CSRF token refused" |
| Secrets | `.env` only (`scripts/make_keys.py`), `.env.example` without values, `.gitignore`; no key/token in code; bot token only in the URL built at call time | leak test scans the repo |
| Prompt injection (customer message) | regex detector -> manual hand-over, no draft (POL-02 s.5.1); message wrapped as `<customer_message>` data; model cannot approve/send (no tools) | sample S03, eval M07, M17 |
| Prompt injection (e-mails, documents) | e-mails/documents are classified by **rules**, never by a model; text from them reaches the model only as short masked evidence lines; output guard rejects anything not grounded | design |
| Output safety | guard: unknown evidence/citation ids, numbers not in the facts, promises of dates/waivers/refunds, privacy tokens, other shipments | `tests/test_harness.py` ("bad" model) |
| Safe file handling | procedure upload: admin only, `.pdf` + `%PDF-` magic bytes, 10 MB cap, `secure_filename`, stored outside web root; file download only from a whitelist / strict regex (path traversal -> 404) | `test_web_flow.py` |
| Security headers | CSP, X-Frame-Options, nosniff, no-referrer, no-store | |
| Audit log | login, views, approvals (with edit flag), rejections, reassignments, sends, reminders, reveals, chat links, uploads, access denied | ticket screen "Audit trail", `/audit` |

## Load management

* **Exactly-once intake:** `telegram_updates.update_id` is a primary key inserted in the same transaction as
  the ticket; the offset is advanced only after storage. Two pollers can run at once.
* **Queue:** tickets are the queue (`status='New'`), claimed with a lease under `BEGIN IMMEDIATE`; an expired
  lease is picked up by another worker; after 3 failed attempts -> manual.
* **No double send:** `outbox.ticket_id UNIQUE`; row marked `sending` before the call (at-most-once). A crash
  mid-send leaves the row for a supervisor instead of resending.
* **Rate limits:** per Telegram chat (`CUSTOMER_MSG_PER_MIN`, excess -> manual), per process model calls
  (`LLM_MAX_CALLS_PER_MIN`), login throttling.
* **Caching:** model responses cached by hash of (model, prompt version, masked prompt); retrieval index built once per process.
* **Timeouts / retries / degradation:** model timeout `LLM_TIMEOUT_S`, retries with exponential backoff, circuit
  breaker after 3 failures (60 s), then **template drafts** - the system stays useful without a model.

**Load test** (`python -m tests.load_test 300 none` and `... 100 down`):

| Run | Messages | Stored / distinct | Duplicate tickets | Left unprocessed | Throughput | Web p50 / p95 (20 staff x 10 requests in parallel) |
|---|---|---|---|---|---|---|
| templates (no model) | 300 from 22 chats | 300 / 300 | 0 | 0 | 51.8 msg/s | 134 ms / 767 ms |
| model **down** (503) | 100 | 100 / 100 | 0 | 0 | 9.7 msg/s (retry + breaker) | 114 ms / 696 ms |

## AI harness

| Part | Where |
|---|---|
| Prompts as versioned files, version id = file name + hash, stored on every ticket and trace | `prompts/draft_reply_v1.txt`, `prompts/staff_answer_v1.txt`, `llm/client.load_prompt` |
| Structured output | JSON mode; schema checked in `llm/guard.check_draft` (types, required fields) |
| Retrieval | `rag/search.py` (current procedures only; cases flagged) |
| Guardrails | privacy `assert_clean` in and out; grounding (ids, numbers); promise filter; other-shipment filter; injection gate before the model |
| Retries / fallback | one guided retry with the validator's findings, then the deterministic template |
| Tracing | `llm_traces`: trace id, prompt version, model, masked prompt/output, tokens, latency, cost, status; trace id shown on the ticket |
| Tests | `tests/test_harness.py` (9 checks: good, hallucinating, down, slow, privacy block, cache) |
