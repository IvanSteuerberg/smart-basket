// Versioned browser storage for the user's saved lists (data model, browser storage).

import type { AgentRunResponse, PriorityMode, Recommendation, RecommendationRequest, TravelMode } from "./api";
import { withCartDefaults, type CartLine, type StoredCartLine } from "./cart";
import { isUnit, isVarietyKey, newId, withLineDefaults, type DraftItem } from "./draft";

export const STORAGE_KEY = "smart-basket.lists";
export const LAST_PLAN_KEY = "smart-basket.last-plan";
/**
 * Version 3 added origin and route options; version 4 the list draft (text and lines).
 * Versions 1, 2 and 3 are still read.
 */
export const SCHEMA_VERSION = 4;
const LEGACY_SCHEMA_VERSIONS = [1, 2, 3];

export interface SavedList {
  id: string;
  name: string;
  created_at: string;
  updated_at: string;
  /** Raw text of the list, so it can be edited again. */
  text: string;
  items: DraftItem[];
}

export interface StoredOrigin {
  lat: number;
  lon: number;
  label: string;
}

export interface StoredRouteOptions {
  mode: TravelMode;
  maxStores: number;
  priority: PriorityMode;
  returnToOrigin: boolean;
}

export const DEFAULT_ROUTE_OPTIONS: StoredRouteOptions = {
  mode: "walk",
  maxStores: 2,
  priority: "balanced",
  returnToOrigin: true,
};

/** The list the user is writing, so a reload does not lose it. */
export interface StoredDraft {
  draftText: string;
  draftItems: DraftItem[];
}

export const EMPTY_DRAFT: StoredDraft = { draftText: "", draftItems: [] };

interface StoredStore extends StoredDraft {
  lists: SavedList[];
  cart: CartLine[];
  origin: StoredOrigin | null;
  options: StoredRouteOptions;
}

interface StoredPayload extends StoredStore {
  schema_version: number;
}

function defaultStorage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null;
  }
}

/** An id as the server accepts it: one that is not makes it refuse the whole request. */
export function isId(value: unknown): value is number {
  return Number.isSafeInteger(value) && (value as number) > 0;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object";
}

/** A line saved before the concrete-product fields existed allows them missing. */
type StoredDraftItem = Omit<
  DraftItem,
  "productId" | "accept" | "locked" | "imageUrl" | "options" | "exactOnly" | "canonicalId" | "family" | "nav" | "values"
> &
  Partial<Omit<DraftItem, "options">> & {
    options?: DraftItem["options"];
  };

function isDraftItem(value: unknown): value is StoredDraftItem {
  if (!isRecord(value)) return false;
  return (
    typeof value.id === "string" &&
    typeof value.text === "string" &&
    (value.categoryKey === null || typeof value.categoryKey === "string") &&
    typeof value.categoryName === "string" &&
    typeof value.quantity === "string" &&
    isUnit(value.unit) &&
    typeof value.brand === "string" &&
    typeof value.privateLabelOk === "boolean" &&
    (value.variants === undefined ||
      (Array.isArray(value.variants) && value.variants.every((item) => typeof item === "string"))) &&
    (value.productId === undefined || value.productId === null || isId(value.productId)) &&
    (value.varietyKey === undefined ||
      (isId(value.productId) && value.unit === "ud" && isVarietyKey(value.varietyKey))) &&
    (value.accept === undefined || value.accept === "exact" || value.accept === "equivalent") &&
    (value.locked === undefined || typeof value.locked === "boolean") &&
    (value.exactOnly === undefined || typeof value.exactOnly === "boolean") &&
    (value.imageUrl === undefined || value.imageUrl === null || typeof value.imageUrl === "string") &&
    (value.canonicalId === undefined || value.canonicalId === null || isId(value.canonicalId)) &&
    (value.genericKey === undefined ||
      value.genericKey === null ||
      typeof value.genericKey === "string") &&
    (value.usualNames === undefined ||
      (Array.isArray(value.usualNames) &&
        value.usualNames.every((name) => typeof name === "string"))) &&
    (value.family === undefined || value.family === null || typeof value.family === "string") &&
    (value.nav === undefined || value.nav === null || typeof value.nav === "string") &&
    (value.values === undefined ||
      (Array.isArray(value.values) && value.values.every((item) => typeof item === "string"))) &&
    (value.options === undefined ||
      (Array.isArray(value.options) &&
        value.options.every(
          (opt) =>
            isRecord(opt) &&
            typeof opt.category_key === "string" &&
            typeof opt.name === "string",
        )))
  );
}

interface StoredSavedList extends Omit<SavedList, "items"> {
  items: StoredDraftItem[];
}

function isSavedList(value: unknown): value is StoredSavedList {
  if (!isRecord(value)) return false;
  return (
    typeof value.id === "string" &&
    typeof value.name === "string" &&
    typeof value.created_at === "string" &&
    typeof value.updated_at === "string" &&
    typeof value.text === "string" &&
    Array.isArray(value.items) &&
    value.items.every(isDraftItem)
  );
}

