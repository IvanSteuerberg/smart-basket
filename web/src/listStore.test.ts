import { describe, expect, it } from "vitest";
import { toRequestItem, GENERIC_DEFAULTS, type DraftItem } from "./draft";
import type { CartLine } from "./cart";
import type { Product } from "./api";
import { readRepeatItems, repeatDraft } from "./repeatPurchase";
import {
  combinedOfferLine,
  conflictingOffers,
  listReducer,
  migrateCartToUnified,
  toDraftItems,
  unifiedLineCount,
  varietyLine,
  type UnifiedLine,
  withProduct,
} from "./listStore";

function line(overrides: Partial<UnifiedLine> = {}): UnifiedLine {
  return {
    id: "l1",
    text: "Leche entera",
    categoryKey: "leche-entera",
    categoryName: "Leche entera",
    productId: null,
    brand: "",
    packaging: null,
    imageUrl: null,
    quantity: "1",
    unit: "ud",
    privateLabelOk: true,
    pinBrand: false,
    exactOnly: false,
    options: [],
    generic: false,
    genericKey: null,
    usual: false,
    canonicalId: null,
    family: null,
    nav: null,
    values: [],
    ...overrides,
  };
}

function cartLine(overrides: Partial<CartLine> = {}): CartLine {
  return {
    id: "c1",
    product_id: 5,
    name: "Leche Pascual 1 L",
    brand: "Pascual",
    packaging: "1 L",
    image_url: null,
    category_key: "leche-entera",
    category_name: "Leche entera",
    quantity: 2,
    accept: "exact",
    locked: false,
    exact_only: false,
    canonical_id: null,
    family: null,
    nav: null,
    values: [],
    ...overrides,
  };
}

function draftItem(overrides: Partial<DraftItem> = {}): DraftItem {
  return {
    id: "d1",
    text: "arroz",
    categoryKey: "arroz",
    categoryName: "Arroz",
    quantity: "500",
    unit: "g",
    brand: "",
    privateLabelOk: true,
    ...GENERIC_DEFAULTS,
    ...overrides,
  };
}

