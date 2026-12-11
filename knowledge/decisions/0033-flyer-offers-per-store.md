---
type: Architecture Decision
title: "0033 Carrefour and Alcampo offers read from their flyers, per store"
description: Carrefour and Alcampo publish no offer we can collect within the rules except their official flyers on RadarSuper; the worker reads the flyer pages with Claude vision, matches each offer to a catalog product with code guards, decides with a stronger model which stores each flyer is for, and completes OpenStreetMap with the chains' own store lists so a flyer reaches exactly the stores it names.
tags: [decision, data, offers, flyers, stores, llm]
status: draft
generated:
  by: claude-code/claude-opus-5-5
  at: 2026-12-11T04:00:00+01:00
sources:
  - id: adr0006
    resource: /decisions/0006-data-collection-with-a-real-browser.md
    title: 0006 Data collection with a real browser
  - id: adr0007
    resource: /decisions/0007-data-model.md
    title: 0007 Data model
  - id: adr0016
    resource: /decisions/0016-ingestion-adapters.md
    title: 0016 Ingestion adapters
  - id: adr0017
    resource: /decisions/0017-single-chain-recommendation.md
    title: 0017 Single-chain recommendation
  - id: adr0032
    resource: /decisions/0032-claude-haiku-agent-model.md
    title: 0032 Claude Haiku 5.5 as the agents' model
  - id: adr0034
    resource: /decisions/0034-catalog-entry-agent.md
    title: 0034 New products enter the curated catalog through an agent
  - id: viability
    resource: /data/source-viability.md
    title: Data-source viability study
  - id: radarsuper-robots
    resource: https://radarsuper.com/robots.txt
    title: RadarSuper robots.txt
  - id: nominatim-policy
    resource: https://operations.osmfoundation.org/policies/nominatim/
    title: Nominatim usage policy
---
# Context

Carrefour and Alcampo are the two chains of León whose offers the app did not know ([data-source viability](/data/source-viability.md)). Their own sites sit behind Cloudflare and AWS WAF: the worker's browser gets a block on `carrefour.es` and a challenge on `compraonline.alcampo.es`, and passing either is outside the rules of [0006](/decisions/0006-data-collection-with-a-real-browser.md). RadarSuper, whose `robots.txt` allows its catalog, flyer and store pages, mirrors their online catalogs and shelf prices, but its product cards carry no promotion, and its flyer transcriptions name products loosely without price or size. What it does carry is every official flyer of each chain for the province, page by page, as images.

A flyer is not valid in every store of its chain. Alcampo prints, on the last page, the towns and often the streets of the centres where it holds (the «Pasamanos» and «Fénix» supermarket flyers list San Andrés del Rabanedo, C/ Colada 7-9-11, but not León; the national «SM» flyer lists León), and the format (supermarket or hypermarket). OpenStreetMap, our store source, keeps the Dia shops Alcampo bought in 2024 under old brands or not at all: it lacked three of the five Alcampo stores of the area and a Carrefour Express.

# Decision

