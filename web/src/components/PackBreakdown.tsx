import type { BaseUnit, PackDetail } from "../api";
import { boughtAmount, formatEuro } from "../format";
import { ProductImage } from "./ProductImage";

/** One checklist entry, with each reference's count, combined amount and subtotal. */
export function PackBreakdown({ parts, unit, checkboxId, checked }: {
  parts: PackDetail[];
  unit?: BaseUnit | null;
  checkboxId?: string;
  checked?: boolean;
}) {
  return (
    <ul className="grid gap-2" aria-label="Envases de este producto">
      {parts.map((part) => {
        const title = `${part.packs} × ${part.product_name}`;
        const amount = boughtAmount(part.quantity_bought, unit);
        return (
          <li key={part.product_id} className="flex min-w-0 items-center gap-2">
            <ProductImage src={part.image_url} alt={part.product_name} thumb
              className="size-12 shrink-0 rounded-lg" />
            <div className="min-w-0 [overflow-wrap:anywhere]">
              <p className={`text-[0.9375rem] font-semibold ${checked ? "line-through" : ""}`}>
                {checkboxId ? <label htmlFor={checkboxId} className="cursor-pointer">{title}</label> : title}
              </p>
              <p className="text-[0.8125rem] tabular-nums text-[var(--ink-secondary)]">
                {amount && `${amount} · `}{formatEuro(part.cost)}
              </p>
            </div>
          </li>
        );
      })}
    </ul>
  );
}
