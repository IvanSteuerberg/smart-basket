import type { Recommendation } from "./api";

// Keep only the local, immutable thumbnails for the current shopping trip.
// The service worker reads this cache without caching catalog or API responses.
const CACHE = "smart-basket-trip-photos-v1";

export function tripPhotoPaths(plan: Recommendation): string[] {
  const paths = new Set<string>();
  for (const store of plan.stores) {
    for (const { image_url: path } of store.lines) {
      if (path && /^\/api\/photos\/[0-9a-f]{2}\/[0-9a-f]{32}\.webp$/.test(path)) {
        paths.add(path);
      }
    }
  }
  return [...paths];
}

/** Photos are optional. A failed download or a full cache must never block the checklist. */
export async function syncTripPhotos(plan: Recommendation | null, signal: AbortSignal) {
  if (!("caches" in window) || !("serviceWorker" in navigator)) return;
  try {
    if (signal.aborted) return;
    if (!plan) {
      await caches.delete(CACHE);
      return;
    }
    const cache = await caches.open(CACHE);
    const paths = tripPhotoPaths(plan);
    const saved = await cache.keys();
    const existing = new Set(saved.map((request) => new URL(request.url).pathname));
    for (const request of saved) {
      if (signal.aborted) return;
      if (!paths.includes(new URL(request.url).pathname)) await cache.delete(request);
    }
    const pending = paths.filter((path) => !existing.has(path));
    async function download() {
      while (!signal.aborted && pending.length) {
        const path = pending.shift()!;
        try {
          const response = await fetch(path, {
            signal, cache: "force-cache", redirect: "error", mode: "same-origin",
          });
          if (!signal.aborted && response.status === 200 &&
              response.headers.get("content-type")?.split(";")[0] === "image/webp") {
            await cache.put(path, response);
          }
        } catch {
          // A copy may not exist yet. Retry it when the device reconnects.
        }
      }
    }
    await Promise.all([download(), download(), download()]);
  } catch {
    // Private browsing and some devices can deny Cache Storage.
  }
}
