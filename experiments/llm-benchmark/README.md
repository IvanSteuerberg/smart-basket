# LLM benchmark, first pass (2026-11-01)

First pass of the [AI model benchmark](../../knowledge/evaluation/ai-model-benchmark.md) for decision 0005, run on the author's laptop (Intel Core Ultra 7 258V, 32 GB, Intel Arc 140V) with Ollama 0.40.13.

* `lists.json`: 8 example shopping lists in Spanish (5 to 29 items) with the expected interpretation. They were written for this pass; the full benchmark needs about 30 real lists.
* `bench.py`: for each model, interprets every list with JSON schema output, asks for one tool call per item on four lists, and writes a ~120-word explanation twice. Temperature 0, seed 42, thinking off for Qwen and Gemma, 1,500 output tokens at most.
* `results.jsonl`: one line per call with validity, F1, token counts and timings.

Run with a local Ollama server (`ollama serve`); the integrated GPU needs a second server started with `OLLAMA_IGPU_ENABLE=1` and its own `OLLAMA_HOST`:

```bash
python bench.py 127.0.0.1:11434 cpu qwen3.5:2b gemma4:e4b
```

## Subscription comparison, 2026-12-28

The first choice to pilot is **GPT-6.1 Terra for shopper requests and complex reviews, GPT-6 Luna for the watcher's simple price rises and drops**. DeepSeek V4.1 Flash via OpenCode Go 2 also worked well on the watcher and conversations. None of the three should approve catalog merges on model confidence alone. This is an offline experiment. It makes no production routing, credential or billing changes.

### Replay

Run from the repository root. The first command only needs Python. The remaining commands use the backend environment. The recorded answers live in [terra-20261228](terra-20261228/). No replay needs network access, model keys or a database.

```bash
python experiments/llm-benchmark/simulate_openai.py --compare
python experiments/llm-benchmark/simulate_openai.py --compare --watcher --recommender
python experiments/llm-benchmark/replay_conversations.py
python -m pytest experiments/llm-benchmark/test_simulate_openai.py
```

| Check | Terra | Luna | DeepSeek Go 2 |
| --- | ---: | ---: | ---: |
| Whole conversations passing every checked turn | 40/40 | 38/40 | 40/40 |
| Individual turns | 89/89 | 87/89 | 89/89 |
| Typed shopper requests with actual messages | 108/108 | 105/108 | 107/108 |
| Original action menu | 183/189 | 182/189 | 180/189 |
| Watcher, frozen set | 78/84 | 78/84 | 80/84 |
| Watcher, previously opened regression set | 111/112 | 107/112 | 111/112 |
| Watcher, critical subset across both sets | 49/49 | 49/49 | 49/49 |
| Original list matching F1 | 0.9872 | 0.9744 | 0.7821 |
| Amount and unit at the original position | 78/78 | 77/78 | 78/78 |
| Reference words including attributes plus amount, by position | 77/78 | 77/78 | 78/78 |

