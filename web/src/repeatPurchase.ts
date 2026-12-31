import type { BaseUnit, BasketLine, Recommendation, RecommendationItemRequest } from "./api";
import { GENERIC_DEFAULTS, isUnit, isVarietyKey, newId, type DraftItem } from "./draft";
import { boughtAmount, parseDecimal } from "./format";
import type { UnifiedLine } from "./listStore";
import { packDetails } from "./packDetails";
import type { AcceptedBasket } from "./savingsHistory";
import { isId } from "./storage";
import { isTripPhoto } from "./tripPhotos";

export interface RepeatItem extends RecommendationItemRequest {
  exact_only?: boolean;
}

/** For display only. Do not copy the previous prices, brand or product into the request. */
export interface PurchasedPack {
  product_id: number;
  variety_key?: string;
  packs: number;
  quantity_bought: number;
  base_unit: BaseUnit;
  image_url: string | null;
  /** Present only for a verified two-product combination. */
  second_image_url?: string | null;
}

function packOf(value: unknown): PurchasedPack | null {
  if (!value || typeof value !== "object") return null;
  const { product_id, variety_key, packs, quantity_bought, base_unit, image_url, product_ids, cost } =
    value as Partial<BasketLine>;
  if (variety_key != null && !isVarietyKey(variety_key)) return null;
  if (!isId(product_id) || typeof packs !== "number" || !Number.isSafeInteger(packs) || packs < 1 ||
      (base_unit !== "kg" && base_unit !== "l" && base_unit !== "ud") ||
      (typeof quantity_bought !== "string" && typeof quantity_bought !== "number") ||
      (product_ids != null && (!Array.isArray(product_ids) ||
        (product_ids.length > 0 && product_ids[0] !== product_id)))) return null;
  const amount = parseDecimal(quantity_bought);
  if (!Number.isFinite(amount) || amount <= 0) return null;
  const pack: PurchasedPack = { product_id, packs, quantity_bought: amount, base_unit,
    ...(variety_key ? { variety_key } : {}),
    image_url: isTripPhoto(image_url) ? image_url : null };
  if (product_ids && product_ids.length > 1) {
    if (product_ids.length !== 2 || !isId(product_ids[1]) || product_ids[1] === product_id ||
        (typeof cost !== "number" && typeof cost !== "string")) return null;
    const parts = packDetails(value as BasketLine);
    if (parts.length !== 2) return null;
    pack.image_url = isTripPhoto(parts[0].image_url) ? parts[0].image_url : null;
    pack.second_image_url = isTripPhoto(parts[1].image_url) ? parts[1].image_url : null;
  } else if ("second_image_url" in value) {
    pack.second_image_url = isTripPhoto(value.second_image_url) ? value.second_image_url : null;
  }
  return pack;
}

/** An absent or damaged preview never invalidates the purchased items themselves. */
export function readPurchasedPacks(
  value: unknown, items: RepeatItem[],
): (PurchasedPack | null)[] | undefined {
  if (!Array.isArray(value) || value.length !== items.length) return;
  const packs = value.map((raw, index) => {
    const pack = packOf(raw);
    const id = items[index].product_id;
    return id != null && (id !== pack?.product_id || pack.second_image_url !== undefined ||
      items[index].variety_key !== pack.variety_key) ? null : pack;
  });
  return packs.some(Boolean) ? packs : undefined;
}

/** Resolve the receipt at display time. Removing it also removes the old pictures and amounts. */
export function withPurchasePreviews(lines: UnifiedLine[], history: AcceptedBasket[]): UnifiedLine[] {
  if (!lines.some((line) => line.repeatSource)) return lines;
  const saved = new Map(history.map((basket) => [basket.recommendation_id, basket]));
  return lines.map((line) => {
    const source = line.repeatSource;
    if (!source || !Number.isSafeInteger(source.position) || source.position < 0) return line;
    const receipt = saved.get(source.receiptId);
    const item = receipt?.repeat_items?.[source.position];
    const pack = receipt?.repeat_packs?.[source.position];
    if (!pack || !item || line.text !== item.text ||
        line.productId !== (item.product_id ?? null) ||
        line.varietyKey !== item.variety_key ||
        line.categoryKey !== (item.category_key ?? null) ||
        line.canonicalId !== (item.canonical_id ?? null)) return line;
    return { ...line, previousPack: pack };
  });
}

export function previousAmount(pack: PurchasedPack): string {
  const count = pack.packs === 1 ? "1 envase" : `${pack.packs} envases`;
  if (pack.base_unit === "ud" && pack.quantity_bought === pack.packs) return count;
  return `${count} · ${boughtAmount(pack.quantity_bought, pack.base_unit)}`;
}

/** Compare per pack, so changing only the number of packs never raises a warning. */
export function changedPack(line: BasketLine, draft?: UnifiedLine): string | null {
  const old = draft?.previousPack;
  if (!old || draft?.productId !== line.product_id || old.product_id !== line.product_id ||
      old.variety_key !== (line.variety_key ?? undefined) ||
      !(draft.pinBrand || draft.exactOnly) || draft.text !== line.text) return null;
  const current = packOf(line);
  if (!current || current.second_image_url !== undefined || old.second_image_url !== undefined) return null;
  const describe = (pack: PurchasedPack) => pack.base_unit === "ud" && pack.quantity_bought === pack.packs
    ? null : boughtAmount(pack.quantity_bought / pack.packs, pack.base_unit);
  const before = describe(old);
  const now = describe(current);
  if (before === now) return null;
  if (!now) return `La ficha indicaba ${before} por envase. Ahora no especifica el contenido.`;
  if (!before) return `La ficha ahora indica ${now} por envase. Antes no constaba el contenido.`;
  return `La ficha ha cambiado de ${before} a ${now} por envase.`;
}

