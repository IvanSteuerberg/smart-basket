import { useEffect, useState } from "react";
import { getPriceAlerts, type PriceAlert } from "../api";
import {
  buyNowText,
  dropPercent,
  formatEuro,
  lowestText,
  offerEndText,
  upcomingText,
} from "../format";
import { STALE_MS } from "../requestCache";
import { productHash } from "../router";
import type { AlertSubjects } from "../usual";
import { hasUnverifiedZone } from "../priceQuality";
import { isPriceStale, PriceDate } from "./PriceDate";
import { ProductImage } from "./ProductImage";

/** The few that fit in a glance; the server sends them best first. */
export const MAX_SHOWN = 5;

const FOCUS =
  "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent-primary)]";

// The last answer, so that coming back to the home paints it at once. A tab may stay open for
// days, and an offer that ended yesterday is no news.
let last: { key: string; alerts: PriceAlert[]; at: number } | null = null;

function lastAnswer(key: string): PriceAlert[] | null {
  return last?.key === key && Date.now() - last.at < STALE_MS ? last.alerts : null;
}

export interface PriceAlertsProps {
  subjects: AlertSubjects;
  /** Chains the shopper buys in; null means all of them. */
  chains: string[] | null;
}

/** «Ha bajado lo que sueles comprar» (FR-43). Shows nothing until there is something to tell. */
export function PriceAlerts({ subjects, chains }: PriceAlertsProps) {
  const key = JSON.stringify([subjects, chains]);
  const [alerts, setAlerts] = useState<PriceAlert[]>(() => lastAnswer(key) ?? []);

  useEffect(() => {
    const stored = lastAnswer(key);
    if (stored !== null) {
      setAlerts(stored);
      return;
    }
    const [asked, only] = JSON.parse(key) as [AlertSubjects, string[] | null];
    if (asked.products.length === 0 && asked.canonicals.length === 0) {
      setAlerts([]);
      return;
    }
    const controller = new AbortController();
    getPriceAlerts({ ...asked, chains: only }, controller.signal)
      .then((response) => {
        if (controller.signal.aborted) return;
        last = { key, alerts: response.items, at: Date.now() };
        setAlerts(response.items);
      })
      // The home works the same without alerts.
      .catch(() => undefined);
    return () => controller.abort();
  }, [key]);

  return <AlertList alerts={alerts} />;
}

export function AlertList({ alerts, today }: { alerts: PriceAlert[]; today?: Date }) {
  const now = today?.getTime() ?? Date.now();
  const shown = alerts
    .filter((alert) => !isPriceStale(alert.price_seen_at, now) &&
      !hasUnverifiedZone(alert.chain, alert.price_seen_at))
    .slice(0, MAX_SHOWN);
  if (shown.length === 0) return null;
  const title = shown.some((alert) => alert.kind === "drop")
    ? "Ha bajado lo que sueles comprar"
    : shown.some((alert) => alert.kind === "upcoming")
      ? "Va a bajar lo que sueles comprar"
      : "Se acaba la oferta de lo que sueles comprar";
  return (
    <section
      className="border-t border-[var(--border-subtle)] py-8"
      aria-labelledby="home-alerts"
      data-testid="price-alerts"
    >
      <h2 id="home-alerts" className="text-[1.375rem] font-bold tracking-tight">
        {title}
      </h2>
      <ul className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {shown.map((alert) => (
          <li key={alert.product_id} className="min-w-0">
            <AlertCard alert={alert} today={today} />
          </li>
        ))}
      </ul>
      <p className="mt-3 text-[0.8125rem] text-[var(--ink-secondary)]">
        Sale de tus listas y planes, que se guardan solo en este navegador.
      </p>
    </section>
  );
}

function AlertCard({ alert, today }: { alert: PriceAlert; today?: Date }) {
  const { drop, upcoming } = alert.signal;
  const coming = alert.kind === "upcoming" ? upcoming : null;
  const now = coming?.price ?? alert.price;
  const before = coming ? alert.price : (drop?.previous_price ?? null);
  const note = coming
    ? upcomingText(coming)
    : (buyNowText(alert.signal, today) ??
      offerEndText(alert.signal.offer_ends_on, today) ??
      lowestText(alert.signal.lowest_since));
  const percent = before === null ? null : dropPercent(before, now);
  return (
    <a
      href={productHash(alert.product_id)}
      className={`flex h-full min-w-0 items-center gap-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-card)] p-3 transition-colors hover:border-[var(--accent-primary)] ${FOCUS}`}
    >
      <ProductImage src={alert.image_url} alt="" thumb className="w-14 shrink-0 rounded-lg" />
      <span className="flex min-w-0 flex-1 flex-col gap-0.5">
        <span className="line-clamp-2 text-[0.9375rem] font-semibold">{alert.name}</span>
        <span className="flex flex-wrap items-baseline gap-x-2 tabular-nums">
          <strong className="text-[1.0625rem]">{formatEuro(now)}</strong>
          {before !== null && (
            <s className="text-[0.8125rem] text-[var(--ink-secondary)]">
              <span className="sr-only">antes </span>
              {formatEuro(before)}
            </s>
          )}
          {percent !== null && (
            <span className="rounded-md bg-[var(--savings-bg)] px-1.5 text-[0.8125rem] font-semibold text-[var(--savings-fg)]">
              −{percent} %
            </span>
          )}
        </span>
        <span className="text-[0.8125rem] text-[var(--ink-secondary)]">
          {alert.chain}
          {note && ` · ${note}`}
        </span>
        <PriceDate seenAt={alert.price_seen_at} now={today?.getTime()} />
      </span>
    </a>
  );
}
