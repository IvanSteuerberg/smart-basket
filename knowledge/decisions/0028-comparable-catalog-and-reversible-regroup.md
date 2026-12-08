---
type: Architecture Decision
title: "0028 Comparable catalog: identity keys, reversible merges and a regroup from product-level grouping"
description: A canonical is what the shopper writes on the list without thinking of the brand; only identity attributes separate canonicals; duplicates are merged reversibly; and, when patching the canonical layer proved not enough, the whole layer was rebuilt from a product-level grouping judged in batches outside the app and applied as a reversible regroup that pins its products against the name rules.
tags: [decision, catalog, matching, embeddings, llm, agents]
status: draft
generated:
  by: claude-code/claude-fable-5-2
  at: 2026-12-07T23:50:00+01:00
sources:
  - id: adr0004
    resource: /decisions/0004-canonical-product-model.md
    title: 0004 Canonical product model
  - id: adr0020
    resource: /decisions/0020-rule-based-canonical-matching.md
    title: 0020 Rule-based canonical matching and canonical baskets
  - id: adr0022
    resource: /decisions/0022-recommender-agent-and-system-agents.md
    title: 0022 Recommender agent and system agents
  - id: adr0027
    resource: /decisions/0027-canonical-split-and-go-embeddings.md
    title: 0027 Splitting broad canonicals, a shared size parser and OpenCode Go embeddings
  - id: catalog-eval
    resource: /evaluation/catalog-agent-evaluation.md
    title: Catalog agent evaluation
  - id: plan-i21
    resource: ../../docs/planes/i21-catalogo-comparable-y-emparejado-autonomo.md
    title: Plan de Iteración 21 (Spanish)
---
# Context

After iteration 20 ([0027](/decisions/0027-canonical-split-and-go-embeddings.md)) no canonical mixed units any more, but the catalog was too fine to compare prices. Measured on 2026-12-06 with the new `metrics` command, before any change: 63.5 % of the matched active products sat in a canonical sold by two or more chains (R1), 74.1 % of the canonicals with products had a single product (R2), and the right canonical was among the eight candidates of a new product in 72.7 % of a frozen gold set of 300 (R4). The cause was the `variant_key`: it carried brand lines, counts and formats next to what really changes the product, so every new combination opened a canonical.

The author fixed the granularity on 2026-12-06: a canonical is «what you would write on the list without thinking about the brand». The flavour separates; the brand line does not; size, pack and unit count never do. He also set the bar: two equal foods must never sit in different canonicals, and two different ones never in the same one. Cross-chain coverage and the singleton share are poor proxies for that, because long assortments (El Corte Inglés, Alcampo) sell products nobody else sells.

# Decision

* **Identity attributes, classified once** (`matching/attributes.py`, migration `0016`). Every `variant_key` token gets a class in `variant_attribute`: `identity` and `unit` separate canonicals; `preference` (brand line, range) and `size` (package amount, count, pack) do not. Rules classify what they can and a model the rest (10,973 tokens: 2,849 by rule, 1,191 by model, none left unclassified); an unclassified token counts as identity, so it can never merge two canonicals by mistake. Formats, ageing and calibres are identity. New canonicals are keyed by the identity part of the key only.
* **Reversible merges** (`agent/catalog_merge.py`, `canonical_merge`). `merge-keys` joins canonicals that share leaf, sold unit and identity key without a model; `merge-judged` and `merge-absorb` ask a model about near duplicates, the second across leaves and only for single-chain canonicals, accepting only unanimous answers over shuffled candidates. Every merge records its sources and products; `undo-merge` restores them. Rule runs, human decisions and the catalog agent follow `merged_into` to the live target.
* **Canonical vector = centroid of its products, and hybrid search** (`matching/embeddings.py`). The name vector moves to `name_embedding`; `embedding` holds the mean of the product vectors. Candidates for a new product come from reciprocal rank fusion of the vector search and `pg_trgm` over the name, after filtering by unit.
* **Autonomy gate and continuous blind audit** (`agent/catalog_gate.py`). The catalog agent assigns on its own only when the model picked the top-1 candidate of the hybrid search and its cosine reaches the stored τ; everything else goes to review. A blind judge samples what the gate let through, and τ rises one step when the rolling precision drops under 98 %. It never falls on its own.
* **A generic line accepts any canonical of its category** (recommender and web). «Yogur» alone is covered by any yogurt, with the shopper's usual choice preselected and one tap to change it.
* **Rebuild the canonical layer from the products, not from the canonicals.** After the key merges, the absorb pass and a cluster pass (19,117 products moved in four runs), whole-catalog blind audits still found an identical twin for 51.5 % of the sampled canonicals and 25 % of the multi-name canonicals impure. Patching canonicals could not reach the author's bar, so the layer was rebuilt bottom-up, outside the app:
  1. a model writes one attribute fiche per product (95,060 products), with criteria general to the 13 sections;
  2. products are grouped by fiche key, and a model judges blocks of at most 36 similar groups and returns the merge sets directly. Pairwise sweeps joined by union-find were dropped after a pilot: one vague group («Huevos M») bridged two different products;
  3. a guard pass looks for intruders in every changed group, a twin pass looks for the same product across the whole catalog, and a last pass names each group;
  4. a final pass over the 1,834 buckets of groups with the same or nearly the same name merges or renames them.
