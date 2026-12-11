---
type: Architecture Decision
title: "0031 Canonicals defined by the characteristics of their family"
description: A canonical becomes its leaf plus the values of the characteristics that separate articles in its family (flavour, variety, filling, diet, shade…), extracted for every product by rules and two models that must agree; duplicates and mixed canonicals are then facts of the data, the entry agent places by lookup, and a line without a variant takes the family's ordinary values. Planned and approved by the author on 2026-12-11; the Señal de Tiempo is still to do.
tags: [decision, catalog, matching, agents, taxonomy]
status: draft
generated:
  by: claude-code/claude-opus-5-5
  at: 2026-12-11T19:30:00+01:00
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
---
# Context

A canonical is «what you would write on the list without thinking about the brand» ([0028](/decisions/0028-comparable-catalog-and-reversible-regroup.md)): the flavour separates, the brand line is a filter, and size, pack and count are compared by price per unit ([0029](/decisions/0029-comparable-unit-and-product-measures.md)). Today that rule lives in the models' judgement and in word lists read from names (`variant_key` tokens classed as identity, unit, preference or size).

That is not enough to reach zero duplicates and zero wrong merges:

* The entry agent ([0034](/decisions/0034-catalog-entry-agent.md)) placed the 2,203 products of the backlog, and a blind audit by three models (DeepSeek V4.1 Flash, SubQ Savant 1.4, Muse Ember 1.1) confirmed 3.5 % duplicated new canonicals and 8.7 % wrong joins. Eighteen of the 23 errors were judgement with no written rule: calibre, shade, fragrance, gift boxes, branded specialties. Each model is right most of the time alone, but they disagree with each other and with the catalog in about one case in ten. The author: if five models are needed to audit it, the catalogador does not work as it should.
* The catalog itself is inconsistent where no rule is written: it splits lipsticks by shade but keeps eyeshadow sticks together, and splits sardines and mussels by calibre although size never separates.
* The 7,757 canonicals made by regroups carry a technical `variant_key` (`regroup:N:i`), and the recommender treats them as a variant, so a line without a variant skips them. Tagging them from their names was tried on 2026-12-10 and undone: it made the real lists dearer (a petit suisse became «Nesquik snack», «Zumo» became a juice drink).
* The author asked on 2026-12-10 for navigation by sections like the chains' shops, without redundant leaves («Queso», «Queso en lonchas», «Queso gouda en lonchas»): sections as views over characteristics, with one-tap filters.

# Decision

Planned with the author on 2026-12-11 and approved by them, with the five rules below. The Señal de Tiempo (the agent in the session and Gemini 4 Neon through `agy`) comes first in the work, before anything is built.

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
* **Values for every product.** Rules first (numbers, calibres, «sin gluten», known flavours), then two free models extract the rest independently; what they agree on is kept, a disagreement goes to a third (DeepSeek through Go key 2). Each value is stored with its source and model (a new migration), so it can be checked and redone.
* **A canonical is its leaf plus its separating values.** Two canonicals of one leaf with the same values are a duplicate by definition, and a canonical whose products differ in a separating value is mixed by definition. Both are fixed by reversible regroups (`regroup`, `undo-merge`), never by hand.
* **The entry agent places by lookup.** The model chooses the leaf and extracts the item's values; the canonical is the one with those values, or a new one made with them, which cannot duplicate. This extends [0034](/decisions/0034-catalog-entry-agent.md): its record, undo, retries and guards stay. With no judgement of «same article» left, Haiku alone can run it every night through the API (about 0.001 $ per product), without Opus.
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

Later, possibly in the next iteration: navigation by sections as views over characteristics, with a sketch of cheeses, yoghurts and oils.

# Where the work stands (2026-12-11)

* Merges 12037–12044 joined eight duplicated canonicals of the entry agent into the ones that existed (`undo-merge` reverses them).
* Thirteen products the audit found in the wrong canonical were released; each has a `catalog_entry` row with model `audit`, waiting for this decision.
* 370 active products have no canonical: 242 of the backlog, 115 the agent left out with their reason and the 13 released. The answers Muse Ember gave for the 242 are kept locally and were not applied: they would enter with the error rate above.
* The nightly entry is off (`CATALOG_ENTRY_ENABLED=false`).

# Consequences

* Placing, merging and splitting become comparisons of stored values; an error has a cause that can be found (a wrong value, a missing characteristic) and fixed in the data.
* The schema is the catalog's written criterion; a new chain or a new region adds products, not rules.
* Extraction costs one pass over the catalog on free models, and one small call per new product afterwards.

# Revisit when

* A family needs a characteristic its list lacks: the list grows and only that family's products are extracted again.
* A rule of the author meets a case it does not cover: the case goes to the author once, as a rule.
