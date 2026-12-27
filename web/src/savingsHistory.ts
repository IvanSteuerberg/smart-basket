// Local history of accepted baskets (FR-30, browser storage; data model `accepted_basket`).

import type { Recommendation, RecommendationItemRequest } from "./api";
import {
  purchasedItems, readPurchasedPacks, readRepeatItems, type PurchasedPack, type RepeatItem,
} from "./repeatPurchase";
import { parseDecimal } from "./format";
import { hasUnverifiedZone } from "./priceQuality";

export const ACCEPTED_BASKETS_KEY = "smart-basket.accepted-baskets";
export const ACCEPTED_BASKETS_SCHEMA_VERSION = 1;

export interface AcceptedBasketStoreSummary {
  chain: string;
  name: string;
  subtotal: number;
  paid?: number;
  /** Absent in older summaries or when any line lacks an observation time. */
  oldest_price_seen_at?: string;
}

type CategoryBudget = { name: string | null; cents: number };
type CategoryBreakdown = { entries: CategoryBudget[]; unitemizedCents: number; unitemizedCount: number };

export interface AcceptedBasket {
  recommendation_id: string;
  accepted_at: string;
  total_cost: number;
  reference_cost: number | null;
  savings: number;
  minutes: number;
  items_count: number;
  /** Original line count for purchases finished with only some of the plan. */
  planned_items?: number;
  stores: AcceptedBasketStoreSummary[];
  /** Planned line costs only. A receipt provides no per-category amounts. */
  category_budgets?: CategoryBudget[];
  completed_at?: string;
  /** Only the requested lines checked out. Older receipts have no line detail. */
  repeat_items?: RepeatItem[];
  /** Previous display information in the same order, independent of the next quote. */
  repeat_packs?: (PurchasedPack | null)[];
  paid_total?: number;
  /** Estimated single-store reference minus receipts, only for a fully covered list. */
  paid_reference_difference?: number;
}

type ChainSpend = { chain: string; spent: number; visits: number };

export interface SavingsHistorySummary {
  /** Estimates for plans without receipts. */
  count: number;
  totalSpent: number;
  totalSaved: number;
  byChain: ChainSpend[];
  byCategory: CategoryBreakdown;
  receipts: {
    count: number;
    budget: number;
    paid: number;
    byChain: ChainSpend[];
    byCategory: CategoryBreakdown;
  };
}

interface StoredPayload {
  schema_version: number;
  baskets: AcceptedBasket[];
}

function defaultStorage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object";
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function isStoreSummary(value: unknown): value is AcceptedBasketStoreSummary {
  if (!isRecord(value)) return false;
  return (
    typeof value.chain === "string" &&
    typeof value.name === "string" &&
    isFiniteNumber(value.subtotal)
  );
}

function validPayment(value: unknown): value is number {
  return isFiniteNumber(value) && value >= 0 && Number.isSafeInteger(toCents(value))
    && roundMoney(value) === value;
}

function validBudget(entries: unknown, total: number): entries is CategoryBudget[] {
  if (!Array.isArray(entries) || !entries.length) return false;
  let cents = 0;
  for (const entry of entries) {
    if (!isRecord(entry) || (entry.name !== null && typeof entry.name !== "string") ||
        typeof entry.cents !== "number" || !Number.isSafeInteger(entry.cents) || entry.cents < 0) {
      return false;
    }
    cents += entry.cents;
  }
  return cents === toCents(total);
}

function validReceipts(value: Record<string, unknown>, stores: AcceptedBasketStoreSummary[]): boolean {
  if (value.paid_total === undefined) {
    return value.completed_at === undefined && value.paid_reference_difference === undefined
      && stores.every((store) => store.paid === undefined);
  }
  if (!validPayment(value.paid_total) || !stores.length ||
      typeof value.completed_at !== "string" || !Number.isFinite(Date.parse(value.completed_at))) {
    return false;
  }
  let total = 0;
  for (const store of stores) {
    if (!validPayment(store.paid)) return false;
    total += toCents(store.paid);
  }
  return total === toCents(value.paid_total) && (
    value.paid_reference_difference === undefined ||
    (isFiniteNumber(value.reference_cost) && value.reference_cost > 0 &&
      value.paid_reference_difference === (toCents(value.reference_cost) - total) / 100)
  );
}

