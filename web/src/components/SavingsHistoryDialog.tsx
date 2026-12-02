import { useEffect, useId, useRef, useState, type Ref } from "react";
import { formatDateTime, formatEuro } from "../format";
import { summarizeSavingsHistory, type AcceptedBasket } from "../savingsHistory";
import { useModalDialog } from "./SavedListsDialog";

const BUTTON =
  "inline-flex min-h-11 items-center justify-center rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-card)] px-4 text-[0.9375rem] font-semibold text-[var(--ink-primary)] transition-colors hover:border-[var(--accent-primary)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent-primary)]";
const DANGER =
  "inline-flex min-h-11 items-center justify-center rounded-xl border border-[var(--danger-fg)] bg-[var(--surface-card)] px-4 text-[0.9375rem] font-semibold text-[var(--danger-fg)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--danger-fg)]";

export const SAVINGS_HISTORY_TITLE = "Historial de ahorro";
export const SAVINGS_HISTORY_EMPTY =
  "Todavía no has guardado ninguna compra. Calcula una cesta y pulsa «Guardar en tu historial» para seguir tu ahorro acumulado.";

/** The chains of a basket without repeating one that appears in two stores. */
function chainNames(basket: AcceptedBasket): string {
  const names = basket.stores
    .map((store) => store.chain.trim() || store.name.trim())
    .filter((name) => name !== "");
  const unique = [...new Set(names)];
  return unique.length > 0 ? unique.join(" · ") : "Sin tiendas";
}

function Kpi({
  label,
  value,
  testId,
  highlight = false,
}: {
  label: string;
  value: string;
  testId: string;
  highlight?: boolean;
}) {
  return (
    <div
      data-testid={testId}
      className={`min-w-0 rounded-xl border border-[var(--border-subtle)] p-3 ${
        highlight
          ? "bg-[var(--savings-bg)] text-[var(--savings-fg)]"
          : "bg-[var(--surface-canvas)] text-[var(--ink-primary)]"
      }`}
    >
      <p className="text-[0.75rem] font-semibold">{label}</p>
      <p className="mt-1 text-[1.125rem] font-extrabold tabular-nums">{value}</p>
    </div>
  );
}

export interface ClearHistoryActionsProps {
  confirming: boolean;
  onAsk(): void;
  onConfirm(): void;
  onCancel(): void;
  askRef?: Ref<HTMLButtonElement>;
  cancelRef?: Ref<HTMLButtonElement>;
}

/** Two-step clear control: «Vaciar historial» asks, then «Confirmar vaciado» or «Cancelar». */
export function ClearHistoryActions({
  confirming,
  onAsk,
  onConfirm,
  onCancel,
  askRef,
  cancelRef,
}: ClearHistoryActionsProps) {
  if (!confirming) {
    return (
      <button
        ref={askRef}
        type="button"
        onClick={onAsk}
        data-testid="savings-history-clear"
        className={`${DANGER} px-3 text-[0.8125rem]`}
      >
        Vaciar historial
      </button>
    );
  }

  return (
    <div className="flex flex-wrap items-center gap-2">
      <button
        type="button"
        onClick={onConfirm}
        data-testid="savings-history-clear-confirm"
        className={`${DANGER} px-3 text-[0.8125rem]`}
      >
        Confirmar vaciado
      </button>
      <button
        ref={cancelRef}
        type="button"
        onClick={onCancel}
        data-testid="savings-history-clear-cancel"
        className={`${BUTTON} px-3 text-[0.8125rem]`}
      >
        Cancelar
      </button>
    </div>
  );
}

export interface SavingsHistoryDialogProps {
  open: boolean;
  onClose: () => void;
  baskets: AcceptedBasket[];
  onRemove: (recommendationId: string) => void;
  onClear: () => void;
}

