import { formatDateTime } from "../format";
import { hasUnverifiedZone } from "../priceQuality";

const PRICE_MAX_AGE_MS = 48 * 60 * 60 * 1000;

/** Reassess saved plans against the time they are opened, including across clock changes. */
export function isPriceStale(seenAt?: string | null, now = Date.now()): boolean {
  return !!seenAt && now - Date.parse(seenAt) > PRICE_MAX_AGE_MS;
}

export function PriceDate({ seenAt, now, chain }: { seenAt?: string | null; now?: number; chain?: string }) {
  if (!seenAt || !Number.isFinite(Date.parse(seenAt))) return null;
  if (hasUnverifiedZone(chain, seenAt)) {
    return (
      <span className="block text-[0.8125rem] tabular-nums text-[var(--ink-secondary)]">
        Precio de referencia · <time dateTime={seenAt}>{formatDateTime(seenAt).split(" ")[0]}</time>
      </span>
    );
  }
  const stale = isPriceStale(seenAt, now);
  return (
    <span
      className={`block text-[0.8125rem] tabular-nums ${
        stale ? "font-semibold text-[var(--alert-fg)]" : "text-[var(--ink-secondary)]"
      }`}
    >
      {stale ? "Sin actualizar · " : "Comprobado el "}
      <time dateTime={seenAt}>{formatDateTime(seenAt)}</time>
    </span>
  );
}
