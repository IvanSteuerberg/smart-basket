import { useEffect, useId, useRef, useState } from "react";
import { describeError, requestRecommendation, type Recommendation } from "../api";
import { boughtAmount, formatEuro, formatMinutes, quantityChange } from "../format";
import { packDetails } from "../packDetails";
import { PackBreakdown } from "./PackBreakdown";
import { sameShoppingPlan, storeLabel, type ShelfActions, type ShelfChange } from "../notFound";
import { hasUnverifiedZone } from "../priceQuality";
import { PriceDate } from "./PriceDate";
import { useModalDialog } from "./SavedListsDialog";

const BUTTON = "min-h-11 rounded-xl border border-[var(--border-subtle)] px-4 font-semibold disabled:opacity-50";

interface ShelfDialogProps {
  change: ShelfChange;
  current: Recommendation;
  apply: ShelfActions["apply"];
  onClose: () => void;
}

function PlanSummary({ plan, lineId }: { plan: Recommendation; lineId?: number }) {
  const stores = [...plan.stores].sort((a, b) => a.position - b.position);
  return (
    <div className="grid gap-2 text-sm">
      <p className="font-bold tabular-nums">
        {formatEuro(plan.total_cost)} · {formatMinutes(plan.minutes)} min
      </p>
      {stores.map((store) => (
        <div key={store.store_id}>
          <p className="font-semibold">{storeLabel(store)} · {formatEuro(store.subtotal)}</p>
          {store.lines.map((line) => {
            const parts = packDetails(line);
            const amount = boughtAmount(line.quantity_bought, line.base_unit);
            return (
              <div key={line.line_id} className={line.line_id === lineId ? "font-bold text-[var(--accent-primary)]" : "text-[var(--ink-secondary)]"}>
                {parts.length ? (
                  <PackBreakdown parts={parts} unit={line.base_unit} />
                ) : (
                  <>{line.packs} × {line.product_name} · </>
                )}
                {amount && `${amount} · `}{formatEuro(line.cost)}
                {line.price_basis === "announced" && " · Oferta anunciada"}
                {line.price_basis === "regular" && " · Precio sin rebaja"}
                <span className="block">{quantityChange(line)?.label}</span>
                {line.lacks && <p>No indica «{line.lacks}».</p>}
                {(line.line_id === lineId || hasUnverifiedZone(store.chain, line.price_seen_at)) && (
                  <PriceDate seenAt={line.price_seen_at} chain={store.chain} />
                )}
              </div>
            );
          })}
        </div>
      ))}
      {plan.missing.length > 0 && (
        <p className="font-semibold text-[var(--alert-fg)]">
          Sin cubrir: {plan.missing.map((item) => item.text).join(", ")}
        </p>
      )}
    </div>
  );
}

export function ShelfDialog({ change, current, apply, onClose }: ShelfDialogProps) {
  const dialog = useModalDialog(true, onClose);
  const titleId = useId();
  const [preview, setPreview] = useState<Recommendation | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const controller = useRef<AbortController | null>(null);
  const lineId = change.request.replacement?.line_id;

  useEffect(() => {
    const abort = new AbortController();
    controller.current = abort;
    // Let an immediately discarded dialog (including StrictMode's first mount) cancel
    // before starting an optimizer run.
    queueMicrotask(async () => {
      if (abort.signal.aborted) return;
      try {
        const result = await requestRecommendation(change.request, abort.signal, true);
        if (!abort.signal.aborted) setPreview(result);
      } catch (reason) {
        if (!abort.signal.aborted) setError(describeError(reason));
      }
    });
    return () => abort.abort();
  }, [change]);

  async function confirm() {
    const signal = controller.current?.signal;
    if (!preview || saving || !signal || signal.aborted) return;
    setSaving(true);
    setError(null);
    try {
      const request = preview.preview_key
        ? { ...change.request, expected_plan: preview.preview_key }
        : change.request;
      const result = await requestRecommendation(request, signal);
      if (signal.aborted) return;
      if (preview.preview_key !== result.preview_key || !sameShoppingPlan(preview, result)) {
        setPreview(result);
        setError("El plan ha cambiado. Revisa los nuevos importes y tiendas antes de confirmar.");
        return;
      }
      apply(change, result);
      onClose();
    } catch (reason) {
      if (!signal.aborted) setError(describeError(reason));
    } finally {
      if (!signal.aborted) setSaving(false);
    }
  }

  return (
    <dialog
      {...dialog}
      aria-labelledby={titleId}
      className="m-auto max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-lg overflow-y-auto rounded-2xl bg-[var(--surface-card)] p-0 text-[var(--ink-primary)] backdrop:bg-black/55"
    >
      <div className="grid min-w-0 gap-4 p-5 [overflow-wrap:anywhere]">
        <h2 id={titleId} className="text-xl font-bold">
          {change.undo ? "Volver a incluir el producto" : "No lo encuentro"}
        </h2>
        <p className="text-sm">
          {change.undo ? "Volveremos a tener en cuenta" : "Si confirmas, este navegador dejará de recomendar"}
          {" "}<strong>{change.report.product}</strong> en {change.report.store}.
        </p>
        {!preview && !error && <p role="status">Comprobando el plan…</p>}
        {preview && (
          <>
            <details>
              <summary className="cursor-pointer font-semibold">
                Plan actual · {formatEuro(current.total_cost)} · {formatMinutes(current.minutes)} min
              </summary>
              <PlanSummary plan={current} lineId={lineId} />
            </details>
            <div className="grid gap-2 rounded-xl bg-[var(--accent-soft)] p-3">
              <h3 className="font-bold">Nuevo plan</h3>
              <PlanSummary plan={preview} lineId={lineId} />
            </div>
          </>
        )}
        {error && <p role="alert" className="text-[var(--danger-fg)]">{error}</p>}
        <div className="flex flex-wrap justify-end gap-2">
          <button type="button" className={BUTTON} onClick={onClose}>Cancelar</button>
          {preview && (
            <button type="button" className={`${BUTTON} bg-[var(--accent-primary)] text-[var(--accent-on-primary)]`} disabled={saving} onClick={confirm}>
              {saving ? "Aplicando…" : "Aplicar cambios"}
            </button>
          )}
        </div>
      </div>
    </dialog>
  );
}
