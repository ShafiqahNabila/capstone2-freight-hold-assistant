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
draft_reply    ok               calls=4    avg_in=1196 avg_out=731 cost/call=$0.000485 total=$0.0019 avg_latency=6391ms
staff_answer   ok               calls=1    avg_in=672 avg_out=85 cost/call=$0.000110 total=$0.0001 avg_latency=2750ms
```

| Call | Tokens in | Tokens out | Cost per call | Latency |
|---|---|---|---|---|
| Customer reply draft (measured, 4 calls) | 1,196 | 731 | **$0.000485** | 6.4 s |
| Staff chatbot answer (measured, 1 call) | 672 | 85 | **$0.000110** | 2.8 s |

## Estimate vs measured, and what I corrected

My first estimate (before running the real model) was ~850 tokens in and ~200 out per draft:

| | Tokens in | Tokens out | Cost per draft (gpt-6-luna prices) |
|---|---|---|---|
| First estimate | 850 | 200 | $0.000185 |
| Measured | 1,196 | 731 | $0.000485 |
| Difference | +41% | +266% | **-62% (estimate far too low)** |

Why: (1) I estimated tokens as characters / 4; JSON facts with ids, dates and numbers tokenise denser, so the
real prompt is 35% larger. (2) gpt-6-luna is a reasoning model: its hidden reasoning tokens are billed as
output, so a ~200-token reply costs ~720 output tokens.
Corrected method: input = 1.4 x characters / 4; output = visible answer + reasoning tokens, and the reasoning
depends on the task. The draft (choose what to say from facts, follow rules, cite ids) used ~530 reasoning
tokens; the chatbot (answer from given excerpts) used almost none:

| Call | Corrected estimate | Measured | Difference |
|---|---|---|---|
| Draft | 1,190 in / 200 + 530 out = $0.000484 | $0.000485 | <1% |
| Chatbot | 735 in / 85 out = $0.000116 (I had assumed ~670 out = $0.00041) | $0.000110 | 5% |

The samples are small (4 drafts, 1 chatbot answer); rerun `python -m scripts.cost_report` after more traffic.

## Cost per question and per day

Volume (stated): the export covers 100 jobs in ~6 months with ~4 shipment e-mails a day. For a full branch
(about 15x this sample) assume **60 customer messages/day** and **80 staff chatbot questions/day**.
In the test set 9 of 20 messages (45%) reached the model; the rest went to a person without a model call.

| Item | Calls/day | Cost/call | Cost/day |
|---|---|---|---|
| Drafts: 60 x 45% + 10% guard retries | ~30 | $0.000485 (measured) | $0.015 |
| Chatbot answers | 80 | $0.000110 (measured) | $0.009 |
| Embeddings | local | $0 | $0 |
| **Total** | | | **~$0.024/day (~$0.52 per 22-day month)** |

Per customer message on average: 0.45 x 1.1 x $0.000485 = **~$0.00024**.

## How the cost is kept low (and could go lower)

1. The model writes words only; facts, causes and arithmetic are code, so prompts stay small.
2. Messages that need a person (injection, unlinked, no reference, other customer's job, money complaint) never call the model.
3. Response cache keyed by the masked prompt: a repeated question costs $0.
4. Minimised payload (max 8 evidence lines, 6 procedure excerpts).
5. Template fallback: `LLM_PROVIDER=none` costs $0 and still gives a correct draft.
6. Next: ask for low reasoning effort (on drafts, reasoning tokens are ~70% of the output tokens); keep the system prompt
   first so OpenAI's prompt caching bills it at $0.01/1M; use the Batch API (half price) for any overnight re-indexing.
