import { describe, expect, it } from "vitest";
import type { BasketLine, BasketStore, Recommendation } from "./api";
import {
  ACCEPTED_BASKETS_KEY,
  ACCEPTED_BASKETS_SCHEMA_VERSION,
  clearAcceptedBaskets,
  completePurchase,
  correctReceipts,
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
  it("does not claim to save a plan when storage is denied, full or read-only", () => {
    expect(() => saveAcceptedBasket(recommendation(), null)).toThrow();
    const storage = memoryStorage();
    const paid = completePurchase(recommendation({ id: 8 }), { 1: 51, 2: 90 }, storage);
    storage.setItem = () => { throw new Error("storage full"); };
    expect(() => saveAcceptedBasket(recommendation(), storage)).toThrow("storage full");
    storage.setItem = () => undefined;
    expect(() => saveAcceptedBasket(recommendation(), storage)).toThrow();
    expect(loadAcceptedBaskets(storage)).toEqual(paid);
  });

  it("prevents a failed read or unsupported history from being replaced by a single plan", () => {
    const storage = memoryStorage();
    const original = JSON.stringify({ schema_version: 2, baskets: [basket()] });
    storage.setItem(ACCEPTED_BASKETS_KEY, original);
    expect(() => saveAcceptedBasket(recommendation(), storage)).toThrow();
    expect(() => removeAcceptedBasket("1", storage)).toThrow();
    expect(storage.getItem(ACCEPTED_BASKETS_KEY)).toEqual(original);
    storage.getItem = () => { throw new Error("read denied"); };
    expect(() => saveAcceptedBasket(recommendation(), storage)).toThrow("read denied");
  });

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

describe("completePurchase", () => {
  it("does not claim savings on a plan whose ECI delivery zone was not confirmed", () => {
    const plan = recommendation({ stores: [store({ chain: "El Corte Inglés",
      lines: [line({ price_seen_at: "2026-12-23T01:00:00Z" })] })] });
    const [saved] = completePurchase(plan, { 1: 120 }, memoryStorage());
    expect(saved.reference_cost).toBeNull();
    expect(saved.savings).toBe(0);
    expect(saved.paid_reference_difference).toBeUndefined();
  });

  it("completes a v1 plan in place and keeps its estimates when correcting a ticket", () => {
    const storage = memoryStorage();
    const plan = recommendation();
    const original = saveAcceptedBasket(plan, storage)[0];
    const completed = completePurchase(plan, { 2: 629, 1: 1301 }, storage);
    expect(completed).toHaveLength(1);
    expect(completed[0]).toMatchObject({
      ...original,
      paid_total: 19.30,
      paid_reference_difference: -0.35,
      stores: [{ ...original.stores[0], paid: 13.01 }, { ...original.stores[1], paid: 6.29 }],
    });
    expect(loadAcceptedBaskets(storage)).toEqual(completed);
    const corrected = correctReceipts(completed[0], [0, 1800], storage);
    expect(corrected).toHaveLength(1);
    expect(corrected[0]).toMatchObject({
      completed_at: completed[0].completed_at,
      paid_total: 18,
      paid_reference_difference: 0.95,
    });
    expect(saveAcceptedBasket(plan, storage)).toEqual(corrected);
  });

  it("does not overwrite a purchase already completed in another tab", () => {
    const storage = memoryStorage();
    const plan = recommendation();
    saveAcceptedBasket(plan, storage);
    const first = completePurchase(plan, { 1: 0, 2: 0 }, storage);
    expect(() => completePurchase(plan, { 1: 1, 2: 2 }, storage)).toThrow("already completed");
    expect(loadAcceptedBaskets(storage)).toEqual(first);
  });

  it("uses only completed plans in totals paid and the corresponding budget", () => {
    const storage = memoryStorage();
    storage.setItem(ACCEPTED_BASKETS_KEY, JSON.stringify({ schema_version: 1, baskets: [basket()] }));
    completePurchase(recommendation(), { 1: 10, 2: 20 }, storage);
    const summary = summarizeSavingsHistory(loadAcceptedBaskets(storage));
    expect(summary).toMatchObject({
      count: 1, totalSpent: 10, totalSaved: 2,
      byChain: [{ chain: "Alimerka", spent: 10 }],
      receipts: {
        count: 1, budget: 15.45, paid: 0.3,
        byChain: [{ chain: "Carrefour", spent: 0.2 }, { chain: "Alimerka", spent: 0.1 }],
      },
    });
  });

  it("does not claim savings on missing products or invalid references", () => {
    for (const plan of [
      recommendation({ missing: [{ line_id: 3, text: "Pan", reason: "not_available", stop: null }] }),
      ...[null, "0", "-1", "unknown"].map((reference_cost) => recommendation({ reference_cost })),
    ]) {
      const [saved] = completePurchase(plan, { 1: 0, 2: 0 }, memoryStorage());
      expect(saved.paid_total).toBe(0);
      expect(saved.paid_reference_difference).toBeUndefined();
      expect(saved.savings).toBe(0);
    }
  });

  it("validates the full set of store ids and integer cents before writing", () => {
    const storage = memoryStorage();
    const invalid: Record<string, number>[] = [
      {}, { 1: 5 }, { 1: 0, 3: 0 }, { 1: 0, 2: 0, 3: 0 },
      ...[-1, 0.1, NaN, Infinity, Number.MAX_SAFE_INTEGER + 1].map((amount) => ({ 1: amount, 2: 0 })),
    ];
    for (const amounts of invalid) {
      expect(() => completePurchase(recommendation(), amounts, storage)).toThrow();
    }
    expect(() => completePurchase(recommendation({ stores: [] }), {}, storage)).toThrow();
    expect(storage.length).toBe(0);
  });

  it("reports failed writes and does not overwrite unreadable history", () => {
    const storage = memoryStorage();
    const save = () => completePurchase(recommendation(), { 1: 100, 2: 200 }, storage);
    expect(() => completePurchase(recommendation(), { 1: 100, 2: 200 }, null)).toThrow();
    storage.setItem(ACCEPTED_BASKETS_KEY, "{bad");
    expect(save).toThrow();
    expect(storage.getItem(ACCEPTED_BASKETS_KEY)).toBe("{bad");
    storage.clear();
    storage.setItem = () => undefined;
    expect(save).toThrow();
    storage.setItem = () => { throw new Error("storage full"); };
    expect(save).toThrow("storage full");
  });

  it("rejects inconsistent receipts on reload without dropping other plans", () => {
    const storage = memoryStorage();
    const [paid] = completePurchase(recommendation(), { 1: 5, 2: 10 }, storage);
    storage.setItem(ACCEPTED_BASKETS_KEY, JSON.stringify({
      schema_version: 1, baskets: [basket(), { ...paid, paid_total: 2 }, { ...paid, completed_at: null }],
    }));
    expect(loadAcceptedBaskets(storage)).toEqual([basket()]);
  });
});

describe("correctReceipts", () => {
  it("preserves dates, order, estimates and unrelated entries when changing a past purchase", () => {
    const storage = memoryStorage();
    const [original] = completePurchase(recommendation(), { 1: 1200, 2: 695 }, storage);
    expect(original.paid_reference_difference).toBe(0);
    const [other] = saveAcceptedBasket(recommendation({ id: 8 }), storage);
    const edited = correctReceipts(original, [1201, 695], storage);
    expect(edited).toEqual([
      other,
      {
        ...original,
        paid_total: 18.96,
        paid_reference_difference: -0.01,
        stores: [{ ...original.stores[0], paid: 12.01 }, original.stores[1]],
      },
    ]);
    expect(loadAcceptedBaskets(storage)).toEqual(edited);
    expect(summarizeSavingsHistory(edited)).toMatchObject({
      count: 1, totalSpent: 15.45, totalSaved: 3.5,
      receipts: {
        count: 1, paid: 18.96, budget: 15.45,
        byChain: [{ chain: "Alimerka", spent: 12.01 }, { chain: "Carrefour", spent: 6.95 }],
      },
    });
  });

  it("does not invent a reference comparison when correcting a zero or incomplete purchase", () => {
    for (const plan of [
      recommendation({ reference_cost: null }),
      recommendation({ missing: [{ line_id: 3, text: "Pan", reason: "not_available", stop: null }] }),
    ]) {
      const storage = memoryStorage();
      const [original] = completePurchase(plan, { 1: 0, 2: 0 }, storage);
      const [edited] = correctReceipts(original, [1, 0], storage);
      expect(edited.paid_total).toBe(0.01);
      expect(edited.paid_reference_difference).toBeUndefined();
    }
  });

  it("cannot change unpaid plans, missing payments, invalid cents or a stale view", () => {
    const storage = memoryStorage();
    const [pending] = saveAcceptedBasket(recommendation(), storage);
    expect(() => correctReceipts(pending, [10, 20], storage)).toThrow();
    const [paid] = completePurchase(recommendation(), { 1: 29, 2: 0 }, storage);
    for (const values of [[1], [1, 2, 3], [10, -1], [2.4, 0], [0, NaN]]) {
      expect(() => correctReceipts(paid, values, storage)).toThrow();
    }
    expect(loadAcceptedBaskets(storage)).toEqual([paid]);
    const edited = correctReceipts(paid, [20, 1], storage);
    expect(() => correctReceipts(paid, [11, 12], storage)).toThrow();
    expect(loadAcceptedBaskets(storage)).toEqual(edited);
    clearAcceptedBaskets(storage);
    expect(() => correctReceipts(edited[0], [11, 12], storage)).toThrow();
    expect(loadAcceptedBaskets(storage)).toEqual([]);
  });

  it("propagates storage failures and leaves previous receipt amounts untouched", () => {
    const storage = memoryStorage();
    const [paid] = completePurchase(recommendation(), { 1: 10, 2: 20 }, storage);
    storage.setItem = () => { throw new Error("storage full"); };
    expect(() => correctReceipts(paid, [0, 0], storage)).toThrow("storage full");
    expect(loadAcceptedBaskets(storage)).toEqual([paid]);
  });
});

describe("removeAcceptedBasket and clearAcceptedBaskets", () => {
  it("reports blocked deletion before the caller clears other local purchase data", () => {
    const storage = memoryStorage();
    const paid = completePurchase(recommendation(), { 1: 0, 2: 1 }, storage);
    storage.setItem = () => undefined;
    storage.removeItem = () => undefined;
    expect(() => removeAcceptedBasket("7", storage)).toThrow();
    expect(() => clearAcceptedBaskets(storage)).toThrow();
    expect(loadAcceptedBaskets(storage)).toEqual(paid);
  });

  it("can clear the history at capacity without touching other storage keys", () => {
    const storage = memoryStorage();
    storage.setItem("other", "keep");
    saveAcceptedBasket(recommendation(), storage);
    storage.setItem = () => { throw new Error("storage full"); };
    expect(clearAcceptedBaskets(storage)).toEqual([]);
    expect(storage.getItem("other")).toBe("keep");
    expect(storage.getItem(ACCEPTED_BASKETS_KEY)).toBeNull();
  });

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

describe("planned categories", () => {
  function categorized() {
    return recommendation({
      stores: [
        store({ subtotal: "10.25", lines: [
          line({ category_name: "Fruta", cost: "8.20", packs: 2 }),
          line({ category_name: null, cost: "2.05" }),
        ] }),
        store({ store_id: 2, subtotal: "5.20", lines: [
          line({ category_name: " Fruta ", cost: "0.10" }),
          line({ category_name: "Pan", cost: "5.10" }),
        ] }),
      ],
    });
  }
  const expected = [
    { name: "Fruta", cents: 830 },
    { name: "Pan", cents: 510 },
    { name: null, cents: 205 },
  ];

  it("groups line totals across stores without persisting products or line details", () => {
    const storage = memoryStorage();
    saveAcceptedBasket(categorized(), storage);
    expect(loadAcceptedBaskets(storage)[0].category_budgets).toEqual(expected);
    const raw = storage.getItem(ACCEPTED_BASKETS_KEY)!;
    expect(raw).not.toContain("Plátano de Canarias");
    expect(raw).not.toContain("1 kg de plátanos");
    expect(raw).not.toContain("product_id");
    expect(raw).not.toContain("lines");
  });

  it("keeps the original category amounts when paid totals change", () => {
    const storage = memoryStorage();
    const plan = categorized();
    saveAcceptedBasket(plan, storage);
    const [paid] = completePurchase(plan, { 1: 600, 2: 0 }, storage);
    expect(paid.category_budgets).toEqual(expected);
    correctReceipts(paid, [2000, 0], storage);
    saveAcceptedBasket(recommendation({ id: 8 }), storage);
    saveAcceptedBasket({ ...plan, id: 9 }, storage);
    saveAcceptedBasket({ ...plan, id: 10 }, storage);
    const summary = summarizeSavingsHistory(loadAcceptedBaskets(storage));
    expect(summary.receipts.paid).toBe(20);
    expect(summary.receipts.byCategory).toEqual({
      entries: expected, unitemizedCents: 0, unitemizedCount: 0,
    });
    expect(summary.byCategory).toEqual({
      entries: expected.map(({ name, cents }) => ({ name, cents: cents * 2 })),
      unitemizedCents: 1545,
      unitemizedCount: 1,
    });
  });

  it("preserves historical totals when the breakdown is missing or inconsistent", () => {
    const storage = memoryStorage();
    storage.setItem(ACCEPTED_BASKETS_KEY, JSON.stringify({
      schema_version: 1,
      baskets: [basket(), { ...basket({ recommendation_id: "2" }), category_budgets: expected }],
    }));
    saveAcceptedBasket({ ...categorized(), total_cost: "15.44" }, storage);
    const summary = summarizeSavingsHistory(loadAcceptedBaskets(storage));
    expect(summary.totalSpent).toBe(35.44);
    expect(summary.byCategory).toEqual({ entries: [], unitemizedCents: 3544, unitemizedCount: 3 });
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
