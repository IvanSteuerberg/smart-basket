---
type: Architecture Decision
title: "0029 One comparable unit per canonical and every stated measure per product"
description: A canonical holds the products of one item whatever measure each chain states, and compares them in the unit most of them state; each product keeps every measure it states and no measure is ever estimated; a product sold by the piece is one unit; a shopping line without a quantity buys the lowest price per kilo around the usual pack.
tags: [decision, catalog, matching, sizes, optimizer]
status: draft
generated:
  by: codex/gpt-6
  at: 2026-12-27T09:23:00+01:00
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
6. **A line without a quantity on a leaf sold by weight or volume buys around the usual pack.** The usual quantity is the leaf's `default_quantity` or, without one, the lower median of the packs on sale as the shopper takes them from the shelf (three tins of 80 g are one pack of 240 g). The optimizer then takes the lowest price per kilo or litre inside the band of decision [0010](/decisions/0010-covering-quantities-with-packs.md). Packs sized only by count cannot be compared by weight and do not take such a line while the store sells one that states it. Such a line may also take a bigger pack, up to twice the usual quantity (`family_band_max`), but only when its price per kilo or litre beats every pack of the usual size by more than the near-tie margin; with nothing of the usual size on sale the fallback picks as before (2026-12-11, the author's rule: the family format when it saves). Replaying the real lists, every bigger pack chosen was cheaper by the kilo (coffee 500 g at 8.80 €/kg against 10.00, shampoo refill 750 ml at 2.52 €/l against 4.75).
7. **The size repair reads the same text as the ingestion** (`size_text`: name plus packaging for El Corte Inglés), so a size the chain writes in the packaging is no longer lost.
8. **A pack with free units or extra content is its whole contents** (`sizes.promo_pack_size`, applied to every observation before it is stored). The price pays for all of it: «30 uds + 30 uds gratis» is 60 tablets, «4+2 rollos» 6 rolls, «330+70 ml» 400 ml, «600 g + 33% gratis» 798 g, «2 x 192 gr + 145 g» 529 g. Free units of an item measured by weight or volume add to the pack only when they are cans or bottles («18 + 6 latas»), follow a lot («lote 2 + 1 und.») or a size printed just before them («90 ml 3+1»); an ice cream box «3 + 1 gratis 384 g» already prints the whole weight. Two different things («16 u + 2 toallitas»), a grade («talla 5+»), an age («45+ 50 ml») and a dose under 10 g («1,25 g + 0,56 g collar») are not gifts.
9. **An item a chain names «… kilo» and prices per kilogram is one kilogram**, whatever weight the name gives a piece (Gadis «Chirimoya (peso pieza 250-350 g) kilo» at 4,49 €/kg).
10. **A product without a stated size is one package** (2026-12-23, `sizes.one_package`). A lipstick, a mop or a cheese with no weight is `1 ud` instead of nothing, so it can be listed and bought. It is still no estimate: it never becomes a weight, it stays apart from the products that state one, and on a shelf sold by weight or volume it does not decide which product is the ordinary one (`_measured`).
11. **A name that ends in its selling unit is one kilogram** whatever other numbers it gives («Pescadilla 700-900, Kg.», «40 a 50 piezas el kilo»), and so is a counter product a chain prices «al peso».
12. **A box counts its units, not its box** when the chain's own unit price says so (Mercadona's bags, toothbrushes), and paper is counted by the roll, never by its sheets.
13. **The unit price follows the size.** A printed unit price that contradicts price over size (more than 5 % and one cent) is replaced by it; one that agrees is kept as printed, so correcting sizes opens no new interval in the price history. El Corte Inglés's printed unit price is trusted less, because it has mistakes of its own (a bottle at the price of ten, a pack of 12 beers at the price of one can, a yoghurt of «950 kg»): it adds units to a size only when the label speaks of several units.
14. **Weighed goods of Froiz.** Its rows mark what is sold by weight (`fractional`, measured in kilograms with a ratio of 1) and their price is always the one of a kilogram. They are stored as one kilogram with the packaging «al peso», whatever weight the name gives: that is the tray's approximate weight or the calibre of the fish.
15. **A number written in the line counts pieces on a shelf sold in packs** (2026-12-23, `recommender.catalog._by_the_piece`). «8 yogures» is one pack of eight: it used to be eight usual packs, 32 yoghurts. It applies when most of the shelf is packs of several pieces and at least a quarter of those packs are no bigger than the number, or when the word says the piece («4 latas de atún»). The packs are then compared by the piece with the count each one states, so nothing is estimated, and pieces much smaller than the usual one are left out. A line taken from the catalog has no number written and its stepper keeps adding packs.
16. **When the pack does not say its pieces, the line is weighed** (2026-12-24, `recommender.catalog._piece_weight`). Most chains print only the grams of a pack of sausages, and «10 salchichas» bought ten packs. The products of the shelf that state both («5 piezas, 200 g») say what a piece weighs, and the line asks for that many times the median. It needs at least three such products and a tenth of the shelf, and a number no smaller than a small pack («2 magdalenas» is two packs); from ten pieces on nobody means packs, so half that share is enough. Fresh food has almost no such statement, so it uses a short table of usual weights (`seed/data/piece_weights_es.json`): «4 manzanas» asked for 4 kg and now for 720 g. This is the shopper's quantity, not a measure of a product: no product gets an estimated size. A container in the line («2 paquetes de salchichas») still counts packs. Tried on 74 lines and on the four real lists, which do not change.

