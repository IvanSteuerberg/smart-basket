import { describe, expect, it } from "vitest";
import type { Recommendation } from "./api";
import type { UnifiedLine } from "./listStore";
import { alertSubjects, forgetUsual, loadUsual, rememberPlan, USUAL_KEY } from "./usual";

function storage(): Storage {
  const values = new Map<string, string>();
  return {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => void values.set(key, value),
    removeItem: (key: string) => void values.delete(key),
  } as Storage;
}

function plan(...lines: { canonical_id: number | null; product_id: number }[]): Recommendation {
  return { id: "r", stores: [{ lines }] } as unknown as Recommendation;
}

const MILK = { canonical_id: 7, product_id: 70 };
const MOP = { canonical_id: null, product_id: 90 };

describe("rememberPlan", () => {
  it("counts days, not the times a plan is computed", () => {
    const box = storage();
    rememberPlan(plan(MILK), new Date(2026, 11, 23), box);
    rememberPlan(plan(MILK, MOP), new Date(2026, 11, 23), box);
    expect(loadUsual(box).map((item) => item.times)).toEqual([1, 1]);
    rememberPlan(plan(MILK), new Date(2026, 11, 24), box);
    expect(loadUsual(box)[0]).toEqual({
      ...MILK,
      times: 2,
      last: "2026-12-24",
    });
  });

  it("learns a new habit when it is full, and forgets what is no longer bought", () => {
    const box = storage();
    const items = Array.from({ length: 200 }, (_, n) => ({
      canonical_id: 1000 + n,
      product_id: 1,
      times: 2,
      last: n === 0 ? "2026-01-01" : "2026-12-01",
    }));
    box.setItem(USUAL_KEY, JSON.stringify({ schema_version: 1, items }));
    rememberPlan(plan(MILK), new Date(2026, 11, 23), box);
    rememberPlan(plan(MILK), new Date(2026, 11, 24), box);
    const kept = loadUsual(box);
    expect(kept).toHaveLength(200);
    expect(kept.find((item) => item.canonical_id === MILK.canonical_id)?.times).toBe(2);
    expect(kept.some((item) => item.canonical_id === 1000)).toBe(false);
  });

  it("forgets everything when asked, and ignores what it cannot read", () => {
    const box = storage();
    rememberPlan(plan(MILK), new Date(2026, 11, 23), box);
    expect(forgetUsual(box)).toEqual([]);
    expect(loadUsual(box)).toEqual([]);
    box.setItem(USUAL_KEY, "{broken");
    expect(loadUsual(box)).toEqual([]);
    // One id the server refuses would leave the shopper without any alert.
    const good = { ...MILK, times: 1, last: "2026-12-23" };
    const ids = [{ product_id: 1.5 }, { product_id: -1 }, { canonical_id: 1e30 }, { times: null }];
    const items = [...ids.map((patch) => ({ ...good, ...patch })), good];
    box.setItem(USUAL_KEY, JSON.stringify({ schema_version: 1, items }));
    expect(loadUsual(box)).toEqual([good]);
  });
});

describe("alertSubjects", () => {
  it("asks for the general product when there is one and for the product otherwise", () => {
    const line = (values: Partial<UnifiedLine>) =>
      ({ canonicalId: null, productId: null, ...values }) as UnifiedLine;
    const usual = [
      { ...MILK, times: 1, last: "2026-12-23" },
      { ...MOP, times: 1, last: "2026-12-23" },
    ];
    expect(
      alertSubjects(usual, [line({ canonicalId: 7 }), line({ productId: 55 }), line({})]),
    ).toEqual({ products: [55, 90], canonicals: [7] });
  });
});
