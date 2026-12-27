import { describe, expect, it } from "vitest";
import type { BasketLine, BasketStore, Recommendation } from "./api";
import { emptyProfile } from "./profile";
import {
  checkoutPlan, lineKey, newTrip, receiptCents, rememberPurchase, toggleLine, transferTrip, tripTotals,
} from "./shoppingTrip";
import { tripPhotoPaths } from "./tripPhotos";

const milk: BasketLine = {
  line_id: 0, text: "Leche", product_id: 12, product_ids: [12, 14], canonical_id: 27,
  exact_only: false, product_name: "Leche entera", brand: "Marca", image_url: null,
  packs: 2, quantity_bought: "2", cost: "2.20",
};
const bread = { ...milk, line_id: 1, text: "Pan", product_id: 22, product_ids: [22], cost: "1.15" };
const store: BasketStore = {
  store_id: 1, chain: "Dia", name: "Centro", address: null, lat: 42, lon: -5,
  position: 1, lines: [milk, bread], subtotal: "3.35",
};
const plan: Recommendation = {
  id: 21, total_cost: "3.35", stores: [store], engine_version: "1", data_as_of: null,
  minutes: "5", missing: [], route: [], explanation: "", degraded: false, flex_savings: null,
};

describe("in-store checklist", () => {
  it("only preloads distinct local product thumbnails, never external or non-photo addresses", () => {
    const own = "/api/photos/ab/" + "ab".repeat(16) + ".webp";
    const urls = [own, own, null, "/api/health", "/api/photos/../settings", own + "?x=1", "https://shop.test" + own];
    expect(tripPhotoPaths({ ...plan, stores: [
      { ...store, lines: urls.map((image_url) => ({ ...milk, image_url })) },
    ] })).toEqual([own]);
  });

  it("uses checked amounts only when requested, dropping the reference and empty stops", () => {
    const trip = { ...toggleLine(newTrip(plan), store, bread), partial: true, receipts: { "1": "1,20" } };
    const original = { ...plan, reference_cost: "4.00", savings: "0.65",
      stores: [store, { ...store, store_id: 2 }] };
    const purchased = checkoutPlan(trip, original);
    expect(purchased).toMatchObject({
      stores: [{ lines: [bread], subtotal: "1.15" }], total_cost: "1.15", reference_cost: null, savings: null,
    });
    expect(transferTrip(trip, original)).toEqual(trip);
    expect(transferTrip(trip, { ...original, id: 33 }).receipts).toEqual({});
    expect(checkoutPlan(toggleLine(trip, store, milk), original)).toBe(original);
    expect(tripTotals(trip, purchased.stores)).toMatchObject({ paidCents: 120, ready: true });
  });

  it("counts cents, requires the receipt and invalidates it when undoing a check", () => {
    const marked = toggleLine(toggleLine(newTrip(plan), store, milk), store, bread);
    expect(tripTotals(marked, [store])).toMatchObject({ picked: 2, estimatedCents: 335, ready: false });
    const paid = { ...marked, receipts: { "1": "3,09" } };
    expect(tripTotals(paid, [store])).toMatchObject({ paidCents: 309, ready: true });
    const undone = toggleLine(paid, store, milk);
    expect(undone.receipts).toEqual({});
    expect(tripTotals(undone, [store])).toMatchObject({ picked: 1, estimatedCents: 115, ready: false });
  });

  it("keeps the rest of the checks, but drops a changed mixed pack and its store receipt", () => {
    const trip = { ...newTrip(plan), checked: store.lines.map((l) => lineKey(store, l)), receipts: { "1": "3.35" } };
    const next = { ...store, lines: [{ ...milk, product_ids: [12, 15] }, bread] };
    expect(transferTrip(trip, { ...plan, id: 22, stores: [next] })).toMatchObject({
      id: "22", checked: [lineKey(store, bread)], receipts: {},
    });
    expect(transferTrip(trip, { ...plan, stores: [{ ...store, lines: [bread] }] }).receipts).toEqual({});
    expect(transferTrip(trip, { ...plan, stores: [{ ...store, store_id: 11 }] }).checked).toEqual([]);
    expect(transferTrip(trip, plan)).toEqual(trip);
    expect(lineKey(store, { ...milk, packs: 3 })).not.toBe(lineKey(store, milk));
  });

  it("does not count the same purchase twice as a habit", () => {
    const first = rememberPurchase(emptyProfile(), plan, "2026-12-27T18:00:00Z");
    const next = rememberPurchase(first, plan, "2026-12-27T19:00:00Z");
    expect(next.events).toHaveLength(2);
    expect(next.events[0]).toMatchObject({ term: "Leche", action: "accepted", canonical_id: 27 });
    expect(next.preferences).toEqual([]);
  });

  it.each(["-1", "3,456", "1.1.1", "1e2", "0.", "", "0,01 €"])("rejects %s", (amount) => {
    expect(receiptCents(amount)).toBeNull();
  });

  it("accepts zero and either decimal separator", () => {
    expect(["0", "0.29", "12,3", "2,05"].map(receiptCents)).toEqual([0, 29, 1230, 205]);
  });
});
