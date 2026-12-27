import { useEffect, useState, type ReactNode } from "react";
import type {
  AgentRunResponse,
  BasketLine,
  CardSaving,
  CheaperPlan,
  Recommendation,
  WaitSaving,
} from "../api";
import {
  formatAmount,
  formatDateTime,
  formatDistance,
  formatEuro,
  formatMinutes,
  formatQuantity,
  formatWeekday,
  haversineDistanceMeters,
  parseDecimal,
  shoppingDay,
} from "../format";
import type { StoredOrigin } from "../storage";
import { DIETARY_DISCLAIMER, DIETARY_LABELS, keepAmounts } from "../texts";
import { AgentTracePanel } from "./AgentTracePanel";
import { chainCode, ChainLogo } from "./ChainLogo";
import { MapView } from "./LazyMap";
import { hasUnverifiedZone } from "../priceQuality";
import { isPriceStale, PriceDate } from "./PriceDate";
import { ProductAlternativesModal } from "./ProductAlternativesModal";
import { ProductImage } from "./ProductImage";
import { ShelfDialog } from "./ShelfDialog";
import { Checkout, StoreReceipt, TripProgress } from "./ShoppingTrip";
import {
  checkoutPlan, lineKey, newTrip, toggleLine, transferTrip, tripDraft, type ShoppingTrip, type TripDraft,
} from "../shoppingTrip";
import { effectiveRequest, shelfChange, shelfReports, type ShelfActions, type ShelfChange, type ShelfReport } from "../notFound";
import { isId } from "../storage";

const FOCUS =
  "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent-primary)]";
const BUTTON =
  "inline-flex min-h-11 items-center justify-center rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-card)] px-4 text-[0.9375rem] font-semibold text-[var(--ink-primary)] transition-colors hover:border-[var(--accent-primary)] disabled:cursor-not-allowed disabled:opacity-50 " +
  FOCUS;
const PRIMARY =
  "inline-flex min-h-11 items-center justify-center rounded-xl bg-[var(--accent-primary)] px-4 text-[0.9375rem] font-bold text-[var(--accent-on-primary)] transition-colors hover:bg-[var(--accent-primary-hover)] disabled:cursor-not-allowed disabled:opacity-50 " +
  FOCUS;
const CHANGE =
  "inline-flex min-h-11 items-center rounded-xl border border-[var(--accent-primary)] bg-[var(--surface-card)] px-3 text-[0.8125rem] font-semibold text-[var(--accent-primary)] transition-colors hover:bg-[var(--accent-soft)] disabled:cursor-not-allowed disabled:opacity-50 " +
  FOCUS;

/** Case- and accent-insensitive comparison base for store and brand names (B4). */
function normalizeFold(value: string): string {
  return value.trim().toLowerCase().normalize("NFD").replace(/\p{M}/gu, "");
}

/**
 * Store heading without duplicated names (B4): «1. Alimerka» when the store name just repeats
 * the chain, «1. Carrefour, Espacio León» when the name adds something the chain lacks.
 */
export function formatStoreHeading(position: number, chain: string, name: string): string {
  const cleanChain = chain.trim();
  const cleanName = name.trim();
  if (cleanName === "") return `${position}. ${cleanChain}`;
  const foldedName = normalizeFold(cleanName);
  const foldedChain = normalizeFold(cleanChain);
  if (foldedChain !== "" && foldedName.includes(foldedChain)) {
    return `${position}. ${cleanName}`;
  }
  return `${position}. ${cleanChain}, ${cleanName}`;
}

/**
 * Whether the line should repeat the brand next to the product name: never when the name
 * already contains it, insensitive to case and accents (B4).
 */
export function shouldShowBrand(productName: string, brand: string | null): boolean {
  const cleanBrand = brand?.trim() ?? "";
  if (cleanBrand === "") return false;
  return !normalizeFold(productName).includes(normalizeFold(cleanBrand));
}

/** A standalone weight or volume unit in the raw line text: the line is bought in bulk. */
const BULK_UNIT_RE = /\b(?:kgs?|kilos?|gramos?|gr|g|litros?|l|mililitros?|mls?|ml)\b/i;

/** True when the line asks for weight or volume, or was bought by a fractional amount (B13). */
function isBulkLine(text: string, quantityBought: string | number): boolean {
  if (BULK_UNIT_RE.test(text)) return true;
  const bought = parseDecimal(quantityBought);
  return Number.isFinite(bought) && bought > 0 && !Number.isInteger(bought);
}