function isAcceptedBasket(value: unknown): value is AcceptedBasket {
  if (!isRecord(value)) return false;
  return (
    typeof value.recommendation_id === "string" &&
    typeof value.accepted_at === "string" &&
    Number.isFinite(Date.parse(value.accepted_at)) &&
    isFiniteNumber(value.total_cost) &&
    (value.reference_cost === null || isFiniteNumber(value.reference_cost)) &&
    isFiniteNumber(value.savings) &&
    isFiniteNumber(value.minutes) &&
    isFiniteNumber(value.items_count) &&
    (value.planned_items === undefined || (typeof value.planned_items === "number" &&
      Number.isSafeInteger(value.planned_items) && value.planned_items >= value.items_count)) &&
    Array.isArray(value.stores) &&
    value.stores.every(isStoreSummary) &&
    validReceipts(value, value.stores)
  );
}

function readBaskets(storage: Storage | null, strict = false): AcceptedBasket[] {
  if (!storage) return [];
  try {
    const raw = storage.getItem(ACCEPTED_BASKETS_KEY);
    if (raw === null) return [];
    const payload: unknown = JSON.parse(raw);
    if (!isRecord(payload) || payload.schema_version !== ACCEPTED_BASKETS_SCHEMA_VERSION ||
        !Array.isArray(payload.baskets)) {
      throw new Error("Unsupported basket history");
    }
    const baskets = payload.baskets.filter(isAcceptedBasket);
    if (strict && baskets.length !== payload.baskets.length) {
      throw new Error("Cannot replace a damaged basket history");
    }
    // A damaged optional breakdown should never hide the original plan or its receipts.
    for (const basket of baskets) {
      if (!validBudget(basket.category_budgets, basket.total_cost)) delete basket.category_budgets;
      const items = basket.completed_at && readRepeatItems(basket.repeat_items, basket.items_count);
      const packs = items && readPurchasedPacks(basket.repeat_packs, items);
      if (packs) basket.repeat_packs = packs;
      else delete basket.repeat_packs;
      if (items) basket.repeat_items = items;
      else delete basket.repeat_items;
    }
    return baskets;
  } catch (error) {
    if (strict) throw error;
    return [];
  }
}

/** All mutations must succeed before the UI or the habit profile can change. */
function writeBaskets(baskets: AcceptedBasket[], storage: Storage | null): void {
  if (!storage) throw new Error("Browser storage unavailable");
  const payload: StoredPayload = {
    schema_version: ACCEPTED_BASKETS_SCHEMA_VERSION,
    baskets,
  };
  const raw = JSON.stringify(payload);
  storage.setItem(ACCEPTED_BASKETS_KEY, raw);
  if (storage.getItem(ACCEPTED_BASKETS_KEY) !== raw) {
    throw new Error("Basket history could not be saved");
  }
}

/** Money rounded to integer cents, avoiding floating-point accumulation drift. */
function toCents(value: number): number {
  return Math.round(value * 100);
}

function roundMoney(value: number): number {
  return toCents(value) / 100;
}

