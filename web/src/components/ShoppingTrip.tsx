import { useState } from "react";
import type { BasketStore, Recommendation } from "../api";
import { formatEuro, parseDecimal } from "../format";
import { storeLabel } from "../notFound";
import type { TripPhotoStatus } from "../tripPhotos";
import { checkoutPlan, lineKey, receiptCents, tripTotals, type ShoppingTrip } from "../shoppingTrip";

const ACTION = "min-h-11 rounded-xl border border-[var(--border-subtle)] px-3 text-sm font-semibold";

export function TripProgress({ trip, stores, photos, onPause }: {
  trip: ShoppingTrip;
  stores: BasketStore[];
  photos?: TripPhotoStatus;
  onPause?: () => void;
}) {
  const { picked, total, estimatedCents, paidCents, receipts } = tripTotals(trip, stores);
  return (
    <section aria-label="En tienda" className="grid gap-2 rounded-xl bg-[var(--accent-soft)] p-3.5">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-lg font-bold" aria-live="polite">{picked} de {total} en el carro</h3>
        {onPause && <button type="button" className={ACTION} onClick={onPause}>Ver plan</button>}
      </div>
      <progress aria-label="Productos en el carro" value={picked} max={total}
        className="h-2 w-full overflow-hidden rounded-full accent-[var(--accent-primary)]" />
      <p className="flex flex-wrap justify-between gap-1 text-sm tabular-nums">
        <span>En el carro · aprox. <strong>{formatEuro(estimatedCents / 100)}</strong></span>
        {Object.keys(receipts).length > 0 && <span>Pagado · <strong>{formatEuro(paidCents / 100)}</strong></span>}
      </p>
      <p className="text-sm text-[var(--ink-secondary)]">
        {trip.partial
          ? "Compra parcial. Solo se incluirán los productos marcados. Revisa los tickets de esas tiendas."
          : "Marca lo que llevas y apunta el total del ticket al salir de cada tienda."}
      </p>
      {photos && (
        <p role="status" className="text-sm text-[var(--ink-secondary)]">
          {photos.done
            ? `Fotos guardadas para usar sin conexión · ${photos.saved} de ${photos.total}`
            : "Guardando fotos para usar sin conexión…"}
        </p>
      )}
    </section>
  );
}

export function StoreReceipt({ store, trip, update }: {
  store: BasketStore;
  trip: ShoppingTrip;
  update: (next: ShoppingTrip) => void;
}) {
  const id = String(store.store_id);
  const amount = trip.receipts[id] ?? "";
  const remaining = store.lines.filter((line) => !trip.checked.includes(lineKey(store, line))).length;
  function change(value: string) {
    update({ ...trip, receipts: { ...trip.receipts, [id]: value } });
  }
  return (
    <div className="grid gap-2 border-t border-[var(--border-subtle)] px-3.5 py-3 text-sm">
      <div className="flex flex-wrap justify-between gap-1 font-semibold">
        <span>{remaining ? (remaining === 1 ? "Falta 1 producto" : `Faltan ${remaining} productos`) : "Todo en el carro"}</span>
        <span>Previsto · {formatEuro(store.subtotal)}</span>
      </div>
      {remaining === 0 && (
        <>
          <div className="flex flex-wrap items-end gap-2">
            <label className="grid min-w-0 flex-1 basis-36 gap-1 font-semibold">
              Total del ticket (€)
              <input
                type="text" inputMode="decimal" autoComplete="off" maxLength={10} placeholder="0,00"
                aria-label={`Total del ticket de ${storeLabel(store)}`}
                aria-invalid={amount !== "" && receiptCents(amount) === null}
                value={amount} onChange={(event) => change(event.target.value)}
                className="min-h-11 w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-card)] px-3 text-base tabular-nums"
              />
            </label>
            <button type="button" className={ACTION}
              onClick={() => change(parseDecimal(store.subtotal).toFixed(2).replace(".", ","))}>
              Coincide con lo previsto
            </button>
          </div>
          {amount !== "" && receiptCents(amount) === null && (
            <p role="alert" className="text-[var(--danger-fg)]">Escribe el importe en euros con hasta dos decimales.</p>
          )}
        </>
      )}
    </div>
  );
}

export function Checkout({ trip, plan, onComplete, disabled, update }: {
  trip: ShoppingTrip;
  plan: Recommendation;
  onComplete: (receipts: Record<string, number>, remember: boolean, purchase: Recommendation) => void;
  disabled: boolean;
  update: (next: ShoppingTrip) => void;
}) {
  const [remember, setRemember] = useState(false);
  const [error, setError] = useState(false);
  const purchase = checkoutPlan(trip, plan);
  const { receipts, ready, paidCents, picked, total } = tripTotals(trip, purchase.stores);
  const delta = paidCents - Math.round(parseDecimal(purchase.total_cost) * 100);
  return (
    <section aria-label="Revisar compra" className="grid gap-3 border-t border-[var(--border-subtle)] pt-4">
      {trip.partial && (
        <p role="status" className="text-sm">
          Compra parcial · {picked} de {plan.stores.reduce((n, store) => n + store.lines.length, 0)} productos.
          Previsto para lo marcado · {formatEuro(purchase.total_cost)}. No se calculará un ahorro.
        </p>
      )}
      {ready ? (
        <>
          <div className="flex flex-wrap items-baseline justify-between gap-1">
            <h3 className="text-lg font-bold">Total pagado</h3>
            <strong className="text-2xl tabular-nums">{formatEuro(paidCents / 100)}</strong>
          </div>
          <p>
            {delta === 0 ? "Coincide con lo previsto." :
              `${formatEuro(Math.abs(delta) / 100)} ${delta > 0 ? "más" : "menos"} de lo previsto.`}
          </p>
          {!trip.partial && plan.missing.length > 0 && (
            <p className="text-sm">Quedan productos sin cubrir. Guardaremos el gasto sin calcular un ahorro.</p>
          )}
          <label className="flex min-h-11 items-center gap-2 text-sm">
            <input type="checkbox" className="size-5 shrink-0 accent-[var(--accent-primary)]"
              checked={remember} onChange={(event) => setRemember(event.target.checked)} />
            Usar mis elecciones en futuras recomendaciones
          </label>
        </>
      ) : (
        <p className="text-sm text-[var(--ink-secondary)]">
          {picked < total ? "Marca los productos del plan para terminar." : "Falta el importe de algún ticket."}
        </p>
      )}
      {picked > 0 && (picked < total || trip.partial) && (
        <button type="button" className={ACTION} disabled={disabled} onClick={() => {
          update({ ...trip, partial: !trip.partial });
          window.scrollTo({ top: 0 });
        }}>
          {trip.partial ? "Volver a la lista completa" : "Comprar solo lo marcado"}
        </button>
      )}
      {error && <p role="alert" className="text-[var(--danger-fg)]">
        No se ha podido guardar la compra. Revisa el almacenamiento del navegador y vuelve a intentarlo.
      </p>}
      <button type="button" disabled={!ready || disabled}
        className="min-h-12 rounded-xl bg-[var(--accent-primary)] px-4 font-bold text-[var(--accent-on-primary)] disabled:opacity-50"
        onClick={() => {
          try {
            onComplete(receipts, remember, purchase);
          } catch {
            setError(true);
          }
        }}>
        Finalizar compra
      </button>
    </section>
  );
}
