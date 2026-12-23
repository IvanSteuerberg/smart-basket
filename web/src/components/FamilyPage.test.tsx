import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type {
  BrandCount,
  CanonicalCard as CanonicalCardData,
  Facet,
  NavSection,
} from "../api";
import { getCanonicals, getFamilyNav } from "../api";
import { filterQuery } from "../catalogQuery";
import { DEFAULT_CATALOG_FILTERS, parseRoute } from "../router";
import {
  activeValueChips,
  addView,
  ADDED_MS,
  AddViewButton,
  brandHash,
  clearedFamilyHash,
  countedSections,
  familyListingQuery,
  familySectionHash,
  FamilyPage,
  FamilyView,
  FilterGroups,
  filterGroupClass,
  filtersHash,
  searchHash,
  sectionHash,
  splitValue,
  toggleValue,
  valueHash,
  viewValueChips,
  VISIBLE_VALUES,
  type FamilyLocation,
  type FamilyPageProps,
  type FamilyViewProps,
  type FilterGroup,
} from "./FamilyPage";

// No test touches the network: the API is simulated, as in the other catalog tests.
vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return { ...actual, getCanonicals: vi.fn(), getFamilyNav: vi.fn() };
});

const sections: NavSection[] = [
  { key: "curados", name: "Curados", count: 12, image_url: null },
  { key: "frescos", name: "Frescos", count: 8, image_url: "https://cdn.test/frescos.jpg" },
];

describe("countedSections", () => {
  it("shows what each section lists under the filters and drops the empty ones", () => {
    expect(countedSections(sections, { curados: 3 }, null).map((s) => [s.key, s.count])).toEqual([
      ["curados", 3],
    ]);
  });

  it("keeps the open section, so the shopper sees it is empty", () => {
    const shown = countedSections(sections, { curados: 3 }, "frescos");
    expect(shown.map((s) => [s.key, s.count])).toEqual([
      ["curados", 3],
      ["frescos", 0],
    ]);
  });

  it("stands on the plain counts until the listing answers", () => {
    expect(countedSections(sections, null, null)).toEqual(sections);
  });
});

const facets: Facet[] = [
  {
    key: "tipo",
    label: "Tipo de queso",
    kind: "pick",
    values: [
      { key: "curado", label: "Curado", count: 12 },
      { key: "fresco", label: "Fresco", count: 8 },
    ],
  },
  {
    key: "sin_lactosa",
    label: "Sin lactosa",
    kind: "flag",
    values: [{ key: "si", label: "Sin lactosa", count: 3 }],
  },
];

const brands: BrandCount[] = [
  { name: "Entrepinares", count: 7 },
  { name: "Hacendado", count: 4 },
];

const cards: CanonicalCardData[] = [
  {
    id: 9,
    name: "Queso curado de oveja",
    category_key: "queso_curado_oveja",
    category_name: "Queso curado de oveja",
    image_url: null,
    from_price: "3.20",
    from_unit_price: "16.00",
    base_unit: "kg",
    product_count: 4,
    chains: ["mercadona"],
    exact_only: false,
  },
];

function props(overrides: Partial<FamilyViewProps> = {}): FamilyViewProps {
  return {
    section: "lacteos",
    family: "quesos",
    name: "Quesos",
    sectionName: "Lácteos",
    nav: null,
    values: [],
    query: "",
    view: "product",
    filters: DEFAULT_CATALOG_FILTERS,
    activeChains: [
      { code: "dia", name: "Dia", store_count: 1, product_count: 2, last_price_at: null },
    ],
    hasOrigin: true,
    lines: [],
    sections,
    familyCount: 320,
    total: 320,
    facets,
    brands,
    cards,
    loading: false,
    loadingMore: false,
    error: null,
    navError: null,
    onToggleValue: () => undefined,
    onToggleBrand: () => undefined,
    onFiltersChange: () => undefined,
    onSearch: () => undefined,
    onClearAll: () => undefined,
    onRetry: () => undefined,
    onLoadMore: () => undefined,
    onAddCanonical: () => undefined,
    onAddView: () => undefined,
    onUpdateLineQuantity: () => undefined,
    onRemoveLine: () => undefined,
    ...overrides,
  };
}