function finiteOr(value: string | number | null | undefined, fallback: number): number {
  const parsed = parseDecimal(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

export function loadAcceptedBaskets(storage: Storage | null = defaultStorage()): AcceptedBasket[] {
  return readBaskets(storage);
}

/**
 * Appends the recommendation to the history (newest first) unless its id is already there, so
 * saving the same basket twice never duplicates it. Empty baskets are ignored.
 */
export function saveAcceptedBasket(
  recommendation: Recommendation,
  storage: Storage | null = defaultStorage(),
): AcceptedBasket[] {
  const current = readBaskets(storage, true);
  if (recommendation.stores.length === 0) return current;
  const recommendationId = String(recommendation.id);
  if (current.some((basket) => basket.recommendation_id === recommendationId)) return current;

  const next = [estimatedBasket(recommendation), ...current];
  writeBaskets(next, storage);
  return next;
}

function groupBudgets(entries: CategoryBudget[]): CategoryBudget[] {
  const amounts = new Map<string | null, number>();
  for (const entry of entries) {
    const name = entry.name?.trim() || null;
    amounts.set(name, (amounts.get(name) ?? 0) + entry.cents);
  }
  return Array.from(amounts, ([name, cents]) => ({ name, cents }))
    .sort((a, b) => b.cents - a.cents);
}

function categoryBudgets(recommendation: Recommendation): CategoryBudget[] | undefined {
  const lines = recommendation.stores.flatMap((store) => store.lines);
  if (!lines.some((line) => line.category_name !== undefined)) return undefined;
  const costs = lines.map((line) => ({
    name: line.category_name ?? null,
    cents: toCents(parseDecimal(line.cost)),
  }));
  // Never apportion a discrepancy, even a cent, across categories.
  return validBudget(costs, parseDecimal(recommendation.total_cost)) ? groupBudgets(costs) : undefined;
}

function oldestObservation(store: Recommendation["stores"][number]): string | undefined {
  let oldest: string | undefined;
  for (const { price_seen_at: seen } of store.lines) {
    if (!seen || !Number.isFinite(Date.parse(seen))) return undefined;
    if (!oldest || Date.parse(seen) < Date.parse(oldest)) oldest = seen;
  }
  return oldest;
}

/** Saving or editing a receipt later cannot confirm the zone of an old observation. */
export function hasComparableReference(basket: AcceptedBasket): boolean {
  return (basket.reference_cost ?? 0) > 0 && !basket.stores.some((store) =>
    hasUnverifiedZone(store.chain, typeof store.oldest_price_seen_at === "string"
      ? store.oldest_price_seen_at : null));
}

function estimatedBasket(recommendation: Recommendation): AcceptedBasket {
  const totalCost = finiteOr(recommendation.total_cost, 0);
  const referenceParsed = parseDecimal(recommendation.reference_cost);
  const unverified = recommendation.stores.some((store) =>
    store.lines.some((line) => hasUnverifiedZone(store.chain, line.price_seen_at)));
  // History aggregates savings without a package breakdown. Only use equal quantities.
  const comparable = !unverified && !recommendation.reference_quantity_changes?.length;
  const referenceCost = comparable && Number.isSafeInteger(toCents(referenceParsed)) && referenceParsed > 0
    ? referenceParsed : null;
  const savedParsed = parseDecimal(recommendation.savings);
  // Keep savings consistent with the single-store callout: without a reference store, savings is 0.
  const savings =
    referenceCost === null || recommendation.missing.length > 0
      ? 0
      : Number.isFinite(savedParsed)
        ? savedParsed
        : referenceCost - totalCost;

  return {
    recommendation_id: String(recommendation.id),
    accepted_at: new Date().toISOString(),
    total_cost: roundMoney(Math.max(0, totalCost)),
    category_budgets: categoryBudgets(recommendation),
    reference_cost: referenceCost === null ? null : roundMoney(referenceCost),
    savings: roundMoney(Math.max(0, savings)),
    minutes: Math.max(0, finiteOr(recommendation.minutes, 0)),
    items_count: recommendation.stores.reduce((sum, store) => sum + store.lines.length, 0),
    stores: recommendation.stores.map((store) => ({
      chain: store.chain,
      name: store.name,
      subtotal: roundMoney(Math.max(0, finiteOr(store.subtotal, 0))),
      oldest_price_seen_at: oldestObservation(store),
    })),
  };
}

/** Keep the budget intact and use integer cents for both entry and correction. */
function withReceipts(
  basket: AcceptedBasket,
  centsByStore: number[],
  compareReference: boolean,
): AcceptedBasket {
  if (!basket.stores.length || centsByStore.length !== basket.stores.length) {
    throw new Error("Each store needs exactly one receipt");
  }
  let total = 0;
  const stores = basket.stores.map((store, index) => {
    const cents = centsByStore[index];
    if (!Number.isSafeInteger(cents) || cents < 0 || toCents(cents / 100) !== cents) {
      throw new Error("Invalid receipt amount");
    }
    total += cents;
    return { ...store, paid: cents / 100 };
  });
  if (!Number.isSafeInteger(total) || toCents(total / 100) !== total) {
    throw new Error("Invalid receipt total");
  }
  const result = { ...basket, stores, paid_total: total / 100 };
  if (compareReference && basket.reference_cost !== null && basket.reference_cost > 0) {
    result.paid_reference_difference = (toCents(basket.reference_cost) - total) / 100;
  }
  return result;
}

/** Complete a saved plan once. Later corrections must use the current history entry. */
export function completePurchase(
  recommendation: Recommendation & { planned_items?: number },
  paidCents: Record<string, number>,
  storage: Storage | null = defaultStorage(),
  requestItems?: RecommendationItemRequest[],
): AcceptedBasket[] {
  const keys = recommendation.stores.map((store) => String(store.store_id));
  if (
    new Set(keys).size !== keys.length ||
    Object.keys(paidCents).length !== keys.length ||
    !keys.every((key) => Object.hasOwn(paidCents, key))
  ) {
    throw new Error("Each store needs exactly one receipt");
  }
  const estimate = estimatedBasket(recommendation);
  if (recommendation.planned_items && recommendation.planned_items > estimate.items_count) {
    estimate.planned_items = recommendation.planned_items;
    estimate.reference_cost = null;
    estimate.savings = 0;
  }
  const basket = withReceipts(
    estimate,
    keys.map((key) => paidCents[key]),
    recommendation.missing.length === 0,
  );
  const current = readBaskets(storage, true);
  const existing = current.find((entry) => entry.recommendation_id === basket.recommendation_id);
  if (existing?.completed_at) throw new Error("Purchase already completed");
  basket.completed_at = basket.accepted_at;
  const items = purchasedItems(recommendation, requestItems);
  if (items) {
    basket.repeat_items = items;
    const lines = recommendation.stores.flatMap((s) => s.lines).sort((a, b) => a.line_id - b.line_id);
    const packs = readPurchasedPacks(lines, items);
    if (packs) basket.repeat_packs = packs;
  }
  basket.accepted_at = existing?.accepted_at ?? basket.accepted_at;
  const next = [
    basket,
    ...current.filter((entry) => entry.recommendation_id !== basket.recommendation_id),
  ];
  writeBaskets(next, storage);
  return next;
}

/** Older summaries have no store ids. Use the saved order only if the purchase is unchanged. */
export function correctReceipts(
  original: AcceptedBasket,
  centsByStore: number[],
  storage: Storage | null = defaultStorage(),
): AcceptedBasket[] {
  const current = readBaskets(storage, true);
  const index = current.findIndex((entry) => entry.recommendation_id === original.recommendation_id);
  const saved = current[index];
  if (saved?.paid_total === undefined || JSON.stringify(saved) !== JSON.stringify(original)) {
    throw new Error("Purchase no longer available or changed in another tab");
  }
  // An absent comparison can also mean the original plan left items uncovered.
  current[index] = withReceipts(saved, centsByStore, saved.paid_reference_difference !== undefined);
  writeBaskets(current, storage);
  return current;
}

export function removeAcceptedBasket(
  recommendationId: string,
  storage: Storage | null = defaultStorage(),
): AcceptedBasket[] {
  const next = readBaskets(storage, true).filter(
    (basket) => basket.recommendation_id !== recommendationId,
  );
  writeBaskets(next, storage);
  return next;
}

export function clearAcceptedBaskets(storage: Storage | null = defaultStorage()): AcceptedBasket[] {
  if (!storage) throw new Error("Browser storage unavailable");
  storage.removeItem(ACCEPTED_BASKETS_KEY);
  if (storage.getItem(ACCEPTED_BASKETS_KEY) !== null) {
    throw new Error("Basket history could not be cleared");
  }
  return [];
}

function spendByChain(baskets: AcceptedBasket[]): ChainSpend[] {
  const chains = new Map<string, { chain: string; spentCents: number; visits: number }>();
  for (const basket of baskets) {
    for (const store of basket.stores) {
      const chain = store.chain.trim() || store.name.trim() || "Sin cadena";
      const stat = chains.get(chain) ?? { chain, spentCents: 0, visits: 0 };
      stat.spentCents += toCents(store.paid ?? store.subtotal);
      stat.visits += 1;
      chains.set(chain, stat);
    }
  }

  return [...chains.values()]
    .map((stat) => ({ chain: stat.chain, spent: stat.spentCents / 100, visits: stat.visits }))
    .sort((a, b) => b.spent - a.spent);
}

function budgetByCategory(baskets: AcceptedBasket[]): CategoryBreakdown {
  const unitemized = baskets.filter((basket) => !basket.category_budgets);
  return {
    entries: groupBudgets(baskets.flatMap((basket) => basket.category_budgets ?? [])),
    unitemizedCents: unitemized.reduce((sum, basket) => sum + toCents(basket.total_cost), 0),
    unitemizedCount: unitemized.length,
  };
}

/** Keep receipts and their matching budgets separate from uncompleted plans. */
export function summarizeSavingsHistory(baskets: AcceptedBasket[]): SavingsHistorySummary {
  const plans = baskets.filter((basket) => basket.paid_total === undefined);
  const completed = baskets.filter((basket) => basket.paid_total !== undefined);
  return {
    count: plans.length,
    totalSpent: plans.reduce((sum, plan) => sum + toCents(plan.total_cost), 0) / 100,
    totalSaved: plans.reduce(
      (sum, plan) => sum + (hasComparableReference(plan) ? toCents(plan.savings) : 0),
      0,
    ) / 100,
    byChain: spendByChain(plans),
    byCategory: budgetByCategory(plans),
    receipts: {
      count: completed.length,
      budget: completed.reduce((sum, plan) => sum + toCents(plan.total_cost), 0) / 100,
      paid: completed.reduce((sum, plan) => sum + toCents(plan.paid_total!), 0) / 100,
      byChain: spendByChain(completed),
      byCategory: budgetByCategory(completed),
    },
  };
}
