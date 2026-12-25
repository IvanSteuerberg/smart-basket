import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearCatalogCache, getCanonicals, getHealth, peekCanonicals } from "./api";
import { familyPageQuery, rememberPages, restoreListing } from "./catalogQuery";
import { firstPhotos, installPrefetch, INTENT_DELAY_MS, prefetchHash } from "./prefetch";
import { DEFAULT_CATALOG_FILTERS } from "./router";

const context = { origin: null, mode: "walk" as const };
const fetchMock = vi.fn();

beforeEach(() => {
  clearCatalogCache();
  fetchMock.mockReset();
  fetchMock.mockImplementation(() => Promise.resolve(new Response('{"items":[]}')));
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("navigator", {});
});

afterEach(async () => {
  vi.useRealTimers();
  // Lets the prefetches in flight end, so their slots are free for the next test.
  await new Promise((resolve) => setTimeout(resolve, 5));
  vi.unstubAllGlobals();
});

const paths = () => fetchMock.mock.calls.map((call) => String(call[0]));

describe("prefetchHash", () => {
  it("leaves in memory the very request the family screen makes", async () => {
    prefetchHash("#/catalogo/lacteos/leche/entera?orden=price", context);
    const filters = { ...DEFAULT_CATALOG_FILTERS, sort: "price" as const };
    const query = familyPageQuery("leche", "entera", [], "", filters, null, "walk");
    await vi.waitFor(() => expect(peekCanonicals(query)).toBeDefined());
    await getCanonicals(query);
    expect(paths()).toHaveLength(2);
    expect(paths()[1]).toBe("/api/families/leche");
  });

  it("asks for the listing and the families of a section", () => {
    prefetchHash("#/catalogo/lacteos?vista=super", context);
    expect(paths()[0]).toMatch(/^\/api\/products\?section=lacteos/);
    expect(paths()[1]).toBe("/api/families?section=lacteos");
  });

  it("asks for nothing when saving data or outside the catalog", () => {
    prefetchHash("#/lista", context);
    vi.stubGlobal("navigator", { connection: { saveData: true } });
    prefetchHash("#/catalogo/lacteos", context);
    vi.stubGlobal("navigator", { connection: { effectiveType: "slow-2g" } });
    prefetchHash("#/catalogo/lacteos", context);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("installPrefetch", () => {
  function point(target: EventTarget, name: string, hash: string | null) {
    const event = new Event(name);
    const link = hash === null ? null : { getAttribute: () => hash };
    Object.defineProperty(event, "target", { value: { closest: () => link } });
    target.dispatchEvent(event);
  }

  it("waits for the pointer to rest and gives up when a scroll starts", () => {
    vi.useFakeTimers();
    const target = new EventTarget();
    const remove = installPrefetch(target as Document, () => context);
    point(target, "touchstart", "#/generico/1");
    point(target, "touchmove", "#/generico/1");
    vi.advanceTimersByTime(INTENT_DELAY_MS);
    expect(fetchMock).not.toHaveBeenCalled();
    point(target, "pointerover", "#/generico/1");
    vi.advanceTimersByTime(INTENT_DELAY_MS);
    expect(paths()).toEqual(["/api/canonicals/1"]);
    remove();
    point(target, "pointerover", "#/generico/2");
    vi.advanceTimersByTime(INTENT_DELAY_MS);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});

describe("restoreListing", () => {
  const pages: Record<number, { items: number[]; page: number }> = {
    1: { items: [1], page: 1 },
    2: { items: [2], page: 2 },
    3: { items: [3], page: 3 },
  };

  it("joins only the pages the shopper opened", () => {
    expect(restoreListing("a", (page) => pages[page])).toEqual({ items: [1], page: 1 });
    rememberPages("a", 2);
    expect(restoreListing("a", (page) => pages[page])).toEqual({ items: [1, 2], page: 2 });
    expect(restoreListing("a", () => undefined)).toBeUndefined();
  });
});

it("never keeps the health answer", async () => {
  await getHealth();
  await getHealth();
  expect(paths()).toHaveLength(2);
});

describe("firstPhotos", () => {
  it("asks early only for the app's own small photos of the first screen", () => {
    const own = (n: number) => ({ image_url: `/api/photos/ab/${n}.webp` });
    const items = [{ image_url: null }, { image_url: "https://prd.an-pcm.com/2mb.png" }];
    const answer = { items: [...items, ...Array.from({ length: 20 }, (_, n) => own(n))] };
    expect(firstPhotos(answer)).toEqual([0, 1, 2, 3, 4, 5].map((n) => own(n).image_url));
    expect(firstPhotos({ key: "quesos" })).toEqual([]);
    expect(firstPhotos(null)).toEqual([]);
  });
});
