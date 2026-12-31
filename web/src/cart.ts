// The cart is the user's list: catalog products added before choosing an origin.

import type { Accept, CanonicalCard, Product } from "./api";
import { GENERIC_DEFAULTS, newId, type DraftItem } from "./draft";

export const MIN_QUANTITY = 1;
export const MAX_QUANTITY = 99;

export interface CartLine {
  id: string;
  /** Product the line was added from; null when the line is generic. */
  product_id: number | null;
  name: string;
  brand: string | null;
  packaging: string | null;
  image_url: string | null;
  /** Category of the canonical product, the one sent when computing the basket. */
  category_key: string | null;
  category_name: string | null;
  quantity: number;
  /** "exact" buys this product; "equivalent" accepts any product of its canonical. */
  accept: Accept;
  /** Pinned with the padlock: the global "Me da igual la marca" switch leaves it exact. */
  locked: boolean;
  /** Product of a category with shades: always "exact", the selector and the switch skip it. */
  exact_only: boolean;
  /** Canonical of the card the line was added from: any product of it; null for other lines. */
  canonical_id: number | null;
  /** Family of the view the line was added from; null for every other line. */
  family: string | null;
  /** Open navigation section of that family; null shows all of them. */
  nav: string | null;
  /** Facet values in force, each "característica:valor". */
  values: string[];
}

/** A line saved before a field existed has it missing; the guards allow that. */
export type StoredCartLine = Omit<
  CartLine,
  "accept" | "locked" | "exact_only" | "canonical_id" | "family" | "nav" | "values"
> &
  Partial<
    Pick<CartLine, "accept" | "locked" | "exact_only" | "canonical_id" | "family" | "nav" | "values">
  >;

/** Fills the fields a saved line may lack: old concrete lines read as exact, generic ones as
 * equivalent, nothing as pinned, and lines saved before view lines as ordinary lines. */
export function withCartDefaults(line: StoredCartLine): CartLine {
  return {
    ...line,
    accept: line.accept ?? (line.product_id === null ? "equivalent" : "exact"),
    locked: line.locked ?? false,
    exact_only: line.exact_only ?? false,
    canonical_id: line.canonical_id ?? null,
    family: line.family ?? null,
    nav: line.nav ?? null,
    values: line.values ?? [],
  };
}

export type CartAction =
  | { type: "add"; line: CartLine }
  | { type: "setQuantity"; id: string; quantity: number }
  | { type: "setAccept"; id: string; accept: Accept }
  | { type: "toggleLock"; id: string }
  | { type: "anyBrand" }
  | { type: "remove"; id: string }
  | { type: "clear" };

export function isGenericLine(line: CartLine): boolean {
  return line.product_id === null;
}

export function clampQuantity(quantity: number): number {
  if (!Number.isFinite(quantity)) return MIN_QUANTITY;
  return Math.min(MAX_QUANTITY, Math.max(MIN_QUANTITY, Math.round(quantity)));
}

/** Same values in force, whatever the order the URL listed them in. */
export function sameValues(a: string[], b: string[]): boolean {
  return a.length === b.length && a.every((value) => b.includes(value));
}

/** Same article name, whatever its capitals and spaces. */
export function sameName(a: string, b: string): boolean {
  return a.trim().toLocaleLowerCase("es") === b.trim().toLocaleLowerCase("es");
}

function sameLine(a: CartLine, b: CartLine): boolean {
  if (a.product_id !== null || b.product_id !== null) return a.product_id === b.product_id;
  // Two view lines are the same only when they name the same view; a view line and a canonical
  // line of its family are not, even though both share the category.
  if (a.family !== null || b.family !== null) {
    return (
      a.family === b.family &&
      a.nav === b.nav &&
      sameValues(a.values, b.values) &&
      (a.brand ?? null) === (b.brand ?? null)
    );
  }
  // A category holds many articles (white and wholemeal bread): the card's canonical decides,
  // or the name on a line that has none.
  if (a.canonical_id != null && b.canonical_id != null) return a.canonical_id === b.canonical_id;
  return a.category_key === b.category_key && sameName(a.name, b.name);
}

export function cartReducer(lines: CartLine[], action: CartAction): CartLine[] {
  switch (action.type) {
    case "add": {
      const quantity = clampQuantity(action.line.quantity);
      const index = lines.findIndex((line) => sameLine(line, action.line));
      if (index === -1) return [...lines, { ...action.line, quantity }];
      return lines.map((line, position) =>
        position === index
          ? { ...line, quantity: clampQuantity(line.quantity + quantity) }
          : line,
      );
    }
    case "setQuantity":
      return lines.map((line) =>
        line.id === action.id ? { ...line, quantity: clampQuantity(action.quantity) } : line,
      );
    case "setAccept":
      return lines.map((line) =>
        line.id === action.id && !line.exact_only ? { ...line, accept: action.accept } : line,
      );
    case "toggleLock":
      return lines.map((line) =>
        line.id === action.id
          ? { ...line, locked: !line.locked, accept: line.locked ? line.accept : "exact" }
          : line,
      );
    case "anyBrand":
      // Same rule as `applyAnyBrand` in draft.ts: pinned lines keep their choice.
      return lines.map((line) =>
        line.product_id !== null && !line.exact_only && !line.locked && line.accept === "exact"
          ? { ...line, accept: "equivalent" }
          : line,
      );
    case "remove":
      return lines.filter((line) => line.id !== action.id);
    case "clear":
      return [];
  }
}

