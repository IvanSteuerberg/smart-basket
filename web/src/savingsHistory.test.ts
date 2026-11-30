import { describe, expect, it } from "vitest";
import type { BasketLine, BasketStore, Recommendation } from "./api";
import {
  ACCEPTED_BASKETS_KEY,
  ACCEPTED_BASKETS_SCHEMA_VERSION,
  clearAcceptedBaskets,
  loadAcceptedBaskets,
  removeAcceptedBasket,
  saveAcceptedBasket,
  summarizeSavingsHistory,
  type AcceptedBasket,
} from "./savingsHistory";

function memoryStorage(): Storage {
  const data = new Map<string, string>();
  return {
    get length() {
      return data.size;
    },
    clear: () => data.clear(),
    getItem: (key: string) => data.get(key) ?? null,
    key: (index: number) => Array.from(data.keys())[index] ?? null,
    removeItem: (key: string) => {
      data.delete(key);
    },
    setItem: (key: string, value: string) => {
      data.set(key, value);
    },
  } as Storage;
}

function line(overrides: Partial<BasketLine> = {}): BasketLine {
  return {
    line_id: 1,
    text: "1 kg de plátanos",
    product_id: 101,
    canonical_id: 11,
    exact_only: false,
    product_name: "Plátano de Canarias",
    brand: null,
    image_url: null,
    packs: 1,
    quantity_bought: "1",
    cost: "1.99",
    ...overrides,
  };
}

function store(overrides: Partial<BasketStore> = {}): BasketStore {
  return {
    store_id: 1,
    name: "Alimerka Centro",
    chain: "Alimerka",
    address: null,
    lat: 42.6,
    lon: -5.5,
    position: 1,
    lines: [line()],
    subtotal: "1.99",
    ...overrides,
  };
}

function recommendation(overrides: Partial<Recommendation> = {}): Recommendation {
  return {
    id: 7,
    data_as_of: "2026-11-20T10:00:00",
    engine_version: "1",
    stores: [
      store({ lines: [line(), line({ line_id: 2 })], subtotal: "10.25" }),
      store({
        store_id: 2,
        name: "Carrefour León",
        chain: "Carrefour",
        position: 2,
        subtotal: "5.20",
      }),
    ],
    total_cost: "15.45",
    minutes: "18.4",
    missing: [],
    route: [],
    explanation: "",
    degraded: false,
    flex_savings: null,
    reference_cost: "18.95",
    savings: "3.50",
    ...overrides,
  };
}

function basket(overrides: Partial<AcceptedBasket> = {}): AcceptedBasket {
  return {
    recommendation_id: "1",
    accepted_at: "2026-11-20T10:00:00.000Z",
    total_cost: 10,
    reference_cost: 12,
    savings: 2,
    minutes: 12,
    items_count: 3,
    stores: [{ chain: "Alimerka", name: "Alimerka Centro", subtotal: 10 }],
    ...overrides,
  };
}

describe("loadAcceptedBaskets", () => {
  it("returns an empty history without storage, without a key or with corrupt JSON", () => {
    expect(loadAcceptedBaskets(null)).toEqual([]);
    expect(loadAcceptedBaskets(memoryStorage())).toEqual([]);

    const corrupt = memoryStorage();
    corrupt.setItem(ACCEPTED_BASKETS_KEY, "{not json");
    expect(loadAcceptedBaskets(corrupt)).toEqual([]);
  });

  it("ignores a different schema version", () => {
    const storage = memoryStorage();
    storage.setItem(
      ACCEPTED_BASKETS_KEY,
      JSON.stringify({ schema_version: ACCEPTED_BASKETS_SCHEMA_VERSION + 1, baskets: [basket()] }),
    );
    expect(loadAcceptedBaskets(storage)).toEqual([]);
  });

  it("drops malformed entries but keeps the valid ones", () => {
    const storage = memoryStorage();
    storage.setItem(
      ACCEPTED_BASKETS_KEY,
      JSON.stringify({
        schema_version: ACCEPTED_BASKETS_SCHEMA_VERSION,
        baskets: [basket(), { recommendation_id: "2", total_cost: "oops" }],
      }),
    );
    expect(loadAcceptedBaskets(storage)).toEqual([basket()]);
  });
});

