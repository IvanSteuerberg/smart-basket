import { formatDateTime } from "../format";
import { hasUnverifiedZone } from "../priceQuality";

const PRICE_MAX_AGE_MS = 48 * 60 * 60 * 1000;

/** Reassess saved plans against the time they are opened, including across clock changes. */
export function isPriceStale(seenAt?: string | null, now = Date.now()): boolean {
  return !!seenAt && now - Date.parse(seenAt) > PRICE_MAX_AGE_MS;
}

export function PriceDate({ seenAt, now, chain }: { seenAt?: string | null; now?: number; chain?: string }) {
  const warning = hasUnverifiedZone(chain, seenAt) && (
    <span className="block font-semibold text-[var(--alert-fg)]">Zona de León sin confirmar</span>
  );
  if (!seenAt || !Number.isFinite(Date.parse(seenAt))) return warning || null;
  const stale = isPriceStale(seenAt, now);
  return (
    <span
      className={`block text-[0.8125rem] tabular-nums ${
        stale ? "font-semibold text-[var(--alert-fg)]" : "text-[var(--ink-secondary)]"
      }`}
    >
      {stale ? "Sin actualizar · " : "Comprobado el "}
      <time dateTime={seenAt}>{formatDateTime(seenAt)}</time>
      {warning}
    </span>
  );
}
