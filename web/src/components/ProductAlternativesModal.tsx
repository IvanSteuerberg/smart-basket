import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import {
  describeError,
  getCanonical,
  getProducts,
  type CanonicalDetail,
  type Product,
  type RecommendationItemRequest,
} from "../api";
import { formatEuro, formatUnitPrice, parseDecimal } from "../format";
import { countsPieces, relatedOptions, sizeChange, swapPreview, type SwapTarget } from "../productSwap";
import { chainCode, ChainLogoPlate } from "./ChainLogo";
import { PriceDate } from "./PriceDate";
import { ProductImage } from "./ProductImage";
import { useModalDialog } from "./SavedListsDialog";

const FOCUS =
  "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent-primary)]";
const BUTTON =
  "inline-flex min-h-11 items-center justify-center rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-card)] px-4 text-[0.9375rem] font-semibold text-[var(--ink-primary)] transition-colors hover:border-[var(--accent-primary)] disabled:cursor-not-allowed disabled:opacity-50";
const SEGMENT =
  "inline-flex min-h-11 items-center justify-center rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-card)] px-3 text-[0.9375rem] font-semibold text-[var(--ink-secondary)] transition-colors hover:border-[var(--accent-primary)]";

export interface ProductOptionRowProps {
  product: Product;
  category?: string;
  /** The product already in the plan: shown with an accent border and a label. */
  current?: boolean;
  /** Chain codes the plan already shops in; other chains get an alert note. */
  plannedChains: string[];
  closedChains?: string[];
  disabled?: boolean;
  item?: RecommendationItemRequest;
  target?: SwapTarget;
  currentPacks: number;
  onSelect: (product: Product, packs: number) => void;
}

/**
 * One selectable product of the modal: always shows the chain and, when it has one, the brand,
 * the price in tabular digits and the unit price. A chain outside the plan gets a clear note.
 */
export function ProductOptionRow({
  product,
  category,
  current = false,
  plannedChains,
  closedChains,
  disabled = false,
  item,
  target,
  currentPacks,
  onSelect,
}: ProductOptionRowProps) {
  const { packs, content, unmeasured, blocked, change } = swapPreview(item, currentPacks, product, target);
  const changedSize = !current && sizeChange(target, product, category);
  const price = parseDecimal(product.price);
  const chain = chainCode(product.chain);
  const outsidePlan = !plannedChains.includes(chain);
  const closed = closedChains?.includes(chain);
  const sameBrandAndChain =
    product.brand !== null &&
    product.brand.trim().toLowerCase() === product.chain.trim().toLowerCase();
  const chainLabel =
    product.brand && !sameBrandAndChain ? `${product.brand} · ${product.chain}` : product.chain;

  return (
    <li>
      <button
        type="button"
        disabled={disabled || closed || !!blocked}
        onClick={() => onSelect(product, packs)}
        className={`grid min-h-11 w-full min-w-0 grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-2 rounded-xl border p-3 text-left transition-colors disabled:cursor-not-allowed disabled:opacity-60 ${FOCUS} ${
          current
            ? "border-[var(--accent-primary)] bg-[var(--accent-soft)]"
            : "border-[var(--border-subtle)] bg-[var(--surface-card)] hover:border-[var(--accent-primary)]"
        }`}
      >
        <ProductImage
          src={product.image_url}
          alt={product.name}
          className="h-10 w-10 shrink-0 rounded-lg sm:h-14 sm:w-14"
        />
        <div className="min-w-0 [overflow-wrap:anywhere]">
          <p className="text-[0.8125rem] font-semibold text-[var(--ink-secondary)]">
            {chainLabel}
          </p>
          <p className="text-[0.9375rem] font-semibold text-[var(--ink-primary)]">
            {product.name}
          </p>
          {product.packaging && (
            <p className="text-[0.8125rem] text-[var(--ink-secondary)]">{product.packaging}</p>
          )}
          <PriceDate seenAt={product.price_seen_at} chain={product.chain} />
        </div>
        <div className="flex shrink-0 flex-col items-end gap-1 text-right">
          <ChainLogoPlate chain={product.chain} className="h-8 w-16 rounded-md" />
          <p className="text-[0.9375rem] font-bold tabular-nums text-[var(--ink-primary)]">
            {formatEuro(product.price)}
          </p>
          <p className="text-[0.8125rem] tabular-nums text-[var(--ink-secondary)]">
            {formatUnitPrice(product.unit_price, product.base_unit)}
          </p>
        </div>
        {current && (
          <p className="col-span-full text-[0.8125rem] font-semibold text-[var(--accent-primary)]">
            En tu plan actual
          </p>
        )}
        {outsidePlan && !closed && (
          <p className="col-span-full text-[0.8125rem] text-[var(--alert-fg)]">
            Otra cadena: puede añadir o cambiar tiendas en tu plan
          </p>
        )}
        <div className="col-span-full border-t border-[var(--border-subtle)] pt-2 text-sm tabular-nums">
          {closed ? (
            <p className="text-[var(--alert-fg)]">
              Según su horario habitual, {product.chain} no abre el día de tu compra.
            </p>
          ) : blocked ? <p className="text-[var(--alert-fg)]">{blocked}</p> : (
            <>
              <p className="flex flex-wrap justify-between gap-1 font-semibold">
                <span>{packs} {packs === 1 ? "envase" : "envases"}{content && ` · ${content}`}</span>
                {packs > 1 && price > 0 && <span>{formatEuro(price * packs)} en total</span>}
              </p>
              {changedSize && (
                <p className="mt-1 font-semibold text-[var(--alert-fg)]">{changedSize}</p>
              )}
              {change && !unmeasured && (
                <p className={`mt-1 ${change.smaller ? "text-[var(--alert-fg)]" : "text-[var(--ink-secondary)]"}`}>
                  {change.smaller ? "Llevarás menos" : "Llevarás más"} que en tu plan ({change.label}).
                </p>
              )}
              {unmeasured && (
                <p className="mt-1 text-[var(--alert-fg)]">
                  No se puede comparar la cantidad. Se mantiene el número de envases.
                </p>
              )}
            </>
          )}
        </div>
      </button>
    </li>
  );
}

