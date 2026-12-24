---
type: Architecture Decision
title: "0037 Small photo copies served by the app and catalog answers kept in memory"
description: The app serves its own 320 px WebP copy of each product photo instead of the chain's original, keeps the catalog answers in memory in the server and in the page, and loads the web in parts, so filtering, opening a family and going back do not wait for anybody's site.
tags: [decision, web, performance, images, caching]
status: stable
generated:
  by: claude-code/claude-opus-5-6
  at: 2026-12-24T20:00:00+01:00
sources:
  - id: caddy
    resource: ../../infra/caddy/Caddyfile
    title: How the web server hands out the copies
---
# Context

The author found that going somewhere and back was slow, and that a filter waited first for the API and then for the photos. The photos were loaded from each chain's site at the size those sites publish. Sampled on 2026-12-23: RadarSuper (Alcampo and Carrefour) 800 px files that took from 1.8 to 7.7 seconds to start, Alimerka PNGs of 55 to 175 KB, Aldi PNGs of 0.8 to 2.6 MB, three of four not finished after 20 seconds. A card shows them at about 160 px.

# Decision

1. **Copies.** `/api/photos/<2>/<md5 of the address>.webp` is a 320 px WebP of the photo (2 to 16 KB in the sample), kept in the `photo-data` volume and cached for a year: a new photo has a new address. Caddy serves the ones on disk without touching the API.
2. **Never wait.** A copy that does not exist yet answers with a redirect to the original and is made in the background by four threads of its own. The worker copies the new ones after each crawl, and `smart-basket-photos` does it on demand, one at a time per server and the cheapest product of each canonical first.
3. **Only where the site allows it.** Dia and Lupa answer photos to a browser only, and their `robots.txt` do not disallow them: the nightly copy opens one page of the site in the Chromium that already reads their catalogs ([0006](/decisions/0006-data-collection-with-a-real-browser.md)) and reads the photos from there, one at a time. A refusal is a failure and nothing more is tried. Aldi's `robots.txt` disallows its photo server, so those are never copied: the person's browser loads them, at the 360 px its own product pages ask for instead of the original of up to 4000 px (measured on 2026-12-24 on six photos: from 517-2,606 ms to 36-201 ms). A card whose cheapest product is Aldi's shows another chain's photo of the same article when there is one.
4. **Alcampo's own site is not a source** of photos: it answers automated access with a CAPTCHA ([0006](/decisions/0006-data-collection-with-a-real-browser.md)). With copies, how slow RadarSuper is stops mattering.
5. **No request leaves the catalog.** The route only fetches an address stored in `chain_product`, only from the listed servers and without following redirects.
6. **Pages of an article** show the copy at once and lay the original over it when it arrives.
7. **Catalog answers.** The server fills family rows, orders, promotions and category rows when it starts, and asks PostgreSQL once a minute whether the catalog changed (the counters of written rows and the day, one small query). Only then does it make them again, behind the requests, which read the old ones meanwhile. Whole answers are kept too until that refresh, up to 8,000, except those that say where the shopper is. It sends an `ETag` and one minute of `max-age`. The page keeps the answers in memory (fresh for 5 minutes, shown while renewed for 30), asks for a family when the finger or pointer reaches its link, and restores the list and the scroll on going back.
8. **The web in parts.** The map, the list, the plan and the history load when needed, preloaded when idle.

9. **One tap away.** After each refresh the API asks itself, leaving room for the shoppers, for the listings a single tap opens from every section and family, for what a list shows of each category and for the common searches.
10. **A restart opens warm.** The answers are also written to `/data/answers.jsonl.gz`, with the code version, the database and the state of the catalog. A restarted API shows them for the seconds its first refresh takes; other code, another database or a copy older than a week is ignored.
11. **PostgreSQL** gets memory for this catalog in `compose.yaml` (1 GB of shared buffers, 32 MB per sort, `jit` off, costs of an SSD): the factory settings read the disk and compiled queries that take milliseconds.
12. **No third party before the first paint.** The font is served by the app.
13. **A general word is not a question for the model.** «queso» is unresolved because it can mean several articles, but the catalog knows what it buys, so only lines with something unexplained go to the LLM. The travel times of the last ten minutes are remembered, in memory only.

Measured with 1,682 different requests, 25 lists and about 750 actions in a browser ([report](../../docs/qa/2026-12-23-qa-rendimiento.md)): first hit p95 139 → 79 ms, the first ten seconds after a restart p50 1,284 → 55 ms, reading a list p50 2,489 → 102 ms, content after a tap p95 47 ms on a desktop.

# Consequences

* The copies are a local cache, never in the repository; deleting the volume only makes them again.
* A change of the catalog shows one or two minutes after it settles, and every 15 minutes during a crawl. Without the watcher (`WARM_CATALOG` off, as in the tests) the entries expire after ten minutes.
* All the photos would take about 0.7 GB: 7.4 KB on average in a sample of 280, 25.8 KB the largest, 92,246 different photos of active products on 2026-12-23.
* A photo the browser asks for goes to nobody else: the chains see one download per photo instead of one per shopper.
* Aldi's own products come from Aldi's server, one download per shopper.

# Revisit when

* The app is published: serving copies of the chains' photos to the public needs their permission or a feed ([competitors](/product/competitors.md)).
* The volume grows past a few gigabytes: photos of withdrawn products are not deleted yet.
