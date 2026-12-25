// What the shopper usually buys, learnt from the plans of this browser (FR-43). It never leaves it
// except as identifiers in the request for alerts, which the server does not store.

import type { Recommendation } from "./api";
import type { UnifiedLine } from "./listStore";
import { isId } from "./storage";

export const USUAL_KEY = "smart-basket.usual";
export const USUAL_SCHEMA_VERSION = 1;
const MAX_USUAL = 200;

export interface UsualProduct {
  /** The general product; null when the plan bought something without one. */
  canonical_id: number | null;
  product_id: number;
  /** Days on which a plan bought it: asking twice for the same plan is one purchase. */
  times: number;
  /** Local day of the last one, `YYYY-MM-DD`. */
  last: string;
}

function defaultStorage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null;
  }
}

function isUsual(value: unknown): value is UsualProduct {
  if (value === null || typeof value !== "object") return false;
  const item = value as Record<string, unknown>;
  return (
    (item.canonical_id === null || isId(item.canonical_id)) &&
    isId(item.product_id) &&
    typeof item.times === "number" &&
    typeof item.last === "string"
  );
}

export function loadUsual(storage: Storage | null = defaultStorage()): UsualProduct[] {
  try {
    const parsed = JSON.parse(storage?.getItem(USUAL_KEY) ?? "null") as {
      schema_version?: unknown;
      items?: unknown;
    } | null;
    if (parsed?.schema_version !== USUAL_SCHEMA_VERSION || !Array.isArray(parsed.items)) return [];
    return parsed.items.filter(isUsual);
  } catch {
    return [];
  }
}

function localDay(now: Date): string {
  const pad = (part: number) => String(part).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

/** Adds what a plan buys, the most repeated first. */
export function rememberPlan(
  recommendation: Recommendation,
  now: Date = new Date(),
  storage: Storage | null = defaultStorage(),
): UsualProduct[] {
  const today = localDay(now);
  const byKey = new Map(loadUsual(storage).map((item) => [keyOf(item), item]));
  for (const line of recommendation.stores.flatMap((store) => store.lines)) {
    const found: UsualProduct = {
      canonical_id: line.canonical_id,
      product_id: line.product_id,
      times: 1,
      last: today,
    };
    const known = byKey.get(keyOf(found));
    if (known) found.times = known.last === today ? known.times : known.times + 1;
    byKey.set(keyOf(found), found);
  }
  // Full, it lets go of what was last bought longest ago: by times, nothing new could ever enter.
  const items = [...byKey.values()]
    .sort((a, b) => b.last.localeCompare(a.last) || b.times - a.times)
    .slice(0, MAX_USUAL)
    .sort((a, b) => b.times - a.times || b.last.localeCompare(a.last));
  try {
    storage?.setItem(USUAL_KEY, JSON.stringify({ schema_version: USUAL_SCHEMA_VERSION, items }));
  } catch {
    // Without room in the browser the alerts still work for this visit.
  }
  return items;
}

export function forgetUsual(storage: Storage | null = defaultStorage()): UsualProduct[] {
  try {
    storage?.removeItem(USUAL_KEY);
  } catch {
    // Nothing was kept.
  }
  return [];
}

function keyOf(item: UsualProduct): string {
  return item.canonical_id === null ? `p${item.product_id}` : `c${item.canonical_id}`;
}

export interface AlertSubjects {
  products: number[];
  canonicals: number[];
}

/** What to ask alerts for: what the plans bought and what the list has now. */
export function alertSubjects(usual: UsualProduct[], lines: UnifiedLine[]): AlertSubjects {
  const products = new Set<number>();
  const canonicals = new Set<number>();
  for (const line of lines) {
    if (line.canonicalId !== null) canonicals.add(line.canonicalId);
    // A pinned product interests by itself, cheapest or not.
    else if (line.productId !== null) products.add(line.productId);
  }
  for (const item of usual) {
    if (item.canonical_id !== null) canonicals.add(item.canonical_id);
    else products.add(item.product_id);
  }
  return {
    products: [...products].slice(0, MAX_USUAL),
    canonicals: [...canonicals].slice(0, MAX_USUAL),
  };
}
