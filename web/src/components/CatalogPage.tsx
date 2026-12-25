import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  ApiError,
  describeError,
  getCanonicals,
  getCategories,
  getFamilies,
  getProducts,
  peekCanonicals,
  peekFamilies,
  peekProducts,
  type ActiveChain,
  type CanonicalCard as CanonicalCardData,
  type CanonicalsPage,
  type CatalogSection,
  type FamilySummary,
  type Product,
  type ProductsPage,
  type SectionCategory,
  type TravelMode,
} from "../api";
import type { CartLine } from "../cart";
import type { UnifiedLine } from "../listStore";
import {
  CATALOG_HASH,
  catalogHash,
  navigate,
  replaceHash,
  type CatalogFilters as Filters,
  type CatalogView,
} from "../router";
import type { StoredOrigin } from "../storage";
import {
  CANONICAL_SORT_OPTIONS,
  CATALOG_BY_CHAIN,
  CATALOG_BY_PRODUCT,
  CATALOG_SECTION_MISSING,
  CATALOG_SEE_ALL,
  FAMILY_COUNT,
} from "../texts";
import { CanonicalCard, PRIORITY_CARDS } from "./CanonicalCard";
import { FamilyPage } from "./FamilyPage";
import { FamilyTiles } from "./FamilyTiles";
import {
  activeFilterChips,
  CatalogFilters,
  clearedFilters,
  countActiveFilters,
  type FilterPatch,
} from "./CatalogFilters";
import {
  changeLineQuantity,
  findCanonicalLine,
  findProductLine,
  lineQuantity,
  ProductCard,
} from "./ProductCard";

import {
  PAGE_SIZE,
  filterQuery,
  listingQuery,
  rememberPages,
  restoreListing,
} from "../catalogQuery";
import { useNearViewport } from "../prefetch";

export { PAGE_SIZE, filterQuery };

const FOCUS =
  "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent-primary)]";

export interface CatalogPageProps {
  section: string | null;
  /** Family being browsed; when set, the page delegates in `FamilyPage`. */
  family?: string | null;
  /** Open navigation section of the family. */
  nav?: string | null;
  /** Facet values in force, each one "característica:valor". */
  values?: string[];
  view: CatalogView;
  filters: Filters;
  sections: CatalogSection[];
  sectionsError: string | null;
  query: string;
  activeChains: ActiveChain[];
  /** Saved origin, used by «Cerca de mí». */
  origin: StoredOrigin | null;
  mode: TravelMode;
  /** «Tu lista», to show the inline stepper on cards already in it. */
  lines: UnifiedLine[];
  onQueryChange: (query: string) => void;
  onAdd: (product: Product) => void;
  onAddCanonical: (card: CanonicalCardData) => void;
  /** Adds the view of a family as a line: any product of it, the cheapest per kilo. */
  onAddView: (line: CartLine) => void;
  onUpdateLineQuantity: (id: string, quantity: string) => void;
  onRemoveLine: (id: string) => void;
}

/** The catalog and the rows of families; a family delegates in its own screen. */
export function CatalogPage(props: CatalogPageProps) {
  if (props.family != null) {
    return (
      <FamilyPage
        section={props.section}
        family={props.family}
        nav={props.nav ?? null}
        values={props.values ?? []}
        query={props.query}
        view={props.view}
        filters={props.filters}
        sections={props.sections}
        activeChains={props.activeChains}
        origin={props.origin}
        mode={props.mode}
        lines={props.lines}
        onAddCanonical={props.onAddCanonical}
        onAddView={props.onAddView}
        onUpdateLineQuantity={props.onUpdateLineQuantity}
        onRemoveLine={props.onRemoveLine}
      />
    );
  }
  return <CatalogListings {...props} />;
}