describe("reviewed varieties", () => {
  const product: Product = {
    id: 8, name: "Batido", brand: "Marca", packaging: "6 × 200 ml", private_label: false,
    image_url: "offer.jpg", price: "1.50", unit_price: null, base_unit: "l", base_quantity: "1.2",
    canonical: null, chain: "eleclerc",
  };
  const strawberry = {
    key: "a".repeat(32), name: "Batido de fresa 6 × 200 ml", label: "Fresa",
    image_url: "fresa.jpg", canonical: {
      id: 12, category_key: "batido", category_name: "Batidos", name: "Batido de fresa",
      exact_only: false,
    },
  };
  const vanilla = {
    key: "b".repeat(32), name: "Batido de vainilla 6 × 200 ml", label: "Vainilla",
    image_url: null, canonical: null,
  };

  it("pins a reviewed choice and retains the key through drafts and repeated trips", () => {
    const first = varietyLine(product, strawberry);
    expect(first).toMatchObject({
      productId: 8, pinBrand: true, exactOnly: false, imageUrl: "fresa.jpg",
      text: strawberry.name, categoryKey: "batido",
    });
    const restored = migrateCartToUnified([], toDraftItems([first]));
    const [item] = toDraftItems(restored);
    const request = toRequestItem(item);
    expect(request).toMatchObject({
      product_id: 8, variety_key: strawberry.key, text: strawberry.name, accept: "exact",
    });
    expect(request).not.toHaveProperty("canonical_id");
    const repeat = readRepeatItems([request], 1)!;
    expect(repeatDraft(repeat).map(toRequestItem)).toEqual([request]);
    expect(readRepeatItems([{ ...request, variety_key: "bad" }], 1)).toBeUndefined();
    expect(readRepeatItems([request, { ...request, variety_key: vanilla.key }], 2)).toBeUndefined();
    expect(readRepeatItems([request, { ...request, variety_key: undefined }], 2)).toBeUndefined();
    expect(readRepeatItems([{ ...request, product_id: null, category_key: "batido" }], 1)).toBeUndefined();
    const any = listReducer(restored, { type: "setPinBrand", id: first.id, pinBrand: false });
    expect(toRequestItem(toDraftItems(any)[0])).toMatchObject({
      accept: "equivalent", variety_key: strawberry.key,
    });
    expect(toRequestItem({ ...item, productId: null })).not.toHaveProperty("variety_key");
  });

  it("counts the same choice, refuses implicit changes and preserves quantity on a switch", () => {
    const first = varietyLine(product, strawberry);
    const second = varietyLine(product, vanilla);
    const two = listReducer([first], { type: "add", line: varietyLine(product, strawberry) });
    expect(two).toEqual([{ ...first, quantity: "2" }]);
    expect(listReducer(two, { type: "add", line: second })).toEqual(two);
    const plain = line({ productId: 8 });
    expect(listReducer([], { type: "replace", lines: [first, first] })).toEqual(two);
    const mixed = migrateCartToUnified([cartLine({ product_id: 8 })], toDraftItems([first, second]));
    expect(mixed.map((item) => item.varietyKey)).toEqual([undefined, strawberry.key, vanilla.key]);
    expect(conflictingOffers(mixed)).toEqual(new Set([8]));
    expect(listReducer([], { type: "replace", lines: mixed })).toEqual(mixed);
    expect(listReducer(two, { type: "add", line: plain })).toEqual(two);
    expect(listReducer([plain], { type: "add", line: second })).toEqual([plain]);
    const next = listReducer(two, { type: "changeVariety", id: first.id, line: second });
    expect(next).toEqual([{ ...second, id: first.id, quantity: "2" }]);
    expect(next[0]).toMatchObject({ exactOnly: true, imageUrl: null, pinBrand: true });
    expect(listReducer(next, { type: "setPinBrand", id: first.id, pinBrand: false })).toEqual(next);
  });

  it("applies an explicit choice to all repeated packs without changing other lines", () => {
    const plain = { text: product.name, quantity: "1", product_id: product.id,
      brand: null, unit: "ud", accept: "exact", private_label_ok: false };
    const items = readRepeatItems([plain, { ...plain, quantity: "2" }], 2)!;
    const [first, second] = migrateCartToUnified([], repeatDraft(items));
    const other = line({ id: "other", productId: 7 });
    expect(combinedOfferLine([first, second])?.quantity).toBe("3");
    const updated = listReducer([first, other, second], {
      type: "changeVariety", id: first.id, line: varietyLine(product, strawberry),
    });
    expect(updated).toHaveLength(2);
    expect(updated[1]).toBe(other);
    expect(updated[0]).toMatchObject({
      quantity: "3", id: first.id, privateLabelOk: false, varietyKey: strawberry.key,
    });
    const restored = migrateCartToUnified([], toDraftItems(updated));
    expect(readRepeatItems(toDraftItems(restored).map(toRequestItem), 2)?.[0])
      .toMatchObject({ quantity: "3", variety_key: strawberry.key });
  });

  it("never drops conflicting flavours, filters or quantities over the limit on restore", () => {
    const first = varietyLine(product, strawberry);
    for (const other of [
      varietyLine(product, vanilla),
      { ...first, id: "b", privateLabelOk: false },
      { ...first, id: "b", variants: ["sin_gluten"] },
      { ...first, id: "b", pinBrand: false },
      { ...first, id: "b", quantity: "99" },
    ]) {
      const restored = migrateCartToUnified([], toDraftItems([first, other]));
      expect(restored).toHaveLength(2);
      expect(combinedOfferLine(restored)).toBeNull();
      expect(conflictingOffers(restored)).toEqual(new Set([8]));
      expect(listReducer(restored, { type: "changeVariety", id: first.id, line: first })).toEqual(restored);
      const resolved = listReducer(restored, { type: "remove", id: other.id });
      expect(conflictingOffers(resolved).size).toBe(0);
    }
  });
});

