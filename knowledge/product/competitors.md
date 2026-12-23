---
type: Market Analysis
title: Competitors
description: Grocery list and price-comparison apps in Spain, what each one does and the gap Smart Basket fills.
tags: [product, market, swot]
status: draft
generated:
  by: claude-code/claude-opus-5-6
  at: 2026-12-23T16:10:00+01:00
sources:
  - id: quefalta
    resource: https://x.com/ingenierotelco/status/2117703955618595266
    title: QuéFalta announcement on X (2026-11-03)
  - id: quefalta-thread
    resource: https://x.com/N1TR08202/status/2118023992208486881
    title: QuéFalta thread on price comparison (2026-11-04)
  - id: quefalta-carrefour
    resource: https://x.com/ingenierotelco/status/2134302758702318016
    title: QuéFalta's affiliate collaboration with Carrefour (2026-12-19)
  - id: quefalta-bots
    resource: https://x.com/ingenierotelco/status/2134695018745245963
    title: QuéFalta's workflow against bots (2026-12-20)
  - id: apps-es
    resource: https://androidphoria.com/aplicaciones/apps-para-comparar-precios-de-supermercados-espana
    title: Apps to compare supermarket prices in Spain
---
Input for the gap and the SWOT analysis of the final report ([course evaluation](/requirements/course-evaluation.md)). Checked on 2026-11-09 from public posts and articles, without using the apps.

# Apps

| App | What it does | Price comparison | Multi-store basket and time |
| --- | --- | --- | --- |
| **QuéFalta** | Shared shopping list built from each supermarket's products and pictures; 20 supermarkets; offers and price changes updated weekly and automatically; iOS and Android; 40,000 registered users in November 2026, launched in 2026 | Per product only: a button inside each product finds similar products in other chains. Its author calls doing it for every product "a bit lazy"; a user replies that comparing prices is what matters most to him | No |
| **Soysuper** | Shopping list across online supermarkets | Shows which single supermarket is cheapest for the whole basket | No: one store, online |
| **Carritus** | Compares the basket price among supermarkets that deliver to the user's area | Whole basket, home delivery | No: delivery, not store visits |
| **Tiendeo** | Flyers and offers by location, with lists | Offers per product | No |
| **OkLista** | iOS app comparing prices at Mercadona, Carrefour, Lidl and others | Per product | Not described |

# Gap

The status quo is to shop at one usual store, or to compare by hand product by product (QuéFalta) or by single store (Soysuper, Carritus). None splits a basket across several **physical stores** weighing money against **travel time**, with a route, for a mid-size city with local chains (Gadis, Lupa, Alimerka in León). Smart Basket does that ([0001](/decisions/0001-agent-as-orchestrator.md), [0002](/decisions/0002-routing-in-three-layers.md), [0013](/decisions/0013-basket-optimizer-rules.md)), takes the list in natural language ([0014](/decisions/0014-rule-based-preprocessor.md)) and adds a BI layer on prices and promotions ([0007](/decisions/0007-data-model.md)).

# For the SWOT

* **Threat:** QuéFalta already has users, native apps, 20 chains updated weekly and product equivalences ("similar products"), the hard part of comparing a whole basket. Adding "where is my list cheapest" is a short step for it.
* **Threat, dependence on other people's sites:** nobody promises that a source will keep its shape, and the shops change it without notice. In December 2026 alone: RadarSuper, the source of Carrefour and Alcampo, moved its products from page data to HTML cards and both crawls read zero products (10th); Dia started answering some listings with its web page instead of data (12th); Froiz rebuilt its site and closed its API (23rd). Carrefour's offers also stopped at a Cloudflare block and Alcampo asked for a CAPTCHA again within the hour. A product with many chains pays this upkeep for as long as it lives, and one person keeps it up here.
* **Weakness that follows:** a reader breaks silently, and a chain is only as fresh as its last good crawl. **What limits the damage:** each chain has its own adapter, a crawl that reads nothing withdraws nothing (it saved about 29,000 products on the 10th), a category that loses half its products at once keeps them for a week, the watcher reports the fall, and a chain that says no in `robots.txt` or with a CAPTCHA is not forced ([0006](/decisions/0006-data-collection-with-a-real-browser.md)).
* **Opportunity that follows:** agreements or official feeds with the chains, which would turn the largest running cost into a contract. There is a first step within reach of one person: QuéFalta, also built by one developer, announced on 2026-12-19 its first collaboration, an affiliate link to Carrefour's online shop with a 5 % commission. What is public is income and a relationship, not data; whether there is more behind it is not known.
* **Threat, the same from the other side:** the sites that hold prices defend themselves. QuéFalta lost its advertising account after a bot read its site at midnight for four days, and now blocks addresses in Cloudflare with an agent that watches the traffic every 30 minutes and asks its author yes or no (2026-12-20). A public Smart Basket would need the same, and its price watcher already works that way: the agent judges and the person decides ([0025](/decisions/0025-price-watcher-agent.md)).
* **Validation:** there is demand for comparing and saving (its own users ask for it), weekly collection from many chains works at commercial scale, and building the list by picking products ([FR-02](/requirements/functional.md)) and sharing it (FR-06) are what users expect.
* **Opportunity:** the multi-store, time-aware basket and local chains are not covered by any of them.
