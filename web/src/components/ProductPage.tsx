import { useLayoutEffect, useState } from "react";
import {
  describeError,
  getProduct,
  peekProduct,
  type PriceSignal,
  type Product,
  type ProductDetail,
} from "../api";
import {
  afterOfferText,
  buyNowText,
  dropPercent,
  formatDay,
  formatEuro,
  formatUnitPrice,
  lowestText,
  offerEndText,
  shoppingDay,
  upcomingText,
} from "../format";
import type { UnifiedLine } from "../listStore";
import { ADD_GENERIC_PREFIX, ADD_SPECIFIC } from "../texts";
import { chainCode, ChainLogoPlate } from "./ChainLogo";
import { isPriceStale, PriceDate } from "./PriceDate";
import { changeLineQuantity, findProductLine, lineQuantity, ProductCard } from "./ProductCard";
import { ProductImage } from "./ProductImage";

const FOCUS =
  "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent-primary)]";

export interface ProductPageProps {
  id: number;
  /** Exact catalog URL (section, search, filters) the «Volver» link returns to. */
  backHref: string;
  lines: UnifiedLine[];
  onAddSpecific: (product: Product) => void;
  onAddGeneric: (product: Product) => void;
  onUpdateLineQuantity: (id: string, quantity: string) => void;
  onRemoveLine: (id: string) => void;
}

/** What the recorded prices say of the product: only facts, and nothing when there are none. */
export function PriceNotes({
  price,
  chain,
  signal,
  today,
}: {
  price: string | number;
  chain: string;
  signal: PriceSignal;
  today?: Date;
}) {
  const { drop, upcoming } = signal;
  const percent = drop && dropPercent(drop.previous_price, price);
  const buyNow = buyNowText(signal, today);
  const ends = offerEndText(signal.offer_ends_on, today);
  const notes = [
    drop &&
      percent !== null &&
      `Ha bajado un ${percent} %: costaba ${formatEuro(drop.previous_price)} antes del ${formatDay(drop.changed_on)}`,
    lowestText(signal.lowest_since),
    buyNow ?? ends,
    upcoming && `${upcomingText(upcoming)}: ${formatEuro(upcoming.price)}`,
  ].filter((note): note is string => typeof note === "string");
  if (notes.length === 0) return null;
  return (
    <ul
      data-testid="price-notes"
      className="mt-3 grid gap-1 rounded-xl bg-[var(--savings-bg)] p-3 text-[0.9375rem] font-semibold text-[var(--savings-fg)]"
    >
      {notes.map((note) => (
        <li key={note}>{note}</li>
      ))}
      {signal.after_offer && ends !== null && (
        <li className="text-[0.8125rem] font-normal">
          {afterOfferText(signal.after_offer, chain)}
        </li>
      )}
    </ul>
  );
}

const ECI_FLYER =
  /^https:\/\/viewer\.ipaper\.io\/el-corte-ingles\/\d{4}\/eci\/gc\/ofertivos\/supermercado\/[a-z0-9-]+\/[a-z0-9-]+\/\?page=([1-9]\d*)$/;

function isCalendarDay(value: string) {
  return typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value) &&
    Number.isFinite(Date.parse(value)) && new Date(value).toISOString().startsWith(value);
}

export function FlyerPrice({ chain, price, advertised_price: ad }: Pick<ProductDetail, "chain" | "price" | "advertised_price">) {
  if (!ad || chainCode(chain) !== "elcorteingles") return null;
  const today = shoppingDay();
  if (
    !isCalendarDay(ad.valid_from) || !isCalendarDay(ad.valid_until) ||
    today < ad.valid_from || today > ad.valid_until ||
    typeof ad.price !== "string" || !/^\d+(?:\.\d{1,2}0*)?$/.test(ad.price) ||
    !Number.isFinite(Number(ad.price)) || Number(ad.price) <= 0 ||
    !Number.isSafeInteger(ad.page) || typeof ad.url !== "string" ||
    ECI_FLYER.exec(ad.url)?.[1] !== String(ad.page)
  ) return null;

  const samePrice = Number(price) === Number(ad.price);
  return (
    <div className="mt-1 text-sm">
      {!samePrice && <p className="font-semibold">Folleto · {formatEuro(ad.price)} por envase</p>}
      <a
        href={ad.url}
        title={`Península y Baleares · del ${formatDay(ad.valid_from)} al ${formatDay(ad.valid_until)} · página ${ad.page}`}
        target="_blank"
        rel="noopener noreferrer"
        className={FOCUS + " inline-flex min-h-11 items-center gap-1 rounded-lg font-semibold text-[var(--accent-primary)] underline underline-offset-4"}
      >
        Ver folleto · hasta el {formatDay(ad.valid_until)}
        <span aria-hidden="true">↗</span>
        <span className="sr-only"> (página {ad.page}, se abre en otra pestaña)</span>
      </a>
    </div>
  );
}

