---
type: Architecture Decision
title: "0035 Catalog navigation by sections defined over characteristics"
description: Each of the 58 families is split into 5 to 15 navigation sections that are rules over a canonical's leaf, values and name, not containers, so a canonical can show in several; each family declares one-tap filters over its characteristics with counts, and a line added from a filtered view is a structured line the recommender resolves to the cheapest article of that view.
tags: [decision, catalog, navigation, ux, characteristics]
status: draft
generated:
  by: claude-code/claude-opus-5-5
  at: 2026-12-12T15:10:00+01:00
sources:
  - id: adr0031
    resource: /decisions/0031-canonical-characteristics.md
    title: 0031 Canonical characteristics
  - id: plan-i23
    resource: ../../docs/planes/i23-navegacion-por-secciones.md
    title: Plan de la iteración 23
---
# Context

The catalog has 13 sections, 58 families (level-2 categories) and about 8,000 leaves. The web app lets a shopper pick a leaf from a list of about 137 per family, which nobody can use, and it has no filter over what an article is (the type of a cheese, its milk, its ripening), only brand, private label, diet, offers and price. Decision [0031](/decisions/0031-canonical-characteristics.md) gave every family closed characteristics and every product its values, and its sketch of cheeses, yoghurts and oils showed that a family reads well as a dozen sections defined by those values. The author asked on 2026-12-12 for the easiest, most intuitive and most complete navigation possible, next to the free-text lists.

# Decision

- A **navigation section** of a family is a rule over a canonical's leaf, its values (`canonical_product.facets`) and its name, written in `seed/data/sections_es.json`: `leaves`, `values`, `name`, and `all`, `any`, `not` to combine them. Sections are views, so a canonical can show in several, and every canonical of a family must show in at least one.
- Each family declares its **filters**: a characteristic offered as one-tap values (`pick`) or a single value as a switch (`flag`). Every filter value shows how many canonicals it leaves, counted with the other filters applied, and the app never offers one that leaves none. Brands are offered the same way.
- `canonical_product.facets` keeps the values of a canonical's active products, refreshed with `ordinary` and `unusual` after every catalog change and every night, so the API filters without aggregating product rows.
- A line added from a filtered view («cualquier queso de vaca en lonchas») keeps the view (family, section, values) and a readable text; the recommender resolves it to the cheapest article by unit price inside that view, and the same text written by hand reaches the same canonicals.

# Consequences

- The quality of the navigation is the quality of the catalog: repeated canonicals and values a name leaves silent show as repeated cards and filters that miss products, which is why the catalog cleanup of Iteration 21 runs over every family first.
- Sections are data, reviewed like the characteristics: a model proposes them, a second one refutes them, and a coverage report proves that no canonical is left out and no section is empty.
- The category tree stays for matching and the recommender; the shopper no longer sees leaves.

# Revisit when

- A family needs more than 15 sections to read well, or a filter is used so little that it only adds noise.