/** Native modal dialog with the accepted baskets and the savings accumulated in this browser. */
export function SavingsHistoryDialog({
  open,
  onClose,
  baskets,
  onRemove,
  onClear,
}: SavingsHistoryDialogProps) {
  const dialog = useModalDialog(open, onClose);
  const titleId = useId();
  const [confirmingClear, setConfirmingClear] = useState(false);
  useEffect(() => {
    if (!open || baskets.length === 0) setConfirmingClear(false);
  }, [open, baskets.length]);
  const askRef = useRef<HTMLButtonElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const wasConfirming = useRef(false);
  const cancelled = useRef(false);
  // Move focus only on real transitions: to the safe «Cancelar» when asking, and back
  // to «Vaciar historial» when the user backs out. Never on mount nor after confirming.
  useEffect(() => {
    const was = wasConfirming.current;
    wasConfirming.current = confirmingClear;
    if (confirmingClear && !was) {
      cancelRef.current?.focus();
    } else if (!confirmingClear && was && cancelled.current) {
      cancelled.current = false;
      askRef.current?.focus();
    }
  }, [confirmingClear]);
  const summary = summarizeSavingsHistory(baskets);
  const newestFirst = [...baskets].sort((a, b) => b.accepted_at.localeCompare(a.accepted_at));

  return (
    <dialog
      ref={dialog.ref}
      aria-labelledby={titleId}
      data-testid="savings-history-dialog"
      onCancel={dialog.onCancel}
      onClose={dialog.onClose}
      onClick={dialog.onClick}
      className="m-auto max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-lg overflow-y-auto rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-card)] p-0 text-[var(--ink-primary)] backdrop:bg-black/55"
    >
      <div className="flex flex-col gap-5 p-5">
        <div className="flex items-center justify-between gap-3">
          <h2 id={titleId} className="text-[1.375rem] font-bold tracking-tight">
            {SAVINGS_HISTORY_TITLE}
          </h2>
          <button type="button" onClick={onClose} autoFocus className={BUTTON}>
            Cerrar
          </button>
        </div>

        {baskets.length === 0 ? (
          <p className="text-[0.9375rem] leading-relaxed text-[var(--ink-secondary)]">
            {SAVINGS_HISTORY_EMPTY}
          </p>
        ) : (
          <>
            <div className="grid min-w-0 grid-cols-1 gap-2 min-[420px]:grid-cols-3">
              <Kpi
                label="Ahorro acumulado"
                value={formatEuro(summary.totalSaved)}
                testId="savings-kpi-total-saved"
                highlight
              />
              <Kpi
                label="Gasto acumulado"
                value={formatEuro(summary.totalSpent)}
                testId="savings-kpi-total-spent"
              />
              <Kpi
                label="Compras guardadas"
                value={String(summary.count)}
                testId="savings-kpi-count"
              />
            </div>

            <section className="flex flex-col gap-2 border-t border-[var(--border-subtle)] pt-4">
              <h3 className="text-[0.9375rem] font-bold">Gasto por cadena</h3>
              <ul className="flex flex-col divide-y divide-[var(--border-subtle)]">
                {summary.byChain.map((chain) => (
                  <li
                    key={chain.chain}
                    className="flex min-w-0 items-baseline justify-between gap-3 py-2 text-[0.9375rem]"
                  >
                    <span className="min-w-0 truncate font-semibold">{chain.chain}</span>
                    <span className="shrink-0 tabular-nums text-[var(--ink-secondary)]">
                      {formatEuro(chain.spent)}
                    </span>
                  </li>
                ))}
              </ul>
            </section>

            <section className="flex flex-col gap-2 border-t border-[var(--border-subtle)] pt-4">
              <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
                <h3 className="text-[0.9375rem] font-bold">Compras guardadas</h3>
                <ClearHistoryActions
                  confirming={confirmingClear}
                  onAsk={() => setConfirmingClear(true)}
                  onConfirm={() => {
                    cancelled.current = false;
                    setConfirmingClear(false);
                    onClear();
                  }}
                  onCancel={() => {
                    cancelled.current = true;
                    setConfirmingClear(false);
                  }}
                  askRef={askRef}
                  cancelRef={cancelRef}
                />
              </div>
              <ol className="flex flex-col divide-y divide-[var(--border-subtle)]">
                {newestFirst.map((basket) => (
                  <li
                    key={basket.recommendation_id}
                    data-testid={`savings-history-item-${basket.recommendation_id}`}
                    className="flex min-w-0 flex-col gap-1.5 py-3 first:pt-1 last:pb-0"
                  >
                    <div className="flex min-w-0 items-baseline justify-between gap-3">
                      <p className="min-w-0 truncate text-[0.9375rem] font-semibold">
                        {chainNames(basket)}
                      </p>
                      <button
                        type="button"
                        onClick={() => onRemove(basket.recommendation_id)}
                        aria-label={`Eliminar la compra del ${formatDateTime(basket.accepted_at)}`}
                        className={`${BUTTON} shrink-0 px-3 text-[0.8125rem]`}
                      >
                        Eliminar
                      </button>
                    </div>
                    <p className="min-w-0 text-[0.8125rem] tabular-nums text-[var(--ink-secondary)]">
                      {formatDateTime(basket.accepted_at)} · {formatEuro(basket.total_cost)} · Ahorro{" "}
                      {formatEuro(basket.savings)}
                    </p>
                  </li>
                ))}
              </ol>
            </section>
          </>
        )}
      </div>
    </dialog>
  );
}
