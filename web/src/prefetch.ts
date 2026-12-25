// Requests a page of the catalog when the shopper points at its link, before the tap ends.

import { useCallback, useRef } from "react";
import {
  getCanonical,
  getCanonicals,
  getFamilies,
  getFamilyNav,
  getProduct,
  getProducts,
  type TravelMode,
} from "./api";
import { familyPageQuery, listingQuery } from "./catalogQuery";
import { isOwnCopy } from "./components/ProductImage";
import { parseRoute, type Route } from "./router";
import type { StoredOrigin } from "./storage";

/** A pointer that only crosses a link, or a finger that starts a scroll, asks for nothing. */
export const INTENT_DELAY_MS = 65;
/** The server answers the taps first: more prefetches than these are dropped. */
const MAX_ACTIVE = 2;

export interface PrefetchContext {
  origin: StoredOrigin | null;
  mode: TravelMode;
}

interface NetworkInformation {
  saveData?: boolean;
  effectiveType?: string;
}

/** The shopper asked to save data, or the connection cannot spare any. */
export function savesData(): boolean {
  if (typeof navigator === "undefined") return false;
  const connection = (navigator as Navigator & { connection?: NetworkInformation }).connection;
  return connection?.saveData === true || /2g$/.test(connection?.effectiveType ?? "");
}

/** The requests the screen of a route makes first; they stay in the cache of `api.ts`. */
export function routeRequests(
  route: Route,
  { origin, mode }: PrefetchContext,
): (() => Promise<unknown>)[] {
  switch (route.name) {
    case "canonical":
      return [() => getCanonical(route.id)];
    case "product":
      return [() => getProduct(route.id)];
    case "catalog": {
      const { family, section, view, filters } = route;
      if (family !== null) {
        const query = familyPageQuery(
          family,
          route.nav,
          route.values,
          filters.q,
          filters,
          origin,
          mode,
        );
        return [() => getCanonicals(query), () => getFamilyNav(family)];
      }
      const query = listingQuery(section, filters.q, filters, origin, mode);
      const listing = () => (view === "product" ? getCanonicals(query) : getProducts(query));
      return section !== null && filters.q.trim() === ""
        ? [listing, () => getFamilies(section)]
        : [listing];
    }
    default:
      return [];
  }
}

/** Photos of a prefetched listing that are asked for with it: about its first screen. */
const FIRST_PHOTOS = 8;

/** The app's own small photos of a listing, in order; the chains' originals are not prefetched. */
export function firstPhotos(answer: unknown): string[] {
  const items = (answer as { items?: { image_url?: string | null }[] } | null)?.items;
  if (!Array.isArray(items)) return [];
  return items
    .slice(0, FIRST_PHOTOS)
    .map((item) => item.image_url)
    .filter((url) => isOwnCopy(url ?? null)) as string[];
}

function loadPhotos(answer: unknown): void {
  if (typeof Image === "undefined") return;
  for (const url of firstPhotos(answer)) new Image().src = url;
}

let active = 0;

export function prefetchHash(hash: string, context: PrefetchContext): void {
  if (active >= MAX_ACTIVE || savesData()) return;
  const requests = routeRequests(parseRoute(hash), context);
  if (requests.length === 0) return;
  active += 1;
  void Promise.allSettled(requests.map((run) => run().then(loadPhotos))).then(() => {
    active -= 1;
  });
}

/** One listener for every link of the app; returns how to remove it. */
export function installPrefetch(target: Document, context: () => PrefetchContext): () => void {
  let timer: ReturnType<typeof setTimeout> | null = null;
  let pending: string | null = null;

  function cancel() {
    if (timer !== null) clearTimeout(timer);
    timer = null;
    pending = null;
  }

  function onIntent(event: Event) {
    const link = (event.target as Element | null)?.closest?.('a[href^="#/"]') ?? null;
    const hash = link?.getAttribute("href") ?? null;
    if (hash === pending) return;
    cancel();
    if (hash === null) return;
    pending = hash;
    timer = setTimeout(() => {
      timer = null;
      prefetchHash(hash, context());
    }, INTENT_DELAY_MS);
  }

  const intents = ["pointerover", "touchstart", "focusin"];
  const cancels = ["touchmove", "pointercancel"];
  for (const name of intents) target.addEventListener(name, onIntent, { passive: true });
  for (const name of cancels) target.addEventListener(name, cancel, { passive: true });
  return () => {
    cancel();
    for (const name of intents) target.removeEventListener(name, onIntent);
    for (const name of cancels) target.removeEventListener(name, cancel);
  };
}

/** Ref for the foot of a listing: calls back when it is about a screen away. */
export function useNearViewport(onNear: () => void): (node: Element | null) => void {
  const latest = useRef(onNear);
  latest.current = onNear;
  const observer = useRef<IntersectionObserver | null>(null);
  return useCallback((node: Element | null) => {
    observer.current?.disconnect();
    observer.current = null;
    if (node === null || typeof IntersectionObserver === "undefined") return;
    observer.current = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting) && !savesData()) latest.current();
      },
      { rootMargin: "800px 0px" },
    );
    observer.current.observe(node);
  }, []);
}
