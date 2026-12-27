import { useEffect, useId, useRef, useState, type Ref } from "react";
import { formatDateTime, formatEuro } from "../format";
import {
  hasComparableReference,
  summarizeSavingsHistory,
  type AcceptedBasket,
  type SavingsHistorySummary,
} from "../savingsHistory";
import { receiptCents } from "../shoppingTrip";
import { previousAmount } from "../repeatPurchase";
import { PurchaseThumbnail } from "./ProductImage";
import { useModalDialog } from "./SavedListsDialog";

const BUTTON =
  "inline-flex min-h-11 items-center justify-center rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-card)] px-4 text-[0.9375rem] font-semibold text-[var(--ink-primary)] transition-colors hover:border-[var(--accent-primary)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent-primary)]";
const DANGER =
  "inline-flex min-h-11 items-center justify-center rounded-xl border border-[var(--danger-fg)] bg-[var(--surface-card)] px-4 text-[0.9375rem] font-semibold text-[var(--danger-fg)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--danger-fg)]";

export const SAVINGS_HISTORY_TITLE = "Historial de ahorro";
export const SAVINGS_HISTORY_EMPTY =
  "Todavía no has guardado ninguna compra. Guarda un plan o anota los tickets al terminar la compra.";

/** The chains of a basket without repeating one that appears in two stores. */
function chainNames(basket: AcceptedBasket): string {
  const names = basket.stores
    .map((store) => store.chain.trim() || store.name.trim())
    .filter((name) => name !== "");
  const unique = [...new Set(names)];
  return unique.length > 0 ? unique.join(" · ") : "Sin tiendas";
}

function ChainTotals({ entries }: { entries: { chain: string; spent: number }[] }) {
  return (
    <ul className="divide-y divide-[var(--border-subtle)]">
      {entries.map(({ chain, spent }) => (
        <li key={chain} className="flex items-baseline justify-between gap-3 py-1 text-sm">
          <span className="truncate">{chain}</span>
          <span className="shrink-0 tabular-nums">{formatEuro(spent)}</span>
        </li>
      ))}
    </ul>
  );
}

function PlannedCategories({
  breakdown,
  withReceipts = false,
}: {
  breakdown: SavingsHistorySummary["byCategory"];
  withReceipts?: boolean;
}) {
  const { entries, unitemizedCents, unitemizedCount } = breakdown;
  return (
    <details className="min-w-0 text-sm">
      <summary className="min-h-11 cursor-pointer py-3 font-semibold">
        Previsto por categoría
      </summary>
      {withReceipts && (
        <p className="mb-2 text-[var(--ink-secondary)]">
          Estos importes proceden del plan. Los tickets solo indican el total pagado en cada tienda.
        </p>
      )}
      <ul className="divide-y divide-[var(--border-subtle)]">
        {entries.map(({ name, cents }) => (
          <li key={JSON.stringify(name)} className="flex items-baseline justify-between gap-3 py-1">
            <span className="min-w-0 [overflow-wrap:anywhere]">{name ?? "Categoría desconocida"}</span>
            <span className="shrink-0 tabular-nums">{formatEuro(cents / 100)}</span>
          </li>
        ))}
        {unitemizedCount > 0 && (
          <li className="flex items-baseline justify-between gap-3 py-1">
            <span>Sin desglose ({unitemizedCount} {unitemizedCount === 1 ? "plan" : "planes"})</span>
            <span className="shrink-0 tabular-nums">{formatEuro(unitemizedCents / 100)}</span>
          </li>
        )}
      </ul>
      {unitemizedCount > 0 && (
        <p className="mt-1 text-[var(--ink-secondary)]">
          Los planes antiguos pueden carecer de datos por categoría.
        </p>
      )}
    </details>
  );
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
      <p className="mt-1 text-[1.125rem] font-extrabold tabular-nums [overflow-wrap:anywhere]">{value}</p>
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
  onCorrectReceipts?: (basket: AcceptedBasket, centsByStore: number[]) => void;
  onRepeat?: (basket: AcceptedBasket) => void;
  hasDraft?: boolean;
  hasTrip?: boolean;
  busy?: boolean;
}

