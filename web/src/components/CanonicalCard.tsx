import { useState } from "react";
import type { CanonicalCard as CanonicalCardData } from "../api";
import { formatUnitPrice } from "../format";
import { hasUnverifiedZone } from "../priceQuality";
import { canonicalHash } from "../router";
import { ADD_BUTTON_CLASS, QuantityStepper } from "./ProductCard";
import { PriceDate } from "./PriceDate";
import { ProductImage } from "./ProductImage";

/** Cards on screen before any scroll: their photos are requested first. */
export const PRIORITY_CARDS = 4;

export interface CanonicalCardProps {
  card: CanonicalCardData;
  onAdd: (card: CanonicalCardData) => void;
  /** Units of this generic product already in «Tu lista»; above 0 a stepper replaces «Añadir». */
  quantityInList?: number;
  onQuantityChange?: (card: CanonicalCardData, quantity: number) => void;
  /** The card is on the first screen, so its photo does not wait. */
  priority?: boolean;
}

/** «3 productos en 2 tiendas», «1 producto». */
export function canonicalCountLabel(card: CanonicalCardData): string {
  const products = `${card.product_count} ${card.product_count === 1 ? "producto" : "productos"}`;
  const stores = card.chains.length;
  if (stores === 0) return products;
  return `${products} en ${stores} ${stores === 1 ? "tienda" : "tiendas"}`;
}

/** Cached responses from older versions may still claim an unverified minimum. */
export function canonicalPriceLabel(card: CanonicalCardData): string | null {
  if (hasUnverifiedZone(card.price_chain, card.price_seen_at)) return null;
  const amount = formatUnitPrice(card.from_unit_price, card.base_unit);
  return amount ? `desde ${amount}` : null;
}

/** A generic product: no brand or size, with the cheapest price per unit. */
export function CanonicalCard({
  card,
  onAdd,
  quantityInList = 0,
  onQuantityChange,
  priority = false,
}: CanonicalCardProps) {
  const [announcement, setAnnouncement] = useState("");
  const inList = !card.exact_only && quantityInList > 0 && onQuantityChange !== undefined;
  const price = canonicalPriceLabel(card);

  function handleAdd() {
    onAdd(card);
    setAnnouncement(`Añadido a tu lista: ${card.name}`);
  }

  function handleChange(quantity: number) {
    onQuantityChange?.(card, quantity);
    setAnnouncement(
      quantity < 1 ? `Quitado de tu lista: ${card.name}` : `${card.name}: ${quantity} en tu lista`,
    );
  }

  return (
    <article className="flex min-w-0 flex-col overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-card)] text-[var(--ink-primary)] transition-shadow hover:shadow-md">
      <a href={canonicalHash(card.id)}>
        <ProductImage
          src={card.image_url} alt={card.name} className="rounded-none border-0"
          priority={priority} alternative={card.image_from_alternative} showStatus
        />
      </a>
      <div className="flex min-w-0 flex-1 flex-col gap-1 p-3">
        <a
          href={canonicalHash(card.id)}
          className="line-clamp-2 text-[0.9375rem] font-semibold leading-snug hover:text-[var(--accent-primary)]"
        >
          {card.name}
        </a>
        <div className="mt-auto pt-2">
          {price && (
            <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
              <p className="text-[0.9375rem] font-bold tabular-nums text-[var(--ink-primary)]">
                {price}
              </p>
              {card.on_promo === true && (
                <span className="rounded-md bg-[var(--savings-bg)] px-2 py-0.5 text-[0.8125rem] font-semibold text-[var(--savings-fg)]">
                  Oferta
                </span>
              )}
            </div>
          )}
          <p className="text-[0.8125rem] tabular-nums text-[var(--ink-secondary)]">
            {canonicalCountLabel(card)}
          </p>
          {price && <PriceDate seenAt={card.price_seen_at} chain={card.price_chain} />}
        </div>
        <div className="mt-2">
          {card.exact_only ? (
            <a href={canonicalHash(card.id)} className={ADD_BUTTON_CLASS}>
              Ver opciones
            </a>
          ) : inList ? (
            <QuantityStepper quantity={quantityInList} name={card.name} onChange={handleChange} />
          ) : (
            <button type="button" onClick={handleAdd} className={ADD_BUTTON_CLASS}>
              Añadir
            </button>
          )}
        </div>
        <p role="status" aria-live="polite" className="sr-only">
          {announcement}
        </p>
      </div>
    </article>
  );
}
