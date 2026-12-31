import { describe, expect, it } from "vitest";
import type { CanonicalCard, Product } from "./api";
import {
  canonicalLine,
  cartItemCount,
  cartReducer,
  clampQuantity,
  draftItemFromCartLine,
  draftItemsFromCart,
  genericLine,
  MAX_QUANTITY,
  specificLine,
  viewLine,
  viewLineName,
  withCartDefaults,
  type CartLine,
  type ViewLineInput,
} from "./cart";
import { toRequestItem } from "./draft";
import { listReducer, migrateCartToUnified, toDraftItems } from "./listStore";
import { readRepeatItems, repeatDraft } from "./repeatPurchase";

function product(overrides: Partial<Product> = {}): Product {
  return {
    id: 1,
    name: "Leche entera 1 L",
    brand: "Pascual",
    private_label: false,
    packaging: "Botella 1 L",
    image_url: "https://photos.test/leche.png",
    chain: "mercadona",
    price: "1.15",
    unit_price: "1.15",
    base_unit: "l",
    base_quantity: "1",
    canonical: {
      id: 10,
      name: "Leche entera",
      category_key: "leche-entera",
      category_name: "Leche entera",
      exact_only: false,
    },
    ...overrides,
  };
}

function line(overrides: Partial<CartLine> = {}): CartLine {
  return { ...specificLine(product()), ...overrides };
}

describe("specificLine", () => {
  it("keeps the product identity and its canonical category", () => {
    const added = specificLine(product());

    expect(added.product_id).toBe(1);
    expect(added.name).toBe("Leche entera 1 L");
    expect(added.brand).toBe("Pascual");
    expect(added.packaging).toBe("Botella 1 L");
    expect(added.category_key).toBe("leche-entera");
    expect(added.quantity).toBe(1);
  });

  it("keeps an unassigned product exact with any brand, on restore and on repeat", () => {
    const added = specificLine(product({ canonical: null }), true);

    expect(added.product_id).toBe(1);
    expect(added.category_key).toBeNull();
    expect(added.category_name).toBeNull();
    expect(added).toMatchObject({ exact_only: true, accept: "exact" });
    const draft = toDraftItems(migrateCartToUnified([added]));
    const [restored] = migrateCartToUnified([], draft);
    expect(restored).toMatchObject({ exactOnly: true, pinBrand: true });
    const request = toRequestItem(draft[0]);
    expect(request).toMatchObject({ product_id: 1, unit: "ud", accept: "exact" });
    const receipt = readRepeatItems([{ ...request, exact_only: true }], 1)!;
    const repeated = migrateCartToUnified([], repeatDraft(receipt));
    const changed = listReducer(repeated, {
      type: "setPinBrand", id: repeated[0].id, pinBrand: false,
    });
    expect(changed[0].exactOnly).toBe(true);
    expect(toDraftItems(changed).map(toRequestItem)).toEqual([request]);
  });
});

describe("genericLine", () => {
  it("uses the canonical name and category, with the photo it was added from", () => {
    const added = genericLine(product());

    expect(added).not.toBeNull();
    expect(added?.product_id).toBeNull();
    expect(added?.name).toBe("Leche entera");
    expect(added?.category_key).toBe("leche-entera");
    expect(added?.image_url).toBe("https://photos.test/leche.png");
    expect(added?.brand).toBeNull();
  });

  it("is not possible without a canonical", () => {
    expect(genericLine(product({ canonical: null }))).toBeNull();
  });
});

