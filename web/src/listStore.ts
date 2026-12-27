// One list model for everything the user wants to buy (I17 M1): products picked in the catalog
// (specific or generic) and lines interpreted from text live in the same shape. A single brand
// switch (`pinBrand`) replaces the old `accept` + `locked` pair.

import type { InterpretOption, Product, Unit } from "./api";
import { MAX_QUANTITY, MIN_QUANTITY, sameName, sameValues, specificLine, type CartLine } from "./cart";
import { GENERIC_DEFAULTS, newId, type DraftItem } from "./draft";
import type { PurchasedPack } from "./repeatPurchase";

export interface UnifiedLine {
  id: string;
  repeatSource?: DraftItem["repeatSource"];
  /** Filled at render time only, never persisted in a draft or sent to the server. */
  previousPack?: PurchasedPack;
  /** What the user wrote, or the catalog name when picked there. */
  text: string;
  categoryKey: string | null;
  categoryName: string;
  /** Concrete product the line was added from; null for a generic line ("Cualquier X"). */
  productId: number | null;
  /** Brand typed by the user (generic text line) or of the picked product. */
  brand: string;
  packaging: string | null;
  imageUrl: string | null;
  /** Decimal string with a dot; for a concrete product it is the number of packs. */
  quantity: string;
  unit: Unit;
  privateLabelOk: boolean;
  variants?: string[];
  /** The user wants exactly this product (brand included); false accepts any of its category. */
  pinBrand: boolean;
  /** The category only sells concrete products (shades): the line is always pinned. */
  exactOnly: boolean;
  /** Choices for a vague line ("¿Qué pollo?"); a generic line keeps them as refinements. */
  options: InterpretOption[];
  /** The line names a general product ("yogur"): any product below its category is accepted. */
  generic: boolean;
  /** The vague node a generic line accepts any product of ("yogures"); null for other lines. */
  genericKey: string | null;
  /** The chosen option came from the usual choice of the profile, not from this list. */
  usual: boolean;
  /** What the bare word buys without choosing («queso» → «Queso en lonchas»), if it is fixed. */
  usualNames?: string[];
  /** Family of the view the line was added from; null for every other line. */
  family: string | null;
  /** Canonical of the catalog card the line was added from: any product of it; null otherwise. */
  canonicalId: number | null;
  /** Open navigation section of that family; null shows all of them. */
  nav: string | null;
  /** Facet values in force, each "característica:valor". */
  values: string[];
}

export type ListAction =
  | { type: "add"; line: UnifiedLine }
  | { type: "replace"; lines: UnifiedLine[] }
  | { type: "update"; id: string; patch: Partial<Omit<UnifiedLine, "id">> }
  | { type: "setQuantity"; id: string; quantity: string }
  | { type: "setPinBrand"; id: string; pinBrand: boolean }
  | { type: "remove"; id: string }
  | { type: "clear" };

function parseQuantity(value: string): number {
  const parsed = Number(value.trim().replace(",", "."));
  return Number.isFinite(parsed) ? parsed : Number.NaN;
}

/** Packs and units are whole numbers within the cart limits; other units keep their decimals. */
function normalizeQuantity(quantity: string, unit: Unit): string {
  const parsed = parseQuantity(quantity);
  if (!Number.isFinite(parsed)) return String(MIN_QUANTITY);
  if (unit === "ud") return String(Math.min(MAX_QUANTITY, Math.max(MIN_QUANTITY, Math.round(parsed))));
  return String(Math.max(0, parsed));
}

/** A pinned line (or one of shades) buys exactly its product; the others accept any of its category. */
function pinned(line: Pick<UnifiedLine, "pinBrand" | "exactOnly">): boolean {
  return line.exactOnly || line.pinBrand;
}

function sameLine(a: UnifiedLine, b: UnifiedLine): boolean {
  if (a.unit !== b.unit) return false;
  if ((a.variants === undefined) !== (b.variants === undefined) ||
      !sameValues(a.variants ?? [], b.variants ?? [])) return false;
  if (a.productId !== null || b.productId !== null) return a.productId === b.productId;
  // Two view lines are the same only when they name the same view; a view line and a canonical
  // line of its family are not, even though both share the category.
  if (a.family !== null || b.family !== null) {
    return (
      a.family === b.family &&
      a.nav === b.nav &&
      sameValues(a.values, b.values) &&
      a.brand.trim() === b.brand.trim()
    );
  }
  // Text lines without a category are never merged: the user has not resolved them yet.
  // A category holds many articles (white and wholemeal bread): the card's canonical decides,
  // or the name on a line that has none.
  if (a.canonicalId !== null && b.canonicalId !== null) return a.canonicalId === b.canonicalId;
  return a.categoryKey !== null && a.categoryKey === b.categoryKey && sameName(a.text, b.text);
}

/** Pin the chosen product with the count shown in the preview. Its identity replaces
 * the previous brand, photo and category, including when the shopper repeats the trip. */
