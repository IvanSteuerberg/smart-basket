---
type: Architecture Decision
title: "0027 Splitting broad canonicals, a shared size parser and OpenCode Go embeddings"
description: Over-broad canonical products are split by unit (deterministic) and by segment (DeepSeek proposals validated in code), with every split recorded and reversible; a shared size parser fills missing sizes; every model call is logged in `llm_usage`; and embeddings move to `text-embedding-3-small` through OpenCode Go with per-model search.
tags: [decision, catalog, matching, embeddings, llm, cost]
status: draft
generated:
  by: claude-code/claude-opus-5-5
  at: 2026-12-05T23:30:00+01:00
sources:
  - id: adr0004
    resource: /decisions/0004-canonical-product-model.md
    title: 0004 Canonical product model
  - id: adr0022
    resource: /decisions/0022-recommender-agent-and-system-agents.md
    title: 0022 Recommender agent and system agents
  - id: adr0025
    resource: /decisions/0025-price-watcher-agent.md
    title: 0025 Price watcher agent
  - id: adr0026
    resource: /decisions/0026-deepseek-agent-model.md
    title: 0026 DeepSeek V4.1 Flash as the agents' model
  - id: catalog-eval
    resource: /evaluation/catalog-agent-evaluation.md
    title: Catalog agent evaluation
  - id: plan-i20
    resource: ../../docs/planes/i20-separar-canonicos-y-tamanos.md
    title: Plan de Iteración 20 (Spanish)
  - id: plan-i21
    resource: ../../docs/planes/i21-catalogo-comparable-y-emparejado-autonomo.md
    title: Plan de Iteración 21 (Spanish)
  - id: opencode-go
    resource: https://opencode.ai/docs/go/
    title: OpenCode Go documentation
---
# Context

After the scale-out to 12 chains (I16–I17) the catalog had three defects that made prices incomparable inside one canonical product ([0004](/decisions/0004-canonical-product-model.md)), measured live on 2026-12-05 before any change:

* 1,375 canonicals mixed units among their sized products (a powder and a liquid, a pack sold per unit and one sold per kilo);
* 379 canonicals with at least 5 products had a p90/p10 unit-price ratio above 5 (`price_spread`), for example cooking brandy next to aged brandy;
* 12.27 % of active products had no size (58.8 % in Lupa), so they had no price per unit at all.

The price watcher ([0025](/decisions/0025-price-watcher-agent.md)) found 395 unit-price outliers above 10× the median, most of them caused by these mixtures rather than by real prices. Gemini credits had also run out, so new products got no embedding.

# Decision

* **Shared size parser** (`ingestion/sizes.py`, `parse_size`). The parser that nine adapters already shared moves out of `dia.py` (kept as the `parse_dia_size` alias) and learns count words («sobres», «cápsulas», «rollos», «bolsitas»…), «Grs», «Unds», «Lt», trailing «kilo» and «al peso», and a weight written after a unit count («pack 3 uds. x 52 g» is 3 × 52 g; «4 uds. 128 g» is a 128 g total). Every name the old parser understood keeps exactly the same answer. `smart-basket-ingest --resize` re-reads stored names: it fills missing sizes and converts `ud` products whose name carries a weight (outside Mercadona and El Corte Inglés, whose sizes come from their own data). Prices per unit come from the existing sanitizer, which rejects implausible results.
* **Unit split, deterministic** (`agent/catalog_split.py`, `split-units`). In a `mixed_units` canonical the products in the canonical's unit stay with its `id` (saved lists and review decisions keep working); each other unit becomes a sibling in the same category with a readable suffix, its `variant_key`, the median size as default quantity and the mean of its products' embeddings. Products without size do not move. No model is called.
* **Segment split, proposed by the model and validated in code** (`agent/catalog_split_llm.py`, `split-segments`). For each `price_spread` canonical the configured provider (DeepSeek, [0026](/decisions/0026-deepseek-agent-model.md)) receives the products as tagged catalog data and answers `no_split` or 2–4 groups. The code applies a proposal only if the groups are an exact partition, each has at least 2 products, labels are distinct and printable, each group has one unit and no `review` or `ean` match moves (those go to a conflicts report). An invalid proposal gets one corrective retry with the exact error. The prompt splits only by use, type or quality and **never by brand, package size, unit count, pack or format**: the first live run, whose prompt listed «formato», split «yogur de fresa» into cup, pack and family size, and was undone.
* **Every split is recorded and reversible.** Migration `0015` adds `canonical_split` (source, kind, run, children with their moved products and prior state) and `undo-split --run-id | --split-id` restores them; `bi.v_catalog_split` feeds a Metabase card. Both bad runs of this iteration were undone live with it.
* **Token log and immediate degraded mode.** `llm_usage` gets one row per model call (component, provider, model, input, cached, output and thinking tokens, latency, error), including calls outside the agents' harness; `bi.v_llm_usage_daily` estimates the daily cost at list prices. A quota or billing error (DeepSeek 402, Gemini billing, OpenCode Go quota) is never retried and switches the caller to its rule policy at once; a per-minute 429 is still retried. Gemini's `thinkingConfig` and `maxOutputTokens` are off unless configured.
* **Embeddings through OpenCode Go.** Go serves embedding models to any application, unlike its text models, which the app never calls. Of the three it serves, `text-embedding-3-small` won on the Mercadona calibration sample (n = 298, 37,692 canonicals, top-1 at τ = 0): 33.6 % against 27.5 % for `qwen3-embedding-8b`, 31.5 % for the old `gemini-embedding-001`, and `gemini-embedding-2` dominated at every threshold. The whole catalog was re-embedded (95,957 products and 37,692 canonicals, 4.07 M tokens, 0 errors) **before** splitting, so children average vectors of the same model. Every `<=>` query filters by `embedding_model`, so vectors of two models are never compared. `tau_high` stays at 0.88 (precision 100 %, coverage 3.4 %).

