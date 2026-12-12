import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { FamilySummary } from "../api";
import { FamilyTiles } from "./FamilyTiles";

const families: FamilySummary[] = [
  { key: "quesos", name: "Quesos", count: 320, image_url: "https://cdn.test/quesos.jpg" },
  { key: "yogures", name: "Yogures", count: 1, image_url: null },
];

function render(
  overrides: Partial<{ families: FamilySummary[]; section: string | null; loading: boolean }> = {},
): string {
  return renderToStaticMarkup(
    <FamilyTiles
      families={overrides.families ?? families}
      section={overrides.section ?? "lacteos"}
      loading={overrides.loading ?? false}
    />,
  );
}

describe("FamilyTiles", () => {
  it("paints every family as a link with its photo and how many products it has", () => {
    const html = render();
    expect(html).toContain('href="#/catalogo/lacteos/quesos"');
    expect(html).toContain('href="#/catalogo/lacteos/yogures"');
    expect(html).toContain("Quesos");
    expect(html).toContain("320 productos");
    expect(html).toContain("1 producto");
    expect(html).toContain("https://cdn.test/quesos.jpg");
  });

  it("lays the tiles out in two columns on a phone and four on a desktop", () => {
    const html = render();
    expect(html).toContain("grid-cols-2");
    expect(html).toContain("md:grid-cols-4");
  });

  it("keeps the space with skeleton tiles while the families load", () => {
    const html = render({ families: [], loading: true });
    expect(html).toContain('data-testid="families-skeleton"');
    expect(html).toContain('aria-busy="true"');
    expect(html).not.toContain("href=");
  });

  it("paints nothing without families", () => {
    expect(render({ families: [] })).toBe("");
  });

  it("uses semantic tokens only and no long dashes", () => {
    const html = render();
    expect(html).not.toMatch(/bg-white|bg-stone-|text-slate-|text-red-700|#2f6f4e|transition-all/);
    expect(html).not.toContain("—");
    expect(html).not.toContain(" – ");
  });
});
