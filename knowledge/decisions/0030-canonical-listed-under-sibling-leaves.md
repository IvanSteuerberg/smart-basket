---
type: Architecture Decision
title: "0030 A canonical listed under sibling leaves as well as its own"
description: A canonical keeps one leaf but can also be listed under sibling leaves whose name it fulfils («Queso gouda en lonchas» in «Queso gouda» and in «Queso en lonchas»); a name rule proposes the candidates, two judges screen them, Opus decides, and a coverage check counts what has no verdict yet.
tags: [decision, catalog, taxonomy, search, recommender]
status: deprecated
superseded_by: /decisions/0036-disjoint-article-types-and-characteristics.md
generated:
  by: claude-code/claude-opus-5-5
  at: 2026-12-23T05:15:00+01:00
sources:
  - id: adr0028
    resource: /decisions/0028-comparable-catalog-and-reversible-regroup.md
    title: 0028 Comparable catalog and reversible regroup
  - id: adr0029
    resource: /decisions/0029-comparable-unit-and-product-measures.md
    title: 0029 One comparable unit per canonical and every stated measure per product
---

# 0030 A canonical listed under sibling leaves as well as its own

## Context

The leaves of a group cut the same products two ways. Cheese has leaves by variety («Queso gouda», «Queso edam», «Queso cheddar») and a leaf by format («Queso en lonchas»); coffee has «Café molido» beside «Café descafeinado»; wine has «Vino tinto» beside «Vino tinto crianza». A canonical lives in one leaf, so a search or a shopping line for «queso en lonchas» never saw the gouda, edam or cheddar slices filed under their variety, and «vino tinto» never saw a crianza. The author found it with two examples on 2026-12-09 and asked for a general answer, not one example at a time.

A rule over the live catalog shows the size: 553 leaves with canonicals name two words or more that 3,770 canonicals of their sibling leaves also say (4,699 pairs, 18,770 products). Many pairs are right (gouda slices are sliced cheese), and many are not (flavoured water is not «Agua mineral», children's toothpaste is not what «Pasta de dientes» means on a list).

## Decision

1. **A canonical keeps one leaf and can be linked to sibling leaves** (migration `0020`, table `canonical_category_link`). A link with `accepted` true lists the canonical under that leaf too: the product and canonical listings, the leaf counts of the catalog tree, a search that names the leaf and the generic shopping lines of the leaf and of the categories above it. A promotion on a category still reaches only its own subtree.
2. **A name rule proposes the candidates** (`smart_basket.matching.links`). A leaf whose folded name says two content words or more, and holds canonicals, takes as candidates the canonicals of its sibling leaves whose name says all of them, with plural and gender folded. A leaf that names alternatives («curado y semicurado») proposes nothing.
3. **Two judges of different models and a stricter Opus check accept a candidate.** The criterion: the canonical is what the leaf names, and someone who writes that name on a list without more detail would be well served by it. Opus decides every candidate at least one judge accepts: one of every seven candidates the judges split on was plainly right («Salsa mexicana de queso» for «Salsa de queso»), so a split alone does not turn it down. A candidate both judges turn down, or Opus turns down, is turned down. Turned-down candidates are stored with `accepted` false, so they are not asked again.
4. **A coverage check counts the candidates without a verdict** (`smart-basket-catalog-agent links-check`). It gives the products a leaf may still miss; new products bring new candidates, and the check tells when to judge again.
5. **A union across sibling leaves keeps the other leaf listing the survivor.** When twin canonicals of two sibling leaves are joined, the survivor stays in the leaf of the canonical with the most products and is linked to the other.
6. **The catalog snapshot carries the links** (format 3) and `finish` restores them.

## Consequences

* Searching or browsing «Queso en lonchas» lists the sliced cheese of every variety; «Queso gouda» lists gouda in every format.
* A generic line can now buy a linked canonical when it is the cheapest of the leaf; the judges' criterion is what keeps that safe.
* Every listing that filters by category pays one more indexed lookup.

## Revisit when

* The tree is rebuilt so that format leaves sit above variety leaves, or the reverse; links would then be the tree itself.
* Candidates appear between cousins (same grandparent), which the rule does not look at.