describe("viewLine", () => {
  function view(overrides: Partial<ViewLineInput> = {}): ViewLineInput {
    return {
      family: "quesos",
      familyName: "Quesos",
      nav: "curados",
      navName: "Curados",
      values: [{ key: "tipo:curado", label: "Curado" }],
      imageUrl: null,
      ...overrides,
    };
  }

  it("accepts any product of the view, with its family, section and values", () => {
    const values = [
      { key: "tipo:lonchas", label: "En lonchas" },
      { key: "leche:de_vaca", label: "De vaca" },
    ];
    const added = viewLine(view({ values }));

    expect(added.product_id).toBeNull();
    expect(added.category_key).toBe("quesos");
    expect(added.category_name).toBe("Quesos");
    expect(added.accept).toBe("equivalent");
    expect(added.brand).toBeNull();
    expect(added.family).toBe("quesos");
    expect(added.nav).toBe("curados");
    expect(added.values).toEqual(["tipo:lonchas", "leche:de_vaca"]);
  });

  it("names the view with its family, section and values", () => {
    expect(
      viewLineName(
        view({
          navName: "En lonchas",
          values: [{ key: "leche:de_vaca", label: "De vaca" }],
        }),
      ),
    ).toBe("Quesos · En lonchas · De vaca");
    expect(viewLineName(view({ values: [] }))).toBe("Quesos · Curados");
    expect(viewLineName(view({ nav: null, navName: null, values: [] }))).toBe(
      "Quesos (cualquiera)",
    );
  });

  it("sums the quantity of the same view instead of repeating it", () => {
    const next = cartReducer([viewLine(view())], { type: "add", line: viewLine(view()) });

    expect(next).toHaveLength(1);
    expect(next[0].quantity).toBe(2);
  });

  it("keeps two views of the same family apart when their values differ", () => {
    const other = viewLine(view({ values: [{ key: "tipo:fresco", label: "Fresco" }] }));
    const next = cartReducer([viewLine(view())], { type: "add", line: other });

    expect(next).toHaveLength(2);
  });

  it("keeps a view line and a canonical line of its family apart", () => {
    const canonical = canonicalLine({
      id: 10,
      name: "Quesos",
      category_key: "quesos",
      category_name: "Quesos",
      image_url: null,
      from_price: "2.00",
      from_unit_price: "10.00",
      base_unit: "kg",
      product_count: 3,
      chains: ["dia"],
      exact_only: false,
    });
    const next = cartReducer([viewLine(view({ nav: null, navName: null, values: [] }))], {
      type: "add",
      line: canonical,
    });

    expect(next).toHaveLength(2);
  });

  it("carries the view to the draft item and to the request", () => {
    const draft = draftItemFromCartLine(viewLine(view()));

    expect(draft).toMatchObject({
      categoryKey: "quesos",
      family: "quesos",
      nav: "curados",
      values: ["tipo:curado"],
    });
    expect(toRequestItem(draft!)).toMatchObject({
      category_key: "quesos",
      accept: "equivalent",
      family: "quesos",
      nav: "curados",
      values: ["tipo:curado"],
    });
  });

  it("reads a line saved before the view fields existed", () => {
    const legacy = {
      id: "old",
      product_id: 1,
      name: "Leche entera 1 L",
      brand: "Pascual",
      packaging: null,
      image_url: null,
      category_key: "leche-entera",
      category_name: "Leche entera",
      quantity: 2,
    };

    expect(withCartDefaults(legacy)).toMatchObject({
      family: null,
      nav: null,
      values: [],
      accept: "exact",
      locked: false,
      exact_only: false,
    });
  });
});

