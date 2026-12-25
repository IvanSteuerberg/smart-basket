---
type: Architecture Decision
title: "0036 Disjoint article types plus characteristics instead of the fine leaf tree"
description: The category tree becomes Section → Family → mutually exclusive article type (300–600 in all), and every other axis the leaves crossed (presentation, ripening, milk, variety, decaf, ageing…) is a characteristic; text lines and navigation clicks produce the same query (type or family, values, brand, diet, quantity); each family is consolidated reversibly by a table «old leaf → type + implied values» (migration 0032) that writes on the products what the leaf's name said without overwriting what they state, and the sibling-leaf links of decision 0030 are retired. Contrasted in Señal de Tiempo 12; moved to the app's database on 2026-12-23.
tags: [decision, catalog, taxonomy, characteristics, migration]
status: stable
generated:
  by: claude-code/claude-opus-5-6
  at: 2026-12-23T16:20:00+01:00
sources:
  - id: plan-i24
    resource: ../../docs/planes/i24-catalogo-por-caracteristicas.md
    title: Plan de la iteración 24
  - id: adr0015
    resource: /decisions/0015-seed-taxonomy.md
    title: 0015 Seed taxonomy
  - id: adr0030
    resource: /decisions/0030-canonical-listed-under-sibling-leaves.md
    title: 0030 A canonical listed under sibling leaves as well as its own
  - id: adr0031
    resource: /decisions/0031-canonical-characteristics.md
    title: 0031 Canonicals defined by the characteristics of their family
  - id: adr0035
    resource: /decisions/0035-navigation-sections-over-characteristics.md
    title: 0035 Catalog navigation by sections defined over characteristics
  - id: st12
    resource: ../../docs/memoria-prompts/entradas/diciembre.tex
    title: Señal de Tiempo 12, tipos de artículo disjuntos en lugar del árbol de hojas
  - id: st12-opus
    resource: ../../docs/memoria-prompts/fuentes/2026-12-15-st12-opus.md
    title: Señal 12, respuesta de Claude Opus con contexto del proyecto
  - id: st12-gemini
    resource: ../../docs/memoria-prompts/fuentes/2026-12-15-st12-gemini.md
    title: Señal 12, respuesta de Gemini 4 Neon por agy, sin contexto
  - id: migration-0032
    resource: ../../backend/src/smart_basket/db/migrations/versions/0032_category_consolidation.py
    title: Migration 0032, category consolidation
  - id: consolidation-service
    resource: ../../backend/src/smart_basket/agent/category_consolidation.py
    title: Consolidation plan, apply and undo
---
# Context

The category tree was born to match products and to resolve typed lists by leaf ([0015](/decisions/0015-seed-taxonomy.md)). Measured on 2026-12-15 it has 8,037 nodes and 7,965 leaves under 13 sections and 58 families, and three layers piled on it:

* **Leaves that cross axes.** «Queso gouda», «Queso en lonchas» and «Queso de oveja» are siblings; so are «Café molido» and «Café descafeinado», «Vino tinto» and «Vino tinto crianza», and even «bagel» and «bagels». 4,686 leaves (58.8 %) hold no canonical, 1,133 hold one and only 1,101 hold more than five. The largest families have hundreds of leaves (`fiambres` 401, `platos_preparados` 373, `conservas` 330, `quesos` 238, `cafe_infusiones` 224).
* **A patch for the crossing.** [0030](/decisions/0030-canonical-listed-under-sibling-leaves.md) lists a canonical under sibling leaves too; `canonical_category_link` holds 4,646 verdicts of models, 1,700 accepted.
* **Characteristics on top.** [0031](/decisions/0031-canonical-characteristics.md) gave every family closed characteristics and every product its values, and [0035](/decisions/0035-navigation-sections-over-characteristics.md) moved the shopper to sections and filters. But 896 of the 900 characteristics and 644 of the 726 sections are still tied to lists of leaves, and the preprocessor, the recommender and the entry agent still resolve against a leaf.

Both sources of Señal de Tiempo 12 found the target design standard: a product has one family in a PIM such as Akeneo (which fixes its attributes) and any number of navigation categories; a GS1 GPC brick holds each item once, with closed attribute values; Baymard calls a type or attribute turned into a category «over-categorization».

# Decision

