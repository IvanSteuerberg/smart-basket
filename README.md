# Smart Basket

**Current work** · [I30 product checklist](docs/planes/i30-pendientes.md). Read and update it when resuming product work. A deployment alone does not close the iteration.

Business Intelligence and semantic recommendation engine for grocery shopping: given a shopping list, it proposes the combination of products and supermarkets that minimizes total cost and travel time, including equivalences between national brands and private labels.

> **Status (2026-12-24):** working end to end for the city of León. Twelve chains are read every day (about 92,000 products on sale and 58 stores), and a written list comes back as a basket with its stores, prices and route. See the [implementation status](knowledge/architecture/system-overview.md#implementation-status) and the [future lines](knowledge/requirements/scope.md#future-lines).

## Problem

Prices change constantly and the retail market is fragmented across chains. Comparing prices and finding cheaper equivalent alternatives by hand is not feasible day to day.

## Proposal

A recommender agent that, from a generic or specific shopping list:

- finds **functionally equivalent** products across brands and chains,
- computes the **lowest-cost** basket,
- takes **travel time** between stores into account.

What the web does today:

- **Lists in free text** («10 salchichas, leche sin lactosa, 4 manzanas»), read by rules and, only for the lines they cannot explain, by a language model.
- **A plan of one to three stores**, on foot or by car, with the offers that apply, the loyalty cards the shopper holds, and what it would cost elsewhere.
- **A catalog to browse** by families, sections and characteristics, where the same article of every chain is one card compared by its price per kilo, litre or unit.
- **Price alerts**: what the shopper usually buys got cheaper, a price is the lowest recorded, or an announced offer makes it worth waiting.
- **«Buy now»**, a first and modest prediction whose hits and misses are [published](docs/prediccion-precios/README.md).
- **Dashboards in Metabase** on prices and inflation, use and savings, and what the agents do.

## Architecture

| Module | Responsibility |
| --- | --- |
| Ingestion | Daily reading of the catalog, prices, offers and flyers of each chain, with a real browser where the site needs one. |
| Catalog | Which products of different chains are the same article, and its characteristics; an agent places the new ones. |
| Persistence | One PostgreSQL: catalog, price history, offers, stores and the `bi` star schema. |
| Recommender | Reads the list, finds the candidates, gets the travel times from Valhalla and optimizes the basket. One agent reads each line against the products on sale (`LINE_READER=true`, it needs a key; without it the rules read) and another carries out what the shopper asks of the plan. |
| Price watcher | An agent that classifies the odd prices of each crawl before they reach a basket. |
| Interface | Responsive web app (PWA): list, catalog, plan with its map, alerts and savings history. |
| Analytics | Metabase over the `bi` schema, with a read-only role. |

The decisions behind it (42 so far) are recorded in the [knowledge base](knowledge/index.md).

## Repository layout

```
backend/              Python package smart_basket (uv project): API, worker, migrations, recommender
  src/smart_basket/
    agent/            Agents: recommender, price watcher and catalog entry, over one harness
    api/              FastAPI app (/api/health, OpenAPI at /api/docs)
    bi/               Star schema refresh
    db/               Engine, sessions and Alembic migrations (hand-written SQL)
    flyers/           Official flyers: page reading and offer matching
    forecast/         «Buy now»: forecasts, their outcomes and their report
    ingestion/        One adapter per chain, sizes and price storage
    matching/         Canonical products, comparable units and characteristics
    navigation/       Families, sections and filters of the catalog
    optimizer/        Basket optimizer (pure Python)
    preprocessor/     Rules that read a written list
    recommender/      From a list to a plan: candidates, offers and savings
    routing/          Valhalla client
    worker/           APScheduler process: the daily cycle
  tests/              pytest suite (synthetic data only)
web/                  React + Vite + TypeScript PWA (Spanish UI)
infra/
  db/                 PostgreSQL 18 image with PostGIS and pgvector, first-start role script
  caddy/              Caddyfile: serves the web app and proxies /api to the backend
compose.yaml          db, migrate, api, worker, routing (Valhalla), web (Caddy), metabase
.env.example          Configuration template (copy to .env, which is git-ignored)
experiments/          One-off benchmarks (LLM benchmark of decision 0005)
knowledge/            Engineering knowledge base (OKF v0.3): vision, architecture, decisions
catalog/              Snapshot of the curated catalog (categories, canonicals, characteristics, product fingerprints)
docs/
  idea-base/          Concept document (LaTeX, Spanish)
  memoria-prompts/    Generative AI prompt log (LaTeX, Spanish)
    entradas/         One entry file per month, included from memoria-prompts.tex
    fuentes/          Raw answers from the second AI source
  registro-actividad/ Weekly activity log of all course work (LaTeX, Spanish)
  lecciones-aprendidas/  What worked and what did not, with its evidence (LaTeX, Spanish)
  herramientas/       Tools and models used (LaTeX, Spanish)
  prediccion-precios/ Published price forecasts and how to check them (Spanish)
  planes/, qa/        Iteration plans and quality reports (Spanish)
scripts/
  osf_publish.py      Compile the documents and publish the PDFs to OSF (dry run by default)
  osf_index.py        Generate the OSF wiki index from the live file listing (+ osf_index.json)
  catalog_snapshot.py Save and rebuild the curated catalog (product to canonical and leaf)
  metabase_bi_dashboards.py, metabase_agent_dashboard.py
                      Create or update the Metabase dashboards
```

## Recommender components

* **Basket optimizer** (`backend/src/smart_basket/optimizer/`): pure Python, no database or network. `optimize(BasketRequest)` takes interpreted lines, candidate stores with products, prices and promotions, a travel-time matrix, max stores and lambda, and returns per-store purchases, totals, minutes, visiting order, missing lines and the engine version. Rules: decisions 0010 and 0013.
* **Product classifier** (`backend/src/smart_basket/matching/`): new products are placed by the catalog entry agent (`CATALOG_ENTRY_ENABLED`, decision 0034). The first version was a rule-based classification of chain products into canonical products (`smart-basket-match run`). Human review decisions are reproducible across database recreations via `MATCH_DECISIONS_FILE`, which points to a JSON file stored outside the repository (under `DATA_DIR`). The decisions file is generated from existing review assignments with `smart-basket-match export-decisions <file>` and applied during migrations with `smart-basket-match sync`.
* **Routing** (`backend/src/smart_basket/routing/`): `RoutingEngine` protocol (origin and stores in, minutes matrix out) and a Valhalla client.
* **Rule-based preprocessor** (`backend/src/smart_basket/preprocessor/`): `Preprocessor(lexicon).preprocess(text)` turns a free-text list into items with the LLM item schema and marks the lines the LLM must interpret. The lexicon sits behind an interface; tests use the synthetic `backend/tests/fixtures/lexicon_es.json`. Rules: decision 0014.
* **LLM providers** (`backend/src/smart_basket/llm/`): OpenAI, Claude, DeepSeek, Gemini and Ollama share a protocol selected by `LLM_PROVIDER`. The Compose overrides below configure the two agents and the daily readers together. `interpret_unresolved` sends only the unresolved lines and falls back to the rules (FR-41).

The evaluation on the benchmark lists prints its figures with `uv run pytest tests/preprocessor -s -k benchmark`.

## Running with Docker Compose

Requires Docker with Compose v2. With `LLM_PROVIDER=ollama`, Ollama runs natively on the host (decision 0005), outside Compose.

```bash
cp .env.example .env
```

Edit `.env` and set the three passwords (letters and digits, since they go inside URLs), then:

```bash
docker compose up -d --build
```

This also starts the worker, which reads the twelve chains at once if it has not done so today. To look at the application without reading any supermarket, leave the worker out; everything starts and answers, with an empty catalog:

```bash
docker compose up -d --build --scale worker=0
```

* Web app: <http://localhost:8080>.
* API: <http://localhost:8080/api/health>, OpenAPI docs at <http://localhost:8080/api/docs>.
* Metabase: <http://localhost:3000>. On first use, create the account it asks for and add a PostgreSQL database named `Smart Basket BI` with host `db`, database `smart_basket`, user `bi_reader` and the `BI_READER_PASSWORD` of `.env`; that role only sees the `bi` schema. The dashboards are then created by two scripts, as described [below](#metabase-dashboards).
* Valhalla: <http://localhost:8002/status>. On first start it downloads the Castilla y León extract from Geofabrik and builds the routing tiles (several minutes); later starts reuse the `routing-data` volume.
* PostgreSQL: `127.0.0.1:5432` (user and password from `.env`).

The `migrate` service applies the migrations and exits; `api`, `worker` and `metabase` wait for it. The roles `bi_reader` and `metabase` are created when the data volume is first initialized, so changing their passwords later needs `ALTER ROLE` (or `docker compose down -v`, which deletes all data).

A new database has no products, prices or stores: they come with the first daily cycle, which takes several hours, and the curated catalog is restored as described below. Until then the catalog is empty and a basket answers that there are no stores with prices nearby. `docker compose logs -f worker` follows the cycle, which has ended when it says `Job "daily_pipeline …" executed successfully`. After that the worker runs it every day at 05:07, or when it starts if the last one was missed:

1. import the stores from OpenStreetMap if there are none (they are refreshed every month) and read the twelve chains,
2. place the new products in the catalog and refresh the columns derived from it,
3. read the flyers, record the forecasts and run the price watcher,
4. refresh the star schema and copy the new product photos.

The daily job reads up to three independent catalog sources at once. Set `INGEST_PARALLEL_SOURCES` to 1, 2 or 3 to adjust this limit. Zones of a single chain run in sequence, as do Carrefour and Alcampo because they share a catalog host. Each reader keeps its request delay. A catalog denial stops the remaining zones on that host. After all readers finish, the worker retries transient failures once and skips denied sources and unverified ECI postcodes.

The scheduled worker opens a dedicated, signed-out Chromium profile for each El Corte Inglés postcode. Compose mounts the private `eci-guest` volume only in the worker at `ECI_GUEST_PROFILE_ROOT`. Keep it out of the repository, captures and shared backups. Leave the root unset outside Compose to use temporary contexts. The daily job runs without Codex, an LLM call or a desktop browser. The store decides whether to retain the selected area and accept future changes.

To test a configured guest, run `docker compose exec -T worker smart-basket-ingest elcorteingles --zone 24001 --check-eci-profile` outside an active ingestion. This opens a live page, checks one listing, ignores any staged files and never writes to the database. A successful check only verifies that sample. Do not delete Chromium locks, import browser data or retry a refusal. Run `scripts/check_eci_profile.py` with networking disabled in the worker image to test selection, restart and expiry against a temporary loopback store.

For the León pilot, El Corte Inglés online prices for `24001` and `28224` are treated as comparable by project assumption. The reader keeps either destination if already selected and retains the actual source on the archived pages. All listings in a run must agree. A third postcode requires a confirmed change to the requested area. Missing or mixed labels, a refusal, a repeated page, an inconsistent count or a truncated section cannot replace the catalog. See the [I30 replay and shopping checks](docs/planes/i30-compra-online.md).

A complete guest capture can also feed the scheduled El Corte Inglés job. The worker looks in `$DATA_DIR/eci-visible/24001/YYYY-MM-DD/` for the current Madrid date. Each UTF-8 JSON fragment contains `zone`, `section`, `total`, `count`, `rows`, `url` and an ISO 8601 observation time `at` with offset. Each row holds the public product URL, name, packaging, displayed selling and previous prices, displayed unit price, offer labels, optional image URL and a boolean availability flag. An unavailable card counts towards coverage but cannot refresh a price or enter a basket. See the [local inbox and coverage check](scripts/eci_guest_inbox.md). Store only visible product data. Never copy a signed-in profile, headers or cookies. Keep the files outside the daily folder until all sections are complete.

To queue one guest capture for the scheduled job, put only the current day's public JSON fragments in a local directory (here `data/eci-inbox/YYYY-MM-DD`). From the repository root in PowerShell, run

```powershell
docker compose run --rm --no-deps -T -v "${PWD}/data/eci-inbox/$(Get-Date -Format yyyy-MM-dd):/inbox:ro" worker smart-basket-ingest elcorteingles --zone 24001 --stage-captures /inbox
```

This checks a private copy and publishes the folder with a single rename in the worker's data volume. It rejects a previous date, an incomplete section, conflicting prices and a second upload for the day. Staging never contacts the store or writes prices. The daily task consumes the files on its next run **on that Madrid date**.

Run `docker compose exec -T worker smart-basket-ingest elcorteingles --zone 24001 --require-captures --dry-run` to validate all eleven sections without opening the shop or changing prices. Omit `--dry-run` to import. The first capture time dates the batch. The worker rejects earlier or repeated observations and conflicting prices. An invalid or partial capture stops this run. Only an absent or empty daily directory selects the normal guest browser. The job does not create an interactive capture or reuse a previous day's files.

For a large offline classification batch (decision 0034), a reservation in `catalog_entry` with `model='offline-queue'`, `created=false`, and no canonical keeps the same product and name out of the paid nightly queue for the existing 14-day retry period. It represents a pending item and assigns no match. `smart-basket-catalog-agent entry --chain elcorteingles --answers DIR --dry-run` sees these items immediately and writes missing questions to `DIR/pending.jsonl`. Other recent decisions still apply. Once the batch is processed, assigned products leave both queues. Use `smart-basket-catalog-agent undo-entry --run-id UUID` with the reservation's run id on this version to release it early. The command keeps any matches made after a reservation or an unresolved decision.

The worker shares its Xvfb display with manual commands run through `docker compose exec worker`. The guest selector waits for the postcode response even if the header changes first. The reader records an access denial for delivery separately from two advertising POST failures. The run history records the stage, method, resource type and sanitized operation of the first refused request. It retains recognized public paths without query strings and uses the store origin for unknown routes. This distinguishes a refused catalog request from a failed delivery selection even after the worker is replaced. A denial before the form is submitted says nothing about postcode coverage. It stops on a refused delivery or catalog request and keeps the previous observation dates. Run `scripts/check_eci_delivery.py` in the worker image with networking disabled to replay the guest dialog and synthetic responses.

The Lidl reader archives the flyer PDF alongside the listing. For shelf prices already included in the observed amount, the watcher requires printed price evidence for the same product, zone and amount, valid both at the change and at review time, without a loyalty requirement. A flyer identifier alone cannot substantiate a price change.

Use `scripts/check_parallel_ingest.py FIRST LAST --current` to distinguish the recorded batch status from today's available products, sightings and price timestamps. The report lists category retention and optional offer failures even on successful runs. Returning a Lidl or E.Leclerc staple to its regular price preserves the original sighting date.

For El Corte Inglés, `docker compose exec worker smart-basket-flyers eci URL` checks the current general supermarket edition from [the official catalog](https://www.elcorteingles.es/catalogos-digitales/supermercado/). Supply the published Contebio or iPaper URL. Add `--apply` to save the advertised single-pack prices for product detail. Set `ECI_FLYER_URL` to the current edition for the daily job and replace it when the issue changes. No credentials or vision model are needed. The reader checks the printed dates, coverage of mainland Spain and the Balearic Islands, exact pack, unit price and a unique branded match. The publication cannot refresh stock, delivery prices or checkout discounts.

The worker's Compose health check verifies that APScheduler started and its process is alive. Use the daily job log to check which sources finished and whether prices were refreshed.

Each step also has a command (`smart-basket-stores`, `-ingest`, `-flyers`, `-forecast`, `-watcher`, `-bi`, `-photos`; `--help` explains them), for example `docker compose exec worker smart-basket-stores import`.

Ollama: install it on the host, pull the model in `OLLAMA_MODEL` (`ollama pull qwen3.5:0.8b`) and keep `ollama serve` running. The containers reach it at `OLLAMA_URL`. `LLM_PROVIDER=none` runs in rules-only mode (FR-41), which is also what happens while Ollama does not answer.

### Run the agents with OpenAI

The [OpenAI override](compose.openai.yaml) routes list interpretation, shelf selection, shopping decisions, catalog entry and flyer images to Terra. Luna judges the price observations. The executors still validate actions and the optimizer computes the basket. `MATCH_AFTER_INGEST` stays off to preserve the curated catalog. The overlay initially processes up to 25 catalog products per run (`OPENAI_CATALOG_LIMIT`, [workload simulation](experiments/llm-benchmark/README.md)). Extra products remain eligible. The limit counts products, not API calls. Embeddings use their own settings. The legacy Anthropic key is cleared in both services.

Set `OPENAI_API_KEY` in the ignored local `.env`. Use the OpenAI override instead of the rules override, with the base file first. The preflight uses synthetic inputs. Without `--live` it checks settings only. The optional live check reserves spend in PostgreSQL and makes billable calls, including a test image. Confirm the account has enough credit and apply migration 0045 before this check. Keep the existing services running until the check succeeds.

```powershell
docker compose -f compose.yaml -f compose.openai.yaml config --quiet
docker compose -f compose.yaml -f compose.openai.yaml build api worker
docker compose -f compose.yaml -f compose.openai.yaml run --rm --no-deps -T api smart-basket-migrate upgrade
docker compose -f compose.yaml -f compose.openai.yaml run --rm --no-deps -T -v "${PWD}/scripts:/qa:ro" worker python -B /qa/check_openai_agents.py --live
```

After a successful check, set `COMPOSE_FILE=compose.yaml;compose.openai.yaml` in the Windows `.env` (use a colon on Unix). Run `docker compose up -d --wait --no-deps api worker`. Restore `compose.rules.yaml` in place of the second file and recreate both services to return to rules. Avoid printing the expanded Compose configuration because it contains credentials.

The [usage view](backend/src/smart_basket/db/migrations/versions/0045_openai_usage.py) estimates charges from the standard [published rates](https://developers.openai.com/api/docs/pricing), including long context above 272,000 input tokens. A model without a listed rate has a null estimate.

The override uses a single cumulative `OPENAI_BUDGET_USD` allowance (default 90 USD) for the API and worker. It never renews automatically. Each request reserves the model's full input window at its uncached long rate plus the requested output ceiling. Settlement replaces the reservation with the reported token cost. Unknown model rates, unavailable storage or insufficient room stop requests. An uncertain delivery can leave a hold. Check `select spent_usd, reserved_usd from openai_budget` and reconcile with the provider before changing the allowance. This local estimate excludes other applications, account adjustments and taxes. It cannot verify the account balance.

### Run without Anthropic

The optional [Compose override](compose.rules.yaml) runs the list interpreter, shopping agent and price watcher on rules. It clears the Anthropic key inside both services, disables the model-based shelf reader and pauses the vision reader for new flyers. Ingestion, expiry of old offers, the separate ECI edition reader and basket optimization keep running. Complex free text and conversational edits lose model assistance. Embedding settings are independent.

Check the configuration with `docker compose -f compose.yaml -f compose.rules.yaml config --quiet`. To activate with the worker code in this branch, use `docker compose -f compose.yaml -f compose.rules.yaml up -d --build --no-deps api worker`. Keep both files on subsequent Compose updates. Running `docker compose -f compose.yaml up -d --no-deps api worker` returns to the base settings, including any provider configured in `.env`.

After ingestion the worker uses a read-only transaction to prepare the day's eligible products in `/data/catalog-review/YYYY-MM-DD` (Madrid date). It skips an empty batch and keeps an existing folder on reruns. This step neither invokes Codex nor applies classifications. The subscription is for supervised work outside the services. Keep login credentials out of the containers.

1. Copy the day's folder locally with `docker compose cp worker:/data/catalog-review/YYYY-MM-DD ./data/`. Keep its `daily-products.json` beside `pending.jsonl`. The manifest limits replay to those products still eligible and keeps reserved batches separate.
2. Review the questions in a local Codex session. Save one JSON object per line in `answers.jsonl` with the original `key` and a `text` string containing the answer in the requested format. The model labels in the override identify the two review stages and form part of each question key.
3. From PowerShell, replay the local copy. Replace the date throughout. This updates the local pending questions and report. Repeat after answering any follow-up questions. Review the report before applying any matches in a separate run.

```powershell
docker compose -f compose.yaml -f compose.rules.yaml run --rm --no-deps -T -v "${PWD}/data/YYYY-MM-DD:/review" worker smart-basket-catalog-agent entry --answers /review --dry-run --report /review/report.json
```

### Metabase dashboards

With the account and the database of the first use, and any Python 3 (standard library only):

```bash
export METABASE_EMAIL=<account email> METABASE_PASSWORD=<account password>
python scripts/metabase_bi_dashboards.py
python scripts/metabase_agent_dashboard.py
```

They can be run again: they update what exists. The charts are empty until the star schema has data.

## Keeping the curated catalog

Products and prices come back with a crawl; the canonical layer does not. Which product belongs to which canonical and leaf comes from batches of model judgements and reviews by hand, so it is saved apart from the database, in two files. `catalog/catalog-snapshot.json` holds the category tree, every canonical with its name, leaf, unit, usual quantity and products, and the consolidations in force, which translate the old leaves to article types (decision 0036). `catalog/catalog-characteristics.json`, written and read next to it (`--characteristics` names another path), holds the characteristics of every product. A product is written as its chain and a fingerprint of its SKU and name, never the SKU or the name themselves, so nothing a chain publishes is in this repository.

```bash
# From backend/, after `uv sync` (see Developing); the variable makes `uv run` read the root .env
export UV_ENV_FILE=../.env

# Save it, both files
uv run python ../scripts/catalog_snapshot.py export ../catalog/catalog-snapshot.json

# Rebuild it on a database that was crawled again (when the first daily cycle has ended)
uv run python ../scripts/catalog_snapshot.py restore ../catalog/catalog-snapshot.json --grouping grouping.json --apply
uv run smart-basket-catalog-agent regroup --grouping grouping.json
uv run python ../scripts/catalog_snapshot.py finish ../catalog/catalog-snapshot.json --apply
uv run python ../scripts/catalog_snapshot.py compare ../catalog/catalog-snapshot.json
```

The files hold no products, only their fingerprints, so there is nothing to restore before the crawl: `restore` and `finish` stop on a database without products. Restore once every chain has been read, because `finish` records each consolidation only once. Then set `MATCH_AFTER_INGEST=false` in `.env` and run `docker compose up -d`, or the rules would add their own duplicates of the curated products at the next cycle.

`restore` creates the categories the seed does not have, finds each product by chain and SKU and leaves the unmatched ones in a staging canonical, because the regroup only moves products that already have a canonical. The regroup is reversible (`undo-regroup`) and pins what it moves against the name rules. `finish` puts the withdrawn products with their group, gives each canonical back its variant key, usual quantity and unit, stores the characteristics and the consolidations, and refreshes the columns derived from them (`ordinary`, `unusual`, `facets`). A restored consolidation cannot be undone, because its undo trail is not in the files. Products the snapshot does not know stay as the crawl left them. Export the snapshot again after every session that changes the catalog; both files have one entry per line and the same catalog always gives the same bytes, so the commit shows what changed.

## Developing

Backend (needs [uv](https://docs.astral.sh/uv/) 0.13.6 or newer; it installs Python 3.15 itself):

```bash
cd backend && uv sync
```

```bash
docker compose up -d db && uv run --env-file ../.env smart-basket-migrate upgrade head && uv run --env-file ../.env smart-basket-seed
```

```bash
uv run --env-file ../.env smart-basket-api
```

The backend reads its settings from the environment or a `.env` file in the working directory (see `smart_basket/config.py`); `--env-file` gives it the one at the root, whose `DATABASE_URL` and `VALHALLA_URL` point at the ports Compose publishes. Lint and format with ruff:

```bash
uv run ruff check . && uv run ruff format --check .
```

Web (Node 26), with `/api` proxied to `http://localhost:8000` (override with `VITE_API_PROXY`):

```bash
cd web && npm ci && npm run dev
```

## Testing

```bash
cd backend && uv run pytest
```

Without `TEST_DATABASE_URL` the tests that need a database are skipped. The migration tests need a disposable database; they downgrade it to empty and upgrade it again:

```bash
docker compose exec db createdb -U smart_basket smart_basket_test
```

```bash
TEST_DATABASE_URL=postgresql+psycopg://smart_basket:<password>@localhost:5432/smart_basket_test uv run pytest tests/db
```

Without `tests/db` the same command runs the whole suite, as CI does.

Web type check, build and unit tests:

```bash
cd web && npm run typecheck && npm run build && npm run test
```

End-to-end tests of the web. They start their own development server and answer the API with mocks, so nothing else has to be running, and they use the Google Chrome of the machine:

```bash
cd web && npm run e2e
```

Without Chrome, use Playwright's own Chromium:

```bash
npx playwright install chromium && PLAYWRIGHT_CHANNEL= npm run e2e
```

`npm run e2e:real` runs one flow against the running app instead (`E2E_BASE_URL`, `http://127.0.0.1:8080` by default); it needs a catalog with prices and Valhalla ready.

CI (`.github/workflows/ci.yml`) runs ruff, pytest with the migration tests against the repository's database image, the TypeScript check, web build, unit and end-to-end tests, and validates and builds the Compose images.

## Building the documentation

Requires a LaTeX distribution (TeX Live or MiKTeX). Build from each document's folder, since `\input` paths are relative:

```bash
cd docs/memoria-prompts && latexmk -pdf memoria-prompts.tex
```

## Context

Course project for *Sistemas de Información de Gestión y Business Intelligence* (Management Information Systems and Business Intelligence), Computer Engineering degree, Universidad de León, 2026-2027.

Author: Iván Rodríguez Steuerberg.
