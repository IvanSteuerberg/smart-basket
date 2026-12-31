import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ProductDetail } from "../api";
import { FlyerPrice, VarietyGallery } from "./ProductPage";

it("presents the individual photos as previews of the same item", () => {
  const photos = [
    { label: "Naranja", image_url: "/api/photos/a1/a1.webp" },
    { label: "Limón", image_url: "/api/photos/b2/b2.webp" },
  ];
  const markup = renderToStaticMarkup(<VarietyGallery title="Refresco" photos={photos} />);
  expect(markup).toContain('aria-label="Fotos de las variedades"');
  expect(markup).toContain('alt="Refresco · Naranja"');
  expect(markup).toContain('aria-label="Ver foto de Limón"');
  expect(markup.match(/aria-pressed="true"/g)).toHaveLength(1);
  expect(markup).not.toContain("Añadir");
});

const url = "https://viewer.ipaper.io/el-corte-ingles/2026/eci/gc/ofertivos/supermercado/1216/ecisupermercado1226q2/?page=30";
const ad = { price: "2.45", valid_from: "2026-12-16", valid_until: "2026-12-31", page: 30, url };
function render(value?: ProductDetail["advertised_price"], chain = "El Corte Inglés", price = "3.20") {
  return renderToStaticMarkup(<FlyerPrice chain={chain} price={price} advertised_price={value} />);
}

describe("ECI flyer reference", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-27T12:00:00Z"));
  });
  afterEach(() => { vi.useRealTimers(); });

  it("only shows evidence for this chain when provided", () => {
    expect(render()).toBe("");
    expect(render(null)).toBe("");
    expect(render(ad, "Carrefour")).toBe("");
    expect(render(ad, "elcorteingles")).toContain("2,45 € por envase");
  });

  it("links to a matching flyer without repeating the price or speculating about delivery", () => {
    const markup = render(ad, "El Corte Inglés", "2.450");
    expect(markup).toContain("Ver folleto");
    expect(markup).toContain("página 30");
    expect(markup).not.toContain("2,45");
    expect(markup).not.toMatch(/envío|sin confirmar/i);
  });

  it("uses the first and last day in León, including the last minute", () => {
    vi.setSystemTime(new Date("2026-12-15T22:59:59Z"));
    expect(render(ad)).toBe("");
    vi.setSystemTime(new Date("2026-12-15T23:00:00Z"));
    expect(render(ad)).toContain("16 de diciembre");
    vi.setSystemTime(new Date("2026-12-31T22:59:59Z"));
    expect(render(ad)).toContain("31 de diciembre");
    vi.setSystemTime(new Date("2026-12-31T23:00:00Z"));
    expect(render(ad)).toBe("");
  });

  it.each([
    url.replace("https:", "http:"),
    url.replace(".io/", ".io.example/"),
    url.replace(".io/", ".io@other.example/"),
    url.replace("el-corte-ingles", "other"),
    url.replace("1216", ".."),
    url.replace("1216", "%2e%2e"),
    url.replace("page=30", "page=31"),
    url + "&to=other",
    url + "#fragment",
  ])("rejects links outside the declared flyer page (%s)", (other) => {
    expect(render({ ...ad, url: other })).toBe("");
  });

  it("allows another edition and rejects malformed evidence", () => {
    expect(render({ ...ad, url: url.replace("1226q2", "1226-q1") })).toContain("página 30");
    expect(render({ ...ad, valid_from: "2026-02-31" })).toBe("");
    expect(render({ ...ad, valid_until: "not-a-date" })).toBe("");
    expect(render({ ...ad, price: "NaN" })).toBe("");
    expect(render({ ...ad, price: "0" })).toBe("");
    expect(render({ ...ad, page: 0, url: url.replace("page=30", "page=0") })).toBe("");
  });
});