const RETAILER_ITEMS = new Map([
  ["alimerka", /^https:\/\/www\.alimerkaonline\.es\/[0-9]+\.html$/],
  ["froiz", /^https:\/\/supermercado\.froiz\.com\/producto\/[0-9]+-[a-z0-9-]+$/],
  ["lupa", /^https:\/\/www\.lupaonline\.com\/santander\/[a-z0-9-]+-[0-9]+$/],
  ["gadis", /^https:\/\/www\.gadisline\.com\/[a-z0-9-]+$/],
]);

/** Only change the preview. The shelf still sells one item at the listed price. */
export function VarietyGallery({ title, photos }: {
  title: string;
  photos: NonNullable<ProductDetail["variant_photos"]>;
}) {
  const [selected, setSelected] = useState(0);
  const current = photos[selected] ?? photos[0];
  return (
    <figure className="min-w-0">
      <ProductImage
        src={current.image_url}
        alt={`${title} · ${current.label}`}
        className="rounded-3xl"
        priority
        showStatus
      />
      <figcaption className="mt-3 flex items-baseline justify-between gap-3 text-sm">
        <span className="shrink-0 text-[var(--ink-secondary)]">Variedades</span>
        <span aria-live="polite" className="text-right font-semibold text-[var(--ink-primary)]">
          {current.label}
        </span>
      </figcaption>
      <div role="group" aria-label="Fotos de las variedades" className="mt-2 flex flex-wrap gap-2">
        {photos.map((photo, index) => (
          <button
            key={photo.image_url}
            type="button"
            aria-label={`Ver foto de ${photo.label}`}
            aria-pressed={current.image_url === photo.image_url}
            title={photo.label}
            className={`size-14 rounded-xl border-2 border-transparent p-0.5 aria-pressed:border-[var(--accent-primary)] ${FOCUS}`}
            onClick={() => setSelected(index)}
          >
            <ProductImage src={photo.image_url} alt="" className="rounded-lg" thumb />
          </button>
        ))}
      </div>
    </figure>
  );
}

function ProductPicture({ product }: { product: ProductDetail }) {
  const variants = product.variant_photos;
  if (variants && variants.length > 1 && variants[0].image_url === product.image_url) {
    return <VarietyGallery key={product.id} title={product.name} photos={variants} />;
  }
  const { flyer_url: flyer, flyer_page: page, retailer_url: item } = product;
  const hasPhoto = Boolean(product.image_url || product.image_full_url);
  const leaflet = !hasPhoto && flyer &&
    /^https:\/\/(?:radarsuper\.com\/img\/s\/chain-leaflets\/|www\.lidl\.es\/l\/folletos\/|folletos\.e-leclerc\.es\/eleclerc-spain\/)/.test(flyer);
  const retailer = item && RETAILER_ITEMS.get(chainCode(product.chain))?.test(item);
  const url = leaflet ? flyer : retailer ? item : null;
  const label = leaflet
    ? (page ? `Ver página ${page} del folleto` : "Ver folleto")
    : `Ver ficha en ${product.chain}`;
  const source = url && (
    <div className="grid content-center justify-items-center gap-1 rounded-3xl bg-[var(--surface-elevated)] p-5 text-center">
      <p className="text-sm text-[var(--ink-secondary)]">
        {hasPhoto ? "No se pudo cargar la foto" : "Sin foto individual"}
      </p>
      <a
        href={url}
        target="_blank"
        rel="noopener noreferrer"
        className={`inline-flex min-h-11 items-center gap-1 rounded-lg px-2 font-semibold text-[var(--accent-primary)] underline underline-offset-4 ${FOCUS}`}
      >
        {label}
        <span aria-hidden="true">↗</span>
        <span className="sr-only"> (se abre en otra pestaña)</span>
      </a>
      {url.startsWith("https://www.lupaonline.com/santander/") && (
        <p className="text-sm text-[var(--ink-secondary)]">
          La web de Lupa muestra la tienda de Santander.
        </p>
      )}
    </div>
  );
  return (
    <ProductImage
      src={product.image_url}
      full={product.image_full_url}
      alt={product.name}
      className="rounded-3xl"
      fallback={source}
      showStatus
    />
  );
}

