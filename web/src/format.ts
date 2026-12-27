// Spanish formatting of the values the API returns.

import type { BaseUnit, BasketLine, Decimal, OfferEnds } from "./api";

/** Nullable values come straight from the API; none of the helpers below ever throws on them. */
type MaybeDecimal = Decimal | null | undefined;

export function parseDecimal(value: MaybeDecimal): number {
  if (value === null || value === undefined) return Number.NaN;
  if (typeof value === "number") return value;
  const normalized = value.trim().replace(",", ".");
  const parsed = Number(normalized);
  return Number.isFinite(parsed) ? parsed : Number.NaN;
}

function formatNumber(value: MaybeDecimal, digits: number, maxDigits = digits): string {
  if (value === null || value === undefined) return "";
  const parsed = parseDecimal(value);
  if (!Number.isFinite(parsed)) return String(value);
  return new Intl.NumberFormat("es-ES", {
    minimumFractionDigits: digits,
    maximumFractionDigits: maxDigits,
  }).format(parsed);
}

/** Amount with two decimals and the euro sign, for prices and totals. */
export function formatEuro(value: MaybeDecimal): string {
  const amount = formatNumber(value, 2);
  return amount === "" ? "" : `${amount} €`;
}

/** Price per unit as the catalog shows it: «1,15 €/kg». */
export function formatUnitPrice(
  unitPrice: MaybeDecimal,
  baseUnit: string | null | undefined,
): string {
  if (!baseUnit) return "";
  // Rounding to cents can hide over 10% of the price of a single piece, even all of it.
  const price = parseDecimal(unitPrice);
  if (price > 0 && price < 0.0001) return `<0,0001 €/${baseUnit}`;
  const amount = formatNumber(unitPrice, 2, price > 0 && price < 0.05 ? 4 : 2);
  return amount === "" ? "" : `${amount} €/${baseUnit}`;
}

/** Amount without unit, for sentences that already carry one. */
export function formatAmount(value: MaybeDecimal): string {
  return formatNumber(value, 2);
}

/** Quantities such as packs or bought amounts, without trailing zeros. */
export function formatQuantity(value: MaybeDecimal): string {
  return new Intl.NumberFormat("es-ES", { maximumFractionDigits: 3 }).format(
    parseDecimal(value) || 0,
  );
}

/** The current content of a purchase, even when the original text names an old size. */
export function boughtAmount(quantity: Decimal, unit?: BaseUnit | null): string {
  const amount = parseDecimal(quantity);
  if (!unit || !(amount > 0) || !Number.isFinite(amount)) return "";
  if (unit !== "ud" && amount < 1) {
    return `${formatNumber(amount * 1000, 0, 4)} ${unit === "kg" ? "g" : "ml"}`;
  }
  return `${formatNumber(amount, 0, 4)} ${unit}`;
}

/** Compare the contents of all packs, keeping both amounts in the same unit. */
export function quantityChange(
  line: Pick<BasketLine, "quantity_bought" | "quantity_requested" | "base_unit">,
): { smaller: boolean; label: string } | null {
  const unit = line.base_unit;
  if (!unit || line.quantity_requested == null) return null;
  const bought = parseDecimal(line.quantity_bought);
  const requested = parseDecimal(line.quantity_requested);
  if (!(bought > 0 && requested > 0) || bought === requested) return null;
  const small = unit !== "ud" && Math.max(bought, requested) <= 1;
  const suffix = small ? (unit === "kg" ? "g" : "ml") : unit;
  const show = (value: number) => `${formatNumber(small ? value * 1000 : value, 0, 4)} ${suffix}`;
  const actual = show(bought);
  const target = show(requested);
  if (actual === target) return null;
  return { smaller: bought < requested, label: `${actual} en lugar de ${target}` };
}

/** A travel time in whole minutes; the raw value if it is not a number. */
export function formatMinutes(value: MaybeDecimal): string {
  if (value === null || value === undefined) return "";
  const parsed = parseDecimal(value);
  if (!Number.isFinite(parsed)) return String(value);
  return new Intl.NumberFormat("es-ES", { maximumFractionDigits: 0 }).format(Math.round(parsed));
}

/** A full timestamp as `dd/mm/yyyy HH:mm`; the raw value if it is not a date. */
export function formatDateTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  const pad = (part: number) => String(part).padStart(2, "0");
  return (
    `${pad(date.getDate())}/${pad(date.getMonth() + 1)}/${date.getFullYear()} ` +
    `${pad(date.getHours())}:${pad(date.getMinutes())}`
  );
}

export interface LatLonPoint {
  lat: number;
  lon: number;
}

/** Great-circle distance between two coordinates in meters. */
export function haversineDistanceMeters(point1: LatLonPoint, point2: LatLonPoint): number {
  const R = 6371000;
  const toRad = (deg: number) => (deg * Math.PI) / 180;
  const dLat = toRad(point2.lat - point1.lat);
  const dLon = toRad(point2.lon - point1.lon);
  const a =
    Math.sin(dLat / 2) * Math.sin(dLat / 2) +
    Math.cos(toRad(point1.lat)) *
      Math.cos(toRad(point2.lat)) *
      Math.sin(dLon / 2) *
      Math.sin(dLon / 2);
  const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
  return R * c;
}