* **Reading.** The worker's `refresh_flyers` job (`FLYER_READER_ENABLED`, after the nightly crawl) lists `radarsuper.com/folletos/<chain>/provincia/leon`, downloads the pages of each current flyer and reads each page with Claude Haiku 5.5 vision and structured outputs into offers: product, brand, size, printed options with price and regular price, mechanic (price, percent, N×M, second unit, card price, card percent, card accumulation) and the page's own dates. A reading is stored per page with the reader's version and reused until it changes.
* **Matching.** Each offer is matched to the chain's products by Haiku 5.5 (effort high) among fuzzy candidates, and the code refuses a choice whose brand is not in the product's name, that is not the chain's own brand when the offer says so, whose size differs, or whose price does not fit the shelf price. An offer whose brand the chain's online catalog lacks is not sent to the model. Unmatched offers stay in `flyer_offer` with the model's reason, for audit.
* **Scope, by a stronger model.** Which stores a flyer is for is decided once per flyer by Claude Opus 5.5 (effort high, adaptive thinking) from the cover, the last page, a zoomed crop of its bottom and the list of our towns: grocery or not, formats (none named means all), the centres with their street, and whether the chain saves card discounts as balance. A centre covers a store when its town is the store's municipality and, if it names a street, the store's street words are in it. The flyer stores `store_ids`, and so does each promotion; the recommender's candidates split a chain's stores by the set of flyers that reach them ([0017](/decisions/0017-single-chain-recommendation.md)). A flyer is scoped again when the scope model or prompt version changes. Haiku was tried first and failed twice on four flyers: it put León in a hypermarket flyer that does not list it and missed San Andrés printed in light type; Opus answered all four right.
* **Items the chain's shop lacks come from their twins (migration 0023).** RadarSuper's Alcampo catalog has almost no household brands, so an offer of Dixan 40 washes has no Alcampo product. When the chain matcher finds none of the chain's products for an offer (the shop may lack the item, or sell only other items of its brand: Carrefour sells LAN Crianza and its flyer offers LAN Reserva), the reader shows Haiku the curated canonicals where other chains sell the item: those of the offer's brand, or for an item without one those whose own names share most of the words that say what it is (articles, «y otras», sizes and the chains' brand words do not count; plurals are compared by their stem, so «Mejillones» finds «Mejillón vivo»), first those that name the same thing first («Naranja de mesa» before «Zumo de naranja»). Each comes with its name, a few products of other chains (chain, size, price) and the chain's own products in it. A canonical holds one item in several sizes, so the printed size need not be among them, but it must be measured alike (washes, doses and units counted alike, «30 + 30» is 60; rolls with rolls; kilos with kilos). The code keeps a pick only if its products carry the brand (any brand for an item without one) and a printed price lies between 0.4 and 1.5 times the median of the twins of the printed size, or, without them, the printed price per wash, roll or kilo between 0.4 and 1.5 times theirs. Any printed price may fit: a 2x1 prints the dear single price, and its price each for two is the one shoppers compare. An item priced by the kilo is one kilo at its price, named «… al peso». The chain then gets the product from the flyer: `chain_sku` `flyer:…`, `match_method = 'flyer'` (the rule matcher leaves it alone), the printed size and price, and a `flyer_product` row with the page's dates and the flyer's stores. The recommender sells it only in those stores; the nightly `end_offers` puts it on sale on its page's first day and off after its last; a crawl never takes it off sale, and the chain matcher never offers it as one of the chain's own products. A brand priced by the kilo (a cheese at the counter) and anything priced per 100 g do not qualify; Christmas hampers, gift cases and toiletry bags are skipped as items no list asks for. One variety makes one product: for an offer of several («Paté con faisán y trufa, ciervo, jabalí o perdiz») the model says which variety each canonical stands for and that variety's own name («Paté de perdiz Carrefour Extra»), kept only if every word of it is printed; two canonicals of one variety (a catalog duplicate such as «Mini vol au vent» and «Mini volovanes») keep the first. One canonical at one size and price makes one product per flyer (a cover and its section name the same item in other words), on sale from the first of their pages' dates to the last and named after the variety when the model gave one; a variety printed with its own size («Saquitos de marisco 150 g (1) o … 200 g (2)») takes only that size, and sizes drop their per-kilo notes. When the model names no variety for an item printed among alternatives, the product takes its canonical's name if the flyer prints all its words («Flan de dulce de leche y plátano»).
* **The chain's own product under another name.** A flyer may name the maker or the parent brand («A. AGUINAGA», «FERRERO ROCHER») where the shop names the product's brand («LA GULA DEL NORTE», «FERRERO»). When the model names one of the chain's own products of the printed size as the item, the offer is that product's (checked on its size and price; an item priced by the kilo has no size to check), and no product is made. A product that fails the check is not the item (another size, or a dearer quality: «Calidad Extra» oranges at 5,79 €/kg against 1,69 € printed), and the twins decide as for any other offer.
* **Sizes and prices the guards read.** A weight span without «de» («Pieza 7,75 kg a 8,25 kg») is a range; alternatives («8 ud. x 20 g o 12 ud. x 18 g») each count; a count beside a weight whose printed price per kilo gives that weight is the pack's total («4 ud., 160 g (kg 11,18 €)» for 1,79 €). «100 g, Pack 4 unidades» is four of 100 g. A price per kilo that fits the printed pack is the pack's: Carrefour prints «El kg sale a 11,98 €» under a 500 g box at 5,99 €, and the model reads it as a price per kilo. A printed volume is always a bottle's, whatever price per litre the flyer prints (Carrefour printed «El litro sale a 4,19 €» under a 75 cl bottle at 3,89 €). A percentage or multi-buy checks the printed regular price against the shelf price within ±25 %: the discount applies to the shelf price, and Alcampo's Fénix flyer printed 2,99 € for a YOPRO sold online at 2,42 €.
* **Card balance is not a price.** «Promoción Club Alcampo» is defined on Alcampo's own flyers as a discount saved on the card «sobre el precio en tienda», whether or not a given flyer prints that line, so for Alcampo (`FLYER_CARD_BALANCE_CHAINS`) and for any flyer that says so, card offers make no promotion: the shopper pays the shelf price at the till. Neither does a saving paid back on a later purchase: Carrefour's blue «2x1 … Acumula» goes to the ChequeAhorro, and its coupons are «para tu próxima compra». The page's legend tells them apart («2x1 Acumulación: … acumulándolo en tu próximo ChequeAhorro» against «3x2: … TE REGALAMOS el de menor precio»), so a label the legend gives as paid later makes nothing even when the model reads it as a plain «2x1».
* **Stores from the chains' lists.** `import_stores` (monthly) reads RadarSuper's store pages (schema.org `GroceryStore`) for Alcampo, Aldi, Carrefour, Dia, Lidl and Mercadona and reconciles them with ours by reference, then street and number, then distance (120 m), then the streets around a mapped store without an address. A listed store we lack is added when its own street passes within 150 m of its point, or else where Nominatim finds that street in that town; each store gets its municipality from OpenStreetMap's boundaries (admin level 8). A store added from a list and gone from it is deactivated; a mapped store missing from the list is only reported. Added on 2026-12-10: Alcampo Avda. Reyes Leoneses 27 and C/ San Ignacio de Loyola 40 (León) and C/ Colada 7-9-11 (San Andrés del Rabanedo), and Carrefour Express C/ Miguel de Zaera 17.
* **RadarSuper catalog cards.** A card that only shows «Último precio conocido, a …» is not a current price: the product stays in the catalog but goes off sale in the zone with its price untouched (16 % of a sample of Alcampo cards, dated 29-11 to 1-12; 9 % of Carrefour's, some from May). A card without a size takes its weight from the price per kilo or litre it prints, so a tray «al peso» at 4.48 € and 8.95 €/kg is 0.5 kg, not 1 kg at 4.48 €/kg.
* **Cost.** Migration 0022 prices Opus 5.5 in `bi.v_llm_usage_daily`. The first full Alcampo pass (16 flyers, 72 pages) cost about $0.90 of scope, $0.27 of matching and $0.20 of reading from the author's monthly API credit ([0032](/decisions/0032-claude-haiku-agent-model.md)); later nights only read new pages and match new offers.

# Consequences

* Carrefour and Alcampo plans can include flyer offers, valid only in the stores the flyer names and only within each page's dates.
* An offer whose item RadarSuper does not mirror reaches the plan through its twins in other chains. One that no other chain sells either (a regional brand) goes to the catalog entry agent of [0034](/decisions/0034-catalog-entry-agent.md), which places it in a canonical or creates one.
* Online-only promotions of `carrefour.es` (3x2, second unit, ChequeAhorro) stay out of reach while Cloudflare blocks the worker; the flyers carry most of them (the 3x2 flyer of 24-11 listed 830 products).
* The app depends on RadarSuper for both chains. If it stops publishing a flyer, the chain's offers stop; the catalog run and the recommender carry on without them.
* Matching errs on the side of no match: a doubtful product, an unnamed special variety or a product of a size the flyer does not print leaves the offer out of the chain's own products; the twin search then decides whether the item reaches the plan as a product of the flyer.

# Revisit when

* Carrefour or Alcampo open an offer source the worker can read within the rules.
* RadarSuper changes its flyer, catalog or store pages.
* The catalog gets an entry path for products only the flyers show; then a flyer product can become an ordinary product of the chain.
* A flyer product turns out to be a wrong twin: the guard that let it through is tightened, and the product is retired with its flyer.