export function ProductPage({
  id,
  backHref,
  lines,
  onAddSpecific,
  onAddGeneric,
  onUpdateLineQuantity,
  onRemoveLine,
}: ProductPageProps) {
  const [product, setProduct] = useState<ProductDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // A layout effect, so what is already in memory is painted at once.
  useLayoutEffect(() => {
    const controller = new AbortController();
    const stored = peekProduct(id) ?? null;
    setLoading(stored === null);
    setError(null);
    setProduct(stored);
    getProduct(id, controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) setProduct(result);
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted) setError(describeError(cause));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [id]);

  return (
    <div className="mx-auto max-w-5xl px-4 py-6">
      <a
        href={backHref}
        className={`inline-flex min-h-11 items-center text-[0.9375rem] font-semibold text-[var(--accent-primary)] hover:underline ${FOCUS}`}
      >
        ← Volver al catálogo
      </a>

      {loading && <p className="mt-6 text-[0.9375rem] text-[var(--ink-secondary)]">Cargando…</p>}
      {error && (
        <p role="alert" className="mt-6 text-[0.9375rem] font-semibold text-[var(--danger-fg)]">
          {error}
        </p>
      )}

      {product && (
        <div className="mt-4 grid min-w-0 gap-6 md:grid-cols-2">
          <ProductPicture product={product} />

          <div className="min-w-0 text-[var(--ink-primary)]">
            <div className="flex min-w-0 items-center gap-3">
              <ChainLogoPlate chain={product.chain} />
              {product.brand && (
                <p className="min-w-0 truncate text-[0.9375rem] font-semibold text-[var(--ink-secondary)]">
                  {product.brand}
                </p>
              )}
            </div>
            <h1 className="mt-2 text-[1.375rem] font-extrabold">{product.name}</h1>
            {product.packaging && (
              <p className="mt-1 text-[0.9375rem] text-[var(--ink-secondary)]">
                {product.packaging}
              </p>
            )}

            <div className="mt-4 flex flex-wrap items-baseline gap-3">
              <p className="text-[1.375rem] font-bold tabular-nums">{formatEuro(product.price)}</p>
              {product.on_promo === true && (
                <span className="rounded-md bg-[var(--savings-bg)] px-2 py-0.5 text-[0.8125rem] font-semibold text-[var(--savings-fg)]">
                  Oferta
                </span>
              )}
            </div>
            <p className="text-[0.8125rem] tabular-nums text-[var(--ink-secondary)]">
              {formatUnitPrice(product.unit_price, product.base_unit)}
            </p>
            <PriceDate seenAt={product.price_seen_at} chain={product.chain} />
            <FlyerPrice chain={product.chain} price={product.price} advertised_price={product.advertised_price} />

            {product.price_signal && !isPriceStale(product.price_seen_at) && (
              <PriceNotes
                price={product.price}
                chain={product.chain}
                signal={product.price_signal}
              />
            )}

            <div className="mt-5 grid gap-2">
              <button
                type="button"
                onClick={() => onAddSpecific(product)}
                className={`min-h-11 w-full rounded-xl bg-[var(--accent-primary)] px-4 text-[0.9375rem] font-bold text-[var(--accent-on-primary)] transition-colors hover:bg-[var(--accent-primary-hover)] ${FOCUS}`}
              >
                {ADD_SPECIFIC}
              </button>
              {product.canonical && !product.canonical.exact_only && (
                <button
                  type="button"
                  onClick={() => onAddGeneric(product)}
                  className={`min-h-11 w-full rounded-xl border border-[var(--accent-primary)] bg-[var(--surface-card)] px-4 text-[0.9375rem] font-semibold text-[var(--accent-primary)] transition-colors hover:bg-[var(--accent-soft)] ${FOCUS}`}
                >
                  {`${ADD_GENERIC_PREFIX} "${product.canonical.name}"`}
                </button>
              )}
            </div>
          </div>
        </div>
      )}

      {product && product.alternatives.length > 0 && (
        <section className="mt-10">
          <h2 className="text-[1.375rem] font-extrabold text-[var(--ink-primary)]">
            Otras opciones
          </h2>
          <div className="mt-4 grid min-w-0 grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
            {product.alternatives.map((alternative) => (
              <ProductCard
                key={alternative.id}
                product={alternative}
                onAdd={onAddSpecific}
                quantityInList={lineQuantity(findProductLine(lines, alternative.id))}
                onQuantityChange={(target, quantity) => {
                  const line = findProductLine(lines, target.id);
                  if (line) changeLineQuantity(line, quantity, onUpdateLineQuantity, onRemoveLine);
                }}
              />
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