describe("listReducer", () => {
  it("merges the same generic category and sums quantities", () => {
    const once = listReducer([], { type: "add", line: line() });
    const twice = listReducer(once, { type: "add", line: line({ id: "l2", quantity: "2" }) });
    expect(twice).toHaveLength(1);
    expect(twice[0].quantity).toBe("3");
  });

  it("tells the cards of a category by their canonical", () => {
    const one = listReducer([], { type: "add", line: line({ canonicalId: 1 }) });
    const other = listReducer(one, { type: "add", line: line({ id: "l2", canonicalId: 2 }) });
    expect(other).toHaveLength(2);
    const again = listReducer(other, { type: "add", line: line({ id: "l3", canonicalId: 2 }) });
    expect(again.map((item) => item.quantity)).toEqual(["1", "2"]);
  });

  it("keeps two articles of the same category apart", () => {
    const one = listReducer([], { type: "add", line: line({ text: "Yogur natural" }) });
    const two = listReducer(one, {
      type: "add",
      line: line({ id: "l2", text: "Yogur griego natural" }),
    });
    expect(two.map((item) => item.text)).toEqual(["Yogur natural", "Yogur griego natural"]);
  });

  it("merges the same view and keeps views of the same family with other values apart", () => {
    const view = line({
      categoryKey: "quesos",
      categoryName: "Quesos",
      productId: null,
      pinBrand: false,
      family: "quesos",
      nav: "curados",
      values: ["tipo:curado"],
    });
    const twice = listReducer(
      listReducer([], { type: "add", line: view }),
      { type: "add", line: { ...view, id: "l2", quantity: "2" } },
    );
    expect(twice).toHaveLength(1);
    expect(twice[0].quantity).toBe("3");

    const other = listReducer(twice, {
      type: "add",
      line: { ...view, id: "l3", values: ["tipo:fresco"] },
    });
    expect(other).toHaveLength(2);
  });

  it("keeps a concrete product apart from its generic category", () => {
    const lines = listReducer(
      listReducer([], { type: "add", line: line() }),
      { type: "add", line: line({ id: "l2", productId: 9, pinBrand: true }) },
    );
    expect(lines).toHaveLength(2);
  });

  it("clamps pack quantities and keeps decimals for weights", () => {
    const packs = listReducer([line()], { type: "setQuantity", id: "l1", quantity: "500" });
    expect(packs[0].quantity).toBe("99");
    const kilos = listReducer([line({ unit: "kg" })], {
      type: "setQuantity",
      id: "l1",
      quantity: "1,5",
    });
    expect(kilos[0].quantity).toBe("1.5");
  });

  it("never unpins a line of shades", () => {
    const lines = listReducer([line({ productId: 1, exactOnly: true, pinBrand: true })], {
      type: "setPinBrand",
      id: "l1",
      pinBrand: false,
    });
    expect(lines[0].pinBrand).toBe(true);
  });

  it("removes, updates and clears", () => {
    const lines = [line(), line({ id: "l2" })];
    expect(listReducer(lines, { type: "remove", id: "l1" })).toHaveLength(1);
    expect(listReducer(lines, { type: "update", id: "l2", patch: { text: "x" } })[1].text).toBe("x");
    expect(listReducer(lines, { type: "clear" })).toEqual([]);
  });
});