export function withProduct(line: UnifiedLine, product: Product, packs: number): UnifiedLine {
  return {
    ...fromCartLine(specificLine(product)),
    id: line.id,
    privateLabelOk: line.privateLabelOk,
    pinBrand: true,
    quantity: String(packs),
  };
}

export function listReducer(lines: UnifiedLine[], action: ListAction): UnifiedLine[] {
  switch (action.type) {
    case "add": {
      const index = lines.findIndex((line) => sameLine(line, action.line));
      if (index === -1) {
        return [
          ...lines,
          { ...action.line, quantity: normalizeQuantity(action.line.quantity, action.line.unit) },
        ];
      }
      return lines.map((line, position) => {
        if (position !== index) return line;
        const total = parseQuantity(line.quantity) + parseQuantity(action.line.quantity);
        return { ...line, quantity: normalizeQuantity(String(total), line.unit) };
      });
    }
    case "replace":
      return action.lines;
    case "update":
      return lines.map((line) =>
        line.id === action.id ? { ...line, ...action.patch, id: line.id } : line,
      );
    case "setQuantity":
      return lines.map((line) =>
        line.id === action.id
          ? { ...line, quantity: normalizeQuantity(action.quantity, line.unit) }
          : line,
      );
    case "setPinBrand":
      return lines.map((line) =>
        line.id === action.id && !line.exactOnly ? { ...line, pinBrand: action.pinBrand } : line,
      );
    case "remove":
      return lines.filter((line) => line.id !== action.id);
    case "clear":
      return [];
  }
}

/** A line of the old cart: a concrete line that accepted only itself reads as pinned. */
function fromCartLine(line: CartLine): UnifiedLine {
  const concrete = line.product_id !== null;
  return {
    id: line.id,
    text: line.name,
    categoryKey: line.category_key,
    categoryName: line.category_name ?? line.name,
    productId: line.product_id,
    brand: concrete || line.family !== null ? (line.brand ?? "") : "",
    packaging: line.packaging,
    imageUrl: line.image_url,
    quantity: String(line.quantity),
    unit: "ud",
    privateLabelOk: true,
    pinBrand: concrete && (line.locked || line.accept === "exact"),
    exactOnly: line.exact_only,
    options: [],
    generic: false,
    genericKey: null,
    usual: false,
    canonicalId: line.canonical_id ?? null,
    family: line.family ?? null,
    nav: line.nav ?? null,
    values: line.values ?? [],
  };
}

function fromDraftItem(item: DraftItem): UnifiedLine {
  const concrete = item.productId !== null;
  return {
    id: item.id,
    ...(item.repeatSource ? { repeatSource: item.repeatSource } : {}),
    text: item.text,
    categoryKey: item.categoryKey,
    categoryName: item.categoryName,
    productId: item.productId,
    brand: item.brand,
    packaging: null,
    imageUrl: item.imageUrl,
    quantity: item.quantity,
    unit: item.unit,
    privateLabelOk: item.privateLabelOk,
    ...(item.variants ? { variants: item.variants } : {}),
    pinBrand: concrete && (item.locked || item.accept === "exact"),
    exactOnly: item.exactOnly,
    options: item.options,
    generic: item.generic,
    genericKey: item.genericKey,
    usual: item.usual,
    usualNames: item.usualNames,
    canonicalId: item.canonicalId ?? null,
    family: item.family ?? null,
    nav: item.nav ?? null,
    values: item.values ?? [],
  };
}

/** Merges the legacy cart and the text draft into one list; the cart lines come first. */
export function migrateCartToUnified(
  cart: CartLine[],
  draftItems: DraftItem[] = [],
): UnifiedLine[] {
  return [...cart.map(fromCartLine), ...draftItems.map(fromDraftItem)];
}

/** The editable lines the recommender flow sends; `locked` mirrors the single brand switch. */
export function toDraftItems(lines: UnifiedLine[]): DraftItem[] {
  return lines.map((line) => {
    const exact = line.productId !== null && pinned(line);
    return {
      id: line.id || newId(),
      ...(line.repeatSource ? { repeatSource: line.repeatSource } : {}),
      text: line.text,
      categoryKey: line.categoryKey,
      categoryName: line.categoryName,
      quantity: line.quantity,
      unit: line.productId !== null ? "ud" : line.unit,
      brand: line.brand,
      privateLabelOk: line.privateLabelOk,
      ...(line.variants ? { variants: line.variants } : {}),
      ...GENERIC_DEFAULTS,
      productId: line.productId,
      accept: exact ? "exact" : "equivalent",
      locked: exact && line.pinBrand,
      imageUrl: line.imageUrl,
      options: line.options,
      exactOnly: line.exactOnly,
      generic: line.generic,
      genericKey: line.genericKey,
      usual: line.usual,
      usualNames: line.usualNames,
      canonicalId: line.canonicalId,
      family: line.family,
      nav: line.nav,
      values: line.values,
    };
  });
}

/** Products in the list, the number the header shows: two dozen eggs are one of them. */
export function unifiedLineCount(lines: UnifiedLine[]): number {
  return lines.length;
}