/** Total number of units in the cart, the number the header shows. */
export function cartItemCount(lines: CartLine[]): number {
  return lines.reduce((total, line) => total + line.quantity, 0);
}

/** A specific product: its own brand and packaging, its canonical for the basket. */
export function specificLine(product: Product, anyBrand = false): CartLine {
  // Without a reviewed equivalent, even the global brand switch must keep this SKU.
  const exactOnly = product.canonical?.exact_only ?? true;
  return {
    id: newId(),
    product_id: product.id,
    name: product.name,
    brand: product.brand,
    packaging: product.packaging,
    image_url: product.image_url,
    category_key: product.canonical?.category_key ?? null,
    category_name: product.canonical?.name ?? null,
    quantity: MIN_QUANTITY,
    accept: anyBrand && !exactOnly ? "equivalent" : "exact",
    locked: false,
    exact_only: exactOnly,
    canonical_id: null,
    family: null,
    nav: null,
    values: [],
  };
}

/** «Cualquier …»: any product of the canonical; null when the canonical has shades. */
export function genericLine(product: Product): CartLine | null {
  if (product.canonical === null || product.canonical.exact_only) return null;
  return {
    id: newId(),
    product_id: null,
    name: product.canonical.name,
    brand: null,
    packaging: null,
    image_url: product.image_url,
    category_key: product.canonical.category_key,
    category_name: product.canonical.name,
    quantity: MIN_QUANTITY,
    accept: "equivalent",
    locked: false,
    exact_only: false,
    canonical_id: product.canonical.id,
    family: null,
    nav: null,
    values: [],
  };
}

/** A generic line added from a canonical card: no concrete product, any of the canonical. */
export function canonicalLine(card: CanonicalCard): CartLine {
  return {
    id: newId(),
    product_id: null,
    name: card.name,
    brand: null,
    packaging: null,
    image_url: card.image_url,
    category_key: card.category_key,
    category_name: card.name,
    quantity: MIN_QUANTITY,
    accept: "equivalent",
    locked: false,
    exact_only: false,
    canonical_id: card.id,
    family: null,
    nav: null,
    values: [],
  };
}

/** Everything the view on screen says, as the line it adds reads it. */
export interface ViewLineInput {
  family: string;
  familyName: string;
  nav: string | null;
  navName: string | null;
  /** Values in force: the URL key and the label the facet gives it. */
  values: { key: string; label: string }[];
  /** Optional brand filter active on the view. */
  brand?: string | null;
  imageUrl: string | null;
}

/** «Quesos · En lonchas · De vaca», or «Quesos (cualquiera)» without section or values. */
export function viewLineName(input: ViewLineInput): string {
  const brand = input.brand?.trim() || null;
  const parts = [
    input.familyName,
    ...(input.nav === null ? [] : [input.navName ?? input.nav]),
    ...input.values.map((value) => value.label),
    ...(brand === null ? [] : [brand]),
  ];
  return parts.length === 1 ? `${input.familyName} (cualquiera)` : parts.join(" · ");
}

/** Any product of the view on screen: the recommender picks the cheapest per kilo. */
export function viewLine(input: ViewLineInput): CartLine {
  const brand = input.brand?.trim() || null;
  return {
    id: newId(),
    product_id: null,
    name: viewLineName(input),
    brand,
    packaging: null,
    image_url: input.imageUrl,
    category_key: input.family,
    category_name: input.familyName,
    quantity: MIN_QUANTITY,
    accept: "equivalent",
    locked: false,
    exact_only: false,
    canonical_id: null,
    family: input.family,
    nav: input.nav,
    values: input.values.map((value) => value.key),
  };
}

/** The editable line sent to the recommender; null when the line has no category. */
export function draftItemFromCartLine(line: CartLine): DraftItem | null {
  if (line.category_key === null) return null;
  return {
    id: newId(),
    text: line.name,
    categoryKey: line.category_key,
    categoryName: line.category_name ?? line.name,
    quantity: String(line.quantity),
    unit: "ud",
    brand: line.family !== null ? (line.brand ?? "") : isGenericLine(line) ? "" : (line.brand ?? ""),
    privateLabelOk: true,
    ...GENERIC_DEFAULTS,
    productId: line.product_id,
    accept: line.accept,
    locked: line.locked,
    imageUrl: line.image_url,
    exactOnly: line.exact_only,
    canonicalId: line.canonical_id ?? null,
    family: line.family ?? null,
    nav: line.nav ?? null,
    values: line.values ?? [],
  };
}

export function draftItemsFromCart(lines: CartLine[]): DraftItem[] {
  return lines
    .map(draftItemFromCartLine)
    .filter((item): item is DraftItem => item !== null);
}
