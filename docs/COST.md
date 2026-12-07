# Cost estimation per run

## Prices used (check on the day you submit)

| Model | Input / 1M tokens | Output / 1M tokens | Source (checked Dec 2026) |
|---|---|---|---|
| OpenAI **gpt-4.1-mini** (default in `.env.example`) | $0.40 | $1.60 | developers.openai.com pricing; e.g. https://www.developersdigest.tech/models/gpt-4-1-mini (verified Oct 2026) |
| Google **gemini-2.5-flash-lite** (cheaper option, same code via OpenAI-compatible endpoint) | $0.10 | $0.40 | ai.google.dev pricing; https://www.developersdigest.tech/models/gemini-2-5-flash-lite |
| OpenAI text-embedding-3-small (only if `EMBED_PROVIDER=openai_compatible`) | $0.02 | - | https://developers.openai.com/api/docs/models/text-embedding-3-small |
| Local LSA embeddings (default) | $0 | - | runs on the PC |

Prices change. Before submitting, open the official pricing page, update `LLM_PRICE_IN_PER_M` /
`LLM_PRICE_OUT_PER_M` in `.env`, and write the date here.

## Tokens per call (measured on the prompts the system builds)

Measured on the 9 drafted test messages and 25 chatbot questions (characters / 4, because no tokenizer is
installed here; `tiktoken` usually gives ~10% fewer for this English text):

| Call | Input tokens | Output tokens (cap 700) |
|---|---|---|
| Customer reply draft (`draft_reply_v1`) | mean ~850, max ~1,060 | ~200 |
| Staff chatbot answer (`staff_answer_v1`) | mean ~525 | ~150 |
| Query embedding (API option) | ~20 | - |
| One-off index embedding (1,327 masked chunks, API option) | ~80,000 total | - |

**Measured cost after your demo:** every real call stores its tokens and cost in `llm_traces`.
Run `python -m scripts.cost_report` and copy the table here (target: estimate within 20% of measured).

## Cost per question and per day (gpt-4.1-mini)

* Draft: 850 x $0.40/1M + 200 x $1.60/1M = $0.00034 + $0.00032 = **$0.00066**; with 10% guard retries ~**$0.00073**
* Chatbot answer: 525 x 0.40/1M + 150 x 1.60/1M = **$0.00045**
* Customer message overall: only messages that pass the checks reach the model (9/20 in the test set),
  so **~$0.00033 per customer message** on average.

Volume assumption (stated): the export covers 100 jobs over ~6 months with ~4 shipment e-mails/day.
For a full branch (about 15x this sample) assume **60 customer messages/day** and **80 staff chatbot
questions/day**.

| Item | Calls/day | Cost/day |
|---|---|---|
| Drafts (60 messages x 45% reach the model, +10% retries) | ~30 | $0.022 |
| Chatbot | 80 | $0.036 |
| Embeddings (local) | - | $0 |
| **Total** | | **~$0.06/day (~$1.30 per 22-day month)** |

With gemini-2.5-flash-lite: about **$0.015/day**. Index re-embedding with the API option: $0.002 per rebuild.

## How the cost is kept low

1. The model writes words only; facts, causes and arithmetic are code (small prompts).
2. Messages that need a person (injection, unlinked, no reference, money complaint) never call the model.
3. Response cache keyed by masked prompt; repeated questions are free.
4. Minimised payload (max 8 evidence lines, 6 procedure excerpts).
5. Template fallback means a cheaper model is acceptable; `LLM_PROVIDER=none` costs $0.
6. Batch API (50% off) for overnight re-indexing if API embeddings are used.
