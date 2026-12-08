# Cost estimation per run

## Model and price (checked 8 December 2026)

| Model | Input / 1M tokens | Output / 1M tokens | Source |
|---|---|---|---|
| OpenAI **gpt-6-luna** (used in the demo) | $0.10 | $0.50 | OpenAI model page https://developers.openai.com/docs/models/gpt-6-luna and pricing page https://developers.openai.com/api/docs/pricing ; same figures at https://www.developersdigest.tech/models/gpt-6-luna (verified from developers.openai.com, 17 Oct 2026) |
| gpt-6-luna cached input / Batch API | $0.01 cached; Batch $0.05 in / $0.25 out | | https://www.economize.cloud/resources/open-ai/pricing/gpt-6-luna/ |
| Google gemini-2.5-flash-lite (alternative, same code) | $0.10 | $0.40 | https://www.developersdigest.tech/models/gemini-2-5-flash-lite |
| Local LSA embeddings (default) | $0 | - | runs on the PC |

The prices are set in `.env` (`LLM_PRICE_IN_PER_M=0.10`, `LLM_PRICE_OUT_PER_M=0.50`) and every call's cost is
computed from them and stored in `llm_traces`.

## Measured (python -m scripts.cost_report, 8 Dec 2026)

```
model gpt-6-luna  price in/out per 1M: $0.1 / $0.5
draft_reply    ok               calls=3    avg_in=1145 avg_out=720 cost/call=$0.000474 total=$0.0014 avg_latency=6322ms
```

| Call | Tokens in | Tokens out | Cost per call | Latency |
|---|---|---|---|---|
| Customer reply draft (measured, 3 calls) | 1,145 | 720 | **$0.000474** | 6.3 s |
| Staff chatbot answer (estimated, see below) | ~710 | ~670 | ~$0.00041 | - |

## Estimate vs measured, and what I corrected

My first estimate (before running the real model) was ~850 tokens in and ~200 out per draft:

| | Tokens in | Tokens out | Cost per draft (gpt-6-luna prices) |
|---|---|---|---|
| First estimate | 850 | 200 | $0.000185 |
| Measured | 1,145 | 720 | $0.000474 |
| Difference | +35% | +260% | **-61% (estimate far too low)** |

Why: (1) I estimated tokens as characters / 4; JSON facts with ids, dates and numbers tokenise denser, so the
real prompt is 35% larger. (2) gpt-6-luna is a reasoning model: its hidden reasoning tokens are billed as
output, so a ~200-token reply costs ~720 output tokens.
Corrected method: input = 1.35 x characters / 4; output = visible answer + ~520 reasoning tokens. On the
measured drafts this gives $0.00047 per draft, within 1% of the measured $0.000474. The sample is small
(3 calls); rerun `python -m scripts.cost_report` after more traffic to confirm.

Chatbot (not yet measured): prompt ~525 tokens by characters / 4 -> ~710 corrected; output ~150 visible + ~520
reasoning = ~670 -> 710 x 0.10/1M + 670 x 0.50/1M = **~$0.00041 per answer**.

## Cost per question and per day

Volume (stated): the export covers 100 jobs in ~6 months with ~4 shipment e-mails a day. For a full branch
(about 15x this sample) assume **60 customer messages/day** and **80 staff chatbot questions/day**.
In the test set 9 of 20 messages (45%) reached the model; the rest went to a person without a model call.

| Item | Calls/day | Cost/call | Cost/day |
|---|---|---|---|
| Drafts: 60 x 45% + 10% guard retries | ~30 | $0.000474 (measured) | $0.014 |
| Chatbot answers | 80 | ~$0.00041 | $0.033 |
| Embeddings | local | $0 | $0 |
| **Total** | | | **~$0.047/day (~$1.03 per 22-day month)** |

Per customer message on average: 0.45 x 1.1 x $0.000474 = **~$0.00023**.

## How the cost is kept low (and could go lower)

1. The model writes words only; facts, causes and arithmetic are code, so prompts stay small.
2. Messages that need a person (injection, unlinked, no reference, other customer's job, money complaint) never call the model.
3. Response cache keyed by the masked prompt: a repeated question costs $0.
4. Minimised payload (max 8 evidence lines, 6 procedure excerpts).
5. Template fallback: `LLM_PROVIDER=none` costs $0 and still gives a correct draft.
6. Next: ask for low reasoning effort (reasoning tokens are ~70% of the output cost); keep the system prompt
   first so OpenAI's prompt caching bills it at $0.01/1M; use the Batch API (half price) for any overnight re-indexing.
