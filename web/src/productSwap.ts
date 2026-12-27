import type { ActiveChain, BasketLine, Decimal, Product, ProductsPage, RecommendationItemRequest } from "./api";
import { MAX_QUANTITY } from "./cart";
import { boughtAmount, parseDecimal, quantityChange } from "./format";

type Requested = Pick<RecommendationItemRequest, "quantity" | "unit" | "product_id" | "private_label_ok">;

/** Match the plan's shopping date, even if the device is in a different time zone. */
export function closedChainsForDay(chains: ActiveChain[], day?: string | null): string[] {
  if (!day || !/^\d{4}-\d{2}-\d{2}$/.test(day)) return [];
  const date = new Date(day);
  if (!Number.isFinite(date.getTime()) || !date.toISOString().startsWith(day)) return [];
  const weekday = date.getUTCDay() || 7;
  return chains.filter((c) => c.closed_weekdays?.includes(weekday)).map((c) => c.code);
}

/** Divide decimal strings exactly. A floating-point quotient just over 3 would buy 4 packs. */
function coveringPacks(quantity: string, pack: Decimal, smallUnit: boolean): number | null {
  const parts = [quantity, pack].map((n) => String(n).trim().replace(",", "."));
  if (!parts.every((s) => /^(?:\d+(?:\.\d*)?|\.\d+)$/.test(s))) return null;
  const [amount, size] = parts.map((s) => {
    const [whole, fraction = ""] = s.split(".");
    return { digits: BigInt(whole + fraction), scale: 10n ** BigInt(fraction.length) };
  });
  if (!amount.digits || !size.digits) return null;
  const top = amount.digits * size.scale;
  const bottom = size.digits * amount.scale * (smallUnit ? 1000n : 1n);
  return Number((top + bottom - 1n) / bottom);
}

export type SwapTarget = Partial<Pick<BasketLine,
  "base_unit" | "quantity_requested" | "quantity_bought" | "product_name">>;

/** Match the printed size, including a plus on the size but not one on a weight. */
function diaperSize(label: string): string | null {
  const found = /\b(?:talla|t)[.:\s-]*(\d{1,2})(?!\d)(?:(\+|\s+\+(?!\s*\d))|\s*[-/]\s*(\d{1,2})(?!\d))?/i.exec(label);
  if (!found) return null;
  const [, size, plus, end] = found;
  return size + (plus ? "+" : end ? "-" + end : "");
}

export function sizeChange(
  target: SwapTarget | undefined, product: Product, key = product.canonical?.category_key,
): string | null {
  if (!target?.product_name || !(key === "panales" || key?.startsWith("panales_"))) return null;
  const before = diaperSize(target.product_name);
  if (!before) return null;
  const next = diaperSize(product.name);
  if (next === before) return null;
  return next ? "Cambiarás de la talla " + before + " a la " + next + "."
    : "La etiqueta no confirma la talla " + before + ".";
}

/** Search beyond the first shelf page when all its cheap options are the wrong size. */
export async function relatedOptions(
  category: string,
  target: SwapTarget | undefined,
  eligible: (product: Product) => boolean,
  read: (page: number, size: number) => Promise<ProductsPage>,
): Promise<Product[]> {
  const limit = 24;
  const sizeKnown = (category === "panales" || category.startsWith("panales_")) &&
    target?.product_name && diaperSize(target.product_name);
  const width = sizeKnown ? 60 : limit;
  const matching: Product[] = [];
  const others: Product[] = [];
  const seen = new Set<number>();
  for (let page = 1; ; page++) {
    const result = await read(page, width);
    const before = seen.size;
    for (const product of result.items) {
      if (seen.has(product.id)) continue;
      seen.add(product.id);
      if (!eligible(product)) continue;
      if (sizeKnown && sizeChange(target, product, category)) {
        if (others.length < limit) others.push(product);
      } else {
        matching.push(product);
        if (matching.length === limit) return matching;
      }
    }
    if (!sizeKnown || page * width >= result.total || seen.size === before) break;
  }
  return [...matching, ...others].slice(0, limit);
}

/** A generic "ud" can mean an egg, a box or a tray. Only count pieces when the
 * optimizer confirmed that the shopper's quantity and the purchase share that unit. */
export function countsPieces(item?: Requested, target?: SwapTarget): boolean {
  const amount = parseDecimal(target?.quantity_requested);
  return item?.unit === "ud" && item.product_id == null && target?.base_unit === "ud"
    && Number.isSafeInteger(amount) && amount > 0 && amount === parseDecimal(item.quantity);
}

/** Follow the original amount, even after a mixed purchase. A specific product counts packs. */
export function swapPreview(
  item: Requested | undefined, currentPacks: number, product: Product, target?: SwapTarget,
) {
  const unit = item?.unit;
  const base = unit === "g" ? "kg" : unit === "ml" ? "l" : unit;
  const counted = countsPieces(item, target);
  const measured = base === "kg" || base === "l" || counted;
  const pack = product.pack_quantity;
  const pieces = product.base_unit === "ud" ? pack : product.pack_pieces;
  const comparable = counted ? pieces : base === product.base_unit ? pack : null;
  const count = item && measured && comparable != null
    ? coveringPacks(item.quantity, comparable, unit === "g" || unit === "ml")
    : null;
  const packs = count ?? (item?.product_id != null ? parseDecimal(item.quantity) : currentPacks);
  const invalid = !Number.isSafeInteger(packs) || packs < 1 || packs > MAX_QUANTITY;
  const blocked = invalid ? `Selecciona un formato de 1 a ${MAX_QUANTITY} envases.`
    : item?.private_label_ok === false && product.private_label ? "Has excluido la marca blanca." : null;
  const total = packs * parseDecimal(pack);
  const units = packs * parseDecimal(pieces);
  const hasBoth = product.base_unit !== "ud" && product.pack_pieces != null && product.pack_pieces > 1;
  const content = [boughtAmount(total, product.base_unit), hasBoth && boughtAmount(units, "ud")]
    .filter(Boolean).join(" · ");
  const after = target?.base_unit === "ud" ? units : target?.base_unit === product.base_unit ? total : NaN;
  const change = quantityChange({
    base_unit: target?.base_unit,
    quantity_requested: target?.quantity_bought,
    quantity_bought: after,
  });
  return {
    packs,
    blocked,
    content: invalid ? "" : content,
    unmeasured: measured && count === null,
    change,
  };
}
