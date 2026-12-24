---
type: Architecture Decision
title: "0038 Price alerts told only from recorded prices and announced offers"
description: The app tells when something the shopper usually buys gets cheaper, when a price is the lowest recorded and what waiting for an announced offer would save on the whole list; it compares only with prices it read itself and what the shopper buys stays in the browser.
tags: [decision, alerts, prices, promotions, privacy]
status: draft
generated:
  by: claude-code/claude-opus-5-6
  at: 2026-12-24T13:00:00+01:00
sources:
  - id: signals
    resource: ../../backend/src/smart_basket/api/price_signals.py
    title: The rules of a drop, a lowest price and an offer
---
# Context

The author asked for alerts and prediction (2026-12-23), and approved on 2026-12-24 an alert block on the home, notes on the product page and a hint to wait in the plan. The prices of the previous seven days held 3,675 drops of 5 % or more, 3,070 of them to the lowest price recorded; 28 came with a change of package size. Only six of the twelve chains publish when an offer ends (Froiz, Gadis, Lidl, Aldi, E.Leclerc, Carrefour), and only Lidl and Aldi announce offers before they start.

# Decision

1. **Only what was observed.** A price is compared with the prices this system read, never with the «before» a chain prints. Stretches with another package size are left out, and so is a price not read for ten days.
2. **A drop** is at least 5 % and 0.10 €, for 14 days. **The lowest price** needs 21 days of history and says since which day.
3. **Dates only when published.** The last day of an offer is shown only if the chain gives it.
4. **Few alerts.** The home shows five at most, one per general product, best first. Of a general product, a drop is told only when that package is now its best buy; a pinned product is told anyway.
5. **What the shopper buys stays in the browser.** The plans add their products to `smart-basket.usual`, once a day each; clearing the history clears it too. `POST /api/price-alerts` receives identifiers and stores nothing.
6. **Waiting is computed, not guessed.** For each day within a week on which an announced offer starts, the plan is computed again with it, so the trip counts too. It is suggested from 0.50 € of saving, with the cards the shopper holds, and not when the new plan leans on an offer that ends before that day, because its price then is unknown.

# Consequences

* `ProductDetail.price_signal`, `RecommendationResponse.wait` and `/api/price-alerts` are new; no table changes.
* The alerts are as good as the daily crawl: a missed day delays them.
* Most lists get no hint to wait, as few offers are announced in advance: 39 of the 85 discounted Lidl offers starting on 2026-12-28 gave one when their article was asked for alone.

# Revisit when

* The «compra ya» of [0039](/decisions/0039-buy-now-from-published-offer-ends.md) is scored: it is the only thing the app says of a price that has not been announced.
* The app has accounts: the usual products could then be told by e-mail or notification.
