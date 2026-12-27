import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { Product } from "../api";
import { closedChainsForDay, relatedOptions, swapPreview } from "../productSwap";
import {
  ProductAlternativesModal,
  ProductOptionRow,
  type ProductAlternativesModalProps,
  type ProductOptionRowProps,
} from "./ProductAlternativesModal";

function product(overrides: Partial<Product> = {}): Product {
  return {
    id: 101,
    name: "Plátano de Canarias",
    brand: "Hacendado",
    private_label: true,
    packaging: "Bolsa 1 kg",
    image_url: null,
    chain: "Mercadona",
    price: "1.99",
    unit_price: "1.99",
    base_unit: "kg",
    base_quantity: "1",
    canonical: null,
    ...overrides,
  };
}

function renderRow(overrides: Partial<ProductOptionRowProps> = {}): string {
  return renderToStaticMarkup(
    <ProductOptionRow
      product={product()}
      currentPacks={1}
      plannedChains={["mercadona"]}
      onSelect={() => undefined}
      {...overrides}
    />,
  );
}

function render(overrides: Partial<ProductAlternativesModalProps> = {}): string {
  return renderToStaticMarkup(
    <ProductAlternativesModal
      open
      canonicalId={11}
      lineId={0}
      currentProductIds={[101]}
      currentPacks={1}
      plannedChains={["mercadona"]}
      onSelect={() => undefined}
      onClose={() => undefined}
      {...overrides}
    />,
  );
}

describe("ProductAlternativesModal", () => {
  it("is a native dialog labelled by its heading, without redundant ARIA (M3)", () => {
    const html = render();
    expect(html).toMatch(/^<dialog /);
    const labelledBy = /aria-labelledby="([^"]+)"/.exec(html)?.[1];
    expect(labelledBy).toBeTruthy();
    expect(html).toContain(`<h2 id="${labelledBy}"`);
    expect(html).not.toContain('role="dialog"');
    expect(html).not.toContain("aria-modal");
    expect(html).not.toMatch(/<dialog[^>]*class="[^"]*\b(flex|block|grid)\b/);
  });

  it("offers both tabs in a connected segmented control (M3)", () => {
    const html = render();
    expect(html).toContain('role="group"');
    expect(html).toContain("Mismo producto");
    expect(html).toContain("Otras opciones parecidas");
    const pressed = html.match(/aria-pressed="(true|false)"/g) ?? [];
    expect(pressed).toHaveLength(2);
    expect(pressed[0]).toBe('aria-pressed="true"');
  });

  it("opens on the first tab and says it is loading the products", () => {
    const html = render();
    expect(html).toContain("Cargando opciones…");
    expect(html).not.toContain("Buscando opciones parecidas…");
  });

  it("explains that picking one option replaces every part of a mixed line", () => {
    const html = render({ currentProductIds: [101, 102], currentPacks: 3 });
    expect(html).toContain("sustituye a toda la combinación");
  });

  it("keeps every control at least 44px tall", () => {
    const html = render();
    const buttons = html.match(/<button[^>]*>/g) ?? [];
    expect(buttons.length).toBeGreaterThan(0);
    for (const button of buttons) expect(button).toContain("min-h-11");
  });

  it("never renders banned styles or dashes in its copy", () => {
    const html = render();
    expect(html).not.toMatch(/transition-all/);
    expect(html).not.toMatch(/bg-white|bg-stone-|text-slate-/);
    expect(html).not.toMatch(/text-\[0\.(7|65)rem\]/);
    expect(html).not.toMatch(/—| – /);
  });
});

