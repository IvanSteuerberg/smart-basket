---
type: Architecture Decision
title: "0039 «Buy now» from the published end of an offer, written down before it happens"
description: The app says «compra ya» only when the chain publishes the last day of the offer and the prices of that chain were seen to go up after earlier ones; each forecast is stored before the offer ends and scored with the first price read afterwards.
tags: [decision, prediction, prices, promotions, bi]
status: draft
generated:
  by: claude-code/claude-opus-5-6
  at: 2026-12-24T16:00:00+01:00
sources:
  - id: prompt-log
    resource: ../../docs/memoria-prompts/entradas/diciembre.tex
    title: "Señal de Tiempo 13"
  - id: forecasts
    resource: ../../docs/prediccion-precios/README.md
    title: The forecasts published before the fact
---
# Context

The author wants a first price prediction now, with its accuracy shown (2026-12-24). There are ten days of readings between 2026-11-20 and 2026-12-24, and in some ten days nine prices out of ten do not move. Measured on windows that the rule had not seen:

| Idea | Result |
| --- | --- |
| «Wait, it will go down»: it has been 5 % cheaper | 16 % went down (4 % of the rest). A logistic regression never passed 27 % |
| «Buy now»: it is 5 % below its highest price | 20 %, 9 % and 39 % in three windows that do not overlap. Gadis gave 74 %, 2 % and 74 % |
| «Buy now»: the published last day of its offer is over | Gadis 541 of 597 (91 %), Froiz 412 of 556 (74 %), Aldi 47 of 63 (75 %) |

The second idea looked good (45 %) on a single window, and was only right when a campaign happened to end inside it. The discount does not tell when a price goes up; the last day of the campaign does.

# Decision

1. **The signal is the last day the chain publishes**, not a model. Only offers of the chain's own site that are already in the price count. An end this system set because the offer disappeared is not published, and is left out.
2. **Written down first.** The daily job stores each offer that is on in `offer_end_forecast`, with its price and the share expected. The row is filled in with the first price read after the last day, within ten days: `rose` or `fell` from 5 %, `same`, `gone` when it is no longer sold or changed its size, `unread`.
3. **What the app says.** «Compra ya: la oferta acaba el …» in the last seven days, always with the cases behind it and in how many campaigns. Before those days, only the date.
4. **When a chain is spoken of:** 50 compared offers, 60 % of rises, and no campaign of 30 offers or more under 50 %. A chain that stops meeting it goes silent by itself.
5. **No «wait» is predicted.** Waiting is only suggested for offers already announced ([0038](/decisions/0038-price-alerts-from-recorded-prices.md)).
6. **Published before the fact.** The open forecasts are exported to the repository, dated by the commit, with the criterion to judge them.

# Consequences

* New table `offer_end_forecast`, view `bi.v_offer_end_outcome`, one more card in the price dashboard, and `smart-basket-forecast` (`refresh`, `backfill`, `report`, `export`).
* The record rests on **one large campaign per chain**: the prices of a campaign move together, so 597 offers are closer to one case than to 597. The text says it.
* Most Aldi offers are not sold after their last day (145 of 208), and its share is of the rest.
* Dia, Mercadona, Lupa, Alimerka, El Corte Inglés and the flyer-only chains publish no last day that can be used, and get no «compra ya».

# Revisit when

* Each chain has three or four campaigns, some of them outside Christmas.
* A model beats this rule on days held out, also in euros saved.
* There are enough campaigns to learn the calendar of the chains that publish no dates.