* **Three levels, one type per product.** Section (13) → Family (58) → **article type**, mutually exclusive, 300–600 in all. A canonical belongs to exactly one type. Everything else a leaf said is a characteristic of the family, scoped to the types where it applies.
* **Type or characteristic, in this order.** (1) A trait that combines freely with the other axes of the same noun is a characteristic: `queso` + `leche = oveja`, not «Queso de oveja». (2) Things that need different characteristic schemas are different types: `queso` and `preparado_fondue`. (3) Things never substituted on a shopping list, with a different legal name, are different types even when GPC groups them: `atun`, `mejillones`, `esparragos`. The author asked on 2026-12-15 to apply it strictly: every fruit, vegetable, legume, nut and fish or seafood species is its own type (`melocoton_en_almibar`, never `fruta_en_almibar` + `variedad`), tea is `te` apart from herbal `infusiones`, and a mix with its own name (menestra, pisto) is a type. A type with fewer than five canonicals is reviewed, not forbidden.
* **One query for text and navigation.** A typed line («queso de oveja en lonchas») and a click produce `(article type or family, characteristic values, brand, diet, quantity)`. Bare lines keep the rule of 0031: they accept the family's ordinary values.
* **Reversible consolidation per family** (migration `0032`, `smart_basket.agent.category_consolidation`, `smart-basket-catalog-agent consolidate | undo-consolidation`). A family is moved by one reviewed table `{"family", "leaves": [{"old", "new", "implied"}]}`; an entry whose `new` is its `old` keeps that leaf as a type. The plan, read only, refuses a table that misses a category holding canonicals, names a type that is not a leaf of the family, or implies an unknown characteristic or value. Applying it:
  * moves every canonical of an old leaf to its type; a retired canonical that would meet a twin's name and variant there takes `variant_key = consolidated:<id>`; **two live canonicals that would meet block the plan** and are merged first with the duplicate protocol of 0031, never by the move;
  * writes the implied values on the products of the moved canonicals with `source = 'leaf_migration'` and `consolidation_id`, under a fixed precedence: a stated value is never overwritten; an `unknown` row, a value that only says it was not specified (`sin_especificar`, `no_especificado`) or no row gets the implied value; another value or `not_applicable` is a conflict, reported (those against `not_applicable` first, as they usually mean a misplaced product) and not written, unless the table lists the pair under `resolved` because a blind review by two models found the leaf right (the author's rule of 2026-12-15); a replaced row is written only while it still is what the plan saw;
  * sends a canonical listed under `canonicals` to its own type with its own values instead of its leaf's: a catch-all leaf («Otras conservas de pescado») is split one canonical at a time;
  * fills, on the products of a type's canonicals, the characteristics the type gains from the leaves it gathers and a product has no row for: the value the rules read in its name, otherwise `not_applicable`, which is what its old leaf said by not listing the characteristic. Without it the canonical's ordinary verdict turns unknown and a bare line drops it. The value a silent name gets is not used: `espresso` fits a capsule, not ground coffee;
  * gives a canonical the values of the old leaves it was linked to (accepted links only) when they agree with its own leaf; a disagreement writes neither and is reported;
  * removes the links into old leaves, and reports accepted links into a type that stays (a canonical under two types breaks disjointness);
  * warns when two old leaves go to the same type with the same implied values, since whatever told them apart is lost unless they are synonyms;
  * records every change and the row each value replaced, so `undo-consolidation` restores the family exactly. One consolidation is active per family (a revised table is applied after undoing the old one), and an undo is refused while a later merge, split or regroup works on the same canonicals: they are undone first, newest first.
* **Hybrid mode while families migrate.** `category_consolidation_leaf` maps each old leaf to `(type, implied values)`, and the readers that still work on old leaves translate through it until F3; families not consolidated keep their leaves:
  * the lexicon keeps the term of a consolidated leaf and weighs a moved canonical where it was, so a type that gathers many leaves does not take the words of another family's leaf («mejillones» stays on fresh mussels);
  * the recommender sends an old leaf to its type: the line takes the canonicals carrying every value the leaf's name implied, plus those the leaf held or was linked to, so a leaf with no value yet («Queso azul») keeps what it held. The implied values count as plain for that line, and on a type that gathers leaves the line's own words narrow the canonicals before the plain ones are chosen («manzanilla» on infusions);
  * a moved canonical's ordinary verdict is computed with the characteristics of its old leaf, so a value only the type separates («molida» on every ground coffee, a `reserva` read from the name) does not change what that leaf's lines take; an unknown verdict stays unknown on the line, and the old leaf decides, with the canonicals it held, whether the line keeps to its plain canonicals or takes its whole shelf; a leaf where none of the canonicals it held was plain by its own verdict keeps taking its whole shelf, since every product there carried what its name says («Pechuga de pollo»); a line follows the canonicals its leaf sent one by one to another type and those linked to its leaf that ended in another type;
  * a leaf kept as a type that other leaves or canonicals joined still means what it held: its own canonicals, the ones linked to it and the ones it sent away, not what joined it («Papillas» does not take every baby cereal);
  * navigation lists a moved canonical under the key of its old leaf, so the `leaves` rules of `sections_es.json` still hold;
  * the entry agent is not offered a consolidated leaf: a new product goes to the type, where the leaf's canonicals are.
* **How F2 builds each table** (2026-12-16, the author's night mandate of 2026-12-15). Ember proposes the table, Savant objects to it, and DeepSeek V4.1 Flash through Go arbitrates each objection; only accepted objections change the table. A family too large for one answer is proposed in parts (the leaves with products first, then the empty ones with the types already proposed). When a free model hangs on a request, DeepSeek answers that request instead, and the substitution is logged. Then:
  * a value the table needs and the schema lacks is added unless refuted; a value whose words already form another value reuses it, since two values with one form break the seed;
  * a leaf holding canonicals of several types (a catch-all) keeps its proposed type only when both models put at least half its canonicals there; otherwise it stays a type of its own, and every canonical both models place in the same type goes there under `canonicals`;
  * types of a family whose names start with the same noun are merged when both models agree, with the values that told them apart (eight vinegars become `vinagre` + `tipo`);
  * a new type named like an existing leaf of the family is that leaf, and a key another family already uses takes the family as a suffix in its key and its name (`pan_congelados`, «Pan (congelados)»), so search tells it from the other family's article of that name;
  * a leaf the proposal forgot that still holds canonicals stays a type of its own, or goes where a hand-written evidence entry says when it has children;
  * conflicts other than an unspecified value are audited blind by both models; agreed verdicts go to `resolved`, disagreements to the author;
  * types under 5 canonicals are reviewed after the family is applied: both models may merge one into a listed type of the family with the values that tell it apart, never a catch-all kept as its own type; agreed merges are read before they are applied (on 2026-12-16 three were refused: «Gin tonic» and «Spritz» into beer, protein toasts into the value that means toasted biscuits);
  * an article split across families against the seed's design (turrón in sweets and in bakery, olives in condiments and in snacks) is moved by a regroup into the family the seed names, with each value translated to that family's schema; every moved canonical gets an accepted link to the leaf it left, so that leaf's line keeps meaning it, except a canonical that was simply misplaced there (2026-12-16: 200 links, three left out);
  * a dispute between the leaf's value and the product's is settled for the leaf when the product's value comes from the rule, equals the characteristic's `silent` value and the product's name holds none of its forms: the name said nothing, so the leaf knows more (45 of 389 on 2026-12-16);
  * a value's forms are words that carry its meaning: a seed test refuses function words («de», «con») as forms and generic words («original», «premium», «clásico») on a value other than the ordinary one;
  * a seeded type keeps its own row when a leaf of its family has its name, and each apply warns when a category the seed renamed «(obsoleta …)» still holds canonicals, which navigation would hide;
  * each family is applied only when every answer it needs is in and the seed loads; after each batch the 116 battery lines, R1–R4, the pilot lines, the 2,531 lines named after each leaf and the navigation sections are measured against the state before F2.
* **What the database holds and what the repository holds.** The consolidation is data and is undone by command. The taxonomy (`taxonomy_es.json`), the characteristics' scope (`characteristics_es.json`, today `leaf_keys`) and the chains' category mappings are seed files under git: a pilot first adds the new type keys to them (harmless before the move), applies the table, and only removes the old keys at the end. An undo recomputes the verdicts of the type's own canonicals with the scope the seed then has, so taking a family fully back also reverts its seed commit and refreshes those verdicts.
* **Retiring decision 0030.** A link is redundant once both leaves are consolidated: its values have been inherited and its leaf is empty. 0030 is `deprecated` with `superseded_by` this decision; the table itself stays as the trail of the moved canonicals (see F3 below).

# What F3 settled (2026-12-23)

Built and checked on `smart_basket_i24dev`. With the author's approval the catalog was moved to the app's database (`smart_basket`) on 2026-12-23: migrations `0031`–`0036`, products remapped by chain and SKU, rehearsed on a copy and with the backup `smart_basket_pre_i24`.

* **Four migrations instead of one.** `0033` marks the characteristics widened onto a kept leaf and the canonicals that arrived from elsewhere; `0034` is the view `leaf_meaning` (what each old leaf still means); `0035` holds its indexes; `0036` clears flyer pages and «no picture» placeholders used as product photos. `canonical_category_link` **stays**: it carries the trail of the canonicals moved across families, and dropping it would empty the lines of the leaves they left. The old leaves also stay, as vocabulary for typed text, but nothing lists them.
* **Navigation reads types and values.** `sections_es.json` no longer names old leaves: a section is a set of types and values, every type of a family has a home section, and the `articulo` filter chooses the type. Families without a guaranteed home are a seed error.
* **When a value is ordinary.** Four in five of the canonical's products must agree (it was unanimity, which one misread product broke), «not said» counts as unknown and not as a value, and a value that only repeats its shelf's name («molde» on «Pan de molde») is ordinary. A shelf counts as having plain products only if they are in enough chains.
* **One key, two meanings.** A type may carry the key of an old leaf, and a typed line on that key means what the leaf held. So:
  * a catalog card sends its `canonical_id`, the line buys that canonical (following merges) and the shopper's edits to the line clear it;
  * a kept leaf whose own products are less than a tenth of the type that took its name was a drawer («Café», 6 products next to 1,641): its line means the type.
* **New products.** The entry agent looks a product up by its values and, when they cannot settle it, by its name; doubtful ones are judged by the model several at a time. A canonical of the same name whose values add nothing is judged instead of creating a twin. Products of the flyer drawers and those with an unknown separating value wait without a canonical.
* **Speed.** The recommender only translates the categories of the request instead of the whole catalog. Navigation and filters answer with a p95 of 37 ms.
* **The name wins over the leaf.** A value inherited from the old leaf gives way to one the product's name states for the same characteristic, when the two exclude each other («masa brisa» is not shortcrust).

# Deliveries and goals

| | Work | Goal |
|---|---|---|
| F0 | Señal de Tiempo 12, this decision, migration `0032` and the consolidation service | ST12 with two sources; `0032` upgrade/downgrade tested; apply and undo of a synthetic family restore it exactly |
| F1 | Pilot in `quesos`, `cafe_infusiones` and `conservas` (792 leaves) | About 45 disjoint types; 0 links left in the three families; the 116 rule lines of the battery and R1–R4 without regressions; entry agent and navigation tested |
| F2 | The other 55 families in 4 batches (Ember proposes the tables, Savant refutes, the author reviews each) | ≤ 650 types; 0 empty leaves; blind audit purity ≥ 97 % and 0 false merges in the twins found |
| F3 | Preprocessor, recommender, entry agent and sections on the single model; migrations `0033`–`0036` (the link table and the old leaves stay, see above) | `sections_es.json` without old leaves; every catalog card buys its own canonical; backend, web, `ruff` and `tsc` green |
| F4 | Final QA | Blind audit of 580 cases, p95 < 250 ms in navigation and filters, R1–R4 and the multi-axis battery without regressions, browser QA APROBADO on mobile and desktop |

Characteristic coverage of the active products stays ≥ 99 % after every family: every distinction an old leaf made exists as a characteristic with values.

A vague leaf that held no products («Leche sin especificar») means, for a general line, the whole type it went to and not the types of its other options.

# Consequences

* A canonical's identity is its type plus its separating values everywhere: matching, merging, the entry agent, the recommender and navigation use one key.
* Twins that lived in sibling leaves meet in one type and surface as plan errors or duplicate-guard candidates; the pilot measures how many.
* Each family can be taken back with one command while no later merge or regroup touches its canonicals.
* A bare general word means the common article, without a question: the seed says which leaves («usual»), so «queso» is sliced cheese and «pollo» a breast, and buys their ordinary products. The refinements stay as optional chips and a choice is remembered in the profile. A line that says more («queso de oveja», a brand) keeps its meaning, and a word whose usual leaves have nothing on sale takes the whole family.
* A type can move to another family with its characteristics and keep its id: `papeleria_juguetes` took the stationery, books and toys that sat in the paper and household families (migration `0038`).
* Filters over several characteristics replace a filter by leaf; `canonical_product.facets` (0031) is the materialized column, and a GIN index is added if p95 needs it.

# Revisit when

* A family's table needs a type with fewer than five canonicals that no rule justifies, or a characteristic list grows past about ten per type: the line between type and characteristic is redrawn for that family.
* The pilot shows the hybrid translation through `category_consolidation_leaf` is not enough for the preprocessor, and it has to be rewritten before F2.