function CatalogListings({
  section,
  view,
  filters,
  sections,
  sectionsError,
  query,
  activeChains,
  origin,
  mode,
  lines,
  onQueryChange,
  onAdd,
  onAddCanonical,
  onUpdateLineQuantity,
  onRemoveLine,
}: CatalogPageProps) {
  const [products, setProducts] = useState<Product[]>([]);
  const [canonicals, setCanonicals] = useState<CanonicalCardData[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sectionMissing, setSectionMissing] = useState(false);
  const [categories, setCategories] = useState<SectionCategory[]>([]);
  const [families, setFamilies] = useState<FamilySummary[]>([]);
  const [familiesLoading, setFamiliesLoading] = useState(false);
  const [familiesError, setFamiliesError] = useState<string | null>(null);

  const trimmedQuery = query.trim();
  // Searching goes across sections: the section filter only applies without a query.
  const effectiveSection = trimmedQuery === "" ? section : null;
  const byProduct = view === "product";
  const apiFilters = filterQuery(filters, origin, mode);
  const requestKey = JSON.stringify([effectiveSection, trimmedQuery, byProduct, filters.sort, apiFilters]);
  // The families belong to a section, so a search across sections hides them.
  const showFamilies = section !== null && trimmedQuery === "";

  useEffect(() => {
    // The tree is heavy and only names the sub-categories, so the listing goes first.
    if (loading && filters.sub === null) return;
    const controller = new AbortController();
    getCategories(controller.signal)
      .then((result) => setCategories(result.sections))
      .catch(() => {
        // The sub-category list is optional: the rest of the filters still work.
      });
    return () => controller.abort();
  }, [loading, filters.sub]);

  // Layout effects, so that what is already in memory is painted at once, without a skeleton.
  useLayoutEffect(() => {
    if (section === null) {
      setFamilies([]);
      setFamiliesError(null);
      setFamiliesLoading(false);
      return;
    }
    const controller = new AbortController();
    const storedFamilies = peekFamilies(section);
    setFamilies(storedFamilies ?? []);
    setFamiliesLoading(storedFamilies === undefined);
    setFamiliesError(null);
    getFamilies(section, controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) setFamilies(result);
      })
      .catch((cause: unknown) => {
        // The families are a shortcut above the listing: the listing still works without them.
        if (!controller.signal.aborted) setFamiliesError(describeError(cause));
      })
      .finally(() => {
        if (!controller.signal.aborted) setFamiliesLoading(false);
      });
    return () => controller.abort();
  }, [section]);

  const firstPage = listingQuery(section, query, filters, origin, mode);
  const listingRef = useRef(requestKey);

  function requestPage(page: number, signal?: AbortSignal): Promise<CanonicalsPage | ProductsPage> {
    const pageQuery = { ...firstPage, page };
    return byProduct ? getCanonicals(pageQuery, signal) : getProducts(pageQuery, signal);
  }

  useLayoutEffect(() => {
    const controller = new AbortController();
    listingRef.current = requestKey;
    setError(null);
    setSectionMissing(false);
    setLoadingMore(false);
    function show(result: CanonicalsPage | ProductsPage) {
      setProducts(byProduct ? [] : (result.items as Product[]));
      setCanonicals(byProduct ? (result.items as CanonicalCardData[]) : []);
      setTotal(result.total);
      setPage(result.page);
    }
    const stored = restoreListing<CanonicalsPage | ProductsPage>(requestKey, (page) => {
      const pageQuery = { ...firstPage, page };
      return byProduct ? peekCanonicals(pageQuery) : peekProducts(pageQuery);
    });
    if (stored !== undefined) {
      show(stored);
      setLoading(false);
      // Renews an old answer for the next visit; a recent one makes no request.
      requestPage(1).catch(() => undefined);
      return;
    }
    setLoading(true);
    requestPage(1, controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) show(result);
      })
      .catch((cause: unknown) => {
        if (controller.signal.aborted) return;
        // B7: a section that does not exist is a 422; explain it and offer the whole catalog.
        if (cause instanceof ApiError && cause.status === 422 && effectiveSection !== null) {
          setSectionMissing(true);
        } else {
          setError(describeError(cause));
        }
        setProducts([]);
        setCanonicals([]);
        setTotal(0);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
    // `requestKey` stands for every request input, so the effect runs once per real change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [requestKey]);

  async function loadMore() {
    setLoadingMore(true);
    setError(null);
    try {
      const result = await requestPage(page + 1);
      // A filter changed meanwhile: these cards belong to the previous listing.
      if (listingRef.current !== requestKey) return;
      rememberPages(requestKey, result.page);
      if (byProduct) {
        setCanonicals((current) => [...current, ...(result.items as CanonicalCardData[])]);
      } else {
        setProducts((current) => [...current, ...(result.items as Product[])]);
      }
      setTotal(result.total);
      setPage(result.page);
    } catch (cause) {
      if (listingRef.current === requestKey) setError(describeError(cause));
    } finally {
      if (listingRef.current === requestKey) setLoadingMore(false);
    }
  }

  const footRef = useNearViewport(() => {
    if (!loading) requestPage(page + 1).catch(() => undefined);
  });

  // Every filter change rewrites the URL (page back to 1), so F5 and «Volver» keep the view.
  const updateFilters = useCallback(
    (patch: FilterPatch) => {
      replaceHash(catalogHash(section, view, { ...filters, ...patch, page: 1 }));
    },
    [section, view, filters],
  );

  function switchView(next: CatalogView) {
    if (next !== view) navigate(catalogHash(section, next, { ...filters, page: 1 }));
  }

  const sectionName = sections.find((candidate) => candidate.key === section)?.name ?? null;
  const title =
    trimmedQuery !== "" ? `Resultados para «${trimmedQuery}»` : (sectionName ?? "Catálogo");
  const itemCount = byProduct ? canonicals.length : products.length;
  const chips = activeFilterChips(filters, categories, activeChains);
  const filterCount = countActiveFilters(filters);

  return (
    <main className="mx-auto max-w-6xl px-4 py-6">
      {section !== null &&
        (showFamilies || familiesLoading) &&
        (families.length > 0 || familiesLoading || familiesError !== null) && (
        <section aria-label="Familias de la sección" className="mb-6">
          {familiesError && (
            <p role="alert" className="mb-2 text-[0.9375rem] font-semibold text-[var(--danger-fg)]">
              {familiesError}
            </p>
          )}
          <FamilyTiles
            families={families}
            section={section}
            view={view}
            loading={familiesLoading && families.length === 0}
          />
        </section>
      )}

      <div
        role="group"
        aria-label="Vista del catálogo"
        className="mb-4 inline-flex max-w-full overflow-hidden rounded-xl border border-[var(--border-subtle)]"
      >
        {(
          [
            ["product", CATALOG_BY_PRODUCT],
            ["super", CATALOG_BY_CHAIN],
          ] as const
        ).map(([value, label]) => (
          <button
            key={value}
            type="button"
            aria-pressed={view === value}
            onClick={() => switchView(value)}
            className={`min-h-11 px-4 text-[0.9375rem] font-semibold ${FOCUS} ${
              view === value
                ? "bg-[var(--accent-primary)] text-[var(--accent-on-primary)]"
                : "bg-[var(--surface-card)] text-[var(--ink-primary)] hover:bg-[var(--accent-soft)]"
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      <div className="lg:flex lg:gap-6">
        <div className="min-w-0 lg:w-64 lg:shrink-0">
          <nav
            aria-label="Secciones del catálogo"
            className="mb-3 flex gap-2 overflow-x-auto pb-2 lg:mb-6 lg:flex-col lg:gap-1 lg:overflow-visible lg:pb-0"
          >
            <a
              href={catalogHash(null, view, { ...filters, q: "", sub: null, page: 1 })}
              onClick={() => onQueryChange("")}
              className={chipClass(section === null && trimmedQuery === "")}
            >
              Todas
            </a>
            {sections.map((candidate) => (
              <a
                key={candidate.key}
                href={catalogHash(candidate.key, view, { ...filters, q: "", sub: null, page: 1 })}
                onClick={() => onQueryChange("")}
                className={chipClass(candidate.key === section && trimmedQuery === "")}
              >
                {candidate.name}
              </a>
            ))}
          </nav>

          <CatalogFilters
            section={effectiveSection}
            filters={filters}
            categories={categories}
            chains={activeChains}
            hasOrigin={origin !== null}
            onChange={updateFilters}
            onClear={() => updateFilters(clearedFilters(filters))}
          />
        </div>

        <div className="mt-4 min-w-0 flex-1 lg:mt-0">
          {sectionsError && (
            <p role="alert" className="mb-3 text-[0.9375rem] font-semibold text-[var(--danger-fg)]">
              {sectionsError}
            </p>
          )}

          <div className="flex flex-wrap items-end justify-between gap-3">
            <div className="min-w-0">
              <h1 className="truncate text-[1.375rem] font-extrabold text-[var(--ink-primary)]">
                {title}
              </h1>
              <p className="text-[0.8125rem] tabular-nums text-[var(--ink-secondary)]">
                {loading ? "Cargando…" : FAMILY_COUNT(total)}
              </p>
            </div>
            <label className="flex items-center gap-2 text-[0.9375rem] text-[var(--ink-secondary)]">
              <span className="whitespace-nowrap">Ordenar por</span>
              <select
                value={filters.sort}
                onChange={(event) =>
                  updateFilters({ sort: event.target.value as Filters["sort"] })
                }
                className={`h-11 w-auto min-w-0 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-card)] px-3 py-2 text-[0.9375rem] leading-normal text-[var(--ink-primary)] ${FOCUS}`}
              >
                {CANONICAL_SORT_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
            </label>
          </div>

          {trimmedQuery !== "" && (
            <div className="mt-3 flex flex-wrap items-center gap-2 text-[0.9375rem] text-[var(--ink-secondary)]">
              <span>Buscando en todas las secciones</span>
              <button
                type="button"
                onClick={() => onQueryChange("")}
                className={`min-h-11 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-card)] px-3 text-[0.9375rem] font-semibold text-[var(--accent-primary)] ${FOCUS}`}
              >
                Quitar búsqueda
              </button>
            </div>
          )}

          {chips.length > 0 && (
            <ul aria-label="Filtros activos" className="mt-3 flex flex-wrap items-center gap-2">
              {chips.map((chip) => (
                <li key={chip.key}>
                  <button
                    type="button"
                    onClick={() => updateFilters(chip.patch)}
                    aria-label={`Quitar filtro: ${chip.label}`}
                    className={`inline-flex min-h-11 items-center gap-2 rounded-xl bg-[var(--accent-soft)] px-3 text-[0.9375rem] font-semibold text-[var(--accent-primary)] ${FOCUS}`}
                  >
                    <span className="min-w-0 truncate">{chip.label}</span>
                    <span aria-hidden="true">×</span>
                  </button>
                </li>
              ))}
              {filterCount > 0 && (
                <li>
                  <button
                    type="button"
                    onClick={() => updateFilters(clearedFilters(filters))}
                    className={`min-h-11 px-2 text-[0.9375rem] font-semibold text-[var(--accent-primary)] underline ${FOCUS}`}
                  >
                    Limpiar filtros
                  </button>
                </li>
              )}
            </ul>
          )}

          {sectionMissing && (
            <div
              role="alert"
              className="mt-4 flex flex-col items-start gap-3 rounded-2xl border border-[var(--danger-fg)] bg-[var(--danger-bg)] p-4 text-[var(--danger-fg)]"
            >
              <p className="text-[0.9375rem] font-semibold">{CATALOG_SECTION_MISSING}</p>
              <a
                href={CATALOG_HASH}
                className={`inline-flex min-h-11 items-center rounded-xl bg-[var(--accent-primary)] px-4 text-[0.9375rem] font-bold text-[var(--accent-on-primary)] ${FOCUS}`}
              >
                {CATALOG_SEE_ALL}
              </a>
            </div>
          )}

          {error && (
            <p role="alert" className="mt-4 text-[0.9375rem] font-semibold text-[var(--danger-fg)]">
              {error}
            </p>
          )}

          {!loading && !error && !sectionMissing && itemCount === 0 && (
            <p className="mt-8 text-[0.9375rem] text-[var(--ink-secondary)]">
              {trimmedQuery !== ""
                ? `No hemos encontrado productos para «${trimmedQuery}».`
                : filterCount > 0
                  ? "Ningún producto cumple estos filtros."
                  : "No hay productos en esta sección."}
            </p>
          )}

          <div
            aria-busy={loading && itemCount > 0}
            className={`mt-4 grid min-w-0 grid-cols-2 gap-3 transition-opacity sm:grid-cols-3 xl:grid-cols-4 ${loading && itemCount > 0 ? "opacity-60" : ""}`}
          >
            {byProduct
              ? canonicals.map((card, index) => (
                  <CanonicalCard
                    key={card.id}
                    card={card}
                    priority={index < PRIORITY_CARDS && !showFamilies}
                    onAdd={onAddCanonical}
                    quantityInList={lineQuantity(findCanonicalLine(lines, card))}
                    onQuantityChange={(target, quantity) => {
                      const line = findCanonicalLine(lines, target);
                      if (line) changeLineQuantity(line, quantity, onUpdateLineQuantity, onRemoveLine);
                    }}
                  />
                ))
              : products.map((product, index) => (
                  <ProductCard
                    key={product.id}
                    product={product}
                    priority={index < PRIORITY_CARDS && !showFamilies}
                    onAdd={onAdd}
                    quantityInList={lineQuantity(findProductLine(lines, product.id))}
                    onQuantityChange={(target, quantity) => {
                      const line = findProductLine(lines, target.id);
                      if (line) changeLineQuantity(line, quantity, onUpdateLineQuantity, onRemoveLine);
                    }}
                  />
                ))}
          </div>

          {itemCount > 0 && itemCount < total && (
            <div ref={footRef} className="mt-6 flex justify-center">
              <button
                type="button"
                onClick={loadMore}
                disabled={loadingMore}
                className={`min-h-11 rounded-xl border border-[var(--accent-primary)] bg-[var(--surface-card)] px-6 text-[0.9375rem] font-semibold text-[var(--accent-primary)] hover:bg-[var(--accent-soft)] ${FOCUS}`}
              >
                {loadingMore ? "Cargando…" : "Cargar más"}
              </button>
            </div>
          )}
        </div>
      </div>
    </main>
  );
}

function chipClass(active: boolean): string {
  return [
    "inline-flex min-h-11 shrink-0 items-center whitespace-nowrap rounded-xl border px-3 text-[0.9375rem] font-semibold",
    FOCUS,
    active
      ? "border-[var(--accent-primary)] bg-[var(--accent-primary)] text-[var(--accent-on-primary)]"
      : "border-[var(--border-subtle)] bg-[var(--surface-card)] text-[var(--ink-primary)] hover:border-[var(--accent-primary)]",
  ].join(" ");
}