describe("ProductOptionRow (M3)", () => {
  const kilo = { text: "Bizcocho", quantity: "1", unit: "kg", brand: null, private_label_ok: true } as const;

  it("finds compatible sizes beyond the first page without duplicating products", async () => {
    const calls: number[] = [];
    const diaper = (id: number, size: string) => product({ id, name: "Dodot T" + size,
      canonical: { id, name: "Pañales", category_name: "Pañales",
        category_key: "panales", exact_only: false } });
    const choices = await relatedOptions("panales", { product_name: "Pañales talla 4+" },
      (p) => p.id !== 62, async (page, size) => {
        calls.push(page);
        const items = page === 1 ? Array.from({ length: 60 }, (_, i) => diaper(i, "4"))
          : [diaper(59, "4"), diaper(60, "4+"), diaper(61, "4+"), diaper(62, "4+")];
        return { items, page, size, total: 64 };
      });
    expect(calls).toEqual([1, 2]);
    expect(choices.map((p) => p.id).slice(0, 3)).toEqual([60, 61, 0]);
    expect(new Set(choices.map((p) => p.id)).size).toBe(24);
  });

  it("keeps a single shelf request for products without a size", async () => {
    let calls = 0;
    await relatedOptions("leche", {}, () => true, async (page, size) => {
      calls++;
      expect(size).toBe(24);
      return { items: [product()], page, size, total: 350 };
    });
    expect(calls).toBe(1);
  });

  it("warns before a deliberate diaper size change even when both packs contain 48", () => {
    const show = (name: string, before = "Dodot T4+ (10-15 kg) 48 ud.") => renderRow({
      target: { product_name: before, base_unit: "ud", quantity_bought: "48" },
      product: product({ name, base_unit: "ud", pack_quantity: "48",
        canonical: { id: 1, name: "Pañales", category_name: "Pañales",
          category_key: "panales", exact_only: false } }),
    });
    expect(show("Pañales talla 4 48 uds")).toContain("Cambiarás de la talla 4+ a la 4.");
    expect(show("Pañales T5/6 48 uds")).toContain("Cambiarás de la talla 4+ a la 5-6.");
    expect(show("Pañales 48 uds")).toContain("La etiqueta no confirma la talla 4+.");
    expect(show("Pañales talla 4+ 48 uds")).not.toContain("Cambiarás");
    expect(show("Pañales T7 +15 kg", "Pañales talla 7")).not.toContain("Cambiarás");
  });

  it("shows packs, total content and shelf cost for the measured request", () => {
    const html = renderRow({ item: kilo, currentPacks: 3, product: product({
      base_quantity: "0.1", pack_quantity: "0.3", price: "1.20",
    }) });
    expect(html).toContain("4 envases · 1,2 kg");
    expect(html).toContain("4,80 € en total");
  });

  it("keeps the number of packs with a warning if an old response lacks the full content", () => {
    const html = renderRow({ item: kilo, currentPacks: 3 });
    expect(html).toContain("3 envases");
    expect(html).toContain("No se puede comparar la cantidad");
  });

  it("never silently caps a large order or offers a forbidden private label", () => {
    const tooMany = renderRow({ item: kilo, product: product({ pack_quantity: "0.01" }) });
    expect(tooMany).toContain('disabled=""');
    expect(tooMany).toContain("99 envases");
    const excluded = renderRow({ item: { ...kilo, private_label_ok: false } });
    expect(excluded).toContain('disabled=""');
    expect(excluded).toContain("Has excluido la marca blanca");
  });

  it("covers the original amount, using the whole pack and exact decimal arithmetic", () => {
    expect(swapPreview(kilo, 3, product({ pack_quantity: "1.7" })).packs).toBe(1);
    expect(swapPreview({ ...kilo, quantity: "2" }, 3, product({ pack_quantity: 1 })).packs).toBe(2);
    expect(swapPreview({ ...kilo, quantity: "0,07" }, 4, product({ pack_quantity: "0.01" })).packs).toBe(7);
    const grams = { ...kilo, unit: "g", quantity: "1700.8" } as const;
    expect(swapPreview(grams, 3, product({ pack_quantity: "0.8504" })).packs).toBe(2);
    expect(swapPreview({ ...grams, quantity: "1700.81" }, 3, product({ pack_quantity: "0.8504" })).packs).toBe(3);
    const drink = product({ base_unit: "l", pack_quantity: "0.75" });
    expect(swapPreview({ ...kilo, quantity: "1500", unit: "ml" }, 4, drink).packs).toBe(2);
    expect(swapPreview(kilo, 3, drink)).toMatchObject({ packs: 3, unmeasured: true });
    expect(swapPreview({ ...kilo, product_id: 5, quantity: "2", unit: "ud" }, 3, drink).packs).toBe(2);
    expect(swapPreview({ ...kilo, quantity: "12", unit: "ud" }, 1, drink).packs).toBe(1);
  });

  it("keeps a dozen eggs when swapping between boxes of six and twelve", () => {
    const item = { ...kilo, text: "Huevos", quantity: "12", unit: "ud" } as const;
    const target = { base_unit: "ud", quantity_requested: "12" } as const;
    const six = product({ base_unit: "ud", pack_quantity: "6", price: "2.57" });
    const dozen = product({ base_unit: "ud", pack_quantity: "12", price: "3.83" });
    const row = renderRow({ item, currentPacks: 1, product: six, target });
    expect(row).toContain("2 envases · 12 ud");
    expect(row).toContain("5,14 € en total");
    expect(render({ item, target })).toContain("Pedido de 12 ud.");
    expect(swapPreview(item, 2, dozen, target)).toMatchObject({ packs: 1, content: "12 ud" });
    expect(swapPreview(item, 1, { ...six, pack_quantity: "10" }, target).packs).toBe(2);
    expect(swapPreview(item, 1, { ...six, pack_quantity: null }, target).unmeasured).toBe(true);
    expect(swapPreview(item, 1, six).packs).toBe(1);
    expect(swapPreview(item, 1, six, { ...target, quantity_requested: null }).packs).toBe(1);
    expect(swapPreview(item, 1, six, { ...target, quantity_requested: "6" }).packs).toBe(1);
    expect(swapPreview({ ...item, product_id: 5 }, 12, six, target).packs).toBe(12);
  });

  it("uses the piece count even when the new pack is sold by weight", () => {
    const item = { ...kilo, text: "8 yogures", quantity: "8", unit: "ud" } as const;
    const target = { base_unit: "ud", quantity_requested: "8", quantity_bought: "8" } as const;
    const four = product({ base_unit: "kg", pack_quantity: "0.5", pack_pieces: 4 });
    const row = renderRow({ item, currentPacks: 1, product: four, target });
    expect(row).toContain("2 envases · 1 kg · 8 ud");
    expect(row).not.toContain("No se puede comparar la cantidad");
    expect(row).not.toContain("Llevarás");
    const unknown = swapPreview(item, 1, { ...four, pack_pieces: null }, target);
    expect(unknown).toMatchObject({ packs: 1, unmeasured: true, change: null });
  });

  it("shows a reduction before substituting a smaller box for a requested box", () => {
    const item = { ...kilo, text: "2 cajas de 12 huevos", quantity: "2", unit: "ud" } as const;
    const target = { base_unit: "ud", quantity_requested: null, quantity_bought: "24" } as const;
    const six = product({ base_unit: "ud", pack_quantity: "6" });
    const row = renderRow({ item, currentPacks: 2, product: six, target });
    expect(row).toContain("2 envases · 12 ud");
    expect(row).toContain("Llevarás menos que en tu plan (12 ud en lugar de 24 ud).");
  });

  it("shows the chain and the brand together, never one instead of the other", () => {
    const html = renderRow();
    expect(html).toContain("Hacendado · Mercadona");
    const withoutBrand = renderRow({ product: product({ brand: null }) });
    expect(withoutBrand).toContain("Mercadona");
    expect(withoutBrand).not.toContain("·");
  });

  it("uses the shopping weekday and leaves unknown or legacy schedules available", () => {
    const store = { code: "gadis", name: "Gadis", store_count: 1, product_count: 5, last_price_at: null };
    const chains = [{ ...store, closed_weekdays: [7] }, { ...store, code: "dia" }];
    expect(closedChainsForDay(chains, "2026-12-27")).toEqual(["gadis"]);
    expect(closedChainsForDay(chains, "2026-12-28")).toEqual([]);
    expect(closedChainsForDay(chains, "2026-02-29")).toEqual([]);
    expect(closedChainsForDay(chains)).toEqual([]);
    const html = renderRow({ product: product({ chain: "Gadis" }), closedChains: ["gadis"] });
    expect(html).toContain('disabled=""');
    expect(html).toContain("Gadis no abre el día de tu compra");
    expect(html).not.toContain("Otra cadena");
  });

  it("warns when the product belongs to a chain outside the plan", () => {
    const outside = renderRow({
      product: product({ chain: "Alimerka", brand: null }),
      plannedChains: ["mercadona"],
    });
    expect(outside).toContain("Otra cadena: puede añadir o cambiar tiendas en tu plan");

    const inside = renderRow({ plannedChains: ["alimerka", "mercadona"] });
    expect(inside).not.toContain("Otra cadena");
  });

  it("marks the product already in the plan with a clear label", () => {
    const current = renderRow({ current: true });
    expect(current).toContain("En tu plan actual");
    expect(current).toMatch(/border-\[var\(--accent-primary\)\]/);

    const other = renderRow({ current: false });
    expect(other).not.toContain("En tu plan actual");
  });

  it("prints price and unit price in tabular digits", () => {
    const html = renderRow();
    expect(html).toContain("1,99 €");
    expect(html).toContain("1,99 €/kg");
    expect(html).toMatch(/tabular-nums[^>]*>1,99 €/s);
  });

  it("keeps the select button at least 44px tall", () => {
    const html = renderRow();
    expect(html).toMatch(/<button[^>]*min-h-11[^>]*>/);
  });
});