export function ReceiptEditor({
  basket,
  onConfirm,
  onCancel,
}: {
  basket: AcceptedBasket;
  onConfirm: (cents: number[]) => void;
  onCancel: () => void;
}) {
  const [values, setValues] = useState(() =>
    basket.stores.map((store) => store.paid?.toFixed(2).replace(".", ",") ?? ""),
  );
  const [failed, setFailed] = useState(false);
  const amounts = values.map(receiptCents);
  const errorId = useId();
  const valid = amounts.every((value) => value !== null);
  return (
    <form
      className="mt-2 grid min-w-0 gap-3"
      aria-label="Corregir tickets"
      onSubmit={(event) => {
        event.preventDefault();
        if (!valid) return;
        try {
          onConfirm(amounts);
        } catch {
          setFailed(true);
        }
      }}
    >
      {basket.stores.map((store, index) => (
        <label key={index} className="grid min-w-0 gap-1 font-semibold">
          Ticket de {store.name || store.chain} (€)
          <input
            type="text"
            inputMode="decimal"
            autoFocus={index === 0}
            className="min-h-11 w-full min-w-0 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-card)] px-3 text-base tabular-nums"
            aria-invalid={amounts[index] === null}
            aria-describedby={amounts[index] === null ? errorId : undefined}
            value={values[index]}
            onChange={(event) => {
              const next = [...values];
              next[index] = event.target.value;
              setValues(next);
              setFailed(false);
            }}
          />
        </label>
      ))}
      {valid ? (
        <p aria-live="polite">
          Nuevo total {formatEuro(amounts.reduce((sum, value) => sum + value, 0) / 100)}
        </p>
      ) : (
        <p id={errorId} role="alert" className="text-[var(--danger-fg)]">
          Escribe un importe por tienda entre 0 y 9999999,99 €, con dos decimales como máximo.
        </p>
      )}
      {failed && (
        <p role="alert" className="text-[var(--danger-fg)]">
          No se han podido guardar los cambios. Revisa el almacenamiento del navegador o recarga el historial.
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <button type="submit" className={`${BUTTON} disabled:opacity-50`} disabled={!valid}>
          Confirmar cambios
        </button>
        <button type="button" className={BUTTON} onClick={onCancel}>Cancelar</button>
      </div>
    </form>
  );
}

/** Native modal dialog with the accepted baskets and the savings accumulated in this browser. */
export function SavingsHistoryDialog({
  open,
  onClose,
  baskets,
  onRemove,
  onClear,
  onCorrectReceipts,
  onRepeat,
  hasDraft,
  hasTrip,
  busy,
}: SavingsHistoryDialogProps) {
  const dialog = useModalDialog(open, onClose);
  const titleId = useId();
  const [confirmingClear, setConfirmingClear] = useState(false);
  const [editing, setEditing] = useState<AcceptedBasket | null>(null);
  const [repeating, setRepeating] = useState<AcceptedBasket | null>(null);
  const cancelRepeat = useRef<HTMLButtonElement>(null);
  const repeatTrigger = useRef<HTMLButtonElement | null>(null);
  useEffect(() => {
    if (repeating && (!open || hasTrip || !baskets.includes(repeating))) {
      setRepeating(null);
    } else if (repeating) {
      cancelRepeat.current?.focus();
    } else if (repeatTrigger.current) {
      if (open) repeatTrigger.current.focus();
      repeatTrigger.current = null;
    }
  }, [open, hasTrip, repeating, baskets]);
  const [updated, setUpdated] = useState<string | null>(null);
  const [deleteFailure, setDeleteFailure] = useState<{ id?: string } | null>(null);
  const editTrigger = useRef<HTMLButtonElement | null>(null);
  useEffect(() => {
    // A deletion from another tab also removes the editor's cancel button.
    if (editing && !baskets.some((item) => item.recommendation_id === editing.recommendation_id)) {
      setEditing(null);
    }
  }, [editing, baskets]);
  useEffect(() => {
    if (!open || baskets.length === 0) {
      setConfirmingClear(false);
      setEditing(null);
      setUpdated(null);
      setDeleteFailure(null);
      editTrigger.current = null;
    }
  }, [open, baskets.length]);
  useEffect(() => {
    if (!editing && editTrigger.current) {
      editTrigger.current.focus();
      editTrigger.current = null;
    }
  }, [editing]);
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
  const { receipts } = summary;
  const newestFirst = [...baskets].sort((a, b) =>
    (b.completed_at ?? b.accepted_at).localeCompare(a.completed_at ?? a.accepted_at),
  );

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
            {receipts.count > 0 && (
              <section className="grid gap-2">
                <h3 className="text-[0.9375rem] font-bold">Compras con ticket ({receipts.count})</h3>
                <div className="grid grid-cols-2 gap-2">
                  <Kpi label="Total pagado" value={formatEuro(receipts.paid)} testId="savings-kpi-paid" />
                  <Kpi label="Total previsto" value={formatEuro(receipts.budget)} testId="savings-kpi-budget" />
                </div>
                <h4 className="mt-1 text-sm font-semibold">Pagado por cadena</h4>
                <ChainTotals entries={receipts.byChain} />
                <PlannedCategories breakdown={receipts.byCategory} withReceipts />
              </section>
            )}

            {summary.count > 0 && (
              <section className="grid gap-2">
                <h3 className="text-[0.9375rem] font-bold">Planes sin ticket</h3>
                <div className="grid min-w-0 grid-cols-1 gap-2 min-[420px]:grid-cols-3">
                  <Kpi
                    label="Ahorro estimado"
                    value={formatEuro(summary.totalSaved)}
                    testId="savings-kpi-total-saved"
                    highlight
                  />
                  <Kpi
                    label="Gasto previsto"
                    value={formatEuro(summary.totalSpent)}
                    testId="savings-kpi-total-spent"
                  />
                  <Kpi label="Planes" value={String(summary.count)} testId="savings-kpi-count" />
                </div>
                <h4 className="mt-1 text-sm font-semibold">Gasto por cadena según el plan</h4>
                <ChainTotals entries={summary.byChain} />
                <PlannedCategories breakdown={summary.byCategory} />
              </section>
            )}

            <section className="flex flex-col gap-2 border-t border-[var(--border-subtle)] pt-4">
              <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
                <h3 className="text-[0.9375rem] font-bold">Compras guardadas</h3>
                {!editing && !repeating && <ClearHistoryActions
                  confirming={confirmingClear}
                  onAsk={() => {
                    setDeleteFailure(null);
                    setConfirmingClear(true);
                  }}
                  onConfirm={() => {
                    cancelled.current = false;
                    setConfirmingClear(false);
                    try {
                      onClear();
                    } catch {
                      setDeleteFailure({});
                    }
                  }}
                  onCancel={() => {
                    cancelled.current = true;
                    setConfirmingClear(false);
                  }}
                  askRef={askRef}
                  cancelRef={cancelRef}
                />}
              </div>
              {deleteFailure && deleteFailure.id === undefined && (
                <p role="alert" className="text-sm text-[var(--danger-fg)]">
                  No se ha podido vaciar el historial. Revisa el almacenamiento del navegador.
                </p>
              )}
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
                        onClick={() => {
                          setDeleteFailure(null);
                          try {
                            onRemove(basket.recommendation_id);
                          } catch {
                            setDeleteFailure({ id: basket.recommendation_id });
                          }
                        }}
                        disabled={editing !== null || confirmingClear || !!repeating}
                        aria-label={`Eliminar la compra del ${formatDateTime(basket.completed_at ?? basket.accepted_at)}`}
                        className={`${BUTTON} shrink-0 px-3 text-[0.8125rem]`}
                      >
                        Eliminar
                      </button>
                    </div>
                    {deleteFailure?.id === basket.recommendation_id && (
                      <p role="alert" className="text-sm text-[var(--danger-fg)]">
                        No se ha podido eliminar la compra. Revisa el almacenamiento del navegador.
                      </p>
                    )}
                    <p className="min-w-0 text-[0.8125rem] tabular-nums text-[var(--ink-secondary)]">
                      {formatDateTime(basket.completed_at ?? basket.accepted_at)} ·{" "}
                      {basket.paid_total === undefined ? "Sin ticket" : "Compra finalizada"}
                      {basket.planned_items !== undefined &&
                        ` · Compra parcial · ${basket.items_count} de ${basket.planned_items} productos`}
                    </p>
                    {basket.paid_total === undefined ? (
                      <p className="text-sm tabular-nums">
                        Previsto {formatEuro(basket.total_cost)} ·{" "}
                        {hasComparableReference(basket)
                          ? `Ahorro estimado ${formatEuro(basket.savings)}`
                          : "Sin referencia para comparar"}
                      </p>
                    ) : (
                      <div className="grid gap-1 text-sm tabular-nums [overflow-wrap:anywhere]">
                        <p>
                          <strong>Pagado {formatEuro(basket.paid_total)}</strong> · Previsto {formatEuro(basket.total_cost)}
                        </p>
                        {basket.stores.map((store, index) => (
                          <p key={index} className="text-[var(--ink-secondary)]">
                            {store.name || store.chain} · Ticket {formatEuro(store.paid)} · Previsto {formatEuro(store.subtotal)}
                          </p>
                        ))}
                        {hasComparableReference(basket) && basket.paid_reference_difference !== undefined && (
                          <p>
                            Referencia estimada {formatEuro(basket.reference_cost)} ·{" "}
                            {basket.paid_reference_difference === 0
                              ? "Has pagado lo mismo"
                              : `Has pagado ${formatEuro(Math.abs(basket.paid_reference_difference))} ${basket.paid_reference_difference > 0 ? "menos" : "más"}`}
                          </p>
                        )}
                        {onRepeat && basket.repeat_items && (
                          <>
                            <details>
                              <summary className="min-h-11 cursor-pointer py-3 font-semibold text-[var(--accent-primary)]">
                                Ver lista para repetir
                              </summary>
                              <table className="mb-2 w-full table-fixed text-left">
                                <thead className="text-[var(--ink-secondary)]">
                                  <tr>
                                    <th scope="col">Línea original</th>
                                    <th scope="col" className="w-24 text-right">Cantidad</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {basket.repeat_items.map((item, index) => {
                                    const pack = basket.repeat_packs?.[index];
                                    return (
                                      <tr key={index} className="border-t border-[var(--border-subtle)] align-top">
                                        <td className="py-2">
                                          <div className="flex items-start gap-2">
                                            {(pack?.image_url || pack?.second_image_url) && (
                                              <PurchaseThumbnail src={pack.image_url} second={pack.second_image_url} alt="" thumb
                                                className="h-10 w-10 shrink-0 rounded-lg" />
                                            )}
                                            <span className="min-w-0 [overflow-wrap:anywhere]">{item.text}</span>
                                          </div>
                                          {pack && <p className="mt-1 text-xs text-[var(--ink-secondary)]">
                                            Compra anterior · {previousAmount(pack)}
                                          </p>}
                                        </td>
                                        <td className="py-2 text-right">{item.quantity.replace(".", ",")} {item.unit}</td>
                                      </tr>
                                    );
                                  })}
                                </tbody>
                              </table>
                            </details>
                            <button
                              className={`${BUTTON} justify-self-start disabled:opacity-50`}
                              type="button"
                              disabled={busy || hasTrip || !!editing || confirmingClear || !!repeating}
                              onClick={(event) => {
                                if (!hasDraft) return onRepeat(basket);
                                repeatTrigger.current = event.currentTarget;
                                setRepeating(basket);
                              }}
                            >
                              Repetir lo comprado
                            </button>
                            {hasTrip ? (
                              <p>Termina o descarta la compra en curso antes de repetir otra.</p>
                            ) : (
                              <p className="text-[var(--ink-secondary)]">
                                Se copiarán las cantidades pedidas de lo comprado. Al calcular se usarán los precios actuales.
                              </p>
                            )}
                            {repeating === basket && !hasTrip && (
                              <div className="grid gap-2" role="group" aria-label="Sustituir la lista actual">
                                <p>¿Sustituir la lista actual y el texto pendiente por lo comprado?</p>
                                <div className="flex flex-wrap gap-2">
                                  <button type="button" className={BUTTON} ref={cancelRepeat}
                                    onClick={() => setRepeating(null)}>Cancelar</button>
                                  <button type="button" className={BUTTON} disabled={busy}
                                    onClick={() => onRepeat(basket)}>Sustituir lista</button>
                                </div>
                              </div>
                            )}
                          </>
                        )}
                        {onCorrectReceipts && (
                          <>
                            <button
                              className={`${BUTTON} justify-self-start disabled:opacity-50`}
                              type="button"
                              disabled={editing !== null || confirmingClear || !!repeating}
                              onClick={(event) => {
                                editTrigger.current = event.currentTarget;
                                setDeleteFailure(null);
                                setUpdated(null);
                                setEditing(basket);
                              }}
                            >
                              Corregir tickets
                            </button>
                            {editing?.recommendation_id === basket.recommendation_id && (
                              <ReceiptEditor
                                basket={editing}
                                onCancel={() => setEditing(null)}
                                onConfirm={(amounts) => {
                                  onCorrectReceipts(editing, amounts);
                                  setUpdated(editing.recommendation_id);
                                  setEditing(null);
                                }}
                              />
                            )}
                            {updated === basket.recommendation_id && (
                              <p role="status">Tickets actualizados.</p>
                            )}
                          </>
                        )}
                      </div>
                    )}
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