function nonempty(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function strings(value: unknown): value is string[] {
  return Array.isArray(value) && value.every(nonempty);
}

/** Project both live and stored lines through the same allowlist. No request or plan metadata. */
function repeatItem(value: unknown): RepeatItem | undefined {
  if (!value || typeof value !== "object") return;
  const item = value as Partial<RepeatItem>;
  const { text, unit, category_key, product_id, canonical_id, family, nav, values,
    variants, brand, private_label_ok, exact_only } = item;
  const { accept = "equivalent", variety_key } = item;
  if (variety_key != null && (product_id == null || !isVarietyKey(variety_key))) return;
  // The decimal input accepts «,5» and sends «.5». Keep the exact decimal string.
  if (!nonempty(item.quantity) || !/^(?:\d+(?:\.\d*)?|\.\d+)$/.test(item.quantity)) return;
  const quantity = item.quantity.replace(/^\./, "0.").replace(/\.$/, "");
  if (!nonempty(text) || !isUnit(unit) || !(Number(quantity) > 0) ||
      Number(quantity) > ({ ud: 1000, kg: 100, g: 100000, l: 100, ml: 100000 })[unit] ||
      (unit === "ud" && !/^\d+(?:\.0+)?$/.test(quantity)) ||
      (brand !== null && typeof brand !== "string") || typeof private_label_ok !== "boolean" ||
      (variants != null && !strings(variants)) ||
      (exact_only !== undefined && typeof exact_only !== "boolean") ||
      (accept !== "any" && accept !== "equivalent" && accept !== "exact")) return;
  const common = {
    text, unit, quantity, brand, private_label_ok, accept,
    ...(variants == null ? {} : { variants: [...variants] }),
  };
  if (product_id != null) {
    if (!isId(product_id) || category_key != null || canonical_id != null || family != null ||
        nav != null || values != null || unit !== "ud" || accept === "any") return;
    return {
      ...common,
      product_id,
      ...(variety_key ? { variety_key } : {}),
      ...(exact_only ? { exact_only: true } : {}),
    };
  }
  if (!nonempty(category_key) || exact_only || accept === "exact") return;
  if (family != null) {
    if (family !== category_key || canonical_id != null || (nav != null && !nonempty(nav)) ||
        (values != null && !strings(values))) return;
    return { ...common, category_key, family, nav: nav ?? null, values: [...(values ?? [])] };
  }
  if (nav != null || values != null ||
      (canonical_id != null && (!isId(canonical_id) || accept === "any"))) return;
  return { ...common, category_key, ...(canonical_id == null ? {} : { canonical_id }) };
}

/** A broken optional snapshot must never hide the receipt or silently shorten the list. */
export function readRepeatItems(value: unknown, count: number): RepeatItem[] | undefined {
  if (!Array.isArray(value) || !value.length || value.length !== count) return;
  const items: RepeatItem[] = [];
  const products = new Map<number, boolean>();
  for (const raw of value) {
    const item = repeatItem(raw);
    if (!item) return;
    if (item.product_id != null) {
      // One reviewed offer cannot be replayed as multiple independent lines.
      const previous = products.get(item.product_id);
      if (previous !== undefined && (previous || item.variety_key)) return;
      products.set(item.product_id, !!item.variety_key);
    }
    items.push(item);
  }
  return items;
}

/** The effective request uses compact positions after chat edits. A partial checkout
 * keeps those positions. Purchased pack totals can exceed the requested amounts. */
export function purchasedItems(
  purchase: Recommendation, requestItems?: RecommendationItemRequest[],
): RepeatItem[] | undefined {
  if (!Array.isArray(requestItems)) return;
  const lines = purchase.stores.flatMap((store) => store.lines).sort((a, b) => a.line_id - b.line_id);
  const items: RepeatItem[] = [];
  for (const [index, line] of lines.entries()) {
    const id = line.line_id;
    if (!Number.isSafeInteger(id) || id < 0 || lines[index - 1]?.line_id === id) return;
    const item = repeatItem(requestItems[id]);
    if (!item || !nonempty(line.text) || item.text.trim() !== line.text.trim()) return;
    if (item.product_id === line.product_id && item.variety_key !== (line.variety_key ?? undefined)) return;
    if (item.accept === "exact" || line.exact_only) {
      if (item.product_id !== line.product_id ||
          (line.product_ids != null && (!Array.isArray(line.product_ids) ||
            line.product_ids.some((pid) => pid !== item.product_id)))) return;
      if (line.exact_only) item.exact_only = true;
    }
    items.push(item);
  }
  return items.length ? items : undefined;
}

export function repeatDraft(items: RepeatItem[], receiptId?: string): DraftItem[] {
  return items.map((item, position) => ({
    ...GENERIC_DEFAULTS,
    id: newId(),
    ...(receiptId ? { repeatSource: { receiptId, position } } : {}),
    text: item.text,
    quantity: item.quantity,
    unit: item.unit,
    categoryKey: item.category_key ?? null,
    categoryName: item.text,
    brand: item.brand ?? "",
    privateLabelOk: item.private_label_ok,
    productId: item.product_id ?? null,
    ...(item.variety_key ? { varietyKey: item.variety_key } : {}),
    accept: item.accept ?? "equivalent",
    locked: item.accept === "exact",
    exactOnly: item.exact_only ?? false,
    generic: item.accept === "any",
    genericKey: item.accept === "any" ? item.category_key ?? null : null,
    canonicalId: item.canonical_id ?? null,
    family: item.family ?? null,
    nav: item.nav ?? null,
    values: [...(item.values ?? [])],
    ...(item.variants ? { variants: [...item.variants] } : {}),
  }));
}
