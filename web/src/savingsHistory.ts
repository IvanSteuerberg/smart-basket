// Local history of accepted baskets (FR-30, browser storage; data model `accepted_basket`).

import type { Recommendation } from "./api";
import { parseDecimal } from "./format";

export const ACCEPTED_BASKETS_KEY = "smart-basket.accepted-baskets";
export const ACCEPTED_BASKETS_SCHEMA_VERSION = 1;

export interface AcceptedBasketStoreSummary {
  chain: string;
  name: string;
  subtotal: number;
}

export interface AcceptedBasket {
  recommendation_id: string;
  accepted_at: string;
  total_cost: number;
  reference_cost: number | null;
  savings: number;
  minutes: number;
  items_count: number;
  stores: AcceptedBasketStoreSummary[];
}

export interface SavingsHistorySummary {
  count: number;
  totalSpent: number;
  totalSaved: number;
  byChain: { chain: string; spent: number; visits: number }[];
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
    Array.isArray(value.stores) &&
    value.stores.every(isStoreSummary)
  );
}

function readBaskets(storage: Storage | null): AcceptedBasket[] {
  if (!storage) return [];
  try {
    const raw = storage.getItem(ACCEPTED_BASKETS_KEY);
    if (!raw) return [];
    const payload: unknown = JSON.parse(raw);
    if (!isRecord(payload)) return [];
    if (payload.schema_version !== ACCEPTED_BASKETS_SCHEMA_VERSION) return [];
    if (!Array.isArray(payload.baskets)) return [];
    return payload.baskets.filter(isAcceptedBasket);
  } catch {
    return [];
  }
}

function writeBaskets(baskets: AcceptedBasket[], storage: Storage | null): void {
  if (!storage) return;
  const payload: StoredPayload = {
    schema_version: ACCEPTED_BASKETS_SCHEMA_VERSION,
    baskets,
  };
  try {
    storage.setItem(ACCEPTED_BASKETS_KEY, JSON.stringify(payload));
  } catch {
    // Storage full or unavailable: the history stays in memory for this session.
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
  const current = readBaskets(storage);
  if (recommendation.stores.length === 0) return current;
  const recommendationId = String(recommendation.id);
  if (current.some((basket) => basket.recommendation_id === recommendationId)) return current;

  const totalCost = finiteOr(recommendation.total_cost, 0);
  const referenceParsed = parseDecimal(recommendation.reference_cost);
  const referenceCost = Number.isFinite(referenceParsed) ? referenceParsed : null;
  const savedParsed = parseDecimal(recommendation.savings);
  // Keep savings consistent with the single-store callout: without a reference store, savings is 0.
  const savings =
    referenceCost === null
      ? 0
      : Number.isFinite(savedParsed)
        ? savedParsed
        : referenceCost - totalCost;

  const basket: AcceptedBasket = {
    recommendation_id: recommendationId,
    accepted_at: new Date().toISOString(),
    total_cost: roundMoney(Math.max(0, totalCost)),
    reference_cost: referenceCost === null ? null : roundMoney(referenceCost),
    savings: roundMoney(Math.max(0, savings)),
    minutes: Math.max(0, finiteOr(recommendation.minutes, 0)),
    items_count: recommendation.stores.reduce((sum, store) => sum + store.lines.length, 0),
    stores: recommendation.stores.map((store) => ({
      chain: store.chain,
      name: store.name,
      subtotal: roundMoney(Math.max(0, finiteOr(store.subtotal, 0))),
    })),
  };

  const next = [basket, ...current];
  writeBaskets(next, storage);
  return next;
}

export function removeAcceptedBasket(
  recommendationId: string,
  storage: Storage | null = defaultStorage(),
): AcceptedBasket[] {
  const next = readBaskets(storage).filter(
    (basket) => basket.recommendation_id !== recommendationId,
  );
  writeBaskets(next, storage);
  return next;
}

export function clearAcceptedBaskets(storage: Storage | null = defaultStorage()): AcceptedBasket[] {
  writeBaskets([], storage);
  return [];
}

/** Totals and spend per chain for the history dialog, chains ordered by spend descending. */
export function summarizeSavingsHistory(baskets: AcceptedBasket[]): SavingsHistorySummary {
  const chains = new Map<string, { chain: string; spentCents: number; visits: number }>();
  let totalSpentCents = 0;
  let totalSavedCents = 0;

  for (const basket of baskets) {
    totalSpentCents += toCents(basket.total_cost);
    totalSavedCents += toCents(basket.savings);
    for (const store of basket.stores) {
      const chain = store.chain.trim() || store.name.trim() || "Sin cadena";
      const stat = chains.get(chain) ?? { chain, spentCents: 0, visits: 0 };
      stat.spentCents += toCents(store.subtotal);
      stat.visits += 1;
      chains.set(chain, stat);
    }
  }

  const byChain = [...chains.values()]
    .map((stat) => ({ chain: stat.chain, spent: stat.spentCents / 100, visits: stat.visits }))
    .sort((a, b) => b.spent - a.spent);

  return {
    count: baskets.length,
    totalSpent: totalSpentCents / 100,
    totalSaved: totalSavedCents / 100,
    byChain,
  };
}