The decision makers received inputs without the reference answers. Terra and Luna used fresh subscription subagents at low reasoning effort. DeepSeek used the second [OpenCode Go subscription](https://opencode.ai/docs/console/go/) through an isolated client with tools and session persistence disabled. Inputs were synthetic prompts, public product labels and catalog options. Batched messages in a single context, model-specific instructions, client overhead and the different subscription routes limit comparisons. Repeated orders test stability. They do not add independent examples. No paid OpenAI calls were used. This does not measure live API latency, token usage, authentication or reliability.

Malformed transport was handled before scoring. An incomplete Luna submission with placeholder answers was discarded and recollected in smaller blocks. Two malformed DeepSeek outputs were requested again. Numeric transport IDs and JSON lines were normalized without changing choices. PowerShell replaced accents with question marks in 24 Luna and three Terra readings. Those characters were restored from the Spanish words. Dependent prompts that changed were submitted afresh. The original local captures were retained. No answers were chosen by their scores.

* **Conversations.** Before collection, the first ten IDs by SHA-256 per writer were taken from four groups of 40 previously opened I24 conversations. The original archive had digest `e0c21c45a1e72ac117ef31235f4ff075f5a9e247a3718212363863d6022e3779`. Each message sees the model's own history. Answers are keyed by a digest of the system, input and schema. Replays use the real request handler with in-memory executors, a scripted initial list and four explicit starting brands. The simulated brand edit now removes the old brand from the label as the real executor does. The scorer splits hyphens and permits long stems for inclusion checks. All models preserved the 14 required unchanged states. Luna made two extra correction calls, restored cheese on a store-only request and undid the wrong priority change. No model used a fallback. Prices, route quality, available stock and generated prose are outside these checks.
* **Shopper requests.** Each model saw three orders of the 41 v1 and 22 v2 menu scenarios and the 36 typed messages. Each path preserved the plan in all 42 designated no-change or untrusted-data runs. A further 24 stale observations with empty shopper text are deterministic no-ops before any model call. Earlier the agent asked a question 16 times and omitted an explicit action eight times. The recorded empty answers remain available for audit. In a separate typed case DeepSeek once turned a hypothetical question about Mercadona into a hard filter.
* **Watcher.** Three orders of the 28 frozen scenarios and two of 56 archived ones. The proposed split uses Luna only for `price_spike` and `price_drop`, and Terra elsewhere, including unsupported discounts and package changes. It recovered 189/196 and 49/49 critical decisions, matching Terra. Luna alone missed a real shrinkflation case. The split was chosen after reviewing these results and still needs independent validation. The reserved evaluation set remains unopened.
* **Lists.** The eight synthetic lists above contain 78 lines. The original lexical scorer is sensitive to plurals and greedy pairing. A second check keeps source order, accepts plural inflections and checks reference words and quantities. It does not prove semantic equivalence. Terra used “bebida de avena” for “leche de avena”. Luna represented six 1.5 L bottles as six units with size in an attribute instead of nine litres. All three flagged six of seven vague lines and preserved the one explicitly graded brand.

### Replay of real price changes

`python experiments/llm-benchmark/replay_price_changes.py` runs the recorded choices through the watcher and its simulated executors. No alert or trace is written. The comparison below measures agreement with the historical action, **not accuracy**.

* From the 479 price movements in the three morning windows, take 12 per direction and presence of supporting evidence. Rank each group by SHA-256 of the observation date and public price fields, using sorted JSON. There are 48 rows and 46 distinct prompts. A repeated observation was kept on each sampled date. Historic actions were hidden from both models.
* Of the 24 cases where the watcher offered an alert, the earlier worker reported 19, Terra 23 and Luna 20. The decisions matched the worker on 43 and 37 rows respectively. Terra and Luna agreed on 40 rows, including 20 alerts. Three alerts issued by Terra went to review with Luna, two of them for the same sea bass on different dates. The original size comparison mixed loose cans and full packs.
* In the scheduled 600 watcher steps there were 351 distinct combinations of model, observation and offered actions. For 241 steps these matched the preceding morning exactly. In 22 cases the action changed, including 14 changes in whether an alert was raised. Reusing all these answers could have saved at most USD 0.72 on Terra, or USD 0.24 with Luna on simple price changes, over the three days. This is a retrospective upper bound. An archived trace does not establish that the exact prompts or model versions were identical. The projected totals assume fresh decisions.

### Controlled comparison of the price evidence

A local replay used the same database, observation time (04:20 Madrid time on December 28) and 134 events before and after the correction. Absolute price comparisons and corroborating moves now use the same canonical product, unit and total content. A chain selling at a stable price counts among the comparison chains. A zone marked unavailable contributes neither a price nor a move.

The paired test includes all 104 changes to the evidence, 52 rises and 52 drops. Each side preserves the product, observed and baseline prices, dates and non-peer evidence. The two versions were separated into blind contexts, with a mix of old and corrected inputs in each. After including stable chains, 61 prior answers per judge still had the same complete prompt. The other 147 were collected for the final paired test. An export wrapper and string IDs in one Luna batch were normalized without altering any judgments. The replay verifies the stored prompt digests. Nothing from the reserved evaluation set was used.

| Policy | Proposed alerts before | Proposed alerts after | Reviews after | Dismissals after | Unchanged decisions |
| --- | ---: | ---: | ---: | ---: | ---: |
| Terra | 52 | 40 | 50 | 14 | 90 |
| Luna | 53 | 40 | 50 | 14 | 88 |

Fifteen events lost the option to alert because the corroborating movement belonged to a different quantity or unit. Of those, both policies had alerted on 13. The two models agreed on 101 decisions before and 104 after. The test measures changes in decisions on these inputs. It cannot certify the underlying promotions or establish that any individual decision was correct. This comparison fixes the evidence about offers to isolate the peer calculation.

### Which offer explains a price change?

This follow-up uses the same 134 observations from the pre-crawl snapshot, including the 104 pairs above. An overlapping campaign had incorrectly labeled 11 previous prices as discounted. The check now considers the applicable zone and compares the recorded discount with the observed amount when the discount amount is known. A newly advertised price can start between two observations.

Five of the 104 revised prompts changed again. The replay keeps 99 matching inputs and adds blind decisions on those five and the 30 events outside the paired comparison. Terra and Luna agreed on 133 of 134 decisions. Luna sent a reduction on Snickers Creamy 146 g at Lupa, from EUR 2.99 to EUR 1.49, to review.

For 27 drops, the product offer in the same zone was valid on the observation and comparison dates, and its normal and discounted amounts matched both observations exactly. Only these 27 prompts were repeated, with that fact added. Luna switched the Lupa decision to an alert. Both models then proposed 48 alerts, 71 reviews and 15 dismissals. Of the 134 events, 56 offered the option to alert. Neither policy proposed an unavailable action. This was an exploratory change after seeing the results. Agreement on this sample does not establish accuracy on new prices.

### Independent check after the next ingestion

Freeze the detector, prompt and selection rules before inspecting the answers. Use only changes in a price interval that began with the December 29 catalog readings and were confirmed by a sighting in those runs. Exclude calendar restorations that have not been seen again, as well as products already present in the 134-event comparison. Deduplicate identical prompts. For each combination of direction and presence of evidence select at most 12 in SHA-256 order of date and public price fields. Fill unoccupied slots from the remaining observations in the same order, up to 48. Withhold identities of the previous policy, previous decisions and other model's decisions.

Check that each choice is valid and runs without a fallback. Report the two action distributions, all differences about whether to alert, and how the policies handled current web offers confirming both prices. Check the underlying price observations and the dated offers independently. Count inconclusive cases separately. Do not select or rewrite any answer after scoring. This is a check on new events. Human evaluation and a metered API trial would be required to estimate precision and actual charges.

The twelve catalog runs ended at 10:25 Madrid time on December 29. Of 139 movements in the detector window, 11 had a newly observed price interval from those runs. One product was already in the previous sample. All [ten remaining prompts](terra-20261228/prices-fresh.jsonl) were distinct. The replay preserves the detector's original field order and verifies each rendered prompt against its digest. Terra and Luna ran independently with low reasoning effort on the subscription. [DeepSeek Flash on Go 2](terra-20261228/dsgo2-prices-fresh.json) saw the same ten inputs without previous decisions. The replay joins its answers by prompt digest.

| New events | Terra | Luna | DeepSeek Go 2 |
| --- | ---: | ---: | ---: |
| Alerts | 4 | 4 | 4 |
| Escalations for review | 6 | 6 | 5 |
| Dismissals as false positives | 0 | 0 | 1 |
| Overrides or defaults | 0 | 0 | 0 |
| Alerts without supporting evidence | 0 | 0 | 0 |

Terra and Luna agreed on all ten decisions. DeepSeek differed only on Alcampo sardines, up from EUR 1.50 to EUR 2.63. It inferred that a promotion probably ended because the new price was close to the EUR 2.58 peer median. The promotion was unconfirmed, so agreement here cannot establish accuracy.

All three models proposed the same alerts. Each of the four alerts involved hake by the kilo. All four had a rise for the same article and weight in another chain that morning. Two alerts concerned the same pair of products at Gadis and Froiz, so those observations are correlated. The other six had no corroboration. Their actual importance remains undetermined. All ten current prices and previous intervals matched the recorded amounts. There were nine rises and only one drop, with no active web offer confirming both prices. This sample cannot test the effect of those offer labels. No alerts were published by this replay.

### Catalog agreement

The index contained other chains only. For each of 11 ECI sections, ten previously mapped products from run 291 were shown with six shuffled candidates. The new classification batch was excluded. Seven prompts per section included the existing equivalent and three deliberately omitted it. Each positive proposal received a separate blind review.

| Check | Terra | Luna | DeepSeek Go 2 |
| --- | ---: | ---: | ---: |
| Agreement including abstentions | 79/110 | 68/110 | 64/110 |
| Chose the existing equivalent when present | 61/77 | 64/77 | 59/77 |
| Abstained when the equivalent was hidden | 18/33 | 4/33 | 5/33 |
| Agreed among all positive proposals | 61/86 | 64/105 | 59/102 |
| Agreed after review | 49/64 | 58/82 | 57/82 |
| Agreed after review and high confidence | 47/55 | 52/69 | 50/67 |

Previous mappings are a reference, with possible errors and differences in category granularity. Even the most selective pass retained disagreements. No test proposal was applied.

### Refresh the morning usage sample

After the scheduled worker has finished, export only aggregated counts in a read-only transaction. From PowerShell in the repository root, for example,

```powershell
Get-Content -Raw -Encoding utf8 experiments/llm-benchmark/morning_usage.py | docker compose exec -T worker python -B - 2026-12-25 2026-12-27 | Set-Content -Encoding utf8 data/mornings.json
python experiments/llm-benchmark/simulate_openai.py --mornings data/mornings.json --new-lines-per-day 25 --calls-per-day recommender_typed=25 --renew-articles 100 --input-scale 1.1 --output-scale 1.25 --grant 90
```

The example reproduces the 1,095 metered calls used for the three-day baseline. Dates are inclusive. By default the local Madrid window is 05:00 through 06:59. Set `--stop-hour 8` on the export if the scheduled work continued into the following hour. Check for additional manual runs in the selected window. This is a time and component filter, with no direct link to the scheduler. Interactive calls and local answer-book misses are excluded. Output includes separately reported reasoning tokens, if any. The 1,900-call manual watcher run is modeled separately with `--extra-watcher-runs 1`.

Usage has no direct link to individual watcher decisions. The export only splits out price changes if every call matches a unique completed run by time and model, with the same number of steps, no retry and no fallback. Otherwise the split estimates are omitted. A missing watcher day or any failed or unmetered call interrupts the export. The optional `--mornings` file replaces the scheduled costs alone. Existing samples for article renewals, interactive calls and extra runs remain fixed.

### Fourth morning and subscription work

The [December 25–28 sample](terra-20261228/mornings-28.json) includes 1,825 calls. The last morning added 529 catalog calls for 173 items, 200 watcher calls and one flyer scope call. Of the 173 items, 109 were from Lidl and 52 from Aldi. The sample days had 32, 21, 106 and 173 catalog decisions respectively. The 106 include four flyer decisions in a later batch.

The table assumes 30 days, 25 typed calls and 25 uncached lines per day, 100 article renewals, 10% more input and 25% more output. Luna judges simple price rises and drops. Terra handles the other tasks except for the alternative product judge in the third column.

| Work on the API | Terra as product judge, USD | Luna as product judge, USD |
| --- | ---: | ---: |
| All four mornings in the average | 102.19 | 80.22 |
| December 28 catalog on the subscription | 74.21 | 52.24 |
| Both mornings above 100 catalog items on the subscription | 56.63 | 34.66 |
| Same exclusions, every day at the new peak and one extra watcher run | 72.37 | 50.40 |

```bash
python experiments/llm-benchmark/simulate_openai.py --mornings experiments/llm-benchmark/terra-20261228/mornings-28.json --new-lines-per-day 25 --calls-per-day recommender_typed=25 --renew-articles 100 --input-scale 1.1 --output-scale 1.25 --grant 90 --catalog-on-subscription 2026-12-27 --catalog-on-subscription 2026-12-28
```

The two exclusions remove 840 catalog calls from the sample, preserve all other calls and recalculate the peak. The calculator excludes the entire catalog workload of each selected morning. It does not divide calls among different batches on the same day. This is a hypothetical use of the existing offline review process for large batches. The simulation neither triggers it nor assumes unlimited subscription quota. The timing, availability and cost of manual review are outside the projection. The threshold is exploratory. The earlier projections below keep the first three mornings unchanged.

### Repeated catalog volume after the billing refusal

The December 29 production job had 74 catalog items. The provider reported insufficient credit. All 74 initial requests failed without metered tokens. This morning cannot be counted as a zero-cost success or included in the observed average. The [four measured mornings](terra-20261228/mornings-28.json) have [332 catalog decisions](terra-20261228/catalog-items-28.json) in total. The largest daily mean for this route after the token allowances was USD 0.02689 per item on December 25. This is a day average, not a bound for one item.

The previous two-day exclusion leaves a largest paid batch of 32 items. A rule excluding only batches above 100 would still pay for 74. To test that gap, replace the catalog traffic in **every** morning by a fixed daily volume at the highest observed daily mean per item. Leave watcher and flyer calls in place. Keep 25 typed calls, 25 new list lines per day, 100 article renewals across the period, 10% more input, 25% more output and a USD 90 planning allowance. Luna handles price rises and drops only. Terra handles the reader, catalog and other calls. Peak columns repeat the busiest remaining morning every day and add one extra 1,900-call watcher run.

| Catalog items on the API every day | 30 days, mean | 30 days, peak | 31 days, mean | 31 days, peak |
| --- | ---: | ---: | ---: | ---: |
| 0 | 47.22 | 61.04 | 48.68 | 62.79 |
| 25 | 67.38 | 81.21 | 69.52 | 83.63 |
| 32 | 73.03 | 86.86 | 75.36 | 89.46 |
| 33 | 73.84 | 87.66 | 76.19 | 90.30 |
| 74 | 106.91 | 120.74 | 110.37 | 124.47 |

```bash
python experiments/llm-benchmark/simulate_openai.py --mornings experiments/llm-benchmark/terra-20261228/mornings-28.json --catalog-counts experiments/llm-benchmark/terra-20261228/catalog-items-28.json --catalog-items-per-day 25 --days 31 --peak-days 31 --new-lines-per-day 25 --calls-per-day recommender_typed=25 --renew-articles 100 --input-scale 1.1 --output-scale 1.25 --extra-watcher-runs 1 --grant 90
```

The two catalog options above must be supplied together. The count file maps each measured catalog date to a positive number of items. This mode replaces the original catalog workload and cannot be combined with `--catalog-on-subscription`. The output `max_catalog_items_per_day_in_grant` holds the other work fixed. A starting scenario of up to 25 paid catalog items daily leaves USD 6.37 inside the planning allowance even in the 31-day peak simulation. It relies on handling any additional workload separately. It does not activate a provider, enforce a cap, include subscription costs or guarantee sufficient credits. A real pilot would require verified funds, a spending limit enforced before requests and a metered trial.

### Budget for a pilot with written shopper requests

The first estimate for `recommender` blended 198 calls since December 10, of which 189 were from the old action-menu test on that date. On December 25 four `recommender` calls coincided with four groups of typed shopper edits. The four calls had 32,463 input and 668 output tokens. Using their size as a separate `recommender_typed` scenario raises the Terra estimate from USD 1.86 to USD 8.95 per 1,000 calls. The sample is small. One call can produce multiple edits, a correction can require another call, and a new line can trigger reader work. The rates below assume independent counts of calls and newly read lines. Use the recent profile for pilot planning and retain the earlier mix for comparison.

Both columns put Luna on price rises and drops, Terra on other monitoring, user messages, line interpretation and final review. The right column also uses Luna for the product judgments. All amounts cover 30 days. A peak month repeats the most expensive morning every day and includes one additional watcher run.

| Daily workload | Terra as product judge | Luna as product judge |
| --- | ---: | ---: |
| Average mornings, 25 typed calls, 25 new lines | 68.42 | 52.12 |
| Average mornings, 100 typed calls, 50 new lines | 111.94 | 79.34 |
| Peak mornings, 100 typed calls, 50 new lines | 153.05 | 120.45 |
| Average mornings, 25 typed calls, 25 new lines, extra tokens and renewals | 83.49 | 61.52 |
| Average mornings, 100 typed calls, 50 new lines, extra tokens and renewals | 133.96 | 92.39 |

Extra tokens and renewals mean 10% more input, 25% more output and 100 renewed article judgments in the period. With a USD 90 planning budget and that overhead, a pilot at 25 new lines per day has room for 46 typed calls per day on the first route, or 120 on the second. These are projections from historical usage on another provider. A budget estimate cannot prevent a charge.

```bash
python experiments/llm-benchmark/simulate_openai.py --new-lines-per-day 25 --calls-per-day recommender_typed=25 --renew-articles 100 --input-scale 1.1 --output-scale 1.25 --grant 90
```

`max_calls_per_day_in_grant` shows how many calls of each specified type would fit if the other work stayed fixed. Use `recommender_typed=0` to quote its capacity before allocating any calls. A null value means the rest of the workload exceeds the assumed budget or the call's calculated price is zero. Capacities for different tasks share the same credit balance and cannot be added.

`max_peak_days_in_grant` holds calls, new lines, renewals and extra runs fixed. It replaces average mornings by the most expensive one in the sample until reaching the allowance. It includes the selected peak days. With the three-day sample, the USD 90 pilot with 25 typed calls, 25 new lines, extra tokens and renewals fits four peak days in 30 or two in 31. With an extra 1,900-call run it fits zero in 30, and in 31 even the mean exceeds USD 90. The day count is a sensitivity test. It gives no probability of a future overrun.

### Earlier projections with the historical call mix

[Standard short-context rates](https://developers.openai.com/api/docs/pricing) read on December 28 were USD 1 input and USD 5 output per million tokens for Terra, and USD 0.10 input and USD 0.50 output for Luna. [workload.json](terra-20261228/workload.json) holds only aggregates. December 25–27, from 05:00 through 06:59 Madrid time, included 1,095 metered calls for catalog entry, flyer handling and monitoring, with 3,086,862 input and 390,740 output tokens. The small sample includes a holiday. Another 1,900 monitoring calls on December 25 were priced separately. Of those, 282 checked simple price movements, compared with 479 of the 600 scheduled monitoring calls. Price subsets use step order aligned with chronological metering within five complete runs. Counts balanced without retries. There is no direct per-step metering key.

| Assumption | Terra | Luna for price changes | Luna for all monitoring | Luna |
| --- | ---: | ---: | ---: | ---: |
| 30 average days, scheduled work only | 50.41 | 38.32 | 35.13 | 5.04 |
| 30 peak days with the extra work below | 101.27 | 88.68 | 79.92 | 10.13 |
| 31 peak days with the same daily traffic | 104.46 | 91.47 | 82.57 | 10.45 |
| 30 peak days with 25% more output tokens | 111.02 | 97.92 | 88.78 | 11.10 |
| 30 peak days with 10% more input and 25% more output | 117.25 | 103.09 | 93.23 | 11.72 |

The stress case repeats the most expensive morning each day. Add 100 interpretation calls and 100 recommender calls every day at their historical mean sizes, plus one extra run of 1,900 monitoring calls across the entire period. These are hypothetical calls. Rules can handle some lists without a call and a single conversation can require several. Go 2 is a separate subscription and has no assumed OpenAI token price.

```bash
python experiments/llm-benchmark/simulate_openai.py --peak-days 30 --calls-per-day interpret=100 --calls-per-day recommender=100 --extra-watcher-runs 1
python experiments/llm-benchmark/simulate_openai.py --peak-days 30 --calls-per-day interpret=100 --calls-per-day recommender=100 --extra-watcher-runs 1 --input-scale 1.1 --output-scale 1.25
```

`--days` sets the period. `--peak-days` replaces average days within it. `--scale` multiplies routine work alone. Token multipliers cover routine, extra and interactive work. Repeating `--calls-per-day` accumulates counts for that component. `--workload` accepts a replacement aggregate file. Set `--grant` to the actual allowance remaining. The comparison uses unrounded USD amounts.

The [Pro credit terms](https://help.openai.com/en/articles/20001626-api-credits-benefit-for-eligible-chatgpt-subscriptions) require activation for a linked API organization and prorate the first grant. A full USD 100 allowance is an assumption. No account grant or balance was verified. Paid credits may be consumed after free credits run out. The calculator cannot cap spending. Before enabling automatic use, measure real tokens including reasoning, retries and images, and enforce a stop before the available allowance is exhausted.

### Shelf reader and reuse of previous decisions

The live API tries the shelf reader before the older interpretation path. A reader call can cover five lines and a judgment up to 45 products. A line with new wording can cause multiple calls. The shelf reader reuses previous readings. The original 100 + 100 stress test above includes 100 calls to the older interpretation path each day, which usually would not run on a successful shelf reading.

The sample uses four lines from each of four synthetic list writers. Within each set, take the first four IDs by SHA-256 from the earlier, opened 99-line evaluation. The source file digest is `ae710a1d6a8419f7f1da0d9c230dd2ae468d588615895d576e7cfe74fdc15901`. The selection was frozen before collecting answers. All 1,018 distinct product IDs still matched the archived store labels. Each judge saw the same 29 numbered blocks containing 1,026 product judgments. The input used the earlier reader's interpretation of the line, the archived label, article and size, and the most recent available store price when the sample was prepared. The writer's intended answer and reference grades were withheld.

```bash
python experiments/llm-benchmark/replay_shelves.py
```

The [sample](terra-20261228/shelves.jsonl) stores each product as `[id,chain,canonical,name,article,size,price,reference,archived_mark]`. A separate model assigned the reference grades during the original evaluation. The archived column replays those earlier reader decisions on this subset. The current runs replay the production judge, settle other brands and reconcile marks within a card. The score gives credit for acceptable products tied at the top in each chain, then averages over the chains for each line, then over 16 lines. It gives half credit when a model would omit a required caveat. The 164 combinations of line and chain form a small regression check. It excludes search recall, extraction of intent, stock and price optimization. A second replay also tests the last review of the proposed purchases.

| Model | Agreement with A and B combined | Mean score before checking declarations | Mean score after checking declarations |
| --- | ---: | ---: | ---: |
| Historical reading | 845/1,026 | 0.8795 | 0.8738 |
| Terra | 929/1,026 | 0.9673 | 0.9617 |
| Luna | 858/1,026 | 0.9153 | 0.9540 |
| DeepSeek Go 2 | 829/1,026 | 0.8716 | 0.9102 |

The check for explicit declarations was added after inspection. One line asked for cooked ham without lactose. Luna marked 41 products without that explicit declaration as possible alternatives. One of these had been accepted by the reference and by Terra because the canonical title mentioned it. The product label did not. The application now checks chain declarations before it uses either a fresh or a cached ranking. The replay has only the labels. Live matching can also use the packaging. The check is deliberately stricter than that reference.

### Blind final check of the proposed purchases

The last step uses the application's own `ShelfReader._checked` on each judge's marks, followed by the same label filter at selection. Here the old reader's unit price is reconstructed from the recorded price and quantity per piece. Terra saw the line, its meaning and the candidate purchases with their prices. The initial judge, grades and reference answers were withheld. Identical prompts across routes reuse one answer. A second pass checks newly selected replacements, when any are required. The 46 calls used [29 distinct prompts](terra-20261228/terra-final-checks.json), including replacement checks. This isolates the final review on the fixed set of products. It does not rerun shelf search or the additional search for missing chains.

| Product judge | Final check | Check calls | Suggested returns | Grades changed by the application | Mean score with both checks |
| --- | --- | ---: | ---: | ---: | ---: |
| Terra | Terra | 14 | 5 | 4 | 0.9643 |
| Luna | Terra | 15 | 2 | 2 | 0.9548 |
| DeepSeek Go 2 | Terra | 17 | 5 | 4 | 0.9130 |

The Terra and Luna routes improved slightly on store-brand rice. The final review did not make up the difference on plain yogurt. There were still 8 products the reference rejected among Terra's top two grades and 13 among Luna's. The review also removed some acceptable products. The sample is too small to treat a one-point gap as a reliable estimate of a production difference.

### Product judgments with the corrected pack sizes

The archived size used the amount per piece with a suffix such as `0,33 l en 12`. The reader also divided the pack price by that single amount. The corrected version shows `12 x 0,33 l` and divides the pack price by 3.96 litres. Search and final choice now have both the volume of one piece and the full volume.

For the comparison we held the 1,026 options and their order fixed. Of these, 157 were packs. Each model evaluated 791 products in the 21 affected prompts for both formats. The eight unchanged prompts reused identical answers. The last review by Terra took 44 calls across the three paths, with [27 distinct inputs](terra-20261228/terra-pack-checks.json). Eleven matched a review in the old format exactly. New answers were collected without access to the prior marks.

| Product judge | Score after checking labels | Score with the final review | Accepted where the reference rejected | Rejected where the reference accepted |
| --- | ---: | ---: | ---: | ---: |
| Terra | 0.9617 | 0.9643 | 8 | 14 |
| Luna | 0.9208 | 0.9370 | 8 | 33 |
| DeepSeek Go 2 | 0.8920 | 0.8948 | 14 | 17 |

Terra retained the same shop scores on all 16 lines. Luna lost ground on the branded tuna, glazed doughnuts and cocoa spread, and improved on plain yogurt and own-brand rice. These are fresh model draws on changed inputs. The difference cannot be attributed to the formatting alone. This comparison tests a fixed selection of products. Separately, the corrected retrieval order changed the set of available candidates on 13 of 14 local searches. No reference scores were assigned to those new sets.

DeepSeek V4.1 Flash on Go 2 scored lowest on dark soy sauce (0.4833), glazed doughnuts (0.5333) and plain yogurt (0.6944) with corrected pack sizes. Use Terra as the selection baseline for now. The strong Go 2 conversation and watcher results do not carry over to ranking these products.

The [original sizes](terra-20261228/dsgo2-shelves.json) and [corrected sizes](terra-20261228/dsgo2-packs.json) use the Go 2 client run requesting no thinking tokens and one JSON line per case. The client setting alone cannot confirm server-side reasoning effort. One 342-option block exceeded the timeout. Splitting it into three groups and then splitting the remaining 114 options into individual prompts preserved the order within each case. The replay verifies every number and every prompt digest. A separate direct check on sliced turkey was excluded from scoring.

A [parallel run](terra-20261228/dsgo2-repeat.json) using the default effort and a JSON array completed 41 of the 50 distinct prompts. Across the 1,475 overlapping judgments, 1,314 grades matched exactly and 1,433 agreed on whether the product received A or B. These are repeated judgments with different transport instructions and overlapping products. They do not measure accuracy or the effect of effort alone.

### Reader cost with the historical call mix

At 20:00–20:59 Madrid time on December 25, 48 new line records and 53 article judgments coincided with 13 reading calls, 120 product judging calls and 58 checks. These totaled 506,076 input and 198,062 output tokens. There is no call-to-line foreign key. Use this hour as one possible ratio of model work to new lines. At historical sizes that is USD 31.17 per 1,000 new lines on Terra, or USD 9.44 when Luna judges the products and Terra reads the lines and checks the choices. No model was timed or billed through the OpenAI API.

For a closer approximation of the active path, keep 100 recommender calls per day and replace the old interpretation calls with 50 uncached lines per day. Each row uses 30 days and Luna for simple price changes. The peak month includes one additional monitoring run. The USD 100 ceiling assumes no other consumption on the organization.

| Workload | Terra for the whole reader | Luna for the product judge only |
| --- | ---: | ---: |
| Average mornings, 50 new lines/day | 90.66 | 58.07 |
| Peak mornings, 50 new lines/day | 131.77 | 99.17 |
| Peak mornings, 100 new lines/day | 178.53 | 113.34 |
| Peak mornings, 50 new lines/day and 25% extra output | 148.33 | 110.15 |
| New lines/day fitting USD 100 at mean scheduled usage | 59 | 198 |
| New lines/day fitting USD 100 at peak scheduled usage | 16 | 52 |

```bash
python experiments/llm-benchmark/simulate_openai.py --calls-per-day recommender=100 --new-lines-per-day 50
python experiments/llm-benchmark/simulate_openai.py --peak-days 30 --calls-per-day recommender=100 --new-lines-per-day 50 --extra-watcher-runs 1
```

A reader change that only affects product selection or judgment now keeps the saved line interpretation. On December 28 the active line version accounted for 48 saved lines and 53 article readings. Of those readings, 40 had seen at least one pack. Refreshing all 53 once, if requested, would amount to USD 1.41 with Terra or USD 0.37 with Luna as judge at the historical token counts. A different line model or a new interpretation prompt still needs a full re-read. The deployed reader uses one provider for product judgment and the final check. The split between these stages is simulated offline.

A fresh cache hit is free. The article marks can be renewed on a later request after 14 days. The reader also reprocesses lines when the model or prompt version changes. Count full re-reads as new lines. Use `--renew-articles` for additional article judgments across the entire period where the line interpretation is still reusable. A renewal pays for the judgment and the final check only. Neither reader estimate can be combined with manual reader stage counts. `max_new_lines_per_day_in_grant` is the total capacity remaining after the other work in a scenario, before subtracting the specified new lines. A null value means the baseline already exceeds the grant, a stage has been priced manually, the sample is absent, or its effective cost is zero. The USD 0.83 margin of the cheaper busy scenario is too narrow to rely on. A pilot should start with real metering and an enforced allowance. It should keep the reader on the higher-scoring model while volumes permit.

The same hour gives USD 26.67 per 1,000 article renewals on Terra, or USD 6.99 with Luna as judge. At the cheaper busy setting, 100 renewals raise the month to USD 99.87 and 500 to USD 102.67. Both counts are scenarios. There were no 14-day-old readings yet on December 28. With a USD 90 budget, 100 renewals, 10% more input and 25% more output, 50 new lines per day cost USD 68.66 under average morning usage and USD 116.51 under peak usage.

```bash
python experiments/llm-benchmark/simulate_openai.py --new-lines-per-day 50 --calls-per-day recommender=100 --renew-articles 100 --input-scale 1.1 --output-scale 1.25 --grant 90
```