/**
 * The bought amount in natural Spanish (B13): «2 envases» for packaged products, and just the
 * clean request text («1 kg de plátanos») for bulk lines, never «1 kg de plátanos · 1 envase».
 */
export function formatBoughtLine(
  line: Pick<BasketLine, "text" | "packs" | "quantity_bought">,
): string {
  const packs = line.packs > 0 ? line.packs : 1;
  if (packs > 1) return `${formatQuantity(packs)} envases`;
  const text = line.text.trim();
  if (isBulkLine(text, line.quantity_bought)) {
    return text !== "" ? text : formatQuantity(line.quantity_bought);
  }
  return "1 envase";
}

/**
 * «En Dia y Mercadona: 12,93 €, 1,30 € menos con 11 min más de trayecto.» Minutes that round to
 * zero are left out.
 */
export function cheaperText(plan: CheaperPlan): string {
  const stores = plan.store_names.join(" y ");
  const extra = formatMinutes(plan.extra_minutes);
  const minutes = extra === "" || extra === "0" ? "" : ` con ${extra} min más de trayecto`;
  return `En ${stores}: ${formatEuro(plan.total_cost)}, ${formatEuro(plan.savings)} menos${minutes}.`;
}

/** «Si puedes esperar al lunes 28 de diciembre, pagarías 5,79 €: 2,00 € menos.» */
export function waitText(wait: WaitSaving): string {
  return `Si puedes esperar al ${formatWeekday(wait.starts_on)}, esta lista te costaría ${formatEuro(wait.total_cost)}: ${formatEuro(wait.savings)} menos por ofertas ya anunciadas.`;
}

/** «Con Club Dia ahorrarías 1,20 €.» */
export function cardSavingText(saving: CardSaving): string {
  return `Con ${saving.program} ahorrarías ${formatEuro(saving.savings)}.`;
}

/** How a line's offer reads under its product: «Precio Club Dia», «2ª UD AL 50% DTO.». */
export function offerText(line: BasketLine): string | null {
  if (line.price_basis === "regular") return null;
  if (line.price_basis === "announced") {
    return line.offer ? `Oferta anunciada · ${line.offer}` : "Oferta anunciada";
  }
  if (!line.offer_kind) return null;
  if (line.offer_kind === "loyalty_price") return `Precio ${line.offer ?? "con tarjeta"}`;
  if (line.offer_kind === "promo_price") return "Precio de oferta";
  return line.offer ?? "Oferta";
}

/** A nuance of the line the product does not state: «No dice “finos”: es lo más parecido.» */
export function lacksText(line: BasketLine): string | null {
  return line.lacks ? `No dice «${line.lacks}»: es lo más parecido aquí` : null;
}

export interface BasketStepProps {
  recommendation: Recommendation;
  origin: StoredOrigin | null;
  calculating?: boolean;
  calcError?: string | null;
  agentRun?: AgentRunResponse | null;
  agentLoading?: boolean;
  withoutAgent?: boolean;
  onToggleWithoutAgent?: (next: boolean) => void;
  /** Sends a natural-language request derived from a Pareto alternative («Usar esta opción»). */
  onApplyAlternative?: (message: string) => void;
  /** Optional interactive controls (e.g. E9 question answers / change request). */
  agentSlot?: ReactNode;
  /** Whether this recommendation is already in the local savings history (FR-30). */
  basketSaved?: boolean;
  /** Saves this recommendation in the local savings history (FR-30). */
  onSaveBasket?: () => void;
  paidTotal?: number;
  paidItems?: number;
  onBackToHistory?: () => void;
  onComplete?: (receipts: Record<string, number>, remember: boolean, purchase: Recommendation) => void;
  draft?: TripDraft | null;
  temporary?: boolean;
  expired?: boolean;
  onTripChange?: (draft: TripDraft | null) => void;
  onResumeTrip?: () => void;
  onBack: () => void;
  onNewList: () => void;
  onApplyAnyBrand: () => void;
  /** Asks again for the cheaper plan the recommendation offers (`cheaper`). */
  onUseCheaper?: () => void;
  /** Marks a chain's card and asks for the plan again (`card_savings`). */
  onUseCard?: (chain: string) => void;
  onChangeProduct: (lineId: number, productId: number) => void;
  appliedDietaryRules?: string[];
  shelf?: ShelfActions;
}

