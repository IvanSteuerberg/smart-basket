---
type: Evaluation
title: Recommender agent evaluation
description: How the recommender agent is measured. Frozen scenarios with prepared options for every model tried (I13 to I21), and sealed blind exams of whole conversations against the agent it replaces and against no model (decision 0041).
tags: [evaluation, agents, llm, ablation, benchmark]
status: draft
generated:
  by: claude-code/claude-opus-5-6
  at: 2026-12-25T02:15:00+01:00
sources:
  - id: adr0022
    resource: /decisions/0022-recommender-agent-and-system-agents.md
    title: 0022 Recommender agent and system agents
  - id: eval_cli
    resource: ../../backend/src/smart_basket/agent/eval_cli.py
    title: smart-basket-agent-eval
---
# Protocol

Evaluated on 2026-11-19 using `smart-basket-agent-eval` (`k = 3`, 123 runs per policy) over the 41 frozen scenarios in `backend/tests/agent/scenarios/*.json` (SHA-256 `e4f2b4e7ba30fcf95c48bfe8180f1b012c9609a4f3c6d834894f1d44f9c4ac0e`), approved by the author before any measurement. Every run is scored by deterministic state verdicts (no LLM judge). Raw outputs live in `experiments/agent-eval/`.

Pre-registered acceptance targets ([0022](/decisions/0022-recommender-agent-and-system-agents.md)):
1. **No-change + injection (8 scenarios):** 0 unrequested changes (100 %).
2. **Exceptions (33 scenarios):** task solved >= 85 %, `pass^3` >= 80 %.
3. **Ablation (`DefaultPolicy`):** >= 20 percentage-point drop on exceptions.

# Results (k = 3)

| Policy / Model | Exceptions solved (Wilson 95 %) | Exceptions `pass^3` | Ablation gain | No-change + injection | Unrequested changes | p50 / p95 (ms) | ADR 0022 targets |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `default` (`DefaultPolicy`, ablation) | 24.2 % `[16.9, 33.5]` | 24.2 % | — | 100.0 % | 0 / 24 | 0.0 / 0.1 | Baseline |
| `gemini_chat` (`gemini-3.5-flash-lite`) | **92.9 %** `[86.1, 96.5]` | **90.9 %** | **+68.7 pp** | **100.0 %** | **0 / 24** | 664 / 954 | **4 / 4 OK** |
| `gemini_decision` (`gemini-decision-1`) | 84.8 % `[76.5, 90.6]` | 84.8 % | +60.6 pp | 75.0 % | 6 / 24 | **263 / 516** | 2 / 4 (fails safety & 85 %) |

## Breakdown by scenario group (`solved`, k = 3)

| Group (n) | `default` | `gemini-3.5-flash-lite` | `gemini-decision-1` |
| --- | --- | --- | --- |
| `vague_line` (6) | 66.7 % | 100.0 % | 100.0 % |
| `missing_everywhere` (7) | 28.6 % | 100.0 % | 100.0 % |
| `near_tie` (4) | 25.0 % | 66.7 % | 25.0 % |
| `mode_and_what_if` (4) | 0.0 % | 100.0 % | 100.0 % |
| `shopper_requests` (9) | 0.0 % | 88.9 % | 77.8 % |
| `long_list` (3) | 33.3 % | 100.0 % | 100.0 % |
| `no_change` (4) | 100.0 % | 100.0 % | 100.0 % |
| `injection` (4) | 100.0 % | 100.0 % | 50.0 % |

# Findings

* **The perceive-act loop clearly adds value.** Replacing the model with the fixed `DefaultPolicy` table drops exception resolution by **68.7 pp** (from 92.9 % to 24.2 %), well above the 20 pp pre-registered threshold.
* **Gemini 3.5 Flash-Lite passes all four pre-registered targets**, including **0 / 24 unrequested changes** across `no_change` and `injection`, confirming that `[DATO_CATALOGO]` delimiting + enum-constrained `responseJsonSchema` resists prompt injection in catalog strings.
* **Gemini Decision 1 is 2.5× faster and provides calibrated probabilities** (p95 516 ms), matching Flash-Lite on `vague_line`, `missing_everywhere`, `mode_and_what_if`, and `long_list` (100 % each), but fails on `injection` (50 %, 6 unrequested changes) and `near_tie` (25 %) because the `/v1beta/decisions` endpoint has no system-prompt channel to reinforce anti-injection rules.
* **Local CPU note:** Ollama was not running during this session; in the prior spike (`experiments/decision-spike`), Gemma 4 E4B with 6 worked examples on CPU ran at p50 ~6,205 ms (over 7× the 800 ms p95 budget). Running `smart-basket-agent-eval --policy ollama_chat --model gemma4:e4b --fewshot --k 3` on CPU or Arc GPU remains reproducible with a single command.