describe("accept mode and padlock", () => {
  it("adds a specific product as exact, or as equivalent while the switch is on", () => {
    expect(specificLine(product()).accept).toBe("exact");
    expect(specificLine(product()).locked).toBe(false);
    expect(specificLine(product(), true).accept).toBe("equivalent");
  });

  it("adds a generic line as equivalent", () => {
    expect(genericLine(product())?.accept).toBe("equivalent");
  });

  it("builds a generic line from a canonical card", () => {
    const card: CanonicalCard = {
      id: 10,
      name: "Leche entera",
      category_key: "leche-entera",
      category_name: "Leche entera",
      image_url: "https://photos.test/leche.png",
      from_price: "1.05",
      from_unit_price: "1.05",
      base_unit: "l",
      product_count: 4,
      chains: ["mercadona", "dia"],
      exact_only: false,
    };

    const added = canonicalLine(card);

    expect(added.product_id).toBeNull();
    expect(added.name).toBe("Leche entera");
    expect(added.category_key).toBe("leche-entera");
    expect(added.image_url).toBe(card.image_url);
    expect(added.accept).toBe("equivalent");
    expect(added.locked).toBe(false);
  });

  it("changes the accept mode of one line", () => {
    const current = [line({ id: "a" }), line({ id: "b", product_id: 2 })];
    const next = cartReducer(current, { type: "setAccept", id: "a", accept: "equivalent" });

    expect(next[0].accept).toBe("equivalent");
    expect(next[1].accept).toBe("exact");
  });

  it("keeps a line of a category with shades exact whatever the selector or the switch say", () => {
    const tinte = line({ id: "t", exact_only: true });
    const loose = line({ id: "b", product_id: 2 });

    const afterSelector = cartReducer([tinte], { type: "setAccept", id: "t", accept: "equivalent" });
    expect(afterSelector[0].accept).toBe("exact");

    const afterSwitch = cartReducer([tinte, loose], { type: "anyBrand" });
    expect(afterSwitch[0].accept).toBe("exact");
    expect(afterSwitch[1].accept).toBe("equivalent");
  });

  it("adds a product of a category with shades as exact, even with the switch on", () => {
    const shades = product({ canonical: { ...product().canonical!, exact_only: true } });
    const added = specificLine(shades, true);

    expect(added.exact_only).toBe(true);
    expect(added.accept).toBe("exact");
    expect(specificLine(product()).exact_only).toBe(false);
  });

  it("offers no generic line for a product with shades", () => {
    const shades = product({ canonical: { ...product().canonical!, exact_only: true } });

    expect(genericLine(shades)).toBeNull();
  });

  it("sends a concrete line of a category with shades as exactOnly", () => {
    const [draft] = draftItemsFromCart([line({ exact_only: true })]);

    expect(draft.exactOnly).toBe(true);
    expect(draft.productId).toBe(1);
  });

  it("pins a line as this product and releases it without touching its choice", () => {
    const current = [line({ id: "a", accept: "equivalent" })];
    const pinned = cartReducer(current, { type: "toggleLock", id: "a" });

    expect(pinned[0].locked).toBe(true);
    expect(pinned[0].accept).toBe("exact");

    const released = cartReducer(
      cartReducer(pinned, { type: "setAccept", id: "a", accept: "equivalent" }),
      { type: "toggleLock", id: "a" },
    );
    expect(released[0].locked).toBe(false);
    expect(released[0].accept).toBe("equivalent");
  });

  it("leaves pinned and generic lines alone when any brand is on", () => {
    const current = [
      line({ id: "a" }),
      line({ id: "b", product_id: 2, locked: true }),
      line({ id: "c", product_id: null, category_key: "pan" }),
    ];
    const next = cartReducer(current, { type: "anyBrand" });

    expect(next[0].accept).toBe("equivalent");
    expect(next[1].accept).toBe("exact");
    expect(next[2]).toBe(current[2]);
  });
});

describe("cartReducer", () => {
  it("appends a new line with a quantity of one", () => {
    const next = cartReducer([], { type: "add", line: line({ id: "a" }) });

    expect(next).toHaveLength(1);
    expect(next[0].quantity).toBe(1);
  });

  it("increments the same specific product instead of repeating it", () => {
    const first = line({ id: "a", quantity: 2 });
    const next = cartReducer([first], { type: "add", line: line({ id: "b" }) });

    expect(next).toHaveLength(1);
    expect(next[0].id).toBe("a");
    expect(next[0].quantity).toBe(3);
  });

  it("merges generic lines of the same category", () => {
    const first = line({ id: "a", product_id: null, category_key: "leche-entera" });
    const next = cartReducer([first], {
      type: "add",
      line: line({ id: "b", product_id: null, category_key: "leche-entera" }),
    });

    expect(next).toHaveLength(1);
    expect(next[0].quantity).toBe(2);
  });

  it("keeps a generic line and a specific line apart", () => {
    const generic = line({ id: "a", product_id: null });
    const next = cartReducer([generic], { type: "add", line: line({ id: "b" }) });

    expect(next).toHaveLength(2);
  });

  it("sets a quantity and never goes below one", () => {
    const current = [line({ id: "a" })];
    expect(cartReducer(current, { type: "setQuantity", id: "a", quantity: 4 })[0].quantity).toBe(4);
    expect(cartReducer(current, { type: "setQuantity", id: "a", quantity: 0 })[0].quantity).toBe(1);
  });

  it("removes a line and clears the cart", () => {
    const current = [line({ id: "a" }), line({ id: "b", product_id: 2 })];
    expect(cartReducer(current, { type: "remove", id: "a" })).toHaveLength(1);
    expect(cartReducer(current, { type: "clear" })).toEqual([]);
  });
});

