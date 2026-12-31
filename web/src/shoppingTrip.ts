import type { BasketLine, BasketStore, Recommendation, RecommendationRequest } from "./api";
import { parseDecimal } from "./format";
import { packDetails } from "./packDetails";
import { appendEvent, type Profile } from "./profile";

export const SHOPPING_TRIP_KEY = "smart-basket.shopping-trip";

/** Checks are specific to a store, an item and the selected packs. */
export interface ShoppingTrip {
  id: string;
  checked: string[];
  receipts: Record<string, string>;
  active: boolean;
  /** Explicit opt-in for finishing with just the checked lines, without a new route. */
  partial?: boolean;
}

export function newTrip(plan: Recommendation): ShoppingTrip {
  return { id: String(plan.id), checked: [], receipts: {}, active: true };
}

export function lineKey(store: BasketStore, line: BasketLine): string {
  const parts = packDetails(line);
  return JSON.stringify([
    String(store.store_id), line.line_id, line.product_ids?.length ? line.product_ids : [line.product_id],
    line.packs, parseDecimal(line.quantity_bought),
    ...(line.variety_key ? [line.variety_key] : []),
    // Keep old keys readable. A different distribution requires a fresh check.
    ...parts.map((part) => [part.packs, parseDecimal(part.quantity_bought)]),
  ]);
}

/** A changed store, reference or quantity needs a new check and a new receipt. */
export function transferTrip(trip: ShoppingTrip, plan: Recommendation): ShoppingTrip {
  const next: ShoppingTrip = { ...newTrip(plan), active: trip.active };
  if (trip.partial === true && trip.id === next.id) next.partial = true;
  const checked = new Set(trip.checked);
  for (const store of plan.stores) {
    const id = String(store.store_id);
    const keys = store.lines.map((line) => lineKey(store, line));
    next.checked.push(...keys.filter((key) => checked.has(key)));
    const previousCount = trip.checked.filter((key) => key.startsWith("[" + JSON.stringify(id) + ",")).length;
    if (previousCount > 0 && previousCount === keys.filter((key) => checked.has(key)).length &&
        (next.partial || previousCount === keys.length) &&
        typeof trip.receipts[id] === "string") {
      next.receipts[id] = trip.receipts[id];
    }
  }
  return next;
}

export interface TripDraft {
  trip: ShoppingTrip;
  plan: Recommendation;
  request: Omit<RecommendationRequest, "origin"> | null;
}

/** Leave out the route, home location, assistant messages and transient confirmation. */
export function tripDraft(trip: ShoppingTrip, plan: Recommendation, request?: RecommendationRequest | null): TripDraft {
  let saved: TripDraft["request"] = null;
  if (request) {
    const { origin: _origin, replacement: _change, expected_plan: _key, ...options } = request;
    saved = options;
  }
  return {
    trip,
    plan: { ...plan, route: [], explanation: "", preview_key: undefined },
    request: saved,
  };
}

export function loadTripDraft(): TripDraft | null {
  try {
    const raw = JSON.parse(localStorage.getItem(SHOPPING_TRIP_KEY) ?? "null") as TripDraft | null;
    if (!raw?.plan || !raw.trip) return null;
    const { trip, plan, request } = raw;
    if (trip.id !== String(plan.id) || typeof trip.active !== "boolean" ||
        !Array.isArray(plan.stores) || !Array.isArray(plan.missing) ||
        !plan.stores.every((store) => Array.isArray(store.lines) && typeof store.chain === "string" &&
          store.lines.every((line) => typeof line.product_name === "string" && Number.isFinite(parseDecimal(line.cost)))) ||
        (request && !Array.isArray(request.items)) ||
        !Array.isArray(trip.checked) || !trip.checked.every((item) => typeof item === "string") ||
        !trip.receipts || typeof trip.receipts !== "object") return null;
    return { trip: transferTrip(trip, plan), plan, request };
  } catch {
    return null;
  }
}

export function saveTripDraft(draft: TripDraft | null): boolean {
  try {
    const serialized = draft ? JSON.stringify(draft) : null;
    if (serialized) localStorage.setItem(SHOPPING_TRIP_KEY, serialized);
    else localStorage.removeItem(SHOPPING_TRIP_KEY);
    return localStorage.getItem(SHOPPING_TRIP_KEY) === serialized;
  } catch {
    return false;
  }
}

export function toggleLine(trip: ShoppingTrip, store: BasketStore, line: BasketLine): ShoppingTrip {
  const key = lineKey(store, line);
  const checked = trip.checked.includes(key)
    ? trip.checked.filter((item) => item !== key)
    : [...trip.checked, key];
  const receipts = { ...trip.receipts };
  delete receipts[String(store.store_id)];
  return { ...trip, checked, receipts, partial: false };
}

/** Unbought stores need no receipt. The original full-basket reference no longer applies. */
export function checkoutPlan(trip: ShoppingTrip, plan: Recommendation): Recommendation & { planned_items?: number } {
  if (!trip.partial) return plan;
  const checked = new Set(trip.checked);
  let total = 0;
  const stores = plan.stores.flatMap((store) => {
    const lines = store.lines.filter((line) => checked.has(lineKey(store, line)));
    if (!lines.length) return [];
    const subtotal = lines.reduce((sum, line) => sum + Math.round(parseDecimal(line.cost) * 100), 0);
    total += subtotal;
    return [{ ...store, lines, subtotal: (subtotal / 100).toFixed(2) }];
  });
  return {
    ...plan, stores, total_cost: (total / 100).toFixed(2),
    planned_items: plan.stores.reduce((sum, store) => sum + store.lines.length, 0),
    reference_cost: null, savings: null, flex_savings: null,
  };
}

/** Exact cents, accepting either decimal separator and rejecting unfinished input. */
export function receiptCents(value: string): number | null {
  const match = /^(\d{1,7})(?:[,.](\d{1,2}))?$/.exec(value.trim());
  return match ? Number(match[1]) * 100 + Number((match[2] ?? "").padEnd(2, "0")) : null;
}

export function tripTotals(trip: ShoppingTrip, stores: BasketStore[]) {
  let total = 0;
  let picked = 0;
  let estimatedCents = 0;
  let paidCents = 0;
  const receipts: Record<string, number> = {};
  for (const store of stores) {
    const before = picked;
    for (const line of store.lines) {
      total++;
      if (trip.checked.includes(lineKey(store, line))) {
        picked++;
        estimatedCents += Math.round(parseDecimal(line.cost) * 100);
      }
    }
    const id = String(store.store_id);
    const cents = receiptCents(trip.receipts[id] ?? "");
    if (cents !== null && picked > before && (trip.partial || picked - before === store.lines.length)) {
      receipts[id] = cents;
      paidCents += cents;
    }
  }
  const ready = total > 0 && picked === total && Object.keys(receipts).length === stores.length;
  return { total, picked, estimatedCents, paidCents, receipts, ready };
}

/** Only confirmed choices count as habits. Never override an explicit preference. */
export function rememberPurchase(profile: Profile, plan: Recommendation, date: string): Profile {
  const ids = new Set(profile.events.map((event) => event.id));
  for (const store of plan.stores) {
    for (const line of store.lines) {
      const id = "purchase/" + plan.id + "/" + line.line_id;
      if (ids.has(id) || !line.text.trim() || !line.canonical_id) continue;
      ids.add(id);
      profile = appendEvent(profile, {
        id, action: "accepted", term: line.text.trim(), date,
        canonical_id: line.canonical_id, product_id: line.product_id,
        brand: line.brand, chain: store.chain,
      });
    }
  }
  return profile;
}