interface EditingLine {
  reports: ShelfReport[];
  lineId: number;
  canonicalId: number;
  currentProductId: number | null;
}

export function BasketStep({
  recommendation,
  origin,
  calculating = false,
  calcError = null,
  agentRun = null,
  agentLoading = false,
  withoutAgent = false,
  onToggleWithoutAgent,
  onApplyAlternative,
  agentSlot,
  basketSaved = false,
  onSaveBasket,
  paidTotal,
  paidItems,
  onBackToHistory,
  onComplete,
  draft,
  temporary = false,
  expired = false,
  onTripChange,
  onResumeTrip,
  onBack,
  onNewList,
  onApplyAnyBrand,
  onUseCheaper,
  onUseCard,
  onChangeProduct,
  appliedDietaryRules,
  shelf,
}: BasketStepProps) {
  const [editingLine, setEditingLine] = useState<EditingLine | null>(null);
  const [change, setChange] = useState<ShelfChange | null>(null);
  const [shelfError, setShelfError] = useState<string | null>(null);
  const [now, setNow] = useState(Date.now);
  const [offline, setOffline] = useState(() => typeof navigator !== "undefined" && navigator.onLine === false);
  useEffect(() => {
    const update = () => setOffline(navigator.onLine === false);
    window.addEventListener("online", update);
    window.addEventListener("offline", update);
    return () => {
      window.removeEventListener("online", update);
      window.removeEventListener("offline", update);
    };
  }, []);
  const trip = draft?.trip.id === String(recommendation.id) ? draft.trip : null;
  const [confirmDiscard, setConfirmDiscard] = useState(false);

  function updateTrip(next: ShoppingTrip | null) {
    if (!next) return onTripChange?.(null);
    if (draft && next.id === draft.trip.id) {
      onTripChange?.({ ...draft, trip: next });
      return;
    }
    try {
      const request = shelf && effectiveRequest(shelf.request, shelf.activeChains, agentRun);
      onTripChange?.(tripDraft(next, recommendation, request));
    } catch (error) {
      setShelfError((error as Error).message);
    }
  }

  function reportButtons(reports: ShelfReport[], lineId: number) {
    if (!shelf || !isId(reports[0]?.store_id)) return null;
    return reports.map((report) => (
      <button
        key={report.product_id}
        type="button"
        disabled={calculating || agentLoading || offline}
        onClick={() => review(report, lineId)}
        className={CHANGE}
      >
        {reports.length === 1 ? "No lo encuentro" : `No encuentro ${report.product} (ref. ${report.product_id})`}
      </button>
    ));
  }

  function review(report: ShelfReport, lineId?: number) {
    if (!shelf) return;
    setEditingLine(null);
    setShelfError(null);
    try {
      setChange(shelfChange(shelf, recommendation, agentRun, report, lineId));
    } catch (error) {
      setShelfError((error as Error).message);
    }
  }

  useEffect(() => {
    const refresh = () => setNow(Date.now());
    const timer = window.setInterval(refresh, 60_000);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, []);

  useEffect(() => {
    try {
      if (
        typeof navigator !== "undefined" &&
        navigator.storage &&
        typeof navigator.storage.persist === "function"
      ) {
        navigator.storage.persist().catch(() => {});
      }
    } catch {
      // Ignore
    }
  }, []);

  const stores = [...recommendation.stores].sort((a, b) => a.position - b.position);
  const day = recommendation.shopping_date;
  const future = day && day > shoppingDay(undefined, now);
  const canShop = onComplete && onTripChange && !future && stores.length > 0;
  const completed = paidTotal !== undefined;
  const shopping = canShop && (trip?.active || expired) ? trip : null;
  const purchase = shopping ? checkoutPlan(shopping, recommendation) : recommendation;
  const plannedItems = stores.reduce((sum, store) => sum + store.lines.length, 0);
  const filters = appliedDietaryRules?.map((rule) => DIETARY_LABELS[rule] ?? rule).join(" · ");
  const plannedChains = stores.map((store) => chainCode(store.chain));
  const staleChains = [
    ...new Set(
      stores
        .filter((store) => store.lines.some((line) => isPriceStale(line.price_seen_at, now)))
        .map((store) => store.chain),
    ),
  ];
  const hasOldPrices = staleChains.length > 0 || isPriceStale(recommendation.data_as_of, now);
  const unverifiedZone = stores.some((store) =>
    store.lines.some((line) => hasUnverifiedZone(store.chain, line.price_seen_at)));
  const needsBasketDate = stores.some((store) => store.lines.some((line) => !line.price_seen_at));

  // One summary, never two (M5): the agent's confirmation when there is one, the engine's
  // explanation only when the agent did not run (or runs without it).
  const buyerSummary = agentRun?.buyer_summary?.trim() || null;
  const summaryText =
    buyerSummary !== null && !withoutAgent ? buyerSummary : recommendation.explanation;

  function lineSavings(lineId: number) {
    if (!recommendation.flex_savings) return null;
    const match = recommendation.flex_savings.lines.find((l) => l.line_id === lineId);
    return match ? match.savings : null;
  }

  const minutesText = formatMinutes(recommendation.minutes);
  const storesLabel = stores.length === 1 ? "1 tienda" : `${stores.length} tiendas`;
  const travelText =
    minutesText === "" ? storesLabel : `${storesLabel} · ${minutesText} min de trayecto`;

  // FR-17/FR-29: what this plan saves against buying everything in the cheapest single store.
  const referenceCost = parseDecimal(recommendation.reference_cost);
  const singleStoreSavings = parseDecimal(recommendation.savings);
  const showSingleStoreSavings =
    !unverifiedZone && recommendation.missing.length === 0 && referenceCost > 0 &&
    Number.isFinite(referenceCost) && Number.isFinite(singleStoreSavings) && singleStoreSavings > 0;

  return (
    <section aria-label="Tu plan de compra" className="flex min-w-0 flex-col gap-4">
      {/* Flat header: title and the big total, left aligned on mobile (A6). */}
      <header className="flex min-w-0 flex-col gap-1 border-b border-[var(--border-subtle)] pb-4 sm:flex-row sm:items-baseline sm:justify-between sm:gap-4">
        <div className="min-w-0">
          <h2 className="text-[1.375rem] font-bold tracking-tight">Tu plan de compra</h2>
          {day && <time dateTime={day} className="font-semibold">{formatWeekday(day)}</time>}
          <p className="text-[0.8125rem] text-[var(--ink-secondary)]">{travelText}</p>
        </div>
        <p className="min-w-0 text-left tabular-nums text-[var(--ink-primary)] sm:text-right">
          {(shopping || completed) && <span className="mr-2 text-sm">Plan completo</span>}
          <span className="text-[clamp(1.5rem,3.5vw,1.75rem)] font-extrabold tracking-tight">
            {formatEuro(recommendation.total_cost)}
          </span>
        </p>
      </header>

      {expired && (
        <p role="status" className="text-sm text-[var(--alert-fg)]">
          Este plan es de un día anterior. Puedes terminar de registrar los tickets o volver a la lista para recalcular.
        </p>
      )}
      {canShop && (
        shopping ? (
          <TripProgress trip={shopping} stores={stores}
            onPause={expired ? undefined : () => updateTrip({ ...shopping, active: false })} />
        ) : paidTotal !== undefined ? (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-[var(--savings-bg)] p-3.5 text-[var(--savings-fg)]">
            <p role="status" className="font-bold">Compra finalizada · {formatEuro(paidTotal)} pagados</p>
            {paidItems !== undefined && paidItems < plannedItems && (
              <p>Compra parcial · {paidItems} de {plannedItems} productos del plan.</p>
            )}
            <button type="button" className={BUTTON} onClick={() => onBackToHistory?.()}>
              Ver historial
            </button>
          </div>
        ) : draft && !trip ? (
          <div className="grid gap-2">
            <p>Ya tienes otra compra en curso en este dispositivo.</p>
            <button type="button" className={PRIMARY} onClick={onResumeTrip}>Retomar compra en tienda</button>
          </div>
        ) : (
          <button type="button" className={PRIMARY} disabled={calculating || agentLoading}
            onClick={() => updateTrip(trip ? { ...trip, active: true } : newTrip(recommendation))}>
            {trip ? "Continuar compra" : "Empezar compra"}
          </button>
        )
      )}
      {trip && temporary && (
        <p role="alert" className="text-sm text-[var(--danger-fg)]">
          Este navegador no ha podido guardar el progreso. Si recargas, puedes perder los cambios.
        </p>
      )}
      {offline && shopping && !expired && (
        <p role="status" className="text-sm text-[var(--ink-secondary)]">
          Sin conexión. Puedes marcar productos y guardar tickets. Para buscar sustitutos necesitas conexión.
        </p>
      )}
      {day && stores.length > 0 && !shopping && !completed && (
        <p className="text-sm text-[var(--ink-secondary)]">
          {future && "El total es orientativo. Los precios observados pueden cambiar. "}
          Los horarios habituales pueden variar en festivos. Confírmalos antes de salir.
        </p>
      )}

      {filters && (
        <p className="text-sm text-[var(--ink-secondary)]">
          <strong>{filters}.</strong> {DIETARY_DISCLAIMER}
        </p>
      )}

      {(hasOldPrices || unverifiedZone) && (
        <p
          role="status"
          className="rounded-xl bg-[var(--alert-bg)] px-4 py-3 text-sm text-[var(--alert-fg)]"
        >
          <strong>El total puede variar.</strong>{" "}
          {hasOldPrices && <>Hay precios{staleChains.length > 0 ? ` de ${staleChains.join(", ")}` : ""} que llevan
          más de 48 horas sin comprobar. </>}
          {unverifiedZone && <>Los precios de El Corte Inglés se recogieron sin confirmar la entrega en León. </>}
          Confírmalos en la tienda.
        </p>
      )}

      {calcError && (
        <p className="text-[0.9375rem] font-semibold text-[var(--danger-fg)]" role="alert">
          {calcError}
        </p>
      )}

      {!shopping && !expired && !completed && <>
      {/* The single summary of the plan (M5). */}
      <p className="min-w-0 max-w-prose text-[0.9375rem] leading-relaxed text-[var(--ink-secondary)]">
        {keepAmounts(summaryText)}
      </p>

      {/* Flex savings callout */}
      {recommendation.flex_savings && parseDecimal(recommendation.flex_savings.total) > 0 && (
        <div className="flex min-w-0 flex-col gap-2 rounded-xl bg-[var(--savings-bg)] p-3.5 text-[var(--savings-fg)] sm:flex-row sm:items-center sm:justify-between">
          <p className="min-w-0 text-[0.9375rem] font-semibold">
            Con cualquier marca ahorrarías {formatEuro(recommendation.flex_savings.total)}.
          </p>
          <button
            type="button"
            onClick={onApplyAnyBrand}
            disabled={calculating}
            className={`${PRIMARY} shrink-0`}
          >
            Aplicar a toda la lista
          </button>
        </div>
      )}

      {/* Savings against the cheapest single-store basket (FR-17/FR-29). */}
      {showSingleStoreSavings && (
        <div
          data-testid="single-store-savings"
          className="min-w-0 rounded-xl bg-[var(--savings-bg)] p-3.5 text-[var(--savings-fg)]"
        >
          <p className="min-w-0 text-[0.9375rem] font-semibold">
            Ahorras {formatEuro(singleStoreSavings)} frente a los {formatEuro(referenceCost)} de
            comprarlo todo en una sola tienda.
          </p>
        </div>
      )}

      {/* A cheaper plan with more minutes: the shopper chooses whether the walk is worth it. */}
      {recommendation.cheaper && onUseCheaper && (
        <div
          data-testid="cheaper-plan"
          className="flex min-w-0 flex-col gap-2 rounded-xl bg-[var(--savings-bg)] p-3.5 text-[var(--savings-fg)] sm:flex-row sm:items-center sm:justify-between"
        >
          <p className="min-w-0 text-[0.9375rem] font-semibold">
            {cheaperText(recommendation.cheaper)}
          </p>
          <button
            type="button"
            onClick={onUseCheaper}
            disabled={calculating}
            className={`${PRIMARY} shrink-0`}
          >
            Usar esta opción
          </button>
        </div>
      )}

      {/* An offer a chain has announced: what the whole list would cost from that day (FR-44). */}
      {recommendation.wait && (
        <div
          data-testid="wait-saving"
          className="grid min-w-0 gap-1 rounded-xl bg-[var(--savings-bg)] p-3.5 text-[0.9375rem] text-[var(--savings-fg)]"
        >
          <p className="font-semibold">{waitText(recommendation.wait)}</p>
          <ul className="grid gap-0.5 text-[0.8125rem]">
            {recommendation.wait.items.map((item) => (
              <li key={`${item.line_id}-${item.product_id}`}>
                {item.product_name} en {item.chain}: {formatEuro(item.price)}
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* A card the shopper has not marked that would make the list cheaper. */}
      {onUseCard &&
        (recommendation.card_savings ?? []).map((saving) => (
          <div
            key={saving.chain}
            data-testid="card-saving"
            className="flex min-w-0 flex-col gap-2 rounded-xl bg-[var(--savings-bg)] p-3.5 text-[var(--savings-fg)] sm:flex-row sm:items-center sm:justify-between"
          >
            <p className="min-w-0 text-[0.9375rem] font-semibold">{cardSavingText(saving)}</p>
            <button
              type="button"
              onClick={() => onUseCard(saving.chain)}
              disabled={calculating}
              className={`${PRIMARY} shrink-0`}
            >
              Tengo {saving.program}
            </button>
          </div>
        ))}

      {/* Local savings history (FR-30). */}
      {onSaveBasket && recommendation.stores.length > 0 && (
        <button
          type="button"
          onClick={onSaveBasket}
          disabled={basketSaved}
          data-testid="save-basket-history-btn"
          className={
            basketSaved
              ? "inline-flex min-h-11 items-center justify-center self-start rounded-xl border border-[var(--savings-fg)]/35 bg-[var(--savings-bg)] px-4 text-[0.9375rem] font-semibold text-[var(--savings-fg)]"
              : `${PRIMARY} self-start`
          }
        >
          {basketSaved ? "Guardada en tu historial" : "Guardar en tu historial"}
        </button>
      )}

      {/* Agent alternatives, follow-up controls and the decision trace */}
      {(onToggleWithoutAgent || agentRun || agentLoading) && (
        <AgentTracePanel
          agentRun={agentRun}
          loading={agentLoading}
          withoutAgent={withoutAgent}
          onToggleWithoutAgent={onToggleWithoutAgent ?? (() => {})}
          onApplyAlternative={onApplyAlternative}
        >
          {agentSlot}
        </AgentTracePanel>
      )}

      </>}
      {/* Store cards on the canvas: no card wrapping other cards. */}
      <ol className="flex min-w-0 flex-col gap-4">
        {stores.map((store) => {
          const checkoutStore = purchase.stores.find((item) => item.store_id === store.store_id);
          const distanceText = origin
            ? formatDistance(
                haversineDistanceMeters(origin, {
                  lat: store.lat,
                  lon: store.lon,
                }),
              )
            : null;

          return (
            <li key={store.store_id} className="min-w-0">
              <article className="min-w-0 overflow-hidden rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-card)]">
                {/* Store header */}
                <div className="flex min-w-0 flex-wrap items-center justify-between gap-2 border-b border-[var(--border-subtle)] p-3.5">
                  <div className="flex min-w-0 items-center gap-3">
                    <ChainLogo chain={store.chain.toLowerCase()} className="h-6 w-16 shrink-0" />
                    <div className="min-w-0">
                      <h3 className="min-w-0 text-[0.9375rem] font-bold text-[var(--ink-primary)]">
                        {formatStoreHeading(store.position, store.chain, store.name)}
                      </h3>
                      {store.address && (
                        <p className="min-w-0 text-[0.8125rem] text-[var(--ink-secondary)]">
                          {store.address}
                        </p>
                      )}
                      {(day || store.opening_status) && (
                        <p className="text-[0.8125rem] font-semibold tabular-nums">
                          {store.opening_status === "open" && store.opening_hours?.length
                            ? `Horario habitual · ${store.opening_hours.join(" y ")}`
                            : "Horario desconocido"}
                        </p>
                      )}
                    </div>
                  </div>
                  {distanceText && (
                    <span className="shrink-0 text-[0.8125rem] font-semibold tabular-nums text-[var(--ink-secondary)]">
                      {distanceText}
                    </span>
                  )}
                </div>

                {/* Store lines */}
                <ul className="min-w-0 divide-y divide-[var(--border-subtle)] p-1">
                  {store.lines.map((line) => {
                    const savings = lineSavings(line.line_id);
                    const checked = shopping?.checked.includes(lineKey(store, line)) ?? false;
                    const checkboxId = `cart-${store.store_id}-${line.line_id}`;
                    return (
                      <li
                        key={`${line.line_id}-${line.product_id}`}
                        className={`flex min-w-0 flex-wrap items-center justify-between gap-3 p-2 ${checked ? "bg-[var(--savings-bg)]" : ""}`}
                      >
                        <div className={`flex min-w-0 flex-1 items-center ${shopping ? "basis-52 gap-1.5" : "basis-36 gap-3"}`}>
                          {shopping && (
                            <label className="flex size-11 shrink-0 cursor-pointer items-center justify-center">
                              <input id={checkboxId} className="size-6 accent-[var(--accent-primary)]"
                                type="checkbox" checked={checked}
                                aria-label={`En el carro · ${line.product_name} · ${store.name || store.chain}`}
                                onChange={() => updateTrip(toggleLine(shopping, store, line))} />
                            </label>
                          )}
                          <ProductImage
                            src={line.image_url}
                            alt={line.product_name}
                            thumb={Boolean(shopping)}
                            className="h-12 w-12 shrink-0 rounded-lg"
                          />
                          <div className="min-w-0">
                            <p className={`min-w-0 text-[0.9375rem] font-semibold text-[var(--ink-primary)] ${shopping ? "[overflow-wrap:anywhere]" : "truncate"} ${checked ? "line-through" : ""}`}>
                              {shopping ? (
                                <label htmlFor={checkboxId} className="cursor-pointer">{line.product_name}</label>
                              ) : line.product_name}
                              {shouldShowBrand(line.product_name, line.brand) && (
                                <span className="font-normal text-[var(--ink-secondary)]">
                                  {" "}
                                  · {line.brand}
                                </span>
                              )}
                            </p>
                            <p className="min-w-0 text-[0.8125rem] text-[var(--ink-secondary)]">
                              {formatBoughtLine(line)}
                            </p>
                            {shopping?.partial && !checked && <p className="text-sm">Fuera de la compra</p>}
                            {filters && <p className="text-xs font-semibold">{filters}</p>}
                            {(line.price_basis === "regular" || (future && line.price_basis !== "announced")) && (
                              <p className="text-[0.8125rem] text-[var(--ink-secondary)]">
                                {line.price_basis === "regular"
                                  ? "Precio previsto sin rebaja. La oferta habrá terminado."
                                  : "Precio observado"}
                              </p>
                            )}
                            <PriceDate seenAt={line.price_seen_at} now={now} chain={store.chain} />
                            {lacksText(line) && (
                              <p className="text-[0.8125rem] text-[var(--ink-secondary)]">
                                {lacksText(line)}
                              </p>
                            )}
                            {offerText(line) && (
                              <p className="text-[0.8125rem] font-semibold text-[var(--savings-fg)]">
                                {offerText(line)}
                              </p>
                            )}
                            {!completed && !shopping && savings && parseDecimal(savings) > 0 && (
                              <p className="text-[0.8125rem] font-semibold text-[var(--savings-fg)]">
                                {formatEuro(savings)} menos con cualquier marca
                              </p>
                            )}
                          </div>
                        </div>

                        <div className="ml-auto flex min-w-0 max-w-full flex-wrap items-center justify-end gap-2 text-right [overflow-wrap:anywhere]">
                          <span className="text-[0.9375rem] font-bold tabular-nums text-[var(--ink-primary)]">
                            {formatEuro(line.cost)}
                          </span>
                          {!completed && !shopping && !expired && line.canonical_id !== null && !line.exact_only ? (
                            <button
                              type="button"
                              disabled={calculating || agentLoading}
                              onClick={() =>
                                setEditingLine({
                                  reports: shelfReports(store, line),
                                  lineId: line.line_id,
                                  canonicalId: line.canonical_id!,
                                  currentProductId: line.product_id,
                                })
                              }
                              className={CHANGE}
                            >
                              Cambiar
                            </button>
                          ) : !completed && reportButtons(shelfReports(store, line), line.line_id)}
                        </div>
                      </li>
                    );
                  })}
                </ul>

                {/* Subtotal */}
                {shopping ? (
                  checkoutStore ? <StoreReceipt store={checkoutStore} trip={shopping} update={updateTrip} /> :
                    <p className="p-3 text-sm">Sin compra en esta tienda. No hace falta ticket.</p>
                ) : (
                <div className="flex min-w-0 items-center justify-between border-t border-[var(--border-subtle)] px-3.5 py-2.5 text-[0.9375rem] font-bold text-[var(--ink-primary)]">
                  <span>Subtotal</span>
                  <span className="tabular-nums">{formatEuro(store.subtotal)}</span>
                </div>
                )}
              </article>
            </li>
          );
        })}
      </ol>

      {shelfError && <p role="alert">{shelfError}</p>}
      {!completed && shelf && shelf.reports.length > 0 && (
        <details className="rounded-xl border border-[var(--border-subtle)] p-3 text-sm">
          <summary className="cursor-pointer font-semibold">
            Productos que no encontraste ({shelf.reports.length})
          </summary>
          <ul className="divide-y divide-[var(--border-subtle)]">
            {shelf.reports.map((report) => (
              <li key={`${report.store_id}-${report.product_id}`} className="flex items-center justify-between gap-2 py-2">
                <div className="min-w-0 [overflow-wrap:anywhere]">
                  <p className="font-semibold">{report.product}</p>
                  <p>{report.store}</p>
                </div>
                <button type="button" className={CHANGE} disabled={calculating || agentLoading || offline} onClick={() => review(report)}>
                  Deshacer
                </button>
              </li>
            ))}
          </ul>
        </details>
      )}

      {/* Missing items */}
      {recommendation.missing.length > 0 && (
        <div className="min-w-0 border-t border-[var(--border-subtle)] pt-3">
          <h3 className="text-[0.9375rem] font-bold text-[var(--ink-primary)]">No incluido</h3>
          <ul className="mt-1.5 flex min-w-0 flex-col gap-1 text-[0.8125rem] text-[var(--ink-secondary)]">
            {recommendation.missing.map((missing, index) => (
              <li key={`${missing.text}-${index}`} className="min-w-0">
                <span className="font-semibold text-[var(--ink-primary)]">{missing.text}</span>
                {missing.reason === "separate_stop" && missing.stop && (
                  <span>
                    {" "}
                    Está en {missing.stop.name}, {formatAmount(missing.stop.cost)} €,{" "}
                    {formatMinutes(missing.stop.extra_minutes)} min más
                  </span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {shopping && onComplete && (
        <Checkout trip={shopping} plan={recommendation} disabled={calculating || agentLoading} update={updateTrip}
          onComplete={(receipts, remember, selected) => {
            onComplete(receipts, remember, selected);
            updateTrip(null);
            window.scrollTo({ top: 0 });
          }} />
      )}

      {trip && (
        <div className="flex flex-wrap items-center gap-2 text-sm">
          {confirmDiscard ? (
            <>
              <p className="w-full">Se perderán las marcas del carro y los importes sin finalizar.</p>
              <button type="button" className={BUTTON} onClick={() => setConfirmDiscard(false)}>Cancelar</button>
              <button type="button" className={BUTTON} onClick={() => {
                setConfirmDiscard(false);
                updateTrip(null);
              }}>Sí, descartar progreso</button>
            </>
          ) : (
            <button type="button" className="min-h-11 text-[var(--ink-secondary)] underline underline-offset-2"
              onClick={() => setConfirmDiscard(true)}>Descartar progreso</button>
          )}
        </div>
      )}

      {/* A draft re-opened on a different day does not describe a current route. */}
      {!expired && !completed && !shopping && <MapView origin={origin} stores={stores} route={recommendation.route} fitContent />}

      {recommendation.data_as_of && needsBasketDate && (
        <p className="text-center text-[0.8125rem] text-[var(--ink-secondary)]">
          Precio más antiguo del plan · {formatDateTime(recommendation.data_as_of)}
        </p>
      )}

      {/* Bottom actions */}
      <div className="grid min-w-0 grid-cols-2 gap-3">
        <button type="button" onClick={onBack} className={BUTTON}>
          Volver a la lista
        </button>
        <button type="button" onClick={onNewList} className={PRIMARY}>
          Nueva lista
        </button>
      </div>

      {editingLine && (
        <ProductAlternativesModal
          open
          canonicalId={editingLine.canonicalId}
          lineId={editingLine.lineId}
          currentProductId={editingLine.currentProductId}
          plannedChains={plannedChains}
          dietaryRules={shelf?.request.dietary_rules ?? appliedDietaryRules}
          notFoundActions={reportButtons(editingLine.reports, editingLine.lineId)}
          onSelect={onChangeProduct}
          onClose={() => setEditingLine(null)}
        />
      )}
      {change && shelf && (
        <ShelfDialog change={change} current={recommendation} apply={(selected, result) => {
          if (trip) onTripChange?.(tripDraft(transferTrip(trip, result), result, selected.request));
          shelf.apply(selected, result);
        }} onClose={() => setChange(null)} />
      )}
    </section>
  );
}