describe("clampQuantity", () => {
  it("keeps whole units within the allowed range", () => {
    expect(clampQuantity(2.4)).toBe(2);
    expect(clampQuantity(-3)).toBe(1);
    expect(clampQuantity(MAX_QUANTITY + 10)).toBe(MAX_QUANTITY);
    expect(clampQuantity(Number.NaN)).toBe(1);
  });
});

describe("cartItemCount", () => {
  it("adds up the units of every line", () => {
    expect(cartItemCount([line({ quantity: 2 }), line({ id: "b", quantity: 3 })])).toBe(5);
    expect(cartItemCount([])).toBe(0);
  });
});

describe("draftItemsFromCart", () => {
  it("sends a specific line as that product, exact, in packs", () => {
    const source = line({ quantity: 2 });
    const draft = draftItemFromCartLine(source);

    expect(draft).not.toBeNull();
    expect(draft?.categoryKey).toBe("leche-entera");
    expect(draft?.categoryName).toBe("Leche entera");
    const request = toRequestItem(draft!);
    expect(request.product_id).toBe(source.product_id);
    expect(request.accept).toBe("exact");
    expect(request.category_key).toBeUndefined();
    expect(request.brand).toBeNull();
    expect(request.quantity).toBe("2");
    expect(request.unit).toBe("ud");
  });

  it("carries the accept mode and the padlock of the line", () => {
    const draft = draftItemFromCartLine(line({ accept: "equivalent", locked: true }));

    expect(draft?.accept).toBe("equivalent");
    expect(draft?.locked).toBe(true);
    expect(toRequestItem(draft!).accept).toBe("equivalent");
  });

  it("sends a generic line without a brand", () => {
    const draft = draftItemFromCartLine(
      line({ product_id: null, name: "Leche entera", brand: null }),
    );

    expect(draft?.categoryKey).toBe("leche-entera");
    expect(draft?.text).toBe("Leche entera");
    expect(toRequestItem(draft!).brand).toBeNull();
  });

  it("drops lines without a category", () => {
    const classified = line({ id: "a" });
    const unclassified = line({ id: "b", product_id: 2, category_key: null });

    expect(draftItemsFromCart([classified, unclassified])).toHaveLength(1);
    expect(draftItemsFromCart([unclassified])).toEqual([]);
  });

  it("preserves the brand of a navigation view line and distinguishes views by brand", () => {
    const branded = viewLine({
      family: "quesos",
      familyName: "Quesos",
      nav: "curados",
      navName: "Curados",
      values: [{ key: "tipo_leche:oveja", label: "De oveja" }],
      brand: "García Baquero",
      imageUrl: null,
    });
    const plain = viewLine({
      family: "quesos",
      familyName: "Quesos",
      nav: "curados",
      navName: "Curados",
      values: [{ key: "tipo_leche:oveja", label: "De oveja" }],
      brand: null,
      imageUrl: null,
    });

    expect(branded.name).toBe("Quesos · Curados · De oveja · García Baquero");
    expect(branded.brand).toBe("García Baquero");
    expect(cartReducer([branded], { type: "add", line: plain })).toHaveLength(2);
    const draft = draftItemFromCartLine(branded);
    expect(draft?.brand).toBe("García Baquero");
    expect(toRequestItem(draft!).brand).toBe("García Baquero");
  });
});
