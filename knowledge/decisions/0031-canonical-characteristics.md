---
type: Architecture Decision
title: "0031 Canonicals defined by the characteristics of their family"
description: A canonical becomes its leaf plus the values of the characteristics that separate articles in its family (flavour, variety, filling, diet, shade…), extracted for every product by rules and two models that must agree; duplicates and mixed canonicals are then facts of the data, the entry agent places by lookup, and a line without a variant takes the family's ordinary values. Planned and approved by the author on 2026-12-11 and contrasted in Señal de Tiempo 11 (2026-12-12), which added three-state values with evidence and two free audit checks.
tags: [decision, catalog, matching, agents, taxonomy]
status: stable
generated:
  by: antigravity/gemini-4-neon
  at: 2026-12-15T11:20:00+01:00
sources:
  - id: adr0028
    resource: /decisions/0028-comparable-catalog-and-reversible-regroup.md
    title: 0028 Comparable catalog and reversible regroup
  - id: adr0029
    resource: /decisions/0029-comparable-unit-and-product-measures.md
    title: 0029 One comparable unit per canonical and every stated measure per product
  - id: adr0034
    resource: /decisions/0034-catalog-entry-agent.md
    title: 0034 New products enter the curated catalog through an agent
  - id: activity-log
    resource: ../../docs/registro-actividad/registro-actividad.tex
    title: Registro de actividad, 11 de diciembre de 2026
  - id: st11
    resource: ../../docs/memoria-prompts/entradas/diciembre.tex
    title: Señal de Tiempo 11, identidad de la ficha por características
  - id: st11-opus
    resource: ../../docs/memoria-prompts/fuentes/2026-12-12-st11-opus.md
    title: Señal 11, respuesta de Claude Opus con contexto del proyecto
  - id: st11-gemini
    resource: ../../docs/memoria-prompts/fuentes/2026-12-12-st11-gemini.md
    title: Señal 11, respuesta de Gemini 4 Neon (app web, sin búsqueda web)
---
# Context

A canonical is «what you would write on the list without thinking about the brand» ([0028](/decisions/0028-comparable-catalog-and-reversible-regroup.md)): the flavour separates, the brand line is a filter, and size, pack and count are compared by price per unit ([0029](/decisions/0029-comparable-unit-and-product-measures.md)). Today that rule lives in the models' judgement and in word lists read from names (`variant_key` tokens classed as identity, unit, preference or size).

That is not enough to reach zero duplicates and zero wrong merges:

* The entry agent ([0034](/decisions/0034-catalog-entry-agent.md)) placed the 2,203 products of the backlog, and a blind audit by three models (DeepSeek V4.1 Flash, SubQ Savant 1.4, Muse Ember 1.1) confirmed 3.5 % duplicated new canonicals and 8.7 % wrong joins. Eighteen of the 23 errors were judgement with no written rule: calibre, shade, fragrance, gift boxes, branded specialties. Each model is right most of the time alone, but they disagree with each other and with the catalog in about one case in ten. The author: if five models are needed to audit it, the catalogador does not work as it should.
* The catalog itself is inconsistent where no rule is written: it splits lipsticks by shade but keeps eyeshadow sticks together, and splits sardines and mussels by calibre although size never separates.
* The 7,757 canonicals made by regroups carry a technical `variant_key` (`regroup:N:i`), and the recommender treats them as a variant, so a line without a variant skips them. Tagging them from their names was tried on 2026-12-10 and undone: it made the real lists dearer (a petit suisse became «Nesquik snack», «Zumo» became a juice drink).
* The author asked on 2026-12-10 for navigation by sections like the chains' shops, without redundant leaves («Queso», «Queso en lonchas», «Queso gouda en lonchas»): sections as views over characteristics, with one-tap filters.

# Decision