# Results against the pre-registered targets

Measured live on 2026-12-05; audit samples with fixed seeds (details in the [evaluation](/evaluation/catalog-agent-evaluation.md)).

| Target (frozen before measuring) | Result | |
| --- | --- | --- |
| Active products without size ≤ 5 % (from 12.27 %) | 6.09 % | missed |
| Lupa without size ≤ 10 % (from 58.8 %) | 9.68 % | met |
| Sample of 50 filled sizes: ≥ 49 correct | 49 / 50 | met |
| Canonicals mixing units = 0 (from 1,375) | 0 | met |
| `price_spread` canonicals ≤ 150 (from 379) | 335 | missed |
| Unit split audit ≥ 90 % (n = 30) | 29 / 30 | met |
| Segment split audit ≥ 90 % (n = 30) | 28–30 / 30 after removing 10 format-only splits (26–27 before) | met |
| Watcher outliers > 10× median at least halved (≤ 197, from 395) | 300 | missed |
| No line of the reference baskets or saved recommendations left without products | 0 of 118 canonicals | met |
| Every model call in `llm_usage` | 1,294 DeepSeek and 2,480 Go calls logged, 0 errors | met |
| Every product and canonical embedded with the chosen model | yes | met |
| Embedding top-1 ≥ I14's 75.7 % | 33.6 % (48.0 % with product centroids) | missed |

The residual products without size are mostly non-food (El Corte Inglés, Aldi), fresh produce sold by the piece (Alcampo) and names with no size at all (Lidl, E.Leclerc flyer entries). The price spread and the outliers stay high because 146 segment splits are fewer than the 434 candidates: 109 were judged not splittable, 122 proposals were invalid (mostly a one-product group) and 37 touched reviewed matches. The embedding target was set against a catalog of 2,185 canonicals; with 37,692, 98 % of the sampled canonicals have a same-category sibling whose name extends theirs, so top-1 measures fragmentation more than the model.

# Consequences

* Comparisons inside a canonical are cleaner: no canonical mixes units, and the clearest segment mixtures are separated with a trace that can be undone by run or by split.
* Spend is visible per day and component: this iteration cost about USD 1.03 of DeepSeek (two segment runs, 1,294 calls) and about USD 0.24 of Go embeddings at list price (selection of three models plus the full re-embed), with no thinking tokens.
* **The catalog is not ready yet.** Splitting cannot fix fragmentation: 74 % of canonicals with products are singletons and split children can duplicate an existing sibling (19 of 1,519 children share a name with another canonical, for example «Yogur natural — yogur natural azucarado» next to «Yogur natural — azucarado»). Merging duplicates, identity versus preference attributes and centroid search are planned for [iteration 21](../../docs/planes/i21-catalogo-comparable-y-emparejado-autonomo.md).
* **Found in the final QA and fixed in this iteration (2026-12-06):**
  * **The rule matcher undid part of the splits.** `docker compose up` runs `smart-basket-match sync`, which derives each rule-matched product's canonical from its name and re-applies the author's decisions; both pulled the products a split had moved back into the source (477 products, 112 canonicals mixing units again). The rules, the imported decisions, the catalog agent's assignments and its taxonomy expansion now follow the active splits (`SplitRoutes`: by unit for unit splits, by the recorded product list for segment splits, along chains of splits), and an export writes the first canonical the human chose instead of a child's key. Merged children are not followed yet; iteration 21 must add that before merging. Re-run live twice: 0 canonicals mixing units, 0 moved products back in their source.
  * **Mercadona pack sizes.** Mercadona's `unit_size` is the whole pack (6 × 125 g arrives as 0.75 kg) while `base_quantity` is the size of one item, so 401 active packs showed their price per unit divided by the pack count (Hacendado natural yogurt, 6 × 125 g at 1.00 €, showed 0.22 €/kg). The adapter now divides by `total_units` (not by `pack_size`, which is the drained weight in canned fish) and the stored rows were corrected. It predates this iteration; the spread and outlier counts did not change, because both use the chain's own price per unit.
  * **Leaves without a parent.** The catalog agent's new-leaf action accepted a leaf when no parent followed from the products' chain sections, and 8 such leaves (Aldi non-food, Alcampo whiskies and supplements, Dia air fresheners; 1 December) appeared as top-level sections on the home page. The action now refuses a leaf without a parent; the 8 proposals were undone and their 56 products went back to review.
* **Found in the final QA, not fixed here:**
  * Stored sizes change only on the next ingestion of each chain: 98 Alimerka products, among others, still lack the pack the new parser reads («Yogur natural 120 g. pack 4» shows 24.08 €/kg).
  * Known parser gaps: «80 sobres x 5 grs» is read as 80 units, «pack 3 briks 20 cl» and «pack de 3 latas de 40 g» lose the pack, and bin-bag capacity («10 l») is read as content.
  * The console error «An unknown error occurred when fetching the script» comes from the service worker registration in the desktop app's built-in browser, which serves `sw.js` to a plain `fetch` but refuses the registration; Playwright's Chromium showed no console errors in I18.
* NFR-06 is unchanged from [0026](/decisions/0026-deepseek-agent-model.md): segment proposals send only public catalog data.

# Revisit when

* Iteration 21 merges duplicate canonicals: re-measure price spread, outliers and embedding top-1 with centroids before judging the model choice again.
* OpenCode Go changes its embedding models or terms for application traffic.
* A chain's ingestion changes the meaning of its size fields (the Mercadona pack contract above).