* **Apply the grouping as a reversible regroup** (`agent/catalog_regroup.py`, migration `0017`, `regroup --grouping` and `undo-regroup`). Each group reuses the free canonical that already holds most of its products, or opens one; the rest of its products move; emptied canonicals are retired into the group that took most of them. A group whose sized products disagree on the unit is rejected whole. Every move, rename and retirement is recorded, so `undo-regroup` puts back products, names, categories, variant keys and merges exactly.
* **A live regroup pins its products.** The name rules ([0020](/decisions/0020-rule-based-canonical-matching.md)) derive a canonical from the product name, and the regroup renamed the canonicals, so the first rule run would have rebuilt the old ones next to the new. While a regroup is not undone:
  * a matched product that the regroup moved, or that sits in a canonical the regroup created or renamed, is not touched by the rules nor by a decision re-applied from the decisions file;
  * the key a renamed canonical had before still names it, so the rules do not open a twin with the old name;
  * the rules do not place an unmatched product in a canonical the regroup created or renamed: those are finer than a rule key («Chocolate negro» became «Chocolate negro 85 % cacao»), so the gated catalog agent places it.
* **The unit of a canonical follows its products.** `canonical_product.base_unit` was written once, when the canonical was created, and a regroup that reused a canonical for products in another unit left it stale: 2,812 canonicals (10.6k products) carried a unit none of their products had, and the hybrid search, which filters candidates by that unit, never offered them to a new product. `sync_canonical_units` (`matching/catalog.py`) now sets it to the unit of the canonical's sized products after every rule run, regroup and undo.
* **A group of the grouping file may name its leaf** (`category_key`). The regroup moves the canonical there and records the previous leaf, so misplaced canonicals are corrected with the same reversible tool; an unknown key rejects the group.
* **The size parser reads what the closing read found wrong** (`ingestion/sizes.py`, third pass of `--resize`): a weight range («Pañales talla 4, 9-14 kg») is a description, not a size, unless the product is a whole piece; units spelled out (`mililitros`, `kilogramos`); a count followed by the size of the package or of each container («6 unidades 120 g», «6 latas de 33 cl»); an open weight bound («T7 (+15 kg) 60 uds», «hasta 3 kg») gives way to the count when the name has one.
* **Batch judging never spends the app's API.** `llm/offline.py` writes each request to a file and reads the answer from another, so the same command runs with any judge. Batches ran as single-shot calls with no tools and low reasoning effort, 10–15 in parallel, with DeepSeek V4.1 Flash through OpenCode Go for most stages and Claude Sonnet for the largest groups, the name buckets and the blind audits. The effort level is validated on a pilot with a blind audit and never changed halfway through a batch.

# Results

Live database, 2026-12-07, after regroup 3 (the whole grouping: 95,060 products in 30,680 groups, 48,449 products moved, 9,648 canonicals created, 20,383 renamed, 9,639 retired, none rejected) and regroup 4 (the name buckets: 2,982 products moved, 799 canonicals renamed, 1,671 retired, 182 merges rejected for mixed units). The targets are the figures proposed in the plan (§2); the author never approved them as final and reframed the goal as the two audited error rates. Details in the [evaluation](/evaluation/catalog-agent-evaluation.md).