describe("withProduct", () => {
  const replacement: Product = {
    id: 99, name: "Arroz en bolsas", brand: "Marca", packaging: "250 g", image_url: "/rice.webp",
    private_label: false, chain: "Dia", price: "1.25", unit_price: "5", base_quantity: "0.25",
    pack_quantity: "0.25", base_unit: "kg", canonical: null,
  };

  it("pins the pack count shown for a line written by weight", () => {
    const rice = line({ productId: null, quantity: "500", unit: "g", canonicalId: 7 });
    const swapped = withProduct(rice, replacement, 2);
    expect(swapped).toMatchObject({ productId: 99, quantity: "2", unit: "ud", canonicalId: null });
    expect(toRequestItem(toDraftItems([swapped])[0])).toEqual({
      product_id: 99, quantity: "2", unit: "ud", text: replacement.name, accept: "exact",
      private_label_ok: true, brand: null,
    });
  });

  it("replaces the old brand, picture and filters while keeping the shopper's restrictions", () => {
    const previous = line({
      productId: 1, quantity: "3", unit: "ud", privateLabelOk: false, variants: ["sin_lactosa"],
      brand: "Old", family: "milk", nav: "whole", values: ["animal:cow"], imageUrl: "/milk.webp",
    });
    const swapped = withProduct(previous, replacement, 3);
    expect(swapped).toMatchObject({
      id: previous.id, quantity: "3", brand: "Marca", imageUrl: "/rice.webp", privateLabelOk: false,
      categoryKey: null, family: null, nav: null, values: [], pinBrand: true,
    });
    expect(swapped.variants).toBeUndefined();
  });
});

describe("migrateCartToUnified", () => {
  it("merges cart lines and draft items into one list", () => {
    const lines = migrateCartToUnified([cartLine()], [draftItem()]);
    expect(lines).toHaveLength(2);
    expect(lines[0]).toMatchObject({ productId: 5, pinBrand: true, quantity: "2", unit: "ud" });
    expect(lines[1]).toMatchObject({ productId: null, pinBrand: false, unit: "g" });
  });

  it("reads generic cart lines as not pinned", () => {
    const [generic] = migrateCartToUnified([
      cartLine({ product_id: null, brand: null, accept: "equivalent" }),
    ]);
    expect(generic).toMatchObject({ productId: null, pinBrand: false, brand: "" });
  });

  it("preserves brand on navigation view cart lines and keeps distinct brands apart", () => {
    const viewBrandA = cartLine({
      id: "v1",
      product_id: null,
      name: "Quesos · García Baquero",
      brand: "García Baquero",
      accept: "equivalent",
      family: "quesos",
      nav: "queso_curado",
      values: ["leche:oveja"],
    });
    const [unified] = migrateCartToUnified([viewBrandA], []);
    expect(unified).toMatchObject({
      productId: null,
      brand: "García Baquero",
      family: "quesos",
      nav: "queso_curado",
      values: ["leche:oveja"],
    });
    const [draft] = toDraftItems([unified]);
    expect(toRequestItem(draft)).toMatchObject({
      family: "quesos",
      nav: "queso_curado",
      values: ["leche:oveja"],
      brand: "García Baquero",
    });
    const combined = listReducer([unified], {
      type: "add",
      line: { ...unified, id: "v2", brand: "El Ventero" },
    });
    expect(combined).toHaveLength(2);
  });
});

describe("toDraftItems", () => {
  it("maps the brand switch to accept and locked", () => {
    const [pinnedItem, anyBrand, generic] = toDraftItems([
      line({ productId: 5, pinBrand: true }),
      line({ id: "l2", productId: 5, pinBrand: false }),
      line({ id: "l3" }),
    ]);
    expect(pinnedItem).toMatchObject({ accept: "exact", locked: true });
    expect(anyBrand).toMatchObject({ accept: "equivalent", locked: false });
    expect(generic).toMatchObject({ accept: "equivalent", locked: false, productId: null });
  });

  it("sends a shades line as exact and builds a valid request item", () => {
    const [item] = toDraftItems([line({ productId: 7, exactOnly: true, quantity: "2" })]);
    expect(item.accept).toBe("exact");
    expect(toRequestItem(item)).toMatchObject({ product_id: 7, accept: "exact", unit: "ud" });
  });
});

describe("unifiedLineCount", () => {
  it("counts products, not their units", () => {
    expect(unifiedLineCount([])).toBe(0);
    expect(
      unifiedLineCount([line({ quantity: "3" }), line({ id: "l2", unit: "kg", quantity: "1.5" })]),
    ).toBe(2);
  });
});
