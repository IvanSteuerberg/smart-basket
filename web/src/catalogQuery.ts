// Translation of the URL filters into the API query, shared by the catalog and a family.

import type { CatalogFilterQuery, TravelMode } from "./api";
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