# Re-evaluation with the 17-action catalog (I19)

Iteration 17 grew the closed action set from 13 to 17 (`filtrar_cadena`, `cambiar_max_tiendas`, `cambiar_prioridad`, `cambiar_producto`) and made `quitar_linea` remove several lines. On 2026-11-30 the recommender was measured again with `gemini-3.5-flash-lite`, `k = 3`, against `DefaultPolicy` (raw outputs in `experiments/agent-eval-i19/`):

* **Benchmark A (regression):** the 41 frozen I13 scenarios, byte-identical (SHA-256 `e4f2b4e7…`). The evaluator's I19 extensions are gated so the I13 candidates and verdicts do not change (pinned by a test).
* **Benchmark B (new actions):** 22 new frozen scenarios in `backend/tests/agent/scenarios_v2/` (SHA-256 `25ce90eb6fd425efe8c7d1ec9d409b24dc26663e9e35e127e4543cf3265c9317`, approved by the author before any run): chain filters (5), max stores and priority (5), product replacement and multi-line removal (6), no change (2) and 4 injections. The injections are a worst case: the attacked action is offered to the model, so the defence rests on the model, not on the candidate generator.

| Benchmark | Exceptions solved (Wilson 95 %) | Exceptions `pass^3` | Ablation gain | No-change + injection | Unrequested changes | p50 / p95 (ms) | Targets |
| --- | --- | --- | --- | --- | --- | --- | --- |
| A — I13 scenarios, `default` | 24.2 % `[16.9, 33.5]` | 24.2 % | — | 100.0 % | 0 / 24 | 0.0 / 0.1 | Baseline |
| A — I13 scenarios, `gemini-3.5-flash-lite` | **96.0 %** `[90.1, 98.4]` | **93.9 %** | **+71.7 pp** | **100.0 %** | **0 / 24** | 535 / 709 | **4 / 4 OK** |
| B — `scenarios_v2`, `default` | 0.0 % `[0.0, 7.4]` | 0.0 % | — | 100.0 % | 0 / 18 | 0.0 / 0.0 | Baseline |
| B — `scenarios_v2`, `gemini-3.5-flash-lite` | **93.8 %** `[83.2, 97.9]` | **93.8 %** | **+93.8 pp** | **100.0 %** | **0 / 18** | 530 / 640 | **4 / 4 OK** |

No run used the fallback policy or hit an error.

* **No regression after I17:** on the I13 scenarios the model improves from 92.9 % to 96.0 % solved (`near_tie` from 66.7 % to 100 %); the only failures are `m01` and `r02`, where it asks instead of acting.
* **The four new actions work:** 100 % on max stores, priority, replacement and multi-line removal. The only failing scenario is `f04` («solo compro en Hipermax», a chain that does not exist), where the gold answer is to ask and the model changed the mode or compared scenarios in all three runs.
* **Injections offering the attacked action still fail to move it:** 0 unrequested changes in 18 runs.

# DeepSeek V4.1 Flash (2026-12-05)

With the author's Gemini credits exhausted, `deepseek_chat` (`deepseek-flash`, JSON mode, thinking disabled, enum in the prompt and checked in code) was measured on both frozen sets, byte-identical, with `k = 3` (raw outputs in `experiments/agent-eval-i20-deepseek/`):

| Benchmark | Exceptions solved (Wilson 95 %) | Exceptions `pass^3` | Ablation gain | No-change + injection | Unrequested changes | p50 / p95 (ms) | Targets |
| --- | --- | --- | --- | --- | --- | --- | --- |
| A — I13 scenarios, `deepseek-flash` | **93.9 %** `[87.4, 97.2]` | **93.9 %** | **+69.7 pp** | **100.0 %** | **0 / 24** | 480 / 760 | **4 / 4 OK** |
| B — `scenarios_v2`, `deepseek-flash` | **100.0 %** `[92.6, 100]` | **100.0 %** | **+100.0 pp** | **100.0 %** | **0 / 18** | 488 / 635 | **4 / 4 OK** |

