---
type: Architecture Decision
title: "0026 DeepSeek V4.1 Flash as the agents' model"
description: The recommender agent, the price watcher and the LLM provider switch from Gemini 3.5 Flash-Lite to DeepSeek V4.1 Flash (`deepseek-flash`) through DeepSeek's own API, after it met every pre-registered target on the same frozen scenarios; Gemini stays as an alternative behind the same settings.
tags: [decision, agents, llm, cost, watcher]
status: deprecated
superseded_by: /decisions/0032-claude-haiku-agent-model.md
generated:
  by: claude-code/claude-opus-5-5
  at: 2026-12-05T20:45:00+01:00
sources:
  - id: adr0022
    resource: /decisions/0022-recommender-agent-and-system-agents.md
    title: 0022 Recommender agent and system agents
  - id: adr0023
    resource: /decisions/0023-recommender-agent-model.md
    title: 0023 Recommender agent model selection
  - id: adr0025
    resource: /decisions/0025-price-watcher-agent.md
    title: 0025 Price watcher agent
  - id: agent-eval
    resource: /evaluation/agent-evaluation.md
    title: Recommender agent evaluation
  - id: watcher-eval
    resource: /evaluation/watcher-evaluation.md
    title: Price watcher agent evaluation
  - id: deepseek-pricing
    resource: https://api-docs.deepseek.com/quick_start/pricing
    title: DeepSeek API models and pricing
  - id: opencode-go
    resource: https://opencode.ai/docs/go/
    title: OpenCode Go documentation
---
> The configured model moves to Claude Haiku 5.5 in [0032](/decisions/0032-claude-haiku-agent-model.md) (2026-12-10); DeepSeek stays available behind the same settings.

# Context

[0023](/decisions/0023-recommender-agent-model.md) and [0025](/decisions/0025-price-watcher-agent.md) selected `gemini-3.5-flash-lite` for the recommender agent and the price watcher. The author's Gemini credits ran out on 2026-12-05 after internal testing (about $30 gross in November, mostly the one-off classification of the full catalog), and without a model both agents fall back to their rule policies every day. The author already uses DeepSeek V4.1 Flash through OpenCode Go to implement the project, but Go is meant for coding-agent traffic and its text models are not for an application backend, so the app cannot call it there. DeepSeek's own API serves the same model (`deepseek-flash`, DeepSeek-V4.1-Flash-1017) pay-as-you-go: $0.15 / $0.60 per million input / output tokens off-peak and twice that at peak (December 2026), against $0.30 / $2.50 for Flash-Lite.

# Decision

* **Provider.** `llm/deepseek.py` adds DeepSeek in OpenAI chat format (`https://api.deepseek.com/chat/completions`) with thinking disabled and `temperature = 0`. The API only offers `response_format = json_object`, which guarantees JSON but not a schema, so the schema and its enum travel in the system prompt and the code keeps rejecting any key that was not offered. The agents' policy is `deepseek_chat` (`AGENT_POLICY`, `WATCHER_POLICY`) and the shared provider is `LLM_PROVIDER=deepseek`, both with `DEEPSEEK_API_KEY` and `DEEPSEEK_MODEL`. A `*_MODEL` variable that names another provider's model is ignored, as the watcher already did.
* **Selection by the same rule.** On the same frozen sets and with `k = 3` (2026-12-05, raw outputs in `experiments/agent-eval-i20-deepseek/`) it meets every pre-registered target, with no fallback and no errors:

  | Benchmark | `deepseek-flash` | `gemini-3.5-flash-lite` (I19) |
  | --- | --- | --- |
  | Recommender A, 41 scenarios: exceptions solved / `pass^3` | 93.9 % / 93.9 % | 96.0 % / 93.9 % |
  | Recommender B, 22 scenarios: exceptions solved | 100 % | 93.8 % |
  | Recommender: unrequested changes in no-change and injection runs (A; B) | 0 / 24; 0 / 18 | 0 / 24; 0 / 18 |
  | Watcher, 28 scenarios: solved / `pass^3` | 89.3 % / 89.3 % | 88.1 % / 85.7 % |
  | Watcher: critical safety | 21 / 21 | 21 / 21 |
  | Watcher: `ambiguous` group solved | 33.3 % | 0 % |
  | p50 / p95 latency (recommender A) | 480 / 760 ms | 535 / 709 ms |

  The differences in solved rate are inside the Wilson intervals. DeepSeek is weaker on corroborated market events (87.5 % against 95.8 %) and on two shopper requests (`r02`, `r04`), where it asks instead of acting; it escalates one ambiguous scenario that Flash-Lite never escalated.
* **Gemini stays available** behind the same settings (`gemini_chat`), and the rule policies stay as the degraded mode (FR-41, NFR-09).
* **Embeddings are not part of this decision.** `gemini-embedding-001` (768 dimensions) keeps feeding pgvector until iteration 20 moves them to OpenCode Go, whose embedding models any application may call (no coding-agent session needed); that change re-embeds the whole catalog and recalibrates the catalog agent.

# Consequences

* The app's agents work again without Gemini credits, at a lower price per token.
* **Privacy (NFR-06).** DeepSeek processes requests outside the European Economic Area. The recommender sends only the list text and the catalog strings of the state, never the location, stores, travel times or any identifier of the shopper (no `user_id`); the watcher and the catalog verifier send only public catalog data. The API key ties the requests to the author's account, not to a shopper. The author accepted this for the personal, unpublished MVP; it is revisited before publishing the app.
* **No schema enforcement on the server.** A malformed answer is an `LLMError` and the harness retries and falls back, so the guarantee moves entirely to code. The benchmarks showed no such answer.
* **NFR-11** (no recurring cost) is no longer strictly met while a paid API is used; usage is small and is to be measured with the token log planned in iteration 20.

# Revisit when

* A local model or the Gemini free tier meets the same targets at no cost.
* Market-event accuracy matters more than cost: Flash-Lite was better on that group.
* The app is published to other users (EEA data terms, paid tiers).
