---
type: Requirements
title: Functional requirements
description: Functional requirements of the MVP with MoSCoW priorities.
tags: [requirements, functional, mvp]
status: draft
generated:
  by: codex/gpt-6
  at: 2026-12-27T13:56:00+01:00
---
Priorities follow MoSCoW: **M** must, **S** should, **C** could. Scope is defined in [MVP scope](/requirements/scope.md).

# Shopping list

| ID | Pri. | Requirement |
| --- | --- | --- |
| FR-01 | M | The user writes the list in free text ("leche, pan, algo para desayunar") and the agent turns it into items, generic or specific, with quantities. |
| FR-02 | M | The user builds the list from the catalog, browsing the seed taxonomy or searching it. Picking a product adds its generic (canonical) item by default, so the optimizer can still choose brand and chain; a specific brand is kept as a line preference (FR-04). |
| FR-03 | M | The user reviews and corrects the agent's interpretation before the recommendation is computed. |
| FR-04 | S | Per item, the user states preferences: exact brand only, private label accepted, dietary restrictions (gluten-free, lactose-free). |
| FR-42 | S | The user sets dietary filters for the whole list or profile (gluten-free, lactose-free and other declared variants) and can filter the catalog by them. They apply to every line, each line shows the filter, and lines no product satisfies are reported (FR-21). Filters rely only on what the chain declares (today the variant in the product name, [0020](/decisions/0020-rule-based-canonical-matching.md)). The app never infers them, never labels a product as safe for coeliacs on its own, and says that a product without the declaration may still be suitable ([0019](/decisions/0019-shopper-preferences.md)). |
| FR-05 | S | Lists are saved in the browser and can be reused. |
| FR-06 | C | A list can be shared as a link. |

# Location and travel

| ID | Pri. | Requirement |
| --- | --- | --- |
| FR-07 | M | The user sets the starting point with the browser's geolocation or an address in León. |
| FR-08 | M | The user chooses walking or car and the maximum number of stores (1 to 3). |
| FR-09 | S | The user chooses how to trade money against time: prioritize savings, balanced, or prioritize time. Each mode sets the time value lambda in the objective cost + lambda * minutes: 0.05, 0.15 and 0.40 €/min (3, 9 and 24 €/h) as starting values. |
| FR-10 | S | The user excludes chains or specific stores. |
| FR-11 | C | The user forces a store to be included in the route. |
| FR-12 | S | The user states which loyalty cards they have, so only usable loyalty prices are applied. |
| FR-36 | M | Calculate prices and promotions for the current calendar day in León (Europe/Madrid). The shopper can compare a basket at any time without selecting a day or time. |

# Recommendation

| ID | Pri. | Requirement |
| --- | --- | --- |
| FR-13 | M | The system computes the best basket: what to buy in each store, total cost, travel time and visiting order ([0002](/decisions/0002-routing-in-three-layers.md)). |
| FR-14 | M | Equivalent products are proposed through the canonical product model, showing why they are equivalent (format, unit price) ([0004](/decisions/0004-canonical-product-model.md)). |
| FR-15 | M | Promotions valid on the shopping date are applied according to the quantity bought (NxM, second unit, volume discounts). |
| FR-16 | S | Loyalty-card prices and public coupons are applied when the user has the card, and are labeled as such. |
| FR-17 | M | Savings are shown against a reference: buying the whole list at the cheapest single nearby store. |
| FR-18 | M | The agent explains the result in natural language: savings, extra time, substitutions made ([0001](/decisions/0001-agent-as-orchestrator.md)). Figures in the explanation come from templates, not from the LLM. |
| FR-41 | S | If no LLM is available, the system still returns a basket: the list is interpreted by rules only, the explanation comes from a template and the interface shows that it is working in degraded mode ([0005](/decisions/0005-local-first-ai-models.md)). |
| FR-19 | S | Two or three alternatives along the cost-time trade-off are offered (e.g. one store vs. three stores). |
| FR-20 | M | The route is shown on a map. |
| FR-21 | M | Items with no match or no equivalent are reported, not silently dropped. |
| FR-22 | M | Each price shows the date it was last updated. |
| FR-38 | S | The user marks a recommended product as not found at a store. The system remembers it and penalizes or excludes that product at that store in later recommendations. |
| FR-39 | S | Each item in the recommendation shows a fallback in case it is not on the shelf: another equivalent in the same store or the next best store on the route. |
| FR-40 | C | When a chain gives no per-store catalog, the store format (e.g. Dia, Dia Market, Carrefour Express) is used to estimate which products a store is likely to carry. |

# Data ingestion and catalog

| ID | Pri. | Requirement |
| --- | --- | --- |
| FR-23 | M | Catalog, prices and promotions of each chain are ingested at least daily. |
| FR-24 | M | Price and promotion history is kept for every product. |
| FR-37 | M | Each promotion is stored with its validity period (start and end dates) when the chain publishes it. |
| FR-25 | M | Store locations in León are stored for every included chain. |
| FR-26 | S | Keep weekly store hours as metadata. They do not restrict recommendations, routes or substitutions. Apply the shopper's chain choices. |
| FR-27 | M | Each scraped product is assigned to a canonical product; low-confidence assignments go to a manual review queue. |
| FR-28 | M | An admin view shows ingestion status per chain: last run, products updated, errors. |

# BI: consumer

| ID | Pri. | Requirement |
| --- | --- | --- |
| FR-29 | M | Each recommendation shows a savings summary. |
| FR-30 | S | The browser keeps a local history of accepted recommendations and shows accumulated savings and spending per category. |
| FR-43 | S | The app tells when something the shopper usually buys gets cheaper, when a price is the lowest recorded and until when an offer lasts, only from recorded prices and published dates ([0038](/decisions/0038-price-alerts-from-recorded-prices.md)). |
| FR-44 | S | When an offer announced for the next seven days would make the whole list cheaper, the plan says from which day and how much ([0038](/decisions/0038-price-alerts-from-recorded-prices.md)). |
| FR-45 | S | The app says «compra ya» when the published last day of an offer is near and the prices of that chain went up after earlier offers, always with the cases behind it; every forecast is stored before the offer ends and scored afterwards ([0039](/decisions/0039-buy-now-from-published-offer-ends.md)). |

# BI: analyst

| ID | Pri. | Requirement |
| --- | --- | --- |
| FR-31 | M | Price evolution by canonical product, category and chain. |
| FR-32 | M | Private label vs. national brand comparison by category and chain. |
| FR-33 | S | Price index of a reference basket per chain over time (grocery inflation). |
| FR-34 | S | Frequency and depth of promotions per chain and category. |
| FR-35 | C | Anonymous usage analytics: most requested items, average recommended savings. |