export interface ProductAlternativesModalProps {
  open: boolean;
  canonicalId: number;
  /** Index of the basket line being changed (the request's `items` index). */
  lineId: number;
  currentProductIds: number[];
  currentPacks: number;
  target?: SwapTarget;
  item?: RecommendationItemRequest;
  chains?: string[] | null;
  closedChains?: string[];
  /** Chain codes the plan already shops in, to warn about products in other chains. */
  plannedChains: string[];
  onSelect: (lineId: number, product: Product, packs: number) => void;
  notFoundActions?: ReactNode;
  dietaryRules?: string[];
  onClose: () => void;
}

/**
 * «Cambiar»: native modal dialog to swap the product of a plan line. The first tab lists the
 * products of the same canonical; the second one widens the choice to related products of the
 * same category, so a line is never stuck with one option (M3).
 */
export function ProductAlternativesModal({
  open,
  canonicalId,
  lineId,
  currentProductIds,
  currentPacks,
  target,
  item,
  chains,
  closedChains,
  plannedChains,
  onSelect,
  notFoundActions,
  dietaryRules,
  onClose,
}: ProductAlternativesModalProps) {
  const dialog = useModalDialog(open, onClose);
  const titleId = useId();
  const tabsId = useId();
  const [tab, setTab] = useState<"same" | "related">("same");
  const [detail, setDetail] = useState<CanonicalDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(true);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [related, setRelated] = useState<Product[]>([]);
  const [relatedLoading, setRelatedLoading] = useState(false);
  const [relatedError, setRelatedError] = useState<string | null>(null);
  // Set as soon as the related tab fetches once: an empty answer must not fetch forever.
  // A ref, not state: setting it inside the effect would re-run (and abort) the very fetch
  // it guards, leaving the tab stuck on «Buscando opciones parecidas…».
  const relatedLoadedRef = useRef(false);

  useEffect(() => {
    if (!open) return;
    setTab("same");
    setDetail(null);
    setDetailLoading(true);
    setDetailError(null);
    setRelated([]);
    setRelatedError(null);
    relatedLoadedRef.current = false;
  }, [open, canonicalId]);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setDetailLoading(true);
    setDetailError(null);
    getCanonical(canonicalId, controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) setDetail(res);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setDetailError(describeError(err));
      })
      .finally(() => {
        if (!controller.signal.aborted) setDetailLoading(false);
      });
    return () => controller.abort();
  }, [open, canonicalId]);

  // The related tab loads on first use, not on open: the shopper often stays on the first one.
  useEffect(() => {
    if (!open || tab !== "related" || detail === null || relatedLoadedRef.current) {
      return;
    }
    const controller = new AbortController();
    relatedLoadedRef.current = true;
    let settled = false;
    setRelatedLoading(true);
    setRelatedError(null);
    relatedOptions(
      detail.category_key,
      target,
      (product) => !currentProductIds.includes(product.id) && product.canonical?.id !== detail.id,
      (page, size) => getProducts({
        category: detail.category_key, size, page: page === 1 ? undefined : page,
        dietary: dietaryRules, chains: chains ?? undefined,
      }, controller.signal),
    )
      .then((products) => {
        if (!controller.signal.aborted) setRelated(products);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setRelatedError(describeError(err));
      })
      .finally(() => {
        settled = true;
        if (!controller.signal.aborted) setRelatedLoading(false);
      });
    return () => {
      controller.abort();
      if (!settled) relatedLoadedRef.current = false;
    };
  }, [open, tab, detail, currentProductIds, dietaryRules, chains, target]);

  const eligible = (product: Product) =>
    (!chains?.length || chains.includes(chainCode(product.chain))) &&
    (!dietaryRules?.length || dietaryRules.every((rule) => product.dietary_tags?.includes(rule)));
  const loading = detailLoading || (tab === "related" && relatedLoading);
  const error = detailError ?? (tab === "related" ? relatedError : null);
  const options = tab === "same" ? detail?.products ?? [] : related;
  const similar: Product[] = [];
  const otherSizes: Product[] = [];
  for (const product of options) {
    if (!eligible(product)) continue;
    const changed = !currentProductIds.includes(product.id)
      && sizeChange(target, product, detail?.category_key);
    (changed ? otherSizes : similar).push(product);
  }

  function optionList(products: Product[]) {
    return (
      <ul className="flex min-w-0 flex-col gap-2">
        {products.map((product) => (
          <ProductOptionRow
            key={product.id}
            product={product}
            category={detail?.category_key}
            current={currentProductIds.includes(product.id)}
            currentPacks={currentPacks}
            target={target}
            item={item}
            plannedChains={plannedChains}
            closedChains={closedChains}
            disabled={loading}
            onSelect={handleSelect}
          />
        ))}
      </ul>
    );
  }

  function handleSelect(product: Product, packs: number) {
    onSelect(lineId, product, packs);
    onClose();
  }

  return (
    <dialog
      ref={dialog.ref}
      aria-labelledby={titleId}
      onCancel={dialog.onCancel}
      onClose={dialog.onClose}
      onClick={dialog.onClick}
      className="m-auto max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-lg overflow-y-auto rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-card)] p-0 text-[var(--ink-primary)] backdrop:bg-black/55"
    >
      <div className="flex min-w-0 flex-col gap-4 p-5">
        <div className="flex min-w-0 items-center justify-between gap-3">
          <h2 id={titleId} className="min-w-0 text-[1.375rem] font-bold tracking-tight">
            {detail ? `Cambiar: ${detail.name}` : "Cambiar producto"}
          </h2>
          <button type="button" onClick={onClose} autoFocus className={BUTTON}>
            Cerrar
          </button>
        </div>

        {notFoundActions}

        <p className="text-sm text-[var(--ink-secondary)]">
          {item && (item.unit !== "ud" || countsPieces(item, target)) && (
            <>Pedido de {String(item.quantity).replace(".", ",")} {item.unit}. </>
          )}
          {currentProductIds.length > 1 && <>El producto elegido sustituye a toda la combinación. </>}
          Precios de catálogo. Al elegir un producto se recalculan las ofertas y la ruta.
        </p>

        <div
          role="group"
          aria-labelledby={tabsId}
          className="flex min-w-0 flex-wrap gap-2"
        >
          <p id={tabsId} className="sr-only">
            Opciones del producto
          </p>
          <button
            type="button"
            aria-pressed={tab === "same"}
            onClick={() => setTab("same")}
            className={`${SEGMENT} ${tab === "same" ? "border-[var(--accent-primary)] bg-[var(--accent-soft)] text-[var(--accent-primary)]" : ""}`}
          >
            Mismo producto
          </button>
          <button
            type="button"
            aria-pressed={tab === "related"}
            onClick={() => setTab("related")}
            className={`${SEGMENT} ${tab === "related" ? "border-[var(--accent-primary)] bg-[var(--accent-soft)] text-[var(--accent-primary)]" : ""}`}
          >
            Otras opciones parecidas
          </button>
        </div>

        <div className="flex min-w-0 flex-col">
          {loading && (
            <p className="py-8 text-center text-[0.9375rem] text-[var(--ink-secondary)]">
              {detailLoading ? "Cargando opciones…" : "Buscando opciones parecidas…"}
            </p>
          )}
          {error && (
            <p className="py-4 text-center text-[0.9375rem] font-semibold text-[var(--danger-fg)]" role="alert">
              {error}
            </p>
          )}
          {!loading && !error && similar.length === 0 && (
            <p className="py-4 text-center text-[0.9375rem] text-[var(--ink-secondary)]">
              {otherSizes.length ? "No encontramos otra opción que confirme tu talla."
                : tab === "same" ? "No hay otras opciones de este producto."
                : "No encontramos otras opciones parecidas."}
            </p>
          )}
          {similar.length > 0 && optionList(similar)}
          {otherSizes.length > 0 && (
            <details key={tab} className="mt-3">
              <summary className={`min-h-11 cursor-pointer py-3 text-sm font-semibold ${FOCUS}`}>
                Otras tallas o sin talla confirmada ({otherSizes.length})
              </summary>
              {optionList(otherSizes)}
            </details>
          )}
        </div>
      </div>
    </dialog>
  );
}