function isCartLine(value: unknown): value is StoredCartLine {
  if (!isRecord(value)) return false;
  return (
    typeof value.id === "string" &&
    (value.product_id === null || isId(value.product_id)) &&
    typeof value.name === "string" &&
    (value.brand === null || typeof value.brand === "string") &&
    (value.packaging === null || typeof value.packaging === "string") &&
    (value.image_url === null || typeof value.image_url === "string") &&
    (value.category_key === null || typeof value.category_key === "string") &&
    (value.category_name === null || typeof value.category_name === "string") &&
    typeof value.quantity === "number" &&
    Number.isFinite(value.quantity) &&
    value.quantity >= 1 &&
    (value.accept === undefined || value.accept === "exact" || value.accept === "equivalent") &&
    (value.locked === undefined || typeof value.locked === "boolean") &&
    (value.exact_only === undefined || typeof value.exact_only === "boolean") &&
    (value.canonical_id === undefined ||
      value.canonical_id === null ||
      isId(value.canonical_id)) &&
    (value.family === undefined || value.family === null || typeof value.family === "string") &&
    (value.nav === undefined || value.nav === null || typeof value.nav === "string") &&
    (value.values === undefined ||
      (Array.isArray(value.values) && value.values.every((item) => typeof item === "string")))
  );
}

function isStoredOrigin(value: unknown): value is StoredOrigin {
  if (!isRecord(value)) return false;
  return (
    typeof value.lat === "number" &&
    Math.abs(value.lat) <= 90 &&
    typeof value.lon === "number" &&
    Math.abs(value.lon) <= 180 &&
    typeof value.label === "string"
  );
}

function isStoredRouteOptions(value: unknown): value is StoredRouteOptions {
  if (!isRecord(value)) return false;
  const modes: TravelMode[] = ["walk", "car"];
  const priorities: PriorityMode[] = ["savings", "balanced", "time"];
  return (
    typeof value.mode === "string" &&
    modes.includes(value.mode as TravelMode) &&
    [1, 2, 3].includes(value.maxStores as number) &&
    typeof value.priority === "string" &&
    priorities.includes(value.priority as PriorityMode) &&
    typeof value.returnToOrigin === "boolean"
  );
}

function readStore(storage: Storage | null): StoredStore {
  const empty: StoredStore = {
    lists: [],
    cart: [],
    origin: null,
    options: DEFAULT_ROUTE_OPTIONS,
    ...EMPTY_DRAFT,
  };
  if (!storage) return empty;
  try {
    const raw = storage.getItem(STORAGE_KEY);
    if (!raw) return empty;
    const payload: unknown = JSON.parse(raw);
    if (!isRecord(payload) || !Array.isArray(payload.lists)) {
      return empty;
    }
    if (
      payload.schema_version !== SCHEMA_VERSION &&
      !LEGACY_SCHEMA_VERSIONS.includes(payload.schema_version as number)
    ) {
      return empty;
    }
    return {
      lists: payload.lists
        .filter(isSavedList)
        .map((list) => ({ ...list, items: list.items.map(withLineDefaults) })),
      cart: Array.isArray(payload.cart)
        ? payload.cart.filter(isCartLine).map(withCartDefaults)
        : [],
      origin: isStoredOrigin(payload.origin) ? payload.origin : null,
      options: isStoredRouteOptions(payload.options) ? payload.options : DEFAULT_ROUTE_OPTIONS,
      draftText: typeof payload.draftText === "string" ? payload.draftText : "",
      draftItems: Array.isArray(payload.draftItems)
        ? payload.draftItems.filter(isDraftItem).map(withLineDefaults)
        : [],
    };
  } catch {
    return empty;
  }
}

function writeStore(store: StoredStore, storage: Storage | null): void {
  if (!storage) return;
  const payload: StoredPayload = { schema_version: SCHEMA_VERSION, ...store };
  try {
    storage.setItem(STORAGE_KEY, JSON.stringify(payload));
  } catch {
    // Storage full or unavailable: the content stays in memory for this session.
  }
}

export function loadLists(storage: Storage | null = defaultStorage()): SavedList[] {
  return readStore(storage).lists;
}

export function saveLists(lists: SavedList[], storage: Storage | null = defaultStorage()): void {
  const current = readStore(storage);
  writeStore({ ...current, lists }, storage);
}

export function loadCart(storage: Storage | null = defaultStorage()): CartLine[] {
  return readStore(storage).cart;
}

export function saveCart(cart: CartLine[], storage: Storage | null = defaultStorage()): void {
  const current = readStore(storage);
  writeStore({ ...current, cart }, storage);
}

export function loadOrigin(storage: Storage | null = defaultStorage()): StoredOrigin | null {
  return readStore(storage).origin;
}

