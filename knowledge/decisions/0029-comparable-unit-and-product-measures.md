---
type: Architecture Decision
title: "0029 One comparable unit per canonical and every stated measure per product"
description: A canonical holds the products of one item whatever measure each chain states, and compares them in the unit most of them state; each product keeps every measure it states and no measure is ever estimated; a product sold by the piece is one unit; a shopping line without a quantity buys the lowest price per kilo around the usual pack.
tags: [decision, catalog, matching, sizes, optimizer]
status: draft
generated:
  by: claude-code/claude-fable-5-2
  at: 2026-12-08T17:45:00+01:00
sources:
  - id: adr0010
    resource: /decisions/0010-covering-quantities-with-packs.md
    title: 0010 Covering quantities with packs
  - id: adr0027
    resource: /decisions/0027-canonical-split-and-go-embeddings.md
    title: 0027 Splitting broad canonicals, a shared size parser and OpenCode Go embeddings
  - id: adr0028
    resource: /decisions/0028-comparable-catalog-and-reversible-regroup.md
    title: 0028 Comparable catalog and reversible regroup
  - id: catalog-eval
    resource: /evaluation/catalog-agent-evaluation.md
    title: Catalog agent evaluation
---

# 0029 One comparable unit per canonical and every stated measure per product

## Context

Chains state the size of the same product in different measures: mayonnaise by weight or by volume, coffee capsules by count or by weight, detergent by washes or by litres, a lettuce head by the piece or by its minimum weight. Decision [0027](/decisions/0027-canonical-split-and-go-embeddings.md) kept a canonical to one unit, so after the regroup of decision [0028](/decisions/0028-comparable-catalog-and-reversible-regroup.md) 661 names were still held by canonicals that differed only in the unit, and 1,603 products sat outside the dimension of their leaf.

The author ruled out estimating a measure from another (a learned grams-per-unit factor): a wrong factor gives a wrong price per kilo with nothing on screen to show it. Three symptoms on the author's real lists set the rest of the decision: a line "atún" bought two 52 g tins at 18 €/kg next to a 195 g tin at 10.7 €/kg, a line "lechuga" took the dearer of the heads a store sold because the cheaper ones stated a weight, and whole heads shared a canonical with bags of cut leaves.

## Decision

1. **Every measure a product states is stored** (migration `0019`). `chain_product.measures` holds, per unit (`kg`, `l`, `ud`), the total of the package as the size and the name give it. `base_quantity`, `base_unit` and `pack_count` remain the size a product is compared by; `stated_quantity`, `stated_unit` and `stated_pack_count` keep the chain's size only when the product is compared in another measure.
2. **A canonical is compared in one unit, the one most of its active products state** (`smart_basket.matching.comparable`). A tie goes to the count when the leaf is covered by the piece and every product that states a count is one whole piece; then to the unit more products are sold by, the unit of the leaf and the current unit.
3. **A product is compared in the unit of its canonical only when it states that measure.** Otherwise it keeps its own size, is listed with its canonical and is not compared by unit price. No measure is ever estimated.
4. **A product sold by the piece is one unit** when the chain says so without a count: `unidad`, `und`, `ud` in the name (not after an ordinal or a slash) or a packaging that starts with `pieza`. A name with no other size becomes `1 ud`; a name that also states a weight keeps the weight as its size and gains the unit as a second measure.
5. **Whole pieces and cut bags are different canonicals.** A lettuce head and a bag of washed leaves are not the same item; the head is compared by the piece and the bag by the kilo.
6. **A line without a quantity on a leaf sold by weight or volume buys around the usual pack.** The usual quantity is the leaf's `default_quantity` or, without one, the lower median of the packs on sale as the shopper takes them from the shelf (three tins of 80 g are one pack of 240 g). The optimizer then takes the lowest price per kilo or litre inside the band of decision [0010](/decisions/0010-covering-quantities-with-packs.md). Packs sized only by count cannot be compared by weight and do not take such a line while the store sells one that states it.
7. **The size repair reads the same text as the ingestion** (`size_text`: name plus packaging for El Corte Inglés), so a size the chain writes in the packaging is no longer lost.

## Consequences

* Live catalog on 2026-12-08: 27,615 canonicals with products, no name held twice, 969 products compared in another measure than the one they state, and 1,020 sized products (571 canonicals) that do not state the unit of their canonical: 328 by count in a weight canonical, 206 by volume in a weight one, 194 by weight in a volume one, 167 by weight in a count one, 111 by volume in a count one and 14 by count in a volume one.
* The size repair filled 1,094 products that had no size (997 of El Corte Inglés, whose packaging gives `1 unidad`, `24 cápsulas` or `87 dosis`); 4,381 active products still state none.
* Lettuce heads of eight chains are compared by the piece; regroup 20 split the bags of cut iceberg, romaine, trocadero and curly endive from the heads.
* On the author's three real lists nothing is missing. "Atún" is the 195 g tin, "lechuga" the cheapest head of the store, and lines such as "yogur" or "natillas" buy a pack of four or six instead of one single pot. The totals rise because of that (16.07 → 17.25 €, 39.65 → 42.31 €, 20.98 → 21.10 € by car): the earlier totals bought less product.
* A whole piece whose chain states only a weight (Mercadona's trocadero filed as `Paquete`, Carrefour's "250 g aprox") stays compared by weight and off the unit of its canonical.

## Revisit when

* The author approves estimated conversions for the products that state only one measure.
* The adapters read the structured piece information some chains publish (Mercadona's approximate size per piece), which would settle the whole pieces that state only a weight.
