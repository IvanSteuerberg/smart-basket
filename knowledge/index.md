---
okf_version: "0.3"
title: Smart Basket knowledge base
description: Vision, requirements, architecture, data and decisions of Smart Basket, a grocery basket recommender for León.
---
# Smart Basket knowledge base

Engineering knowledge for Smart Basket, structured as an [Open Knowledge Format](https://github.com/open-knowledge-format/open-knowledge-format) v0.3 bundle. This is the source of truth for scope, architecture and decisions. The academic documents (concept document and prompt log, in Spanish) live in `docs/` and cite this bundle.

## Product

* [Current product work and outstanding checks](../docs/planes/i30-pendientes.md) - I30 remains open. Update this checklist as work is verified.

* [Vision](/product/vision.md) - Problem, value proposition and users of Smart Basket.
* [Glossary](/product/glossary.md) - Domain and technical terms used across the project.
* [Competitors](/product/competitors.md) - Grocery list and price-comparison apps in Spain and the gap Smart Basket fills.

## Requirements

* [MVP scope](/requirements/scope.md) - What the MVP covers and excludes, constraints and assumptions agreed with the author.
* [Functional requirements](/requirements/functional.md) - Functional requirements of the MVP with MoSCoW priorities.
* [Non-functional requirements](/requirements/non-functional.md) - Quality targets for the MVP; numeric values are proposals to confirm.
* [Course evaluation](/requirements/course-evaluation.md) - Deliverables and report structure of the course project (class of 2026-11-04).

## Architecture

* [System overview](/architecture/system-overview.md) - Modules and how a recommendation flows through them.
* [Data model](/architecture/data-model.md) - Transactional entities and the BI star schema of the MVP.
* [Agents](/architecture/agents.md) - Draft map of the system's agents (recommender, catalog agent, watcher), their shared harness and memory, and the multi-agent process iteration 12 ran outside the product.

## Data

* [Data-source viability study](/data/source-viability.md) - What each chain in León publishes, how to collect it automatically and what is still to check.

## Decisions

* [0001 Agent as orchestrator](/decisions/0001-agent-as-orchestrator.md) - The required recommender agent is an LLM orchestrator; numbers come from deterministic tools.
* [0002 Routing in three layers](/decisions/0002-routing-in-three-layers.md) - Spatial filter in PostGIS, travel-time matrix from an external routing engine, basket optimizer in our code.
* [0003 PostgreSQL as single database](/decisions/0003-postgresql-single-database.md) - pgvector, PostGIS and native partitioning in one PostgreSQL instance for the MVP.
* [0004 Canonical product model](/decisions/0004-canonical-product-model.md) - Equivalences resolved by mapping every scraped product to a canonical product.
* [0005 Local-first AI models](/decisions/0005-local-first-ai-models.md) - Local embeddings and a local-first LLM on the author's laptop, Gemini as fallback, a single agent and a pre-registered benchmark rule.
* [0006 Data collection with a real browser](/decisions/0006-data-collection-with-a-real-browser.md) - Every chain with an online catalog, collected periodically with a real browser or the site's own API; catalog, prices and promotions stored apart.
* [0007 Data model](/decisions/0007-data-model.md) - Brand- and size-agnostic canonical products, prices as change-only intervals, typed promotions and an aggregated star schema in the same PostgreSQL.
* [0008 Application structure and stack](/decisions/0008-application-structure-and-stack.md) - Python backend and React web app as Docker Compose services, Ollama native on the host, the HTTP API as the only contract for web and future Android clients.
* [0009 Valhalla as routing engine](/decisions/0009-valhalla-routing-engine.md) - Self-hosted Valhalla returns walking and driving travel-time matrices; OSRM to be compared later.
* [0010 Covering quantities with packs](/decisions/0010-covering-quantities-with-packs.md) - Pack combinations within 80-150 % of the requested quantity compete on price per base unit; near ties go to the one reaching the quantity.
* [0011 Skeleton layout and tooling](/decisions/0011-skeleton-layout-and-tooling.md) - Repository layout, pinned versions (Python 3.15), database image with PostGIS and pgvector, Alembic SQL migrations, Compose services and CI.
* [0012 Schema implementation details](/decisions/0012-schema-implementation-details.md) - Columns added to the logical model, yearly partition management, validity types, the as-of price view and embeddings without a fixed dimension.
* [0013 Basket optimizer rules](/decisions/0013-basket-optimizer-rules.md) - Stores compared by comparable cost, coverage first, round trips, missing lines with a reason, promotion details and tie-breaks; the store count can rise with lambda.
* [0014 Rule-based preprocessor v1](/decisions/0014-rule-based-preprocessor.md) - Normalization pipeline, resolution criteria, the lexicon interface with a synthetic fixture, and the LLM provider protocol for unresolved lines.
* [0015 Seed taxonomy](/decisions/0015-seed-taxonomy.md) - Three levels of interchangeable product types covering the whole Mercadona catalog, with forms for the preprocessor, loaded idempotently after every migration.
* [0016 Ingestion adapters](/decisions/0016-ingestion-adapters.md) - One adapter per chain, shared persistence with change-only prices, run bookkeeping that survives failures and safeguards before marking products unavailable.
* [0017 Single-chain recommendation end to end](/decisions/0017-single-chain-recommendation.md) - The API routes, one provisional comparable product per list line with unit, name and brand guards, the brand seed, a template explanation and an anonymous record without the origin.
* [0018 Stores from OpenStreetMap and geocoding through the backend](/decisions/0018-osm-stores-and-backend-geocoding.md) - Supermarkets of the ten chains imported monthly from Overpass, and typed addresses geocoded with Nominatim through the backend, kept out of logs.
* [0019 Shopper preferences](/decisions/0019-shopper-preferences.md) - One profile model in three layers, in the browser for the MVP and in PostgreSQL with accounts; preferences constrain the basket but never enter the objective; no graph store until thresholds are met.
* [0020 Rule-based canonical matching and canonical baskets](/decisions/0020-rule-based-canonical-matching.md) - Products assigned to canonicals by rules with a review queue decided by the author, decisions re-applied by chain and SKU from outside the repository, and list lines resolved through canonicals with vague terms asked.
* [0021 Supermarket-style web and low-friction list](/decisions/0021-supermarket-style-web.md) - Catalog with photos, generic and concrete products, Tailwind and logos, cart lines that say what they accept, a one-screen typed list and a minimal browser profile.
* [0022 Recommender agent and system agents](/decisions/0022-recommender-agent-and-system-agents.md) - The recommender is a rational agent with a perceive-act loop started on observations and a closed action set in a shared harness; three agents coordinate through the database with graded autonomy; the model is chosen by a rule fixed before measuring.
* [0023 Recommender agent model selection](/decisions/0023-recommender-agent-model.md) - Gemini 3.5 Flash-Lite selected for the recommender agent's perceive-act loop after passing all four pre-registered ADR 0022 targets (92.9 % exceptions, 100 % zero-change on safety, +68.7 pp over ablation); DefaultPolicy stays as degraded fallback.
* [0024 Dia ingestion adapter and Catalog Agent foundation](/decisions/0024-dia-ingestion-and-catalog-agent.md) - Multi-chain postal_code ingestion, Dia plp-insight adapter with headed Playwright transport, 768-dim pgvector HNSW embeddings, and Catalog Agent on the shared ADR 0022 harness.
* [0025 Price watcher agent](/decisions/0025-price-watcher-agent.md) - Deterministic SQL detector plus a model that classifies each price anomaly with five closed actions under code-enforced risk guards; writes only its own table and feeds the anomalies API and the BI market cards; Gemini 3.5 Flash-Lite selected.
* [0026 DeepSeek V4.1 Flash as the agents' model](/decisions/0026-deepseek-agent-model.md) - The recommender agent, the watcher and the LLM provider move from Gemini 3.5 Flash-Lite to `deepseek-flash` through DeepSeek's own API after meeting every pre-registered target on the same frozen scenarios; Gemini stays available. Superseded by [0032](/decisions/0032-claude-haiku-agent-model.md).
* [0027 Splitting broad canonicals, a shared size parser and OpenCode Go embeddings](/decisions/0027-canonical-split-and-go-embeddings.md) - Over-broad canonicals are split by unit and by DeepSeek-proposed segment with code validation and undo; a shared parser fills sizes; every model call goes to `llm_usage`; embeddings move to `text-embedding-3-small` through OpenCode Go.
* [0028 Comparable catalog: identity keys, reversible merges and a regroup from product-level grouping](/decisions/0028-comparable-catalog-and-reversible-regroup.md) - Only identity attributes separate canonicals; duplicates merge reversibly; the canonical layer is rebuilt from a product-level grouping judged in batches and applied as a reversible regroup that pins its products against the name rules; centroid vectors, hybrid search and an autonomy gate.
* [0029 One comparable unit per canonical and every stated measure per product](/decisions/0029-comparable-unit-and-product-measures.md) - A canonical holds one item whatever measure each chain states and compares it in the unit most products state; no measure is estimated; a product sold by the piece is one unit; a line without a quantity buys the lowest price per kilo around the usual pack.
* [0030 A canonical listed under sibling leaves as well as its own](/decisions/0030-canonical-listed-under-sibling-leaves.md) - **Deprecated**, superseded by 0036. A canonical keeps one leaf and can be linked to sibling leaves whose name it fulfils (gouda slices in «Queso gouda» and in «Queso en lonchas»); a name rule proposes the candidates, two judges screen them, Opus decides, a refuter of another model checks what was accepted, and a coverage check counts what has no verdict yet.
* [0031 Canonicals defined by the characteristics of their family](/decisions/0031-canonical-characteristics.md) - Stable since 2026-12-12 (Señal de Tiempo 11): each family lists the characteristics that separate articles (flavour, variety, filling, diet, shade, fragrance, sales format), every product gets their values from rules and two models that must agree, a canonical is its leaf plus those values, and the entry agent places by lookup; a value is a key, no aplica, the ordinary one or unknown, with evidence from the name, and an unknown value never merges.
* [0032 Claude Haiku 5.5 as the agents' model](/decisions/0032-claude-haiku-agent-model.md) - The recommender agent, the watcher and the LLM provider move to `claude-haiku-5-5` through the Anthropic API with structured outputs, after meeting every pre-registered target on the same frozen scenarios; it is paid from the author's monthly API credit and costs less per token than DeepSeek, which stays available.
* [0033 Carrefour and Alcampo offers read from their flyers, per store](/decisions/0033-flyer-offers-per-store.md) - The worker reads the chains' official flyers on RadarSuper with Claude vision, matches each offer to a catalog product with code guards, lets Opus decide which stores each flyer is for, and completes OpenStreetMap with the chains' own store lists; card balance is never a till price, and stale RadarSuper prices go off sale.
* [0034 New products enter the curated catalog through an agent](/decisions/0034-catalog-entry-agent.md) - Haiku places each product without a canonical (crawl or flyer) in the canonical of the same article or a new one; a Haiku reviewer checks every join, Opus confirms every new canonical and settles what the guards stop; runs are recorded and reversible, and the worker catches up a missed night.
* [0035 Catalog navigation by sections defined over characteristics](/decisions/0035-navigation-sections-over-characteristics.md) - each family splits into 5 to 15 sections that are rules over leaf, values and name; one-tap filters with counts; a line added from a view is resolved to the cheapest article of the view.
* [0036 Disjoint article types plus characteristics instead of the fine leaf tree](/decisions/0036-disjoint-article-types-and-characteristics.md) - Señal de Tiempo 12: Section → Family → mutually exclusive article type, every other axis a characteristic, one query for text and navigation; each family consolidated reversibly by a reviewed table «old leaf → type + implied values» (migration 0032) that never overwrites stated values; the sibling-leaf links of 0030 are retired; built on the clone `smart_basket_i24dev` and moved to the app's database on 2026-12-23.
* [0037 Small photo copies served by the app and catalog answers kept in memory](/decisions/0037-small-photo-copies-and-catalog-caches.md) - 320 px copies of the product photos made in the background and never waited for, caches in the server and in the page, and the web loaded in parts.
* [0038 Price alerts told only from recorded prices and announced offers](/decisions/0038-price-alerts-from-recorded-prices.md) - drops of what the shopper usually buys, lowest recorded prices and the saving of waiting for an announced offer; nothing predicted, and what the shopper buys stays in the browser.
* [0039 «Buy now» from the published end of an offer](/decisions/0039-buy-now-from-published-offer-ends.md) - what prices did after earlier offers of the same chain, stored before the fact, scored after it and shown with its cases; no «wait» is predicted.
* [0040 A line buys what it says, read from the names on sale](/decisions/0040-a-line-buys-what-it-says.md) - the names of the products on sale decide the shelf of a line and which of its products it can buy; containers and numbers give the amount a person means, and a line nothing on sale answers buys nothing
* [0041 The model reads, the code decides, and a blind exam grades both](/decisions/0041-agents-that-read-code-that-decides.md) - a message read whole into typed orders that the code checks and applies together, a watcher with its sums done, reversible corrections of the catalog, and sealed exams with their scores in the BI
* [0042 An agent reads the shelves for every line, and the code buys](/decisions/0042-a-reader-of-the-shelves.md) - each line of a list is read by a model that looks at the products on sale in every chain and marks which are what it asks for; amounts, prices and the plan stay in the code. Four blind exams of 300 lines: 52 % right with the rules, 66 % with the reader.

## Evaluation

* [AI model benchmark](/evaluation/ai-model-benchmark.md) - How the candidate LLMs and embedding models are measured on the laptop, and the rule that picks them.
* [Recommender agent evaluation](/evaluation/agent-evaluation.md) - Frozen scenarios with prepared options for every model tried, and sealed blind exams of whole conversations against the agent it replaces and against no model.
* [Price watcher agent evaluation (I19)](/evaluation/watcher-evaluation.md) - Frozen 28-scenario k=3 benchmark of the price watcher against its rule-only baseline, and the first live run over the León catalog.
* [Catalog agent calibration, audits, canonical split, regroup and correction (I14–I24)](/evaluation/catalog-agent-evaluation.md) - Cosine calibration on Mercadona (I14), blind audits of the catalog agent (I15–I17), sizes, splits and embedding selection (I20), and comparability metrics and blind audits before and after the catalog regroup (I21).
* [Recommender evaluation plan](/evaluation/recommender-evaluation.md) - Optimizer correctness, data quality, savings against baselines, robustness, performance, usability and BI.