| Measure | Before | After | Plan figure | |
| --- | --- | --- | --- | --- |
| R1 products in a canonical with 2+ chains | 63.5 % | 78.4 % (74,508 / 95,060) | ≥ 85 % | missed |
| R2 canonicals with a single product | 74.1 % (27,550 / 37,192) | 58.0 % (16,822 / 29,009) | ≤ 30 % | missed |
| R4 right canonical in the top 8 (gold, n = 300) | 72.7 % | 87.0 % (top-1 35.7 % → 49.7 %) | ≥ 95 % | missed |
| R5 precision of autonomous assignments | — | not measured | ≥ 98 % | open |
| R6 new products assigned without review | 56.6 % (1,460 / 2,578) | not re-measured after the regroup | ≥ 90 % | open |
| R7 lines of the author's lists priced in 3+ chains | — | not measured | ≥ 90 % | open |
| Multi-name canonicals judged pure (blind, Claude Sonnet, n = 200) | 75 % on 2026-12-06 | 96.0 % | 0 false merges | not yet |
| Canonicals with an identical twin (blind, Claude Sonnet, n = 150) | 51.5 % on 2026-12-06 | 5.3 % | 0 false splits | not yet |

Canonicals sold by two or more chains went from 6,722 to 10,669. No audited impurity mixed a dietary or allergy attribute, or a flavour.

## Corrections after the closing read

The closing read of the whole catalog (see the [evaluation](/evaluation/catalog-agent-evaluation.md)) was turned into corrections the same day. The stored sizes were repaired first (887 counts re-read as a weight or a volume, 201 weight ranges re-read, 28 of them left without a size). Then every candidate was judged with its products in front, by Claude Sonnet in batches, and applied as three more regroups:

