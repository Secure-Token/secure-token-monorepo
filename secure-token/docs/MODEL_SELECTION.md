# Model selection: the best free model for each kind of work

ST sends each model call to the model best suited to its task class, not to one fixed provider. The ranked list is
the **model roster**, `src/st_app/model_roster.py`. When a model is rate limited or out of credit, ST moves straight
to the next-best model for the same task class.

## How a model is chosen

1. **Roster priors.** Each roster entry carries a quality prior (0–1) per task class, taken from public leaderboards
   (sources below). Priors only set the starting order.
2. **ST's own results.** `routing.record_outcome` blends each real pass/fail into the model's profile. The prior counts
   as 10 observations, so after a few dozen tasks ST's own results lead.
3. **Router score** (`routing.score_candidates`): 0.40 quality + 0.25 token efficiency + 0.20 latency + 0.10
   availability + 0.05 context fit. The specialist order adds a small bonus.
4. **Judge independence.** For EVALUATE and REVIEW, models from the same family as the author are left out
   (`generate(..., author_model_key=...)`). No model grades its own family's work.
5. **Free-tier limits** (`src/st_app/model_quota.py`):
   - Each model's requests per minute and per day are counted, and a model at its limit is skipped.
   - A **429** cools the model down: it honours `Retry-After`, defaults to 60 s and is capped at 1 h. The task then
     goes to the next model **without waiting**.
   - A **402** (no credit) marks every model of that provider `UNAVAILABLE` until an operator re-enables it.

## Current ranking (provisional, December 2026)

| Task class | 1st | 2nd | 3rd |
|---|---|---|---|
| DESIGN (UI, creative) | Gemini Flash | Kimi K2 (Groq) | Gemini Flash-Lite |
| CODE | Qwen3-Coder (OpenRouter free) | Kimi K2 (Groq) | Kimi K2 (OpenRouter free) |
| PLAN, REQUIREMENT_ANALYSIS (brainstorming) | GPT-OSS-120B (Groq) | DeepSeek-R1 (OpenRouter free) | Gemini Flash |
| DIAGNOSE (agent, tool use) | Kimi K2 (Groq) | Kimi K2 (OpenRouter free) | GLM-4.5-Air (OpenRouter free) |
| EVALUATE, REVIEW (judging) | DeepSeek-R1 / GPT-OSS-120B, never the author's family | Mistral Medium (paid) | Gemini Flash |
| CLASSIFY, EXTRACT, SUMMARIZE | GPT-OSS-120B (Groq) | Gemini Flash | Qwen3-32B (Groq) |

Claude and GPT-5 lead most coding and web-dev leaderboards, but neither has a free API tier. They are left out of
the free roster and stay available as paid providers.

## What was checked live (2026-12-10)

`python scripts/check_providers.py --ping` with the keys in `.env`:

| Provider | Key | Model list | Tiny prompt |
|---|---|---|---|
| Gemini | set | ok (70 models; both roster ids listed) | 429 rate limited / 503 |
| Mistral | set | ok (51 models; both roster ids listed) | **402 Payment Required**, now marked paid |
| DeepSeek | set | ok | (not in free roster: paid) |
| Groq, OpenRouter | **no key** | – | – |

So **no free cloud model is usable with the current keys**. Groq and OpenRouter keys are free and need no card:
- https://console.groq.com/keys
- https://openrouter.ai/settings/keys

## Free-tier landscape (December 2026, from third-party trackers, unverified)

- **Groq:** free, no card; about 30 RPM and 1,000 requests a day per model. The most dependable free option.
- **OpenRouter `:free` models:** about 20 RPM; the daily cap is higher once the account has bought $10 of credit.
  Free model ids rotate.
- **Gemini (Google AI Studio):** free tier, but low daily limits and frequent 429s.
- **Cerebras:** reportedly trial-only since July 2026.
- **GitHub Models:** reportedly retired its API in July 2026.
- **Hugging Face free inference:** reportedly stopped in November 2026.
- **Mistral:** the free account returned 402 on our test.

Model ids change often. Re-run `scripts/check_providers.py` after any change. Disable a model with
`ST_ROSTER_DISABLE=<id>`, or replace the roster with a JSON file via `ST_MODEL_ROSTER=path`.

## Sources

Read 2026-12-10. Scores vary between sites; priors are rounded judgments, not copied scores.
- Free tiers: [OpenRouter: free LLM APIs compared](https://openrouter.ai/blog/tutorials/free-llm-apis-compared/),
  [awesome-free-llm-apis](https://github.com/amardeeplakshkar/awesome-free-llm-apis),
  [AgentDeals free LLM APIs](https://agentdeals.dev/free-llm-apis), [Groq rate limits](https://console.groq.com/docs/rate-limits)
- Coding: [Morph: best AI model for coding, Dec 2026](https://www.morphllm.com/best-ai-model-for-coding),
  [BenchLM coding](https://benchlm.ai/coding), [gpuwerk open-weight coding](https://gpuwerk.com/blog/best-open-weight-coding-models/)
- UI / web dev: [Arena WebDev leaderboard](https://arena.ai/leaderboard/code/webdev?rankBy=models)