**Variable counts and grouped packages (I27).** A printed range such as “14–18 uds” establishes neither endpoint as the number of pieces. Keep an independent weight or an explicit container count. With neither, a tray counts as a single package. The offline repair must preserve measured gifts and structured weights that require the original card to verify. When replacing an existing multiplier from the outer weight, require the printed inner size and count to give exactly that total. For a mixed box of sachets, accept a flavour breakdown only when its sum agrees with the pack count and the packaging confirms the individual weight.

## Consequences

* Live catalog on 2026-12-08: 27,615 canonicals with products, no name held twice, 969 products compared in another measure than the one they state, and 1,020 sized products (571 canonicals) that do not state the unit of their canonical: 328 by count in a weight canonical, 206 by volume in a weight one, 194 by weight in a volume one, 167 by weight in a count one, 111 by volume in a count one and 14 by count in a volume one.
* The size repair filled 1,094 products that had no size (997 of El Corte Inglés, whose packaging gives `1 unidad`, `24 cápsulas` or `87 dosis`); 4,381 active products still state none.
* Lettuce heads of eight chains are compared by the piece; regroup 20 split the bags of cut iceberg, romaine, trocadero and curly endive from the heads.
* On the author's three real lists nothing is missing. "Atún" is the 195 g tin, "lechuga" the cheapest head of the store, and lines such as "yogur" or "natillas" buy a pack of four or six instead of one single pot. The totals rise because of that (16.07 → 17.25 €, 39.65 → 42.31 €, 20.98 → 21.10 € by car): the earlier totals bought less product.
* A whole piece whose chain states only a weight (Mercadona's trocadero filed as `Paquete`, Carrefour's "250 g aprox") stays compared by weight and off the unit of its canonical.
* On 2026-12-11, 194 products of seven chains were stored with one part of a gift pack (Gadis and Lupa kept 30 of «30 + 30», Froiz the 3 of «15+3», Gadis 70 ml of «330+70 ml», Carrefour 1 kg of «5 kg + 1 kg») and 26 Gadis fruits and fish by the kilo with the weight of one piece, so their price per unit was up to twice, or ten times, too high. Both were fixed in place (backups `i21_backup_promo_sizes`, `i21_backup_gadis_kilo`) and the crawl applies the rules from then on.

## Revisit when

* The author approves estimated conversions for the products that state only one measure.
* The adapters read the structured piece information some chains publish (Mercadona's approximate size per piece), which would settle the whole pieces that state only a weight.