describe("saveAcceptedBasket", () => {
  it("stores the totals, the lines and the stores newest first", () => {
    const storage = memoryStorage();
    const saved = saveAcceptedBasket(recommendation(), storage);

    expect(saved).toHaveLength(1);
    expect(saved[0]).toMatchObject({
      recommendation_id: "7",
      total_cost: 15.45,
      reference_cost: 18.95,
      savings: 3.5,
      minutes: 18.4,
      items_count: 3,
      stores: [
        { chain: "Alimerka", name: "Alimerka Centro", subtotal: 10.25 },
        { chain: "Carrefour", name: "Carrefour León", subtotal: 5.2 },
      ],
    });
    expect(Number.isNaN(Date.parse(saved[0].accepted_at))).toBe(false);
    expect(loadAcceptedBaskets(storage)).toEqual(saved);
  });

  it("is idempotent per recommendation id", () => {
    const storage = memoryStorage();
    const first = saveAcceptedBasket(recommendation(), storage);
    const second = saveAcceptedBasket(recommendation(), storage);

    expect(second).toEqual(first);
    expect(second).toHaveLength(1);
    expect(loadAcceptedBaskets(storage)).toHaveLength(1);
  });

  it("prepends a different basket and derives savings when the field is missing", () => {
    const storage = memoryStorage();
    saveAcceptedBasket(recommendation(), storage);
    const saved = saveAcceptedBasket(
      recommendation({
        id: 8,
        total_cost: "20.00",
        reference_cost: "22.50",
        savings: null,
        stores: [store()],
      }),
      storage,
    );

    expect(saved.map((entry) => entry.recommendation_id)).toEqual(["8", "7"]);
    expect(saved[0].savings).toBe(2.5);
  });

  it("never records a negative total or saving", () => {
    const storage = memoryStorage();
    const saved = saveAcceptedBasket(
      recommendation({ total_cost: "-5", savings: "-2", reference_cost: null }),
      storage,
    );
    expect(saved[0].total_cost).toBe(0);
    expect(saved[0].savings).toBe(0);
  });
});

describe("removeAcceptedBasket and clearAcceptedBaskets", () => {
  it("removes only the requested basket", () => {
    const storage = memoryStorage();
    saveAcceptedBasket(recommendation({ id: 1 }), storage);
    saveAcceptedBasket(recommendation({ id: 2 }), storage);

    const left = removeAcceptedBasket("1", storage);
    expect(left.map((entry) => entry.recommendation_id)).toEqual(["2"]);
    expect(loadAcceptedBaskets(storage)).toEqual(left);
  });

  it("empties the history", () => {
    const storage = memoryStorage();
    saveAcceptedBasket(recommendation(), storage);

    expect(clearAcceptedBaskets(storage)).toEqual([]);
    expect(loadAcceptedBaskets(storage)).toEqual([]);
  });
});

describe("summarizeSavingsHistory", () => {
  it("aggregates count, spend and savings", () => {
    const summary = summarizeSavingsHistory([
      basket({ recommendation_id: "1", total_cost: 10, savings: 2 }),
      basket({ recommendation_id: "2", total_cost: 5.5, savings: 1.5, stores: [] }),
    ]);

    expect(summary.count).toBe(2);
    expect(summary.totalSpent).toBe(15.5);
    expect(summary.totalSaved).toBe(3.5);
  });

  it("groups spend by chain, ordered from highest to lowest", () => {
    const summary = summarizeSavingsHistory([
      basket({
        stores: [
          { chain: "Alimerka", name: "Alimerka Centro", subtotal: 4 },
          { chain: "Carrefour", name: "Carrefour León", subtotal: 6 },
        ],
      }),
      basket({ recommendation_id: "2", stores: [{ chain: "Alimerka", name: "Alimerka Sur", subtotal: 7 }] }),
    ]);

    expect(summary.byChain).toEqual([
      { chain: "Alimerka", spent: 11, visits: 2 },
      { chain: "Carrefour", spent: 6, visits: 1 },
    ]);
  });
});
