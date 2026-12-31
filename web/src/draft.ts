// The editable line the user reviews before asking for a basket.

import type {
  Accept,
  ChoiceRequiredDetail,
  InterpretOption,
  InterpretedItem,
  RecommendationItemRequest,
  SearchResult,
  Unit,
} from "./api";

export const UNITS: Unit[] = ["ud", "kg", "g", "l", "ml"];

export interface DraftItem {
  id: string;
  /** Local link only. The history owns the thumbnail and the old package size. */
  repeatSource?: { receiptId: string; position: number };
  /** Original text the user wrote, or the catalog name when picked there. */
  text: string;
  categoryKey: string | null;
  categoryName: string;
  quantity: string;
  unit: Unit;
  brand: string;
  privateLabelOk: boolean;
  /** Explicit selections after a chat edit. Absent means derive from the text. */
  variants?: string[];
  /** Concrete product the line was added from; null for a generic line ("Cualquier X"). */
  productId: number | null;
  varietyKey?: string;
  /** Only meaningful with `productId`: "exact" buys that product, "equivalent" any of its canonical. */
  accept: Accept;
  /** Pinned with the padlock: the global "Me da igual la marca" switch leaves it "exact". */
  locked: boolean;
  imageUrl: string | null;
  /** Choices for a vague line ("¿Qué pollo?"); the line cannot be sent until one is chosen. */
  options: InterpretOption[];
  /** The category only sells concrete products (shades): the line needs a product to be sent. */
  exactOnly: boolean;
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

export function newId(): string {
  // `randomUUID` needs a secure context; keep working when the PWA is opened by IP.
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `id-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

export function draftFromInterpreted(item: InterpretedItem): DraftItem {
  return {
    id: newId(),
    text: item.text,
    categoryKey: item.category_key,
    categoryName: item.category_name ?? "",
    quantity: item.quantity,
    unit: item.unit,
    brand: item.brand ?? "",
    privateLabelOk: true,
    ...GENERIC_DEFAULTS,
    imageUrl: item.image_url,
    options: item.options,
    exactOnly: item.exact_only,
    generic: item.generic === true,
    genericKey: item.generic === true ? item.category_key : null,
    usualNames: item.usual_names ?? [],
  };
}

/** Defaults of a generic line, the shape every line has unless it names a product. */
export const GENERIC_DEFAULTS = {
  productId: null,
  accept: "equivalent",
  locked: false,
  imageUrl: null,
  options: [],
  exactOnly: false,
  generic: false,
  genericKey: null,
  usual: false,
  canonicalId: null,
  family: null,
  nav: null,
  values: [] as string[],
} as const satisfies Pick<
  DraftItem,
  | "productId"
  | "accept"
  | "locked"
  | "imageUrl"
  | "options"
  | "exactOnly"
  | "generic"
  | "genericKey"
  | "usual"
  | "canonicalId"
  | "family"
  | "nav"
  | "values"
>;

/** Lines saved before the concrete-product fields existed read as generic lines. */
export function withLineDefaults(item: Omit<DraftItem, keyof typeof GENERIC_DEFAULTS> &
  Partial<DraftItem>): DraftItem {
  return {
    ...GENERIC_DEFAULTS,
    ...item,
    options: item.options ?? [],
    canonicalId: item.canonicalId ?? null,
    family: item.family ?? null,
    nav: item.nav ?? null,
    values: item.values ?? [],
  };
}

export function draftFromSearchResult(result: SearchResult): DraftItem {
  return {
    id: newId(),
    text: result.name,
    categoryKey: result.key,
    categoryName: result.name,
    quantity: "1",
    unit: "ud",
    brand: "",
    privateLabelOk: true,
    ...GENERIC_DEFAULTS,
    exactOnly: result.exact_only,
  };
}

/** A vague line becomes the option the user picked: a generic line of that category. */
export function chooseOption(item: DraftItem, option: InterpretOption): DraftItem {
  return {
    ...item,
    categoryKey: option.category_key,
    categoryName: option.name,
    imageUrl: option.image_url,
    options: [],
    exactOnly: option.exact_only,
  };
}

/** The explicit usual choice of a term, as stored in the profile (`term_choice`). */
export interface UsualChoice {
  category_key: string;
  name: string;
}

/** Fields the generic-line helpers touch; both `DraftItem` and `UnifiedLine` have them. */
interface GenericChoiceFields {
  generic: boolean;
  genericKey: string | null;
  categoryKey: string | null;
  categoryName: string;
  imageUrl: string | null;
  exactOnly: boolean;
  usual: boolean;
  options: InterpretOption[];
}

/**
 * A generic line ("Cualquier yogur") narrowed to one of its options: it still accepts
 * the whole category of that option, and the chips stay so the shopper can change it.
 */
export function chooseGenericOption<T extends GenericChoiceFields>(
  item: T,
  option: InterpretOption,
): T {
  return {
    ...item,
    categoryKey: option.category_key,
    categoryName: option.name,
    imageUrl: option.image_url,
    exactOnly: option.exact_only,
    usual: false,
  } as T;
}

/** A generic line back to "Cualquiera": any product below its vague node. */
export function chooseAny<T extends GenericChoiceFields>(item: T): T {
  return {
    ...item,
    categoryKey: item.genericKey,
    categoryName: "",
    imageUrl: null,
    exactOnly: false,
    usual: false,
  } as T;
}

/**
 * Preselects the usual choice of the shopper when it is still one of the options the server
 * returned; otherwise the line stays on "Cualquiera".
 */
export function applyUsualChoice<T extends GenericChoiceFields>(
  item: T,
  usual: UsualChoice | null | undefined,
): T {
  if (!item.generic || !usual) return item;
  const option = item.options?.find(
    (candidate) => candidate.category_key === usual.category_key,
  );
  if (!option) return item;
  return { ...chooseGenericOption(item, option), usual: true } as T;
}

/** A resolved category the user picked for an unknown line, as the fields of that line. */
export function lineFromSearchResult(result: SearchResult): Partial<DraftItem> {
  return {
    categoryKey: result.key,
    categoryName: result.name,
    canonicalId: null,
    options: [],
    exactOnly: result.exact_only,
  };
}

/**
 * The line the server refused with a 422 because the user must choose first: a vague one goes
 * back to "unknown", one of shades waits for a concrete product.
 */
export function markChoiceRequired(item: DraftItem, code: ChoiceRequiredDetail["code"]): DraftItem {
  if (code === "EXACT_ONLY") return { ...item, productId: null, exactOnly: true };
  // The server does not take «any»: back to the old vague line, which blocks until a choice.
  return {
    ...item,
    categoryKey: null,
    productId: null,
    options: [],
    generic: false,
    genericKey: null,
    usual: false,
  };
}

export function isResolved(item: DraftItem): boolean {
  if (item.exactOnly && item.productId === null) return false;
  // A generic line accepts whatever hangs below its vague node, so it can be sent as is.
  if (item.generic && item.categoryKey !== null) return true;
  return item.options.length === 0 && (item.productId !== null || item.categoryKey !== null);
}

/**
 * "Me da igual la marca": every concrete line that is not pinned accepts its whole canonical.
 * Pinned lines keep their choice (decision 0019: the line's own choice wins over the switch).
 */
export function applyAnyBrand(items: DraftItem[]): DraftItem[] {
  return items.map((item) =>
    item.productId !== null && !item.exactOnly && !item.locked && item.accept === "exact"
      ? { ...item, accept: "equivalent" }
      : item,
  );
}

export function allResolved(items: DraftItem[]): boolean {
  return items.length > 0 && items.every(isResolved);
}

/** Quantities travel as decimal strings with a dot, whatever the user typed. */
export function normalizeQuantity(value: string): string {
  return value.trim().replace(",", ".");
}

export function isVarietyKey(value: unknown): value is string {
  return typeof value === "string" && /^[a-f0-9]{32}$/.test(value);
}

export function toRequestItem(item: DraftItem): RecommendationItemRequest {
  const brand = item.brand.trim();
  // A generic line with no option picked accepts anything below its vague node.
  const anyOfGeneric =
    item.generic && item.genericKey !== null && item.categoryKey === item.genericKey;
  const target =
    item.productId !== null
      ? {
          product_id: item.productId,
          ...(item.varietyKey ? { variety_key: item.varietyKey } : {}),
          accept: item.accept,
          unit: "ud" as const,
        }
      : anyOfGeneric
        ? { category_key: item.genericKey, accept: "any" as const, unit: item.unit }
        : {
            category_key: item.categoryKey,
            accept: "equivalent" as const,
            unit: item.unit,
            ...(item.canonicalId === null || item.family !== null
              ? {}
              : { canonical_id: item.canonicalId }),
          };
  // A view line says which family, section and values the recommender may pick from;
  // a concrete product line never carries a navigation view.
  const view =
    item.productId !== null || item.family === null
      ? {}
      : { family: item.family, nav: item.nav, values: item.values };
  return {
    text: item.text,
    ...target,
    ...view,
    quantity: normalizeQuantity(item.quantity),
    ...(item.variants ? { variants: item.variants } : {}),
    // A concrete line names its product; its brand is not a filter.
    brand: item.productId !== null || brand === "" ? null : brand,
    private_label_ok: item.privateLabelOk,
  };
}

export function isUnit(value: unknown): value is Unit {
  return typeof value === "string" && (UNITS as string[]).includes(value);
}
