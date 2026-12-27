import type { BasketLine, PackDetail } from "./api";
import { parseDecimal } from "./format";

/** Older plans have only the combined count. Never guess its distribution. */
export function packDetails(line: BasketLine): PackDetail[] {
  const parts = line.pack_details;
  if (!Array.isArray(parts) || parts.length < 2 || parts.length !== line.product_ids?.length) return [];
  let count = 0;
  let amount = 0;
  let cents = 0;
  for (const [index, part] of parts.entries()) {
    if (!part || part.product_id !== line.product_ids[index] ||
        typeof part.product_name !== "string" || !part.product_name.trim() ||
        (part.image_url !== null && typeof part.image_url !== "string") ||
        !Number.isSafeInteger(part.packs) || part.packs < 1 ||
        !["string", "number"].includes(typeof part.quantity_bought) ||
        !["string", "number"].includes(typeof part.cost)) return [];
    const quantity = parseDecimal(part.quantity_bought);
    const cost = parseDecimal(part.cost);
    if (!(quantity > 0) || !(cost >= 0)) return [];
    count += part.packs;
    amount += quantity;
    cents += Math.round(cost * 100);
  }
  return count === line.packs && Math.abs(amount - parseDecimal(line.quantity_bought)) < 1e-8 &&
    cents === Math.round(parseDecimal(line.cost) * 100) ? parts : [];
}
