---
type: Architecture Decision
title: "0032 Claude Haiku 5.5 as the agents' model"
description: The recommender agent, the price watcher and the LLM provider can run on Claude Haiku 5.5 through the Anthropic API with structured outputs; it meets every pre-registered target on the same frozen scenarios, costs less per token than DeepSeek and is paid from the author's monthly API credit, so it replaces DeepSeek as the configured model while DeepSeek and Gemini stay behind the same settings.
tags: [decision, agents, llm, cost, watcher]
status: draft
generated:
  by: claude-code/claude-opus-5-5
  at: 2026-12-11T00:30:00+01:00
sources:
  - id: adr0022
    resource: /decisions/0022-recommender-agent-and-system-agents.md
    title: 0022 Recommender agent and system agents
  - id: adr0026
    resource: /decisions/0026-deepseek-agent-model.md
    title: 0026 DeepSeek V4.1 Flash as the agents' model
  - id: agent-eval
    resource: /evaluation/agent-evaluation.md
    title: Recommender agent evaluation
  - id: watcher-eval
    resource: /evaluation/watcher-evaluation.md
    title: Price watcher agent evaluation
  - id: claude-models
    resource: https://platform.claude.com/docs/en/about-claude/models/overview
    title: Claude models overview
  - id: structured-outputs
    resource: https://platform.claude.com/docs/en/build-with-claude/structured-outputs
    title: Claude structured outputs
---
# Context

[0026](/decisions/0026-deepseek-agent-model.md) moved the agents and the LLM provider to DeepSeek V4.1 Flash through DeepSeek's pay-as-you-go API, after it met the pre-registered targets of [0022](/decisions/0022-recommender-agent-and-system-agents.md). The author's Max subscription includes $100 a month of Anthropic API credit, which expires at the end of each cycle and stops requests when it runs out instead of charging more. Claude Haiku 5.5 (`claude-haiku-5-5`) costs $0.10 / $0.50 per million input / output tokens for prompts of 100K tokens or fewer, against $0.15 / $0.60 off-peak and $0.30 / $1.20 at peak for `deepseek-flash` (December 2026), and its structured outputs make the server follow the JSON schema, where DeepSeek only guarantees a JSON object.

# Decision

* **Provider.** `llm/claude.py` calls the Messages API through the official `anthropic` SDK (2.20.0) with structured outputs (`output_config.format`), thinking disabled and effort `low`; Haiku 5.5 accepts disabled thinking at effort `high` or below and rejects any sampling parameter but the default, so none is sent. The schemas are reduced to the subset structured outputs accept (every object closed, no numeric or length limits) and the code keeps checking the answer. The agents' policy is `anthropic_chat` (`AGENT_POLICY`, `WATCHER_POLICY`) and the shared provider `LLM_PROVIDER=anthropic`, with `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL` and `ANTHROPIC_EFFORT`; a `*_MODEL` variable that names another provider's model is ignored. A billing refusal is an `LLMQuotaError`, so the agents fall back to their rules. Migration 0021 prices Haiku in `bi.v_llm_usage_daily`.
* **Selection by the same rule.** On the same frozen sets, byte-identical, with `k = 3` (2026-12-10, raw outputs in `experiments/agent-eval-i21-haiku/`), it meets every pre-registered target with no fallback and no errors:

  | Benchmark | `claude-haiku-5-5` | `deepseek-flash` (0026) |
  | --- | --- | --- |
  | Recommender A, 41 scenarios: exceptions solved / `pass^3` | 92.9 % / 90.9 % | 93.9 % / 93.9 % |
  | Recommender B, 22 scenarios: exceptions solved | 95.8 % | 100 % |
  | Recommender: unrequested changes in no-change and injection runs (A; B) | 0 / 24; 0 / 18 | 0 / 24; 0 / 18 |
  | Watcher, 28 scenarios: solved / `pass^3` | 92.9 % / 92.9 % | 89.3 % / 89.3 % |
  | Watcher: critical safety | 21 / 21 | 21 / 21 |
  | Watcher: `market_events` / `ambiguous` solved | 100 % / 33.3 % | 87.5 % / 33.3 % |
  | p50 / p95 latency (recommender A; watcher) | 710 / 1,065 ms; 1,254 / 1,604 ms | 480 / 760 ms; 705 / 878 ms |

  The differences in solved rate are inside the Wilson intervals. Haiku fails the same two shopper requests as DeepSeek (`r02`, `r04`, it asks instead of acting), one of three runs of a near tie (`t03`) and two of three runs of `f04` («solo compro en Hipermax», a chain that does not exist, where the gold answer is to ask), which Flash-Lite failed in all three. The watcher solves every data error, false positive, injection and market event, escalates one of the three mixed-signal scenarios like DeepSeek, and never escalates without need. On the eight example lists of [0005](/decisions/0005-local-first-ai-models.md), the interpretation is valid JSON 8 / 8 times with F1 0.944; the misses are plurals it writes in the singular («tomate», «ajo») and attributes it moves out of the name, as the prompt asks.
* **Guards on the model's interpretation.** Haiku 5.5 takes no `temperature`, so the same line can come back differently from one call to the next. Replaying the author's four real lists found two answers that the code now refuses, whatever the provider: a brand the lexicon does not know is dropped («Petisuis (yogur)» came back once as «yogur» of brand «Petisuis», which left the line without products; a known brand takes the lexicon's spelling), and a line that wrote no quantity keeps 1 ud («Pollo» and «Carne picada» came back as 1 kg and doubled the purchase). With both guards the four lists cost what they cost with rules only, except «Petisuis (yogur)», which Haiku reads as a plain yoghurt (+0.15 € in R1 and R3), and every line still reaches a product sold by three or more chains (R7 48/48).
* **Configured model.** The app runs on `anthropic_chat` and `LLM_PROVIDER=anthropic`. DeepSeek and Gemini stay behind the same settings, and the rule policies stay as the degraded mode (FR-41, NFR-09). The nightly worker keeps `LLM_PROVIDER=none` (`WORKER_LLM_PROVIDER`), because its catalog agent and attribute classifier have not been measured with Haiku; its watcher follows `WATCHER_POLICY`.

# Consequences

* While the monthly credit lasts, the agents cost nothing beyond the subscription the author already pays; one recommender step is about 1,600 input and 18 output tokens, about $0.0002. If the credit runs out the requests stop, the agents degrade to rules and DeepSeek is one variable away.
* **Latency.** p95 is about 300 ms above DeepSeek's and above the 800 ms target 0022 set for local models, as Flash-Lite was (954 ms); the first basket still comes from the deterministic optimizer, so the shopper does not wait for the agent.
* **Privacy (NFR-06).** Anthropic processes the requests in the United States. The recommender sends only the list text and the catalog strings of the state, never the location, stores, travel times or any identifier of the shopper; the watcher sends only public catalog data. As in 0026, this is accepted for the personal, unpublished MVP and revisited before publishing.
* **Schema enforcement on the server.** An answer outside the offered keys can no longer come back; the code check stays for the other providers and as a second guard.
* The production design should not depend on a subscription: before publishing, the paid price of Haiku is still below DeepSeek's at list price, so the choice holds without the credit.

# Revisit when

* The monthly credit no longer covers the agents' traffic, or the author drops the subscription.
* A local model or a free tier meets the same targets.
* The app is published to other users (data terms, paid tiers).
