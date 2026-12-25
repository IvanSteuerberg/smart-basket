// Translation of the URL filters into the API query, shared by the catalog and a family.

import type { CanonicalsQuery, CatalogFilterQuery, TravelMode } from "./api";
import type { CatalogFilters } from "./router";
import type { StoredOrigin } from "./storage";

export const PAGE_SIZE = 24;

/** API filters of the URL filters; `category` is the chosen sub-category. */
export function filterQuery(
  filters: CatalogFilters,
  origin: StoredOrigin | null,
  mode: TravelMode,
): CatalogFilterQuery & { category: string | null } {
  const near = filters.near && origin !== null;
  return {
    category: filters.sub,
    chains: filters.chains,
    brand: filters.brand.trim() === "" ? null : filters.brand.trim(),
    private_label: filters.privateLabel ? true : null,
    dietary: filters.dietary,
    on_promo: filters.onPromo ? true : null,
    min_price: filters.minPrice,
    max_price: filters.maxPrice,
    near_lat: near ? origin.lat : null,
    near_lon: near ? origin.lon : null,
    mode: near ? mode : null,
  };
}

/** The first page of the plain catalog. A search goes across sections. */
export function listingQuery(
  section: string | null,
  query: string,
  filters: CatalogFilters,
  origin: StoredOrigin | null,
  mode: TravelMode,
) {
  const q = query.trim();
  return {
    section: q === "" ? section : null,
    q,
    sort: filters.sort,
    size: PAGE_SIZE,
    ...filterQuery(filters, origin, mode),
    page: 1,
  };
}

/**
 * The listing of a family: the family is enough, and the section comes back in the navigation
 * answer, so the one in the URL is never sent (it may name another section).
 */
export function familyListingQuery(
  family: string,
  nav: string | null,
  values: string[],
  query: string,
  sort: CatalogFilters["sort"],
  apiFilters: CatalogFilterQuery,
): CanonicalsQuery {
  return { family, nav, values, q: query, sort, ...apiFilters };
}

/** The first page of a family. */
export function familyPageQuery(
  family: string,
  nav: string | null,
  values: string[],
  query: string,
  filters: CatalogFilters,
  origin: StoredOrigin | null,
  mode: TravelMode,
): CanonicalsQuery {
  return {
    ...familyListingQuery(
      family,
      nav,
      values,
      query.trim(),
      filters.sort,
      filterQuery(filters, origin, mode),
    ),
    size: PAGE_SIZE,
    page: 1,
  };
}

// Pages opened with «Cargar más» in each listing, so going back finds the same cards (and the
// scroll position still exists).
const openedPages = new Map<string, number>();

export function rememberPages(listing: string, pages: number): void {
  openedPages.set(listing, pages);
}

/** The pages of a listing still in memory, joined; undefined when the first one is not. */
export function restoreListing<T extends { items: unknown[]; page: number }>(
  listing: string,
  peekPage: (page: number) => T | undefined,
): T | undefined {
  let restored = peekPage(1);
  if (restored === undefined) return undefined;
  for (let page = 2; page <= (openedPages.get(listing) ?? 1); page += 1) {
    const next = peekPage(page);
    if (next === undefined) break;
    restored = { ...restored, items: [...restored.items, ...next.items], page };
  }
  return restored;
}
