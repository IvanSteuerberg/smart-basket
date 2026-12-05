---
type: Architecture Decision
title: "0025 Price watcher agent"
description: Third agent of ADR 0022. A deterministic SQL detector finds price anomalies after each ingestion and a model classifies each one with five closed actions under risk guards enforced in code; it writes only its own table, feeds a read-only API and the BI market cards, and Gemini 3.5 Flash-Lite is selected after passing the pre-registered targets.
tags: [decision, agents, watcher, bi, llm, safety]
status: draft
generated:
  by: claude-code/claude-opus-5-5
  at: 2026-11-30T23:00:00+01:00
sources:
  - id: adr0022
    resource: /decisions/0022-recommender-agent-and-system-agents.md
    title: 0022 Recommender agent and system agents
  - id: adr0023
    resource: /decisions/0023-recommender-agent-model.md
    title: 0023 Recommender agent model selection
  - id: eval
    resource: /evaluation/watcher-evaluation.md
    title: Price watcher agent evaluation (I19)
  - id: plan
    resource: ../../docs/planes/i19-vigilante-y-reevaluacion.md
    title: Iteration 19 plan
---
# Context

[0022](/decisions/0022-recommender-agent-and-system-agents.md) defines three agents that coordinate through the database: the recommender, the catalog agent ([0024](/decisions/0024-dia-ingestion-and-catalog-agent.md)) and a price watcher. The catalog now holds about 96,000 products from 12 chains in León, scraped daily, and a pure SQL detector is noisy on it: a dozen eggs read as one egg, a misplaced decimal, a multipack read as a single unit or a half-failed ingestion look the same as a real olive-oil rise, a shrinkflation or an organic product that is simply expensive.

# Decision

* **Detector, then judgement.** A deterministic, read-only SQL detector (`agent/watcher_detector.py`) emits typed observations: day-over-day price spikes and drops, unit-price outliers against the canonical median, shrinkflation (content implied by `price / price_per_unit`, since the price history stores no content), impossible promotions and ingestion drops or staleness. Each carries its evidence (peers' median, corroborating chains, flyer, previous promotion, segment such as organic or capsules, title content). The model never searches; it only classifies.
* **Five closed actions** on the shared harness: `registrar_alerta` (market event), `marcar_error_dato` (data error), `marcar_falso_positivo` (legitimate difference, dismissed), `escalar_revision` (a human looks) and `no_hacer_nada`.
* **Graded autonomy enforced in code, not trusted to the model:** critical anomalies (failed or stale ingestion, impossible promotions, critical severity) cannot be dismissed, and extreme outliers (> 10× or < 0.1× with ≥ 5 peers) cannot be dismissed or recorded as market events. Forbidden actions are not offered and are re-checked in `validate`; low confidence (< 0.65) escalates; any model failure falls back to `DefaultWatcherPolicy`.
* **Single writer:** the watcher writes only `price_anomaly` and its trace (`agent_run`, `agent_step`); it never changes prices or products. One open row per (kind, chain, product), at most one dismissed row per key, and open rows that stop firing in a full sweep are resolved. A detector failure aborts the run instead of resolving everything.
* **Where it shows:** the worker's daily pipeline (05:07) runs it right after ingestion, matching and the catalog agent and before the BI refresh, also when the ingestion fails, and isolates any crash; `GET /api/anomalies` lists them read-only; `bi.v_market_event` and two Metabase cards in the price observatory (confirmed market events, detected shrinkflation) turn confirmed events into market information, and two agent cards show runs, latency and escalation rate.
* **Model:** `gemini-3.5-flash-lite` with an enum-constrained JSON schema, catalog strings inside `[DATO_CATALOGO]`, and confidence required. On the frozen scenarios it passes the four pre-registered targets (88.1 % solved, 85.7 % `pass^3`, 21/21 critical safety, +66.7 pp over the rules) with no fallback ([evaluation](/evaluation/watcher-evaluation.md)). `DefaultWatcherPolicy` stays as the degraded mode (NFR-09).

# Consequences

* Data errors and market events become visible without the author reading every price change; escalations are the only items meant for the author.
* In this iteration the anomalies do not change recommendations: a price marked as a data error is still used by the optimizer.
* The market cards depend on fresh ingestion: with the worker stopped they stay empty and the watcher reports the staleness instead.

# Revisit when

* **The model must learn to escalate.** It solved 0 of 3 ambiguous scenarios in every run and escalated nothing in the live run beyond 7 of 200; before reducing human review, add ambiguous few-shot examples or a stricter confidence rule and measure again on a new frozen set. The first run on fresh data (2026-12-01) confirms it: 88 of 122 market events had no corroboration from other chains or a flyer, so the market card is not trustworthy until this is fixed, either through the prompt or a guard in code that only offers `registrar_alerta` when there is corroborating evidence.
* **Extreme outliers with segment evidence stay blocked from dismissal (decided by the author, 2026-12-01).** Premium products such as reserve wines or XO cognac are escalated, not dismissed. Most live extremes come from canonicals that are too broad (household vs disposable gloves, cooking brandy vs XO cognac), so the next step is to have the catalog agent split them. Relaxing the guard when there is a segment marker with ≥ 2 peers and a price within 0.5–2× the segment median is reconsidered only if extremes remain after that; it would need new frozen scenarios and a new measurement.
* Many live "data errors" are canonical-matching errors; route them to the catalog agent's review queue instead of a separate list.
* If an anomaly should stop a price from being recommended, that is a new decision (it would make the watcher a writer of data the recommender reads).
* **Model changed by [0026](/decisions/0026-deepseek-agent-model.md) (2026-12-05):** `deepseek-flash` met the four targets on the same 28 scenarios (89.3 % solved, 21/21 critical safety) and is the configured model; Flash-Lite stays available.