* **Regroup 5, merges, names and units.** 1,246 candidate sets (every name held by two or more canonicals plus the readers' twins: 2,634 canonicals, 14,193 products) gave 1,076 merge groups; the 380 that joined different names went to a second judge told to refute them, who confirmed 364, and 1,060 were applied. Of 102 flagged names, 61 canonicals were renamed and 11 split by product (two air fresheners into 24 and 16 scents, «Mayonesa clásica con huevos camperos» into plain, gluten-free and gluten- and lactose-free). A new name that an existing canonical already had was merged with it when a judge saw the same product (13 of 22) and dropped otherwise. Every group was cut by the unit of its products: 1,909 groups, 1,398 products moved, 143 canonicals created, 598 retired, none rejected.
* **Regroup 6, leaves.** Of 721 canonicals in a catch-all leaf or reported as misplaced, 658 had a candidate leaf in their own unit among the leaves of their nearest canonicals; a judge moved 490 and 479 were applied.
* **Regroup 7, names told apart.** The 68 names still held by two canonicals in the same unit went to one more judge: 26 pairs were told apart by renaming («… congelada», «Perejil seco» / «Perejil fresco»). Its 22 merges were not applied, because an earlier judge had found each of them different or doubtful.
* **Regroup 8, units again.** A last gap of the parser (an open weight bound, «T7 (+15 kg) 60 uds», read as 15 kg) was closed and 24 products re-read; the nappies that became counts joined their twins (7 groups, 8 products moved, 3 canonicals retired). The script that cuts approved twins by unit can be run again after any size repair.
* **Regroup 9, by hand.** Cases the author pointed at, checked product by product: two pairs of size-6 nappies merged, a tinned «Judías verdes redondas» told apart from the frozen one and moved to its leaf, four names made exact, and 18 nappy canonicals moved to the leaf of their size (25 groups, 6 products moved, 3 canonicals retired). Every nappy sat in «Pañales talla 5» because a canonical created or renamed by a regroup inherits the leaf of the canonical its products come from, and the old name rules had put all nappies in one canonical. The same inheritance applies to the 9,793 canonicals the regroups created: their leaves were only corrected where a reader flagged them.
* **Listing speed.** Browsing took 0.7–0.9 s per page and 1.5 s per search, all of it SQL. Each listing now reads its page in one statement and the cards of that page in another, the search is answered by two trigram indexes on the folded names (migration `0018`; their expression must equal the one the API folds names with), and the order of the whole catalog is kept in the API process for 60 s, so a page without search or product filters is a slice of it. 104 requests gave byte-identical responses before and after with the cache off. Cached pages take 5–43 ms, the first one after expiry about 0.2 s and a search about 0.1 s; queries shorter than three letters cannot use the indexes and stay at 0.5–0.8 s. A regroup can take up to a minute to show in the listing order.

| Measure | At the closing read | After regroups 5–9 |
| --- | --- | --- |
| Canonicals with products | 29,010 | 28,551 |
| Canonicals mixing units (after the size repair) | 150 | 0 |
| Canonicals whose stored unit is not their products' | 2,812 | 0 |
| Names held by two or more canonicals | 842 | 690 |
| … of them with two canonicals in the same unit | 174 | 38 |
| Canonicals in catch-all leaves | 547 | 160 |
| Names that list alternatives («… o …») | 25 | 1 |
| R1 products in a canonical with 2+ chains | 78.4 % | 78.9 % (75,050 / 95,077) |
| R2 canonicals with a single product | 58.0 % | 57.7 % (16,464 / 28,551) |
| R4 right canonical in the top 8 (gold, n = 300) | 87.0 % | 94.0 % (top-1 49.7 % → 54.0 %) |

R4 rose mostly because the canonicals with a stale unit are offered again. The blind purity and twin audits were not repeated after these regroups.

# Consequences

* Prices are now comparable for most of the catalog, and every structural change of the iteration (merges, regroups) can be undone by id or by run. A binary dump taken before the regroup and another after it stay outside the repository.
* **The catalog is not yet at the author's bar.** About 4 % of the multi-name canonicals still mix two products and at least 5 % still have a twin (the audit draws its candidates with the same embedding model that built the groups, so it cannot see what that model misses). The blind audits were not repeated after the corrections above, so those two rates are the last measured ones.
* **Products that the chains measure differently are the false split that is left.** 661 names are still held by canonicals in two or three units (1,362 canonicals, 6,637 products, 1,461 of them on the smaller side; in 530 names the smaller side has one or two products): 389 names in `kg` and `ud`, 170 in `kg` and `l`, 71 in `l` and `ud`, 31 in all three. These sizes are read correctly; the chains describe the same product by different measures (ice cream by litres or grams, coffee capsules by count or weight, detergent by washes or litres, tortillas by pieces or grams), and a canonical never mixes units ([0027](/decisions/0027-canonical-split-and-go-embeddings.md)). About 390 of the smaller-side products give both measures in their name, which is where a conversion factor per canonical could be learned. The same cause hides 1,603 products from generic lines: they are measured by mass in a leaf measured by volume or the other way round (162 leaves, «Mayonesa» first), and a line never compares across dimensions.
* 38 names are still held by two canonicals in the same unit: the judges disagreed or could not tell from the product names. 160 canonicals stay in catch-all leaves because no candidate leaf was clearly right, and a handful of canonicals hold flyer or promotion entries that are not products.
* **R2 has a structural floor.** Most single-product canonicals are specialty items that one chain sells and nobody else does (El Corte Inglés and Alcampo carry the long tail); they are not duplicates, so the figure is reported but no longer used as a target.
* **New products are the open point.** The rules no longer place a product in a regrouped canonical, and the gated agent, measured before the regroup, assigned 56.6 % of the new products on its own. 1,180 active products are unmatched after the closing sync. Without a path that writes a fiche for each new product and looks its key up, the catalog will fragment again with every ingestion.
* A human decision made before a regroup does not override it. To correct a regrouped product, a new decision must be newer than the regroup, which the decisions file cannot express yet; until then the correction is another regroup or an undo.
* The daily worker has not run since the regroup. Its matching and catalog-agent steps must be re-checked against the regrouped catalog before it is switched on again.
* 113 live canonicals without products still carry a `gemini-embedding-001` vector; searches filter by model, so they are never compared.
* NFR-06 is unchanged: fiches and judgements send only public catalog data.

# Revisit when

* The path for new products exists: re-measure R4, R5 and R6 on products ingested after the regroup.
* A blind audit with a fresh seed finds more than 5 % of twins or impure canonicals after an ingestion.
* The author decides how a canonical holds products measured differently (a main unit plus a conversion factor learned from the products that give both measures, or a line that accepts both dimensions): it would merge the 661 names split by unit and revises the invariant of 0027.
* Human decisions need to override a regroup: add a date to the decisions file or a pin exception.