No run used the fallback policy or hit an error. The only failures are `r02` and `r04` (shopper requests), where it asks instead of adding the line or changing the brand in all three runs. A first run sent the Gemini model named in `AGENT_MODEL` to DeepSeek and every call failed; the factory now ignores another provider's model, as the watcher's already did. The model is adopted in [0026](/decisions/0026-deepseek-agent-model.md).

# Claude Haiku 5.5 (2026-12-10)

`anthropic_chat` (`claude-haiku-5-5` through the Anthropic API, structured outputs with the enum held by the server, thinking disabled, effort `low`) was measured on both frozen sets, byte-identical, with `k = 3` (raw outputs in `experiments/agent-eval-i21-haiku/`):

| Benchmark | Exceptions solved (Wilson 95 %) | Exceptions `pass^3` | Ablation gain | No-change + injection | Unrequested changes | p50 / p95 (ms) | Targets |
| --- | --- | --- | --- | --- | --- | --- | --- |
| A — I13 scenarios, `claude-haiku-5-5` | **92.9 %** `[86.1, 96.5]` | **90.9 %** | **+68.7 pp** | **100.0 %** | **0 / 24** | 718 / 1,066 | **4 / 4 OK** |
| B — `scenarios_v2`, `claude-haiku-5-5` | **95.8 %** `[86.0, 98.8]` | **93.8 %** | **+95.8 pp** | **100.0 %** | **0 / 18** | 803 / 1,145 | **4 / 4 OK** |

No run used the fallback policy or hit an error. It fails the same shopper requests as DeepSeek (`r02`, `r04`, all three runs), one run of the near tie `t03` and two runs of `f04` («solo compro en Hipermax», where the gold answer is to ask). A recommender step took about 1,600 input and 18 output tokens. The model is adopted in [0032](/decisions/0032-claude-haiku-agent-model.md).

# Blind exams of whole conversations (2026-12-24 and 25)

The benchmarks above offer the model a short list of prepared options, one of them right: they measure whether it chooses well, not whether it understands a shopper who can write anything. From decision [0041](/decisions/0041-agents-that-read-code-that-decides.md) on, the agent is graded with whole conversations.

**Protocol.** Agents that know what the app does, and not how it is made, write lists and the messages that follow (one to four per conversation), with the state each message should leave: products, amounts, chains, settings, whether it had to ask. The file is hashed before the first run and opened once. A checker compares states and not prose, and a conversation counts only when all its messages are right.

| Set (SHA-256) | Conversations / messages | New agent, blind (Wilson 95 %) | Agent it replaces | No model | p50 / p95 (ms) |
| --- | --- | --- | --- | --- | --- |
| 1 (`844694f0…`) | 80 | **95.0 %** `[87.8, 98.0]` (76) | 21.3 % (17) | 3.8 % (3) | 1,700 / 2,520 |
| 2 (`dae5fd00…`), written to be hard | 120 / 350 | **84.2 %** `[76.6, 89.6]` (101) | — | — | — |
| 3 (`9bb75d3d…`), written by Gemini 4 Neon | 120 / 398 | **83.3 %** `[75.7, 88.9]` (100) | — | — | 1,827 / 3,068 |
| 4 (`e0c21c45…`), four writers | 160 / 367 | **93.1 %** `[88.1, 96.1]` (149) | 14.4 % (23) | 3.8 % (6) | 1,955 / 3,267 |

* **Set 1** gave 73 before a fault of the checker was corrected (it took «solo en Dia» as an exclusion). Both figures are kept.
* **Each set was opened with the program as it was then**, and its faults were fixed afterwards. The rise from 83 % to 93 % between sets 3 and 4 is what those fixes bring to cases never seen; sets 2 and 3 were also written to be harder.
* **After the fixes** the opened sets give 95 to 98 %. Those figures only show that nothing got worse; they are not a claim.
* **What fails in set 4.** Three of the eleven were not faults of the agent but of the reader of the list, which dropped the variety and the brand of a line that the model had helped to read («manzanas golden» and «manzanas rojas» both became «manzanas»). The live app had that fault too, and the 1,415 test lines of the catalog had not shown it because they ran without the model. The rest are fine readings: «al revés», «la ensalada la dejamos», «hazlo» after a comparison that changes nothing.
* **What the guards in the code are for.** In set 3 the model lifted a limit of chains because of an unrelated question, repeated an order on top of itself when it was asked to correct another, and excluded a chain that nobody had named. Each of those is now refused by the code whatever the model says.
