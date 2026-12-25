---
type: Architecture Overview
title: System overview
description: Modules and how a recommendation flows through them.
tags: [architecture]
status: draft
generated:
  by: claude-code/claude-opus-5-6
  at: 2026-12-25T09:30:00+01:00
sources:
  - id: concept
    resource: ../../docs/idea-base/idea.tex
    title: Documento de Concepto v1.1
---
# Modules

| Module | Responsibility |
| --- | --- |
| Ingestion | Daily reading of catalogs, prices, promotions and flyers of twelve chains, over plain HTTP or with a real browser ([0006](/decisions/0006-data-collection-with-a-real-browser.md), [0016](/decisions/0016-ingestion-adapters.md), [0033](/decisions/0033-flyer-offers-per-store.md)); store locations from OpenStreetMap ([0018](/decisions/0018-osm-stores-and-backend-geocoding.md)). Runs in the `worker` service. |
| Catalog | Canonical products compared in one unit ([0029](/decisions/0029-comparable-unit-and-product-measures.md)), under mutually exclusive article types with characteristics ([0036](/decisions/0036-disjoint-article-types-and-characteristics.md)). An agent places what each crawl brings ([0034](/decisions/0034-catalog-entry-agent.md)). |
| Persistence | Single PostgreSQL instance with PostGIS and pgvector: catalog, price history, promotions, stores, agent runs. See [0003](/decisions/0003-postgresql-single-database.md) and the [data model](/architecture/data-model.md). |
| Recommender | An agent reads each line against the products on sale and marks which ones answer it ([0042](/decisions/0042-a-reader-of-the-shelves.md)), with the rules ([0014](/decisions/0014-rule-based-preprocessor.md)) underneath; the optimizer picks stores and packs ([0013](/decisions/0013-basket-optimizer-rules.md), [0010](/decisions/0010-covering-quantities-with-packs.md)); an agent negotiates alternatives with the shopper ([0022](/decisions/0022-recommender-agent-and-system-agents.md)). |
| Price watcher | An agent that classifies the odd prices of each crawl under guards enforced in code ([0025](/decisions/0025-price-watcher-agent.md)). |
| Alerts and forecast | Alerts told only from recorded prices ([0038](/decisions/0038-price-alerts-from-recorded-prices.md)) and «buy now» from published ends of offers ([0039](/decisions/0039-buy-now-from-published-offer-ends.md)). |
| Analytics (BI) | Star schema in the `bi` schema of the same PostgreSQL, refreshed by the worker, read by Metabase through a read-only role. See [0007](/decisions/0007-data-model.md). |
| User interface | React web app, mobile first and installable as a PWA: list, catalog by sections ([0035](/decisions/0035-navigation-sections-over-characteristics.md)), plan with its map, alerts and savings history. Photos and catalog answers are kept by the app ([0037](/decisions/0037-small-photo-copies-and-catalog-caches.md)). |

# Recommendation flow

1. The preprocessor turns the written list into items; the model gets only the lines with something unexplained.
2. Each item becomes the set of products that satisfy it in every chain, compared by kilo, litre or piece.
3. PostGIS selects nearby candidate stores ([0002](/decisions/0002-routing-in-three-layers.md)).
4. Valhalla returns the travel-time matrix for those stores.
5. The optimizer picks the stores and the purchases in each, minimizing cost + lambda * minutes.
6. The answer adds the route, the saving against a single store, the cheaper plan with fewer comforts, what a loyalty card would save and whether waiting for an announced offer pays.
7. The agent, when the shopper asks, proposes changes over that result.

# Daily cycle

The worker starts it at 05:07, or at once when it starts and the last one was missed: the stores if there are none yet, twelve chains, entry of new products, derived catalog columns, flyers, forecasts, price watcher, star schema and photos. A failing step is logged and the rest go on ([NFR-09](/requirements/non-functional.md)). On 2026-12-24 it took from 12:28 to 17:52: the chains until 14:04 and the photos, more than half of them for the first time, most of the rest.

# Deployment

Docker Compose services `db`, `migrate` (one-shot), `api`, `worker`, `routing`, `web` and `metabase` on the author's laptop. The backend is one Python package (`backend/`, package `smart_basket`) used by `migrate`, `api` and `worker`; the web app lives in `web/`. See [0008](/decisions/0008-application-structure-and-stack.md) and [0011](/decisions/0011-skeleton-layout-and-tooling.md). The language model is Claude Haiku 5.5 through its API ([0032](/decisions/0032-claude-haiku-agent-model.md)); without it the app keeps working with rules only (FR-41).

# Implementation status

As of 2026-12-24, in the app's database: 12 chains, 58 stores, 91,969 products on sale in 31,358 canonicals and 10,437 promotions in force.

| Part | Status |
| --- | --- |
| Reading the twelve chains and the flyers of Carrefour and Alcampo every day | Done. A chain can refuse a day: El Corte Inglés answered 403 to everything on 2026-12-11 and 2026-12-24; its last prices are kept |
| Comparable catalog with article types and characteristics, and its public snapshot | Done ([0036](/decisions/0036-disjoint-article-types-and-characteristics.md)); some article types still mix things or lack values |
| List, plan, map, savings, catalog and alerts in the web | Done, with end-to-end tests |
| Agents: recommender, reader of the shelves, price watcher and catalog entry | Done, each with its [evaluation](/evaluation/recommender-evaluation.md) |
| Star schema and dashboards | Done; no prices from 2 to 8 December 2026, when the app did not run |
| «Buy now» | Done as a first version; 1,473 forecasts wait to be checked from 2026-12-28 |

# Known limits

* It runs on one laptop: a day it is off is a day without prices.
* Online prices are taken as the prices of the stores in León, and small stores carry less than the web of their chain.
* The adapters depend on sites that change without notice: Froiz rebuilt its site in December 2026.
* Six weeks of prices are few to predict with: only published ends of offers are used.

What could come next is in the [future lines](/requirements/scope.md#future-lines).