Planned with the author on 2026-12-11 and approved by them, with the five rules below, and contrasted in Señal de Tiempo 11 (Claude Opus with the project's context, Gemini 4 Neon from its web app without it). Both sources found the design standard: a GS1 GPC brick with closed-value attributes, or a schema.org `ProductGroup` whose `variesBy` are the axes that do not separate.

* **Characteristics per family.** Each of the 58 second-level families gets a short list of characteristics with closed values and «no aplica». Each characteristic has one role:
  * **separates** canonicals: flavour, variety, filling, diet (gluten-free, lactose-free, 0 %), species, preparation (raw, cooked, smoked), cut, function, audience (children, pets), shade, fragrance, sales format (single item against a gift box or a bundle of different products);
  * **filter**: the brand line or range, the calibre;
  * **compared by price**: size, count and packs of equal units.
* **The author's rules (2026-12-11).**
  1. The calibre does not separate: it is a filter, like the size. The canonicals the catalog splits by calibre today are merged.
  2. A shade separates (hair dye, lipstick, make-up): each buyer buys their own.
  3. A fragrance separates, like a shade. «Colonia» with no fragrance takes any.
  4. Gift boxes and bundles of different products separate and get their own canonical, as the catalog already does.
  5. Packs of equal units (3 croissants, 6 beers) do not separate; they are compared per unit, the rule in force.
* **Values for every product.** Rules first (numbers, calibres, «sin gluten», known flavours), then two free models extract the rest independently; what they agree on is kept, a disagreement goes to a third (DeepSeek through Go key 2). Each value is stored with its source and model (a new migration), so it can be checked and redone. From the Señal:
  * a value has three states besides its key: «no aplica» (the schema says so), the ordinary value and «desconocido». The absence of a claim (sin gluten, sin lactosa, integral) is the ordinary value; the absence of a characteristic that partitions the product (shade, fragrance, the tuna's covering) is unknown;
  * a model gives the words of the name that state each value; a value whose evidence is not in the name counts as unknown;
  * an unknown value never merges or splits a canonical: it stays incomplete until resolved.
* **What a name's silence means (2026-12-12, first pilot).** Each characteristic stores the value a name that does not mention it gets (`silent`):
  * a claim («sin lactosa», «ahumado», «mate») gets its ordinary value;
  * a variety, species, can liquid or type of a food gets `sin_especificar`, its own value: «atún» is a legal name apart from «atún claro». An unspecified article never equals a written value, and the products that do not say it group together. Flavour is a claim here, because a flavoured food must say it in its legal name;
  * a shade or a fragrance gets none: a name without it was cut by the chain, and the value is unknown.
  Packaging (can, jar, bag) and packs of equal units are the single unit, by rule 5.
* **A characteristic only counts in the leaves where it distinguishes something.** A variety, species or type applies to a leaf only if the leaf's names write at least two of its values. Otherwise it is «no aplica» there: a list of tuna species says nothing in the artichoke leaf, and leaving it unknown would block every artichoke. The leaves are written into the schema, so rules, import and signatures agree.
* **A canonical is its leaf plus its separating values.** Two canonicals of one leaf with the same values are a duplicate by definition, and a canonical whose products differ in a separating value is mixed by definition. Both are fixed by reversible regroups (`regroup`, `undo-merge`), never by hand. Two free checks back the audit: products with the same EAN in two chains must have the same values, and a canonical whose price per unit spreads more than 3.5 times between its 10th and 90th percentile is looked at as possibly mixed. Leaves whose names already carry a value («Queso en lonchas» beside «Queso») can hold duplicates across siblings; they are reported apart, not merged automatically.
* **The entry agent places by lookup.** The model chooses the leaf and extracts the item's values; the canonical is the one with those values, or a new one made with them, which cannot duplicate. This extends [0034](/decisions/0034-catalog-entry-agent.md): its record, undo, retries and guards stay. With no judgement of «same article» left, Haiku alone can run it every night through the API (about 0.001 $ per product), without Opus.
* **The role comes from the rules, not from the model that proposed the schema (2026-12-12).** Reviewing every filter and price characteristic found 24 against the rules (the olive variety, the wine's designation, the size of a nappy, the cocoa percentage, a spirit's age). They separate now with `plain: any`, so a bare list line still accepts every value. A filter is only a calibre or a size.
* **No merge on a model's word.** Every merge a regroup would make passes the duplicate guard and is read before it is applied; doubtful ones are blocked per family. Two models agreeing that held canonicals are «the same» released nappies of sizes 7 and 8 and Iberian pork with ordinary pork.
* **A line without a variant takes the family's ordinary values** (natural, with gluten, whole…) instead of word lists, which also covers the canonicals made by regroups.
* **Providers.** The batch work (schemas, extraction, audits) runs on free models through Go (Muse Ember to propose, SubQ Savant to refute), with DeepSeek through Go key 2 in reserve and Claude through the author's subscription only where none of them serves; the API credit stays for production.

# Deliveries and goals

| | Work | Goal |
|---|---|---|
| E0 | This decision made stable, with its Señal de Tiempo | Señal written with two sources; status `stable` |
| E1 | Characteristics of the 58 families: Ember proposes them from the products, Savant refutes, only conflicts go to the author | Every leaf in use (3,267) has its family's list |
| E2 | Values of the 91,645 active products, by rules and two models | 100 % of the products with every separating characteristic filled or «no aplica»; no open disagreement |
| E3 | Mixed canonicals split, duplicates merged, all reversible | Zero mixed and zero duplicated canonicals by the data; a blind audit by three models confirms zero errors; the real lists R1–R4 cost the same or less, with no empty line |
| E4 | The entry agent places by lookup; the 370 products without a canonical and the Carrefour and Alcampo flyer offers are placed; the nightly entry is switched on | Audit at zero; every flyer offer has a canonical |
| E5 | Lines without a variant take the ordinary values | The battery of 132 typical lines and R1–R4 without empty lines and the same or cheaper |

Later, possibly in the next iteration: navigation by sections as views over characteristics. A clickable sketch with the live catalog of 2026-12-12 (cheeses, yoghurts and oils) is waiting for the author's review: 15, 13 and 6 sections in place of 89, 20 and 12 leaves; every canonical falls in at least one section, a section is a rule over values with the leaf filling a value the name does not say, and filters are one-tap chips with counts. Its rules live in `data/i21-work/nav/build.py` (local, as the catalog data is the chains'). The sketch showed two gaps to close before building it: 30 % of the cheese and yoghurt canonicals repeat another's name (the silent value, misread values, overlapping values and claims such as «sin gluten» on a processed cheese), and the cheese `variedad` lacks the common types (edam, manchego, havarti, feta…) because each has its own leaf; with sections as views the type has to be a value, so the sketch takes it from the leaf or the name.

# Where the work stands (2026-12-14)

* E0–E5 are merged in `feat/i21-catalogo-comparable` (local commits). The 58 schemas are in `seed/data/characteristics_es.json` and seeded in the live database.
* E2c and E3b ran in all 58 families: values by rules, Muse Ember and Haiku 5.5 (subscription) with SubQ Savant breaking ties, then reversible regroups per family. The local working material is in `data/i21-work/char/` (not versioned).
* The first blind audit (pilot, 280 cases) confirmed 52 errors, most of them twins left apart because their products lacked values after the schema grew; missing values were filled and the schema gaps closed (shade numbers, stout variety, gluten-free cheese, cold-cut presentation).
* The second blind audit of the pilot (another seed, 287 cases) confirmed 61 errors. 32 of its 54 twins differ only where one name is silent and the other states a value; the author chose option (c) on 2026-12-12 (models state the real value when the name is silent). The audit over all 58 families follows.
* Bare lines (E5b, migration 0028): a line that names a non-ordinary value takes the canonicals whose non-ordinary values are exactly the named ones; values the category's own name says do not count.
* A canonical whose products all state non-ordinary values of one characteristic is not ordinary even when those values differ (2026-12-13): a null verdict would let a bare line take it through its variant key.
* Values that are all ordinary agree for the verdict even when they differ (`not_applicable` counts as ordinary), and a characteristic whose `plain` is `any` never blocks the agreement (2026-12-13): «mermelada» and «confitura» are both what a bare line means, and a null verdict kept «Mermelada de fresa» out of the line that names it.
* A brand is never a value, a type included (author, 2026-12-13): a cheese sold under a brand name (La Cava Barus, Caprice des Dieux) takes its general type, and «cocacola» is a cola drink. A shopper who wants the brand filters by it (the navigation of Iteration 23 offers brands as a filter) or pins it on the list line. **Perfumery exception (author, 2026-12-14):** signature colognes whose commercial name *is* their scent formula (Heno de Pravia, Don Algodón, Agua Brava, Alma; 26 products) keep it as their fragrance value, because buyers do not treat different colognes as interchangeable and compare each one across chains.
* **93 unresolved pairs closed (2026-12-14):** all 93 pairs from `char/resolve-13-12/left.jsonl` were settled (`char/resolve_left93.py`), adding 42 genuine non-brand values to the schema (58 written, 35 already present).
* **Near-synonyms, E3b merges and readable names (2026-12-14):** 10 verified synonym pairs were folded (size labels `talla_grande`/`talla_mediana` → `talla_l`/`talla_m`, `vino.origen.sin_denominacion` → `sin_especificar`, `cinta_lomo` → `lomo`, `boletus_edulis` → `boletus`, and 5 air-freshener scent synonyms; 0 broken references in I23 `sections_es.json`), category-redundant flavours (`aceituna` on olive leaves, `whisky` on whisky leaves) were reset to silent, and 36 verified E3b merges were applied across 8 families (3 doubtful pairs blocked: Don Algodón, Kalamata DOP, Suave vs Clásica). Fixing `readable_names.py` (`says()` requiring all content words and guarding `sin`/`no`/`con`, `PHRASE` / first-clause fallback for ` o `/`, ` labels, and stripping foreign split modifiers) applied 1,034 renames and cut repeated-name groups from **797 → 285** (`named`: 681 → 205, `incomplete`: 101 → 50, `ordinary`: 4 → 2, `twins`: 28) in 17 s with zero LLM calls.
* **Full-catalog 3-model blind audit (2026-12-14, `char/blind-full-14-12`, seed `20261214`):** 580 cases (5 purity + 5 twins per family across all 58 families; DeepSeek V4.1 Flash on Go key 2 judged 74/74 requests at 0 % net monthly quota bump, SubQ Savant 1.4 and Muse Ember 1.1 confirmed all 166 flags free). Results: **18 / 290 confirmed purity issues (93.8 % purity)** and **62 / 290 confirmed twin flags**, of which **12 were `huevos` calibre false alarms** because `blind_audit.py`'s prompt did not yet state the 2026-12-12 egg-calibre rule (now updated). Excluding those 12 leaves **50 / 278 twins (18.0 %)**: 30 differ on a single silent-vs-stated characteristic, 9 share the same signature and are held by `dup_guard`, 5 are incomplete/mixed, and 6 differ on 2–3 characteristics.
* **Checks green (2026-12-14):** 132-line rules battery (116 rule lines compared against `battery-13-12f.json`, 0 regressions), R1–R4 replay (0 missing lines; R1 15.57 / 18.39 €, R2 38.05 / 37.92 €, R3 18.72 / 20.93 € — car only reflects the Dec 13 Lidl flyer expiring on Dec 14, R4 12.41 / 12.93 €), and 306 `tests/seed` + `tests/matching` tests pass. `smart-basket-backend:dev` updated and `migrate`/`api` containers recreated (`0 removed, 0 kept` on seed).
* **Second cleanup pass, entry agent & fresh 58-family blind audit (2026-12-14 night):**
  * **121 more duplicate canonicals retired + 30 purity splits applied** across 3 batches (`Batch 1` blind-audit purity fixes + 22 verified duplicates; `Batch 2` blind 3-model round `named-14-12b` on 257 repeated-name groups retiring 27 duplicates + 7 `limpieza` fragrance splits; `Batch 3` overriding 77 verified `mismo` groups blocked by stale `source='rule'` values + 8 twin pairs + 18 `limpieza` WC-gel fragrance splits, 0 rejected; `pescado_fresco` `1097` congrio/gallo mix separated). Repeated-name groups dropped further from **285 → 170** (`named`: 113, `twins`: 17, `incomplete`: 40, `ordinary`: 0), and `readable_names.py` now also guards against DB unique constraints on merged/inactive canonicals and strips `"sin especificar"` leftovers.
  * **Entry agent (`entry/book-14-12`, free Ember + Savant, 0 € API / 0 % Go monthly quota):** placed **255 active products** (136 into existing canonicals + 119 new canonicals, including the 10 real products ejected by the Dec 11 blind audit), cutting unmapped active products from **406 → 151** (**99.84 %** of all 91,650 active products mapped; remaining 151 are mostly multi-variety flyer lines, non-food bazaar items, unit-mismatch guards, or incomplete deodorant/paper shades/scents).
  * **Fresh 58-family 3-model blind audit (`char/blind-full-14-12b`, unseen seed `20261215`, updated egg-calibre prompt):** 580 cases (DeepSeek V4.1 Flash 74/74, monthly quota unchanged at 41 %; Savant + Ember 169/169 free). **Purity improved from 93.8 % (18/290) → 96.9 % (9/290)** (and the single species mix caught, `1097` gallo/congrio, was fixed immediately); unique canonicals with a confirmed twin flag: **56 / 290 (19.3 %)** (mostly silent-vs-stated values, calibre/weight in names, or packaging variants).
  * **Regression catches & final checks:** `battery_rules.py` caught `queso en lonchas` dropping 111 → 94 after `held2` re-wrote `para_sandwich` on 15 plain sliced cheeses (reverted immediately -> back to 13 canonicals / 111 products) and canonical `78` (`Chocolate negro 85% cacao`) carrying a legacy empty `variant_key` that hijacked `"chocolate negro 70%"` (fixed to `'85%|negro'`). Final checks green: 116-line battery (0 regressions vs `battery-14-12a`), R1–R4 identical costs and 0 missing lines, 306 `tests/seed` + `tests/matching` pass, and `catalog/catalog-snapshot.json` exported (33,655 canonicals, 99,366 products). Nightly entry remains off (`CATALOG_ENTRY_ENABLED=false`) pending author go-ahead.
* **Final targeted cleanup pass & I23 QA APROBADO (2026-12-15):**
  * Applied Batch 4 across 32 families (`0 rejected`): retired ~60 more confirmed blind-audit duplicate canonicals (including artichoke heart & salt-cod calibres, `1906 Red Vintage` ×4, `Carlsberg` ×3, `7Up Zero` ×3, `Skip Ciclos Cortos` ×3, `KH-7` spray + refill, `Micolor` ×3, `Salsa brava` ×3, `Mango universal` ×3, `Limpiador WC` equal-unit pack) plus purity splits (`15080` Mini fuet `sin_gluten`, `990` Perfumador ropa `fragancia`). Active canonicals dropped from `31,225 → 31,169`.
  * Fixed 13 broken size/unit parses (`L'OR` ×6 capsules `kg→ud`, `Hellmann's` `+10 ml` → `450`/`210 ml`, `Kellogg's Variety` `pack_count=8`, ECI weighed fruit/seafood `1 kg`, `Revitalift` neceser `1 ud`) + 24 `waiting:unknown` real supermarket items and placed **14 more products** via free entry agent (`0` errors, `0%` rolling quota): unmapped active products dropped **406 → 151 → 137** (**99.85 %** of all 91,650 active products mapped).
  * Final verification green: 116-line rules battery (`0` regressions; gains on `café en cápsulas nespresso` +4, `mayonesa hellmann's` +2, `cereales kellogg's` +1, `manzanas` +1, `nesquik` +1, `bolsas de basura` +1, plus retired duplicates on `estropajo` and `fregona`), R1–R4 0 missing lines, 306/306 `tests/seed` + `tests/matching`, and `catalog/catalog-snapshot.json` exported (**33,599 canonicals, 99,379 products**).
  * **I23 Browser QA (`smart_basket_i23qa_1512`, `docs/qa/2026-12-14-qa-i23.md`):** **APROBADO (6/6 flows PASS)** — 59 options in `#desktop-sub`, 24/24 green «Oferta» pills in both *Por producto* and *Por supermercado*, *Despensa* 0 stuck skeletons, *Quesos* brand filter (`García Baquero`) preserved end-to-end into `POST /api/recommendations`, `Cambiar` HTTP 200 (0 HTTP 422), and Mobile `375×812` 0 px overflow.

# Consequences

* Placing, merging and splitting become comparisons of stored values; an error has a cause that can be found (a wrong value, a missing characteristic) and fixed in the data.
* The schema is the catalog's written criterion; a new chain or a new region adds products, not rules.
* Extraction costs one pass over the catalog on free models, and one small call per new product afterwards.

# Open for the author

None — all earlier open questions were resolved and confirmed:

* **2026-12-12:** prudent separation choices kept (egg calibre, organic, labels, sizes, shades, cleaning fragrances, assorted packs, gift packs); bare «Leche» accepts whole milk; silent values resolved with option (c) (two models infer the product's real value).
* **2026-12-14:** signature colognes (Heno de Pravia, Don Algodón, Agua Brava, Alma; 26 products) keep their own scent name as their `fragancia` value (perfumery exception to the brand rule).

# Revisit when

* A family needs a characteristic its list lacks: the list grows and only that family's products are extracted again.
* A rule of the author meets a case it does not cover: the case goes to the author once, as a rule.