export function saveOrigin(
  origin: StoredOrigin | null,
  storage: Storage | null = defaultStorage(),
): void {
  const current = readStore(storage);
  writeStore({ ...current, origin }, storage);
}

export function loadOptions(storage: Storage | null = defaultStorage()): StoredRouteOptions {
  return readStore(storage).options;
}

export function saveOptions(
  options: StoredRouteOptions,
  storage: Storage | null = defaultStorage(),
): void {
  const current = readStore(storage);
  writeStore({ ...current, options }, storage);
}

export function loadDraft(storage: Storage | null = defaultStorage()): StoredDraft {
  const { draftText, draftItems } = readStore(storage);
  return { draftText, draftItems };
}

export function saveDraft(draft: StoredDraft, storage: Storage | null = defaultStorage()): void {
  const current = readStore(storage);
  writeStore({ ...current, draftText: draft.draftText, draftItems: draft.draftItems }, storage);
}

/** The last computed plan; it lives in the tab session so a reload (F5) keeps the result. */
export interface LastPlan {
  request?: RecommendationRequest | null;
  recommendation: Recommendation;
  /** The agent run that produced it, when the plan came from the agent. */
  agentRun: AgentRunResponse | null;
  savedAt: string;
}

function sessionStorageOrNull(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.sessionStorage;
  } catch {
    return null;
  }
}

/** The part of a plan every screen walks through; without it the plan cannot be shown. */
function isPlan(value: unknown): boolean {
  return (
    isRecord(value) &&
    Array.isArray(value.stores) &&
    value.stores.every((store) => isRecord(store) && Array.isArray(store.lines))
  );
}

export function loadLastPlan(storage: Storage | null = sessionStorageOrNull()): LastPlan | null {
  if (!storage) return null;
  try {
    const raw = storage.getItem(LAST_PLAN_KEY);
    if (!raw) return null;
    const value: unknown = JSON.parse(raw);
    if (!isRecord(value) || !isPlan(value.recommendation)) return null;
    if (value.agentRun !== null && !isRecord(value.agentRun)) return null;
    if (value.agentRun?.recommendation && !isPlan(value.agentRun.recommendation)) return null;
    return {
      request: isRecord(value.request) && Array.isArray(value.request.items) && isRecord(value.request.origin)
        ? (value.request as unknown as RecommendationRequest)
        : null,
      recommendation: value.recommendation as unknown as Recommendation,
      agentRun: (value.agentRun ?? null) as AgentRunResponse | null,
      savedAt: typeof value.savedAt === "string" ? value.savedAt : "",
    };
  } catch {
    return null;
  }
}

export function saveLastPlan(
  plan: Omit<LastPlan, "savedAt"> & { savedAt?: string },
  storage: Storage | null = sessionStorageOrNull(),
): void {
  if (!storage) return;
  const value: LastPlan = { ...plan, savedAt: plan.savedAt ?? new Date().toISOString() };
  try {
    storage.setItem(LAST_PLAN_KEY, JSON.stringify(value));
  } catch {
    // Storage full or unavailable: the plan stays in memory for this page.
  }
}

export function clearLastPlan(storage: Storage | null = sessionStorageOrNull()): void {
  try {
    storage?.removeItem(LAST_PLAN_KEY);
  } catch {
    // Nothing to clear when storage is unavailable.
  }
}

export function deleteSavedList(lists: SavedList[], id: string): SavedList[] {
  return lists.filter((list) => list.id !== id);
}

/** Renames a list; a name already used by another list is refused (returns the lists as they were). */
export function renameSavedList(
  lists: SavedList[],
  id: string,
  name: string,
  now: Date = new Date(),
): SavedList[] {
  const trimmed = name.trim();
  if (trimmed === "") return lists;
  const taken = lists.some(
    (list) => list.id !== id && list.name.toLowerCase() === trimmed.toLowerCase(),
  );
  if (taken) return lists;
  return lists.map((list) =>
    list.id === id ? { ...list, name: trimmed, updated_at: now.toISOString() } : list,
  );
}

export function createSavedList(
  name: string,
  text: string,
  items: DraftItem[],
  now: Date = new Date(),
): SavedList {
  const timestamp = now.toISOString();
  return {
    id: newId(),
    name,
    text,
    items,
    created_at: timestamp,
    updated_at: timestamp,
  };
}

/** Adds the list or replaces the one with the same name, keeping its identity. */
export function upsertSavedList(lists: SavedList[], list: SavedList): SavedList[] {
  const index = lists.findIndex(
    (candidate) =>
      candidate.id === list.id || candidate.name.toLowerCase() === list.name.toLowerCase(),
  );
  if (index === -1) return [list, ...lists];
  const previous = lists[index];
  const next = [...lists];
  next[index] = { ...list, id: previous.id, created_at: previous.created_at };
  return next;
}