function render(overrides: Partial<FamilyViewProps> = {}): string {
  return renderToStaticMarkup(<FamilyView {...props(overrides)} />);
}

function location(overrides: Partial<FamilyLocation> = {}): FamilyLocation {
  return {
    section: "lacteos",
    family: "quesos",
    nav: null,
    values: [],
    view: "product",
    filters: DEFAULT_CATALOG_FILTERS,
    ...overrides,
  };
}

describe("FamilyView", () => {
  it("shows the breadcrumb catalog, section and family", () => {
    const html = render();
    expect(html).toContain('aria-label="Migas de pan"');
    expect(html).toContain('href="#/catalogo"');
    expect(html).toContain('href="#/catalogo/lacteos"');
    expect(html).toContain("Lácteos");
    expect(html).toContain('aria-current="page"');
  });

  it("titles the family with how many products it has", () => {
    expect(render()).toContain("320 productos");
    expect(render({ loading: true })).toContain("Cargando…");
  });

  it("strips the sections sideways, «Todo» first and the open one marked", () => {
    const html = render({ nav: "curados" });
    expect(html).toContain('aria-label="Secciones de la familia"');
    expect(html.indexOf(">Todo<")).toBeLessThan(html.indexOf(">Curados<"));
    expect(html).toContain('href="#/catalogo/lacteos/quesos"');
    expect(html).toContain('href="#/catalogo/lacteos/quesos/frescos"');
    expect(html).toContain("https://cdn.test/frescos.jpg");
    expect(html).toContain('aria-current="true"');
  });

  it("searches inside the family", () => {
    expect(render()).toContain('placeholder="Buscar en Quesos"');
    expect(render()).toContain("Buscar en Quesos");
  });

  it("offers one-tap values and flags with their count", () => {
    const html = render();
    expect(html).toContain("Tipo de queso");
    expect(html).toContain("Curado");
    expect(html).toContain("(12)");
    expect(html).toContain("Fresco");
    expect(html).toContain("(8)");
    expect(html).toContain("Sin lactosa");
    expect(html).toContain("(3)");
  });

  it("marks the active value, gives it a cross and keeps it in «Filtros activos»", () => {
    const html = render({ values: ["tipo:curado"] });
    expect(html).toContain('aria-pressed="true"');
    expect(html).toContain("✕");
    expect(html).toContain('aria-label="Filtros activos"');
    expect(html).toContain("Quitar filtro: Tipo de queso: Curado");
    expect(html).toContain("Quitar todo");
  });

  it("cuts a long row of values after twelve, with «Ver más»", () => {
    const many: Facet[] = [
      {
        key: "tipo",
        label: "Tipo de queso",
        kind: "pick",
        values: Array.from({ length: VISIBLE_VALUES + 3 }, (_, index) => ({
          key: `v${index}`,
          label: `Valor ${index}`,
          count: index,
        })),
      },
    ];
    const html = render({ facets: many });
    expect(html).toContain("Valor 11");
    expect(html).not.toContain("Valor 12");
    expect(html).toContain("Ver más");
    expect(render({ facets: [{ ...many[0], values: many[0].values.slice(0, 2) }] })).not.toContain(
      "Ver más valores",
    );
  });

  it("offers the brands of the listing as one-tap chips", () => {
    const html = render();
    expect(html).toContain("Marcas");
    expect(html).toContain("Entrepinares");
    expect(html).toContain("(7)");
    expect(render({ brands: [] })).not.toContain("Marcas");
  });

  it("keeps the usual filters without the sub-category selector", () => {
    const html = render();
    expect(html).toContain("Solo ofertas");
    expect(html).toContain("Sin gluten");
    expect(html).toContain("Cerca de mí");
    expect(html).not.toContain("Subcategoría");
  });

  it("shows skeletons while the first page loads", () => {
    const html = render({ loading: true, cards: [] });
    expect(html).toContain('data-testid="family-skeleton"');
    expect(html).toContain('aria-busy="true"');
    expect(html).not.toContain("Queso curado de oveja");
  });

  it("shows the error with «Reintentar»", () => {
    const html = render({ error: "El servicio no responde en este momento.", cards: [] });
    expect(html).toContain('role="alert"');
    expect(html).toContain("El servicio no responde en este momento.");
    expect(html).toContain("Reintentar");
  });

  it("says there is nothing with these filters and offers to clear them", () => {
    const html = render({ cards: [], total: 0, values: ["tipo:curado"] });
    expect(html).toContain("No hay productos con estos filtros.");
    expect(html).toContain("Quitar filtros");
  });

  it("shows only the search, the usual filters and the cards in a family without sections or filters", () => {
    const html = render({ sections: [], facets: [], brands: [] });
    expect(html).not.toContain('aria-label="Secciones de la familia"');
    expect(html).not.toContain("Marcas");
    expect(html).toContain('placeholder="Buscar en Quesos"');
    expect(html).toContain("Solo ofertas");
    expect(html).toContain("Queso curado de oveja");
  });

  it("pages with «Ver más» while there are more cards", () => {
    expect(render({ total: 40 })).toContain(">Ver más<");
    expect(render({ total: 1 })).not.toContain(">Ver más<");
  });

  it("uses semantic tokens only and no long dashes", () => {
    const html = render({ values: ["tipo:curado"] });
    expect(html).not.toMatch(/bg-white|bg-stone-|text-slate-|text-red-700|#2f6f4e|transition-all/);
    expect(html).not.toContain("—");
    expect(html).not.toContain(" – ");
  });
});

describe("adding the whole view to the list", () => {
  const source = {
    family: "quesos",
    familyName: "Quesos",
    nav: "curados",
    navName: "Curados",
    values: viewValueChips(facets, ["tipo:curado", "sin_lactosa:si"]),
    imageUrl: "https://cdn.test/frescos.jpg",
  };

  it("hands the active view, with its section and both values, to onAddView", () => {
    const onAddView = vi.fn();

    addView(source, onAddView);

    expect(onAddView).toHaveBeenCalledTimes(1);
    expect(onAddView.mock.calls[0][0]).toMatchObject({
      product_id: null,
      category_key: "quesos",
      category_name: "Quesos",
      accept: "equivalent",
      family: "quesos",
      nav: "curados",
      values: ["tipo:curado", "sin_lactosa:si"],
      name: "Quesos · Curados · Curado · Sin lactosa",
      image_url: "https://cdn.test/frescos.jpg",
    });
  });

  it("labels the values with the value alone, not with its facet", () => {
    expect(viewValueChips(facets, ["tipo:curado", "sin_lactosa:si", "otra:x"])).toEqual([
      { key: "tipo:curado", label: "Curado" },
      { key: "sin_lactosa:si", label: "Sin lactosa" },
      { key: "otra:x", label: "x" },
    ]);
  });

  it("shows the button with the cards of the view and confirms the add", () => {
    const idle = renderToStaticMarkup(
      <AddViewButton total={320} added={null} onAdd={() => undefined} />,
    );
    expect(idle).toContain("Añadir cualquiera a la lista");
    expect(idle).toContain("320 productos");
    expect(idle).not.toContain("ficha");
    expect(idle).toContain('role="status"');
    // The status is announced, not drawn, until something is added.
    expect(idle).toContain("sr-only");

    const done = renderToStaticMarkup(
      <AddViewButton total={320} added="Quesos · Curados" onAdd={() => undefined} />,
    );
    expect(done).toContain("Añadido ✓");
    expect(done).toContain("Añadido a la lista: Quesos · Curados");
    expect(done).toContain('role="status"');
    expect(done).not.toContain("sr-only");
  });

  it("keeps the notice visible for about two and a half seconds", () => {
    expect(ADDED_MS).toBe(2500);
  });

  it("puts the button on the family screen, with the cards it would add", () => {
    const html = render({ nav: "curados", values: ["tipo:curado", "sin_lactosa:si"] });
    expect(html).toContain("Añadir cualquiera a la lista");
    expect(html).toContain("320 productos");
    expect(html).not.toContain("ficha");
    expect(html).toContain('role="status"');
  });
});

describe("filter groups on a phone", () => {
  function group(key: string, active = false): FilterGroup {
    return {
      key,
      label: `Grupo ${key}`,
      active,
      chips: [{ key: `${key}:v`, label: `Valor ${key}`, active, onClick: () => undefined }],
    };
  }

  const five = ["a", "b", "c", "d", "e"].map((key) => group(key));

  /** The class React gives the wrapper of one group in the static markup. */
  function groupClass(html: string, key: string): string {
    return new RegExp(`data-filter-group="${key}"[^>]*class="([^"]*)"`).exec(html)?.[1] ?? "";
  }

  function renderGroups(expanded: boolean, groups: FilterGroup[] = five): string {
    return renderToStaticMarkup(
      <FilterGroups groups={groups} expanded={expanded} onToggle={() => undefined} />,
    );
  }

  it("shows two groups and offers the other three behind «Más filtros (3)»", () => {
    const html = renderGroups(false);
    expect(html).toContain("Más filtros (3)");
    expect(html).toContain('aria-expanded="false"');
    expect(groupClass(html, "a")).not.toContain("hidden");
    expect(groupClass(html, "b")).not.toContain("hidden");
    for (const key of ["c", "d", "e"]) {
      expect(groupClass(html, key)).toContain("hidden md:block");
    }
  });

  it("opens the rest and offers to close them again", () => {
    const html = renderGroups(true);
    expect(html).toContain("Menos filtros");
    expect(html).toContain('aria-expanded="true"');
    for (const key of ["a", "b", "c", "d", "e"]) {
      expect(groupClass(html, key)).not.toContain("hidden");
    }
  });

  it("always shows a group with a chosen value, and does not count it as hidden", () => {
    const withActive = five.map((candidate) =>
      candidate.key === "d" ? group("d", true) : candidate,
    );
    const html = renderGroups(false, withActive);
    expect(groupClass(html, "d")).not.toContain("hidden");
    expect(html).toContain("Más filtros (2)");
  });

  it("collapses only after the second group", () => {
    expect(filterGroupClass(1, false, false)).toBe("");
    expect(filterGroupClass(2, false, false)).toBe("hidden md:block");
    expect(filterGroupClass(2, true, false)).toBe("");
    expect(filterGroupClass(2, false, true)).toBe("");
  });
});

describe("FamilyPage", () => {
  function pageProps(overrides: Partial<FamilyPageProps> = {}): FamilyPageProps {
    return {
      section: "lacteos",
      family: "quesos",
      nav: "curados",
      values: ["tipo:curado"],
      query: "",
      view: "product",
      filters: DEFAULT_CATALOG_FILTERS,
      sections: [{ key: "lacteos", name: "Lácteos", products: 4, image_url: null }],
      activeChains: [],
      origin: null,
      mode: "walk",
      lines: [],
      onAddCanonical: () => undefined,
      onAddView: () => undefined,
      onUpdateLineQuantity: () => undefined,
      onRemoveLine: () => undefined,
      ...overrides,
    };
  }

  it("paints the shell of the family with its skeletons and asks nothing yet", () => {
    const html = renderToStaticMarkup(<FamilyPage {...pageProps()} />);

    // Until the server names it, the key of the family is the best name there is.
    expect(html).toContain(">quesos</h1>");
    expect(html).toContain('data-testid="family-skeleton"');
    expect(html).toContain('placeholder="Buscar en quesos"');
    // A server render runs no effect, so no request has left the page.
    expect(getFamilyNav).not.toHaveBeenCalled();
    expect(getCanonicals).not.toHaveBeenCalled();
  });
});

describe("family hashes", () => {
  it("takes a section tap to its URL, keeping the values in force", () => {
    expect(sectionHash(location(), "curados")).toBe("#/catalogo/lacteos/quesos/curados");
    expect(sectionHash(location({ values: ["tipo:curado"] }), null)).toBe(
      "#/catalogo/lacteos/quesos?v=tipo%3Acurado",
    );
  });

  it("adds and removes a value with a tap", () => {
    const base = location({ nav: "curados" });
    const withValue = valueHash(base, "tipo:curado");
    expect(withValue).toBe("#/catalogo/lacteos/quesos/curados?v=tipo%3Acurado");
    expect(parseRoute(withValue).name).toBe("catalog");
    // The same tap again takes it out.
    const again = location({ nav: "curados", values: toggleValue([], "tipo:curado") });
    expect(valueHash(again, "tipo:curado")).toBe("#/catalogo/lacteos/quesos/curados");
  });

  it("switches a flag on and off with one tap", () => {
    expect(valueHash(location(), "sin_lactosa:si")).toBe(
      "#/catalogo/lacteos/quesos?v=sin_lactosa%3Asi",
    );
    expect(valueHash(location({ values: ["sin_lactosa:si"] }), "sin_lactosa:si")).toBe(
      "#/catalogo/lacteos/quesos",
    );
  });

  it("puts a brand and takes it out with the same tap", () => {
    expect(brandHash(location(), "Entrepinares")).toBe(
      "#/catalogo/lacteos/quesos?marca=Entrepinares",
    );
    expect(brandHash(location({ filters: { ...DEFAULT_CATALOG_FILTERS, brand: "Entrepinares" } }), "Entrepinares")).toBe(
      "#/catalogo/lacteos/quesos",
    );
  });

  it("keeps the family when the usual filters or the sorting change", () => {
    expect(filtersHash(location({ values: ["tipo:curado"] }), { onPromo: true })).toBe(
      "#/catalogo/lacteos/quesos?v=tipo%3Acurado&oferta=1",
    );
    expect(filtersHash(location(), { sort: "price", page: 3 })).toBe(
      "#/catalogo/lacteos/quesos?orden=price",
    );
  });

  it("writes the search inside the family as q", () => {
    expect(searchHash(location({ nav: "curados" }), "manchego")).toBe(
      "#/catalogo/lacteos/quesos/curados?q=manchego",
    );
  });

  it("«Quitar todo» drops the values and the filters but keeps the search and the sorting", () => {
    const hash = clearedFamilyHash(
      location({
        nav: "curados",
        values: ["tipo:curado", "sin_lactosa:si"],
        filters: {
          ...DEFAULT_CATALOG_FILTERS,
          brand: "Entrepinares",
          onPromo: true,
          q: "manchego",
          sort: "price",
        },
      }),
    );
    expect(hash).toBe("#/catalogo/lacteos/quesos/curados?q=manchego&orden=price");
  });
});

describe("a family with a section in the address", () => {
  it("asks for the family alone, never for the section of the address", () => {
    const query = familyListingQuery(
      "yogures",
      "naturales",
      ["tipo:natural"],
      "",
      "relevance",
      filterQuery(DEFAULT_CATALOG_FILTERS, null, "walk"),
    );
    expect(query.section).toBeUndefined();
    expect(query.family).toBe("yogures");
    expect(query.nav).toBe("naturales");
    expect(query.values).toEqual(["tipo:natural"]);
  });

  it("moves a wrong section to the one the family names, keeping the rest of the URL", () => {
    const wrong = location({
      section: "alimentacion",
      family: "yogures",
      nav: "naturales",
      values: ["tipo:natural"],
    });
    expect(familySectionHash(wrong, "lacteos")).toBe(
      "#/catalogo/lacteos/yogures/naturales?v=tipo%3Anatural",
    );
    expect(familySectionHash({ ...wrong, section: "lacteos" }, "lacteos")).toBeNull();
  });
});

describe("value helpers", () => {
  it("splits «característica:valor»", () => {
    expect(splitValue("tipo:curado")).toEqual({ key: "tipo", value: "curado" });
    expect(splitValue("raro")).toEqual({ key: "raro", value: "raro" });
  });

  it("toggles a value in and out", () => {
    expect(toggleValue([], "tipo:curado")).toEqual(["tipo:curado"]);
    expect(toggleValue(["tipo:curado", "sin_lactosa:si"], "tipo:curado")).toEqual([
      "sin_lactosa:si",
    ]);
  });

  it("labels the values in force with their facet", () => {
    expect(activeValueChips(facets, ["tipo:curado", "sin_lactosa:si", "desconocida:1"])).toEqual([
      { key: "tipo:curado", label: "Tipo de queso: Curado" },
      { key: "sin_lactosa:si", label: "Sin lactosa: Sin lactosa" },
      { key: "desconocida:1", label: "desconocida:1" },
    ]);
  });
});