/** Formats straight-line distance from origin: «a 450 m» or «a 1,2 km». */
export function formatDistance(meters: number): string {
  if (!Number.isFinite(meters) || meters < 0) return "";
  if (meters < 1000) {
    return `a ${Math.round(meters)} m`;
  }
  const km = meters / 1000;
  const formatted = new Intl.NumberFormat("es-ES", {
    minimumFractionDigits: 1,
    maximumFractionDigits: 1,
  }).format(km);
  return `a ${formatted} km`;
}

const leonDay = new Intl.DateTimeFormat("sv-SE", { timeZone: "Europe/Madrid" });

/** Calendar date in León, independent of the browser's time zone. */
export function shoppingDay(value?: string, now = Date.now()): string {
  const today = leonDay.format(now);
  if (typeof value !== "string" || value < today || !/^\d{4}-\d{2}-\d{2}$/.test(value)) {
    return today;
  }
  const date = new Date(value);
  return Number.isFinite(date.getTime()) && date.toISOString().startsWith(value) ? value : today;
}

/** A calendar day (`YYYY-MM-DD`) at local midnight; null if it is not one. */
function localDay(value: string | null | undefined): Date | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value ?? "");
  return match ? new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3])) : null;
}

/** «lunes 28 de diciembre». */
export function formatWeekday(value: string): string {
  const day = localDay(value);
  if (day === null) return value;
  const weekday = new Intl.DateTimeFormat("es-ES", { weekday: "long" }).format(day);
  return `${weekday} ${formatDay(value)}`;
}

/** «28 de diciembre». */
export function formatDay(value: string): string {
  const day = localDay(value);
  if (day === null) return value;
  return new Intl.DateTimeFormat("es-ES", {
    day: "numeric",
    month: "long",
  }).format(day);
}

/** «Su precio más bajo desde el 20 de noviembre»: only what was recorded is said. */
export function lowestText(since: string | null | undefined): string | null {
  return localDay(since) === null ? null : `Su precio más bajo desde el ${formatDay(since!)}`;
}

/** «Oferta hasta el 6 de enero»; null once it is over, as an old answer may say. */
export function offerEndText(
  endsOn: string | null | undefined,
  today: Date = new Date(),
): string | null {
  const day = localDay(endsOn);
  if (day === null) return null;
  const start = new Date(today.getFullYear(), today.getMonth(), today.getDate());
  if (day < start) return null;
  if (day.getTime() === start.getTime()) return "La oferta acaba hoy";
  return `Oferta hasta el ${formatDay(endsOn!)}`;
}

/** Days ahead from which an offer that is known to be followed by a rise is «compra ya». */
const BUY_NOW_DAYS = 7;

/** «Compra ya: la oferta acaba el 29 de diciembre»; null when it is far away or over. */
export function buyNowText(
  signal: { offer_ends_on: string | null; after_offer?: OfferEnds | null },
  today: Date = new Date(),
): string | null {
  const day = localDay(signal.offer_ends_on);
  if (day === null || !signal.after_offer) return null;
  const start = new Date(today.getFullYear(), today.getMonth(), today.getDate());
  const days = Math.round((day.getTime() - start.getTime()) / 86_400_000);
  if (days < 0 || days > BUY_NOW_DAYS) return null;
  return days === 0
    ? "Compra ya: la oferta acaba hoy"
    : `Compra ya: la oferta acaba el ${formatDay(signal.offer_ends_on!)}`;
}

/** The record behind it, with its cases: nobody has to take the advice on trust. */
export function afterOfferText(after: OfferEnds, chain: string): string {
  const percent = Math.round((after.rose / after.cases) * 100);
  return (
    `Al acabar otras ofertas de ${chain}, el ${percent} % de los productos subió un 5 % o más ` +
    `(${after.rose} de los ${after.cases} que seguían a la venta). Medido en ` +
    (after.campaigns === 1 ? "una sola campaña." : `${after.campaigns} campañas.`)
  );
}

/** «Desde el lunes 28 de diciembre, con su tarjeta o app». */
export function upcomingText(offer: { starts_on: string; requires_loyalty: boolean }): string {
  const card = offer.requires_loyalty ? ", con su tarjeta o app" : "";
  return `Desde el ${formatWeekday(offer.starts_on)}${card}`;
}

/** Whole percentage a price goes down; null when it does not. */
export function dropPercent(before: MaybeDecimal, now: MaybeDecimal): number | null {
  const [from, to] = [parseDecimal(before), parseDecimal(now)];
  if (!(from > 0) || !(to < from)) return null;
  return Math.max(1, Math.round((1 - to / from) * 100));
}
