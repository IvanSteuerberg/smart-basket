import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { AgentRunResponse, BasketLine, BasketStore, Recommendation } from "../api";
import type { StoredOrigin } from "../storage";
import {
  BasketStep,
  cardSavingText,
  cheaperText,
  formatBoughtLine,
  formatStoreHeading,
  lacksText,
  offerText,
  shouldShowBrand,
  type BasketStepProps,
} from "./BasketStep";
import { hasUnverifiedZone } from "../priceQuality";
import { isPriceStale } from "./PriceDate";
import { sameShoppingPlan, shelfChange, shelfReports, type ShelfActions } from "../notFound";

// Leaflet needs a browser; the step only embeds the map.
vi.mock("./LazyMap", () => ({ MapView: () => <div data-map="" /> }));

const ORIGIN: StoredOrigin = { lat: 42.5987, lon: -5.5671, label: "Av. de Ordoño II 10, León" };

function line(overrides: Partial<BasketLine> = {}): BasketLine {
  return {
    line_id: 0,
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
    name: "Alimerka",
    chain: "Alimerka",
    address: "Av. de Ordoño II 28",
    lat: 42.5989,
    lon: -5.5672,
    position: 1,
    lines: [line()],
    subtotal: "1.99",
    ...overrides,
  };
}

function sampleRecommendation(overrides: Partial<Recommendation> = {}): Recommendation {
  return {
    id: 1,
    data_as_of: "2026-11-20T10:00:00",
    engine_version: "1",
    stores: [store()],
    total_cost: "16.96",
    minutes: "12",
    missing: [],
    route: [
      [42.5987, -5.5671],
      [42.5989, -5.5672],
    ],
    explanation: "Dos tiendas a pie: lo más barato con tu lista.",
    degraded: false,
    flex_savings: null,
    ...overrides,
  };
}

function sampleAgentRun(overrides: Partial<AgentRunResponse> = {}): AgentRunResponse {
  return {
    run_id: "run-1",
    recommendation_id: "1",
    status: "completed",
    policy_name: "default",
    model_name: null,
    steps_count: 0,
    total_latency_ms: 120,
    buyer_summary: "He afinado tu plan con el asistente.",
    pending_question: null,
    alternatives_shown: [],
    mode: "walk",
    excluded_chains: [],
    recommendation: null,
    steps: [],
    ...overrides,
  };
}

function render(overrides: Partial<BasketStepProps> = {}): string {
  return renderToStaticMarkup(
    <BasketStep
      recommendation={sampleRecommendation()}
      origin={ORIGIN}
      onBack={() => undefined}
      onNewList={() => undefined}
      onApplyAnyBrand={() => undefined}
      onChangeProduct={() => undefined}
      {...overrides}
    />,
  );
}

describe("shelf reports", () => {
  it("shows each reference of a mixed line with its own photo, count and subtotal", () => {
    const mixed = line({
      product_ids: [101, 102], packs: 3, product_name: "Small + Large", cost: "4.58",
      quantity_bought: "1", quantity_requested: "1", base_unit: "kg",
      pack_details: [
        { product_id: 101, product_name: "Large", image_url: "/large.webp",
          packs: 1, quantity_bought: "0.4", cost: "1.80" },
        { product_id: 102, product_name: "Small", image_url: "/small.webp",
          packs: 2, quantity_bought: "0.6", cost: "2.78" },
      ],
    });
    const plan = sampleRecommendation({ stores: [store({ lines: [mixed] })] });
    const html = render({ recommendation: plan });
    for (const label of ["1 × Large", "2 × Small", "/small.webp", "/large.webp",
      "400 g · 1,80 €", "600 g · 2,78 €", "3 envases · 1 kg en total", "4,58 €"]) {
      expect(html).toContain(label);
    }
    expect(html).not.toContain("Small + Large");
    const parts = mixed.pack_details!;
    const changed = { ...mixed, pack_details: [
      { ...parts[0], cost: "1.90" }, { ...parts[1], cost: "2.68" },
    ] };
    expect(sameShoppingPlan(plan, { ...plan, stores: [store({ lines: [changed] })] })).toBe(false);
    const incomplete = { ...mixed, pack_details: [parts[0]] };
    const legacy = render({ recommendation: { ...plan, stores: [store({ lines: [incomplete] })] } });
    expect(legacy).toContain("Small + Large");
    expect(legacy).not.toContain("1 × Large");
  });

  it("shows the amount a smaller replacement actually supplies instead of repeating the request", () => {
    const changed = line({
      text: "Crema de calabaza Alvalle 600 ml",
      product_name: "Crema de calabaza Dia Al Punto 500 ml",
      quantity_bought: "0.5", quantity_requested: "0.6", base_unit: "l",
    });
    const html = render({ recommendation: sampleRecommendation({ stores: [store({ lines: [changed] })] }) });
    expect(html).toContain("500 ml en lugar de 600 ml");
    expect(html).toContain("1 envase");
    expect(html).not.toContain("Alvalle");
  });

  const [report] = shelfReports(store(), line());
  const exact = {
    text: "Tinte", product_id: 902, quantity: "1", unit: "ud", accept: "exact",
    brand: "Marca", private_label_ok: false,
  } as const;
  const shelf: ShelfActions = {
    reports: [{ ...report, store_id: 2 }],
    activeChains: ["dia", "alimerka"],
    apply: vi.fn(),
    request: {
      items: [exact], origin: ORIGIN, mode: "walk", max_stores: 3, priority_mode: "balanced",
      shopping_date: "2026-12-27", return_to_origin: true, loyalty_chains: ["dia"], degraded: false,
      dietary_rules: ["sin_lactosa"],
    },
  };

  it("shows the filters applied to the basket and carries them into a shelf change", () => {
    const html = render({ shelf, appliedDietaryRules: ["sin_lactosa"] });
    expect(html).toContain("Sin lactosa");
    expect(html).toContain("Comprueba siempre el etiquetado en tienda");
    const change = shelfChange(shelf, sampleRecommendation(), null, report, 0);
    expect(change.request.dietary_rules).toEqual(["sin_lactosa"]);
  });

  it("preserves the effective line constraints, route order, mixed packs and other branches", () => {
    const diet = {
      text: "Leche", category_key: "leche", quantity: "2", unit: "l" as const,
      variants: ["sin_lactosa"], brand: "Marca", private_label_ok: false,
    };
    const run = sampleAgentRun({
      mode: "car", max_stores: 2, priority: "savings", excluded_chains: ["dia"],
      plan_items: [{ index: 1, ...diet }, { index: 3, ...exact }],
    });
    const plan = sampleRecommendation({ stores: [
      store({ store_id: 3, position: 2, lines: [line({ line_id: 1, product_ids: [902, 911] })] }),
      store(),
    ] });
    const change = shelfChange(shelf, plan, run, report, 0);
    expect(change.request).toEqual({
      ...shelf.request, items: [diet, exact], mode: "car", max_stores: 2,
      priority_mode: "savings", chains: ["alimerka"],
      excluded_products: [{ store_id: 1, product_id: 101 }, { store_id: 2, product_id: 101 }],
      replacement: { line_id: 0, store_id: 1, route_store_ids: [1, 3],
        kept_lines: [{ line_id: 1, store_id: 3, product_ids: [902, 911] }] },
    });
    const undo = shelfChange({ ...shelf, reports: change.reports }, plan, run, report);
    expect(undo.reports).toEqual(shelf.reports);
    expect(undo.request.replacement).toBeUndefined();
  });

  it("reports only the selected reference in a mix, even for matching names", () => {
    const reports = shelfReports(store(), line({ product_ids: [101, 207], product_names: ["Pan", "Pan"] }));
    expect(reports.map((entry) => entry.product_id)).toEqual([101, 207]);
    expect(shelfChange(shelf, sampleRecommendation(), null, reports[1], 0).request.excluded_products)
      .toEqual([{ store_id: 1, product_id: 207 }, { store_id: 2, product_id: 101 }]);
  });

  it("keeps the not-found action on exact products and undo on an empty route", () => {
    const html = render({ shelf, recommendation: sampleRecommendation({
      stores: [store({ lines: [line({ exact_only: true, canonical_id: null })] })],
    }) });
    expect(html).toContain("No lo encuentro");
    expect(html).not.toContain(">Cambiar<");
    expect(render({ shelf, recommendation: sampleRecommendation({ stores: [] }) })).toContain("Deshacer");
  });

  it("requires another confirmation on a price, store, pack or coverage change", () => {
    const plan = sampleRecommendation();
    expect(sameShoppingPlan(plan, { ...plan, id: "another" })).toBe(true);
    expect(sameShoppingPlan(plan, { ...plan, total_cost: "31.99" })).toBe(false);
    expect(sameShoppingPlan(plan, { ...plan, stores: [store({ store_id: 99 })] })).toBe(false);
    expect(sameShoppingPlan(plan, { ...plan, stores: [store({ lines: [line({ packs: 2 })] })] })).toBe(false);
    expect(sameShoppingPlan(plan, { ...plan, stores: [store({ lines: [
      line({ base_unit: "kg", quantity_requested: "1.2" }),
    ] })] })).toBe(false);
    expect(sameShoppingPlan(plan, { ...plan, missing: [
      { text: "pan", line_id: 1, reason: "not_available", stop: null },
    ] })).toBe(false);
  });
});

describe("incomplete plans", () => {
  const missing = [{ line_id: 1, text: "Albóndigas", reason: "not_available", stop: null }] as const;

  it.each([
    ["-0.01", "sin aumentar el tiempo estimado de trayecto"],
    ["0", "sin aumentar el tiempo estimado de trayecto"],
    ["0.23", "menos de 1 min más"],
    ["2.7", "3 min más"],
  ])("describes a separate stop with a %s minute detour", (extra, label) => {
    const html = render({ recommendation: sampleRecommendation({
      missing: [{
        line_id: 1, text: "Pañales", reason: "separate_stop",
        stop: { store_id: 9, name: "Alimerka", cost: "10.99",
          extra_minutes: extra, exceeds_max_stores: true },
      }],
    }) });
    expect(html).toContain(label);
    expect(html).not.toContain("0 min más");
  });

  it("explains the amount and shows missing lines before the first shop", () => {
    const html = render({ recommendation: sampleRecommendation({
      total_cost: "1.99", missing: [...missing], explanation: "Una tienda.",
    }) });
    expect(html).toContain("Total para 1 de 2 productos");
    expect(html).toContain("1,99 €");
    expect(html).toContain("Albóndigas");
    expect(html.indexOf("Albóndigas")).toBeLessThan(html.indexOf("<article"));
    expect(html).not.toContain("Plan completo");
  });

  it("offers a return to the list without a zero quote or route for an empty plan", () => {
    const html = render({ recommendation: sampleRecommendation({
      stores: [], route: [], minutes: "0", total_cost: "0", data_as_of: null,
      missing: [...missing], explanation: "No hemos encontrado el producto.",
    }) });
    expect(html).toContain("Sin productos disponibles con estas opciones");
    expect(html).toContain("Volver a la lista");
    expect(html).not.toContain("0,00 €");
    expect(html).not.toContain("0 tiendas");
    expect(html).not.toContain("data-map");
  });
});

describe("shopping day", () => {
  it("shows all weekly intervals and distinguishes an unknown schedule from a closure", () => {
    const html = render({ recommendation: sampleRecommendation({
      shopping_date: "2026-12-27",
      stores: [
        store({ opening_status: "open", opening_hours: ["09:00–14:00", "16:00–20:00"] }),
        store({ store_id: 2, opening_status: "unknown", opening_hours: [] }),
      ],
    }) });
    expect(html).toContain("domingo 27 de diciembre");
    expect(html).toContain("Horario habitual · 09:00–14:00 y 16:00–20:00");
    expect(html).toContain("Horario desconocido");
    expect(html).toContain("pueden variar en festivos");
    expect(render()).not.toContain("Horario habitual");
  });

  it("distinguishes future price sources without advertising an expired discount", () => {
    const html = render({ recommendation: sampleRecommendation({
      shopping_date: "2099-12-27",
      stores: [store({ lines: [
        line({ price_basis: "observed" }),
        line({ line_id: 1, price_basis: "announced", offer_kind: "promo_price" }),
        line({ line_id: 2, price_basis: "regular", offer_kind: "promo_price" }),
      ] })],
    }) });
    expect(html).toContain("El total es orientativo");
    expect(html).toContain("Precio observado");
    expect(html).toContain("Oferta anunciada");
    expect(html).toContain("Precio previsto sin rebaja");
    expect(html).not.toContain("Precio de oferta");
  });
});

const BANNED_PATTERNS: [string, RegExp][] = [
  ["transition-all", /transition-all/],
  ["transition: all", /transition:\s*all/],
  ["bg-white", /bg-white/],
  ["bg-stone-*", /bg-stone-/],
  ["text-slate-*", /text-slate-/],
  ["hardcoded green", /#2f6f4e/i],
  ["em dash", /—/],
  ["spaced en dash", / – /],
];

/** The opening tag of the button carrying a given `data-testid`, if any. */
function buttonWithTestId(html: string, testId: string): string {
  return (
    (html.match(/<button[^>]*>/g) ?? []).find((button) =>
      button.includes(`data-testid="${testId}"`),
    ) ?? ""
  );
}

describe("BasketStep", () => {
  it("only flags ECI observations from the period without delivery checks", () => {
    expect(hasUnverifiedZone("El Corte Inglés", "2026-12-23T01:00:00Z")).toBe(true);
    expect(hasUnverifiedZone("elcorteingles", null)).toBe(true);
    expect(hasUnverifiedZone("elcorteingles", "2026-12-27T06:00:00Z")).toBe(false);
    expect(hasUnverifiedZone("Alimerka", "2026-12-23T01:00:00Z")).toBe(false);
  });

  it("uses elapsed hours across time zones and treats exactly 48 hours as fresh", () => {
    const now = Date.parse("2026-12-26T14:00:00+01:00");
    expect(isPriceStale("2026-12-24T13:00:00Z", now)).toBe(false);
    expect(isPriceStale("2026-12-24T12:59:59Z", now)).toBe(true);
    expect(isPriceStale(null, now)).toBe(false);
  });

  it("names only the chain with an old price and dates both purchases", () => {
    const old = "2026-12-23T12:00:00Z";
    const recent = "2026-12-26T08:00:00Z";
    const clock = vi.spyOn(Date, "now").mockReturnValue(Date.parse("2026-12-26T14:00:00Z"));
    try {
      const current = store({ lines: [line({ price_seen_at: recent })] });
      const other = store({
        store_id: 2,
        position: 2,
        chain: "El Corte Inglés",
        lines: [line({ price_seen_at: old })],
      });
      const html = render({
        recommendation: sampleRecommendation({ data_as_of: old, stores: [current, other] }),
      });
      expect(html).toContain("Hay precios de El Corte Inglés que llevan más de 48 horas");
      expect(html).toContain("sin confirmar la entrega en León");
      expect(html.match(/Zona de León sin confirmar/g)).toHaveLength(1);
      expect(html.match(/Sin actualizar/g)).toHaveLength(1);
      expect(html.match(/<time /g)).toHaveLength(2);
      expect(html).not.toContain("Precio más antiguo del plan");
      const fresh = sampleRecommendation({ data_as_of: recent, stores: [current] });
      expect(render({ recommendation: fresh })).not.toContain("El total puede variar");
    } finally {
      clock.mockRestore();
    }
  });

  it("warns about an old saved plan without assigning its date to individual products", () => {
    const html = render({
      recommendation: sampleRecommendation({ data_as_of: "2001-01-01T10:00:00Z" }),
    });
    expect(html).toContain("El total puede variar");
    expect(html).toContain("Precio más antiguo del plan");
    expect(html).not.toContain("Sin actualizar ·");
    expect(html).not.toContain("Hay precios de Alimerka");
  });

  it("keeps a restored ECI plan usable but hides every unverified comparison", () => {
    const plan = sampleRecommendation({
      stores: [store({ chain: "El Corte Inglés",
        lines: [line({ price_seen_at: "2026-12-26T22:59:59Z" })] })],
      explanation: "Ahorras con este plan",
      reference_cost: "20", savings: "3.04",
      flex_savings: { total: "1.25", lines: [{ line_id: 0, savings: "1.25" }] },
      cheaper: { store_names: ["Dia"], total_cost: "15", minutes: "15",
        savings: "1.96", extra_minutes: "3" },
      card_savings: [{ chain: "dia", program: "Club Dia", savings: "1.20" }],
      wait: { starts_on: "2026-12-28", total_cost: "12", savings: "4.96", items: [] },
    });
    const html = render({ recommendation: plan, onUseCheaper: vi.fn(), onUseCard: vi.fn() });
    expect(html).toContain("16,96 €");
    expect(html).toContain("sin confirmar la entrega en León");
    expect(html).not.toContain(plan.explanation);
    expect(html).not.toContain("con cualquier marca");
    expect(html).not.toContain("Con cualquier marca");
    const restored = render({ recommendation: plan, agentRun: sampleAgentRun({
      buyer_summary: "Ahorras con esta compra",
      alternatives_shown: [{ store_names: ["Dia"], cost_delta: "-1.50" }],
    }) });
    expect(restored).not.toContain("Ahorras con esta compra");
    expect(restored).not.toContain("Alternativas comparadas");
    for (const id of ["single-store-savings", "cheaper-plan", "card-saving", "wait-saving"]) {
      expect(html).not.toContain(`data-testid="${id}"`);
    }
  });

  it("is titled «Tu plan de compra» with a big tabular total (M1)", () => {
    const html = render();
    expect(html).toContain("Tu plan de compra");
    expect(html).not.toContain("Tu cesta");
    expect(html).toMatch(/tabular-nums[^>]*>.*16,96 €/s);
  });

  it("aligns the total to the left below 640px and to the right above (A6)", () => {
    const html = render();
    expect(html).toMatch(/text-left tabular-nums[^>]*sm:text-right/);
  });

  it("shields every row that can squeeze with min-w-0 (A6)", () => {
    const html = render();
    const rows = html.match(/class="[^"]*\bflex\b[^"]*justify-between[^"]*"/g) ?? [];
    expect(rows.length).toBeGreaterThan(0);
    for (const row of rows) expect(row).toContain("min-w-0");
  });

  it("keeps every control at least 44px tall", () => {
    const html = render();
    const buttons = html.match(/<button[^>]*>/g) ?? [];
    expect(buttons.length).toBeGreaterThan(0);
    for (const button of buttons) expect(button).toContain("min-h-11");
  });

  it("shows the store heading without a duplicated chain name (B4)", () => {
    const html = render();
    expect(html).toContain("1. Alimerka");
    expect(html).not.toContain("Alimerka – Alimerka");

    const carrefour = render({
      recommendation: sampleRecommendation({
        stores: [store({ name: "Espacio León", chain: "Carrefour" })],
      }),
    });
    expect(carrefour).toContain("1. Carrefour, Espacio León");
  });

  it("shows one summary, never the buyer summary and the explanation twice (M5)", () => {
    const explanation = "Dos tiendas a pie: lo más barato con tu lista.";
    const summary = "He afinado tu plan con el asistente.";

    const withAgent = render({ agentRun: sampleAgentRun({ buyer_summary: summary }) });
    expect(withAgent.match(new RegExp(summary, "g")) ?? []).toHaveLength(1);
    expect(withAgent).not.toContain(explanation);

    const withoutAgentToggle = render({
      agentRun: sampleAgentRun({ buyer_summary: summary }),
      withoutAgent: true,
      onToggleWithoutAgent: () => undefined,
    });
    expect(withoutAgentToggle).toContain(explanation);
    expect(withoutAgentToggle).not.toContain(summary);

    const noAgent = render();
    expect(noAgent.match(new RegExp(explanation, "g")) ?? []).toHaveLength(1);
  });

  it("prints the bought amount naturally: no «envase» on bulk fruit (B13)", () => {
    const html = render();
    expect(html).toContain("1 kg de plátanos");
    expect(html).not.toContain("envase");
  });

  it("shows the brand only when the product name does not carry it (B4)", () => {
    const withBrand = render({
      recommendation: sampleRecommendation({
        stores: [
          store({
            lines: [
              line({ product_name: "Leche semidesnatada Hacendado", brand: "Hacendado" }),
              line({ product_name: "Leche entera", brand: "Pascual", text: "1 l" }),
            ],
          }),
        ],
      }),
    });
    expect(withBrand).not.toContain("· Hacendado");
    expect(withBrand).toContain("· Pascual");
  });

  it("summarizes the savings against buying everything in one store (FR-17/FR-29)", () => {
    const html = render({
      recommendation: sampleRecommendation({ reference_cost: "20.46", savings: "3.50" }),
    });
    expect(html).toContain('data-testid="single-store-savings"');
    expect(html).toContain(
      "Ahorras 3,50 € frente a los 20,46 € de comprarlo todo en una sola tienda.",
    );
  });

  it("shows which quantities change before unlocking brands, without promising savings", () => {
    const html = render({
      recommendation: sampleRecommendation({
        stores: [store({ lines: [line(), line({ line_id: 1, text: "Leche" })] })],
        flex_savings: {
          total: "1.50", lines: [{ line_id: 0, savings: "1.50" }],
          quantity_changes: [
            { line_id: 0, current: "1", alternative: "0.9", base_unit: "kg" },
            { line_id: 1, current: "1", alternative: "1.2", base_unit: "l" },
          ],
        },
      }),
    });
    expect(html).toContain("Al cambiar de marca pagarías 1,50 € menos.");
    expect(html).toContain("cambia la cantidad de 2 productos. Baja en 1.");
    expect(html).toContain("900 g en lugar de 1000 g");
    expect(html).toContain("1,2 l en lugar de 1 l");
    expect(html).not.toContain("menos con cualquier marca");
  });

  it("keeps the quantities for one store, a different route, waiting and a card separate", () => {
    const amounts = (alternative: string) => [
      { line_id: 0, current: "1", alternative, base_unit: "kg" as const },
    ];
    const html = render({
      recommendation: sampleRecommendation({
        reference_cost: "20.46", savings: "3.50", reference_quantity_changes: amounts("1.2"),
        cheaper: { store_names: ["Dia"], total_cost: "15", minutes: "15", savings: "1.96",
          extra_minutes: "3", quantity_changes: amounts("0.8") },
        wait: { starts_on: "2026-12-28", total_cost: "14", savings: "2.96", items: [],
          quantity_changes: amounts("0.9") },
        card_savings: [{ chain: "dia", program: "Club Dia", savings: "1.20",
          quantity_changes: amounts("0.95") }],
      }),
      onUseCard: () => undefined, onUseCheaper: () => undefined,
    });
    expect(html).toContain("En una sola tienda llevarías <strong>1,2 kg en lugar de 1 kg");
    expect(html).toContain("800 g en lugar de 1000 g");
    expect(html).toContain("900 g en lugar de 1000 g");
    expect(html).toContain("Con Club Dia pagarías 1,20 € menos.");
    expect(html).toContain("950 g en lugar de 1000 g");
    expect(html).not.toContain("Ahorras");
  });

  it("offers the cheaper plan with what it saves and the minutes it adds", () => {
    const cheaper = {
      store_names: ["Dia", "Mercadona"],
      total_cost: "12.93",
      minutes: "21.2",
      savings: "1.30",
      extra_minutes: "10.6",
    };
    const html = render({
      recommendation: sampleRecommendation({ cheaper }),
      onUseCheaper: () => undefined,
    });
    expect(html).toContain('data-testid="cheaper-plan"');
    expect(html).toContain(
      "En Dia y Mercadona: 12,93 €, 1,30 € menos con 11 min más de trayecto.",
    );
    expect(html).toContain("Usar esta opción");
    expect(cheaperText({ ...cheaper, extra_minutes: "0" })).toBe(
      "En Dia y Mercadona: 12,93 €, 1,30 € menos.",
    );
    // Without a cheaper plan, or without a way to take it, nothing is offered.
    expect(render({ onUseCheaper: () => undefined })).not.toContain('data-testid="cheaper-plan"');
    expect(render({ recommendation: sampleRecommendation({ cheaper }) })).not.toContain(
      'data-testid="cheaper-plan"',
    );
  });

  it("hints at a card the shopper has not marked, with a button to mark it", () => {
    const saving = { chain: "dia", program: "Club Dia", savings: "1.20" };
    const html = render({
      recommendation: sampleRecommendation({ card_savings: [saving] }),
      onUseCard: () => undefined,
    });
    expect(html).toContain('data-testid="card-saving"');
    expect(html).toContain("Con Club Dia ahorrarías 1,20 €.");
    expect(html).toContain("Tengo Club Dia");
    expect(cardSavingText(saving)).toBe("Con Club Dia ahorrarías 1,20 €.");
    expect(render({ onUseCard: () => undefined })).not.toContain('data-testid="card-saving"');
  });

  it("dates a card comparison when a price in the other shop is over 48 hours old", () => {
    const price_seen_at = "2026-12-10T18:50:29Z";
    const saving = { chain: "dia", program: "Club Dia", savings: "1.80", price_seen_at };
    const boundary = Date.parse(price_seen_at) + 48 * 60 * 60 * 1000;
    expect(cardSavingText(saving, boundary)).toBe("Con Club Dia ahorrarías 1,80 €.");
    expect(cardSavingText(saving, boundary + 1)).toContain("el ahorro era de 1,80 €");
    expect(cardSavingText(saving, boundary + 1)).toContain("Comprueba si la oferta sigue vigente");
    const item = line({ offer_kind: "loyalty_price", offer: "Club Dia", price_seen_at });
    expect(offerText(item, boundary)).toBe("Precio Club Dia");
    expect(offerText(item, boundary + 1)).toBe("Última oferta vista · Club Dia");
  });

  it("names the offer a line's cost includes", () => {
    expect(offerText(line())).toBeNull();
    expect(offerText(line({ offer_kind: "loyalty_price", offer: "Club Dia" }))).toBe(
      "Precio Club Dia",
    );
    expect(offerText(line({ offer_kind: "promo_price" }))).toBe("Precio de oferta");
    expect(offerText(line({ offer_kind: "second_unit", offer: "2ª UD AL 50% DTO." }))).toBe(
      "2ª UD AL 50% DTO.",
    );
  });

  it("says when the product lacks a nuance of the line", () => {
    expect(lacksText(line())).toBeNull();
    expect(lacksText(line({ lacks: "finos" }))).toBe("No dice «finos»: es lo más parecido aquí");
  });

  it("hides the single-store summary without positive savings or a reference cost", () => {
    const cases: Partial<Recommendation>[] = [
      { savings: "0.00", reference_cost: "16.96" },
      { savings: null, reference_cost: null },
      { savings: "3.50", reference_cost: null },
    ];
    for (const overrides of cases) {
      const html = render({ recommendation: sampleRecommendation(overrides) });
      expect(html).not.toContain('data-testid="single-store-savings"');
    }
  });

  it("offers saving the basket in the local history and reflects the saved state (FR-30)", () => {
    const unsaved = render({ onSaveBasket: () => undefined });
    expect(unsaved).toContain('data-testid="save-basket-history-btn"');
    expect(unsaved).toContain("Guardar en tu historial");
    // The `disabled:` classes in the shared styles must not be mistaken for the attribute.
    const disabledAttr = /\sdisabled(?:="")?[ >]/;
    expect(buttonWithTestId(unsaved, "save-basket-history-btn")).not.toMatch(disabledAttr);

    const saved = render({ onSaveBasket: () => undefined, basketSaved: true });
    expect(saved).toContain("Guardada en tu historial");
    expect(saved).not.toContain("Guardar en tu historial");
    expect(buttonWithTestId(saved, "save-basket-history-btn")).toMatch(disabledAttr);
  });

  it("does not offer the history save without a handler or without stores", () => {
    expect(render()).not.toContain('data-testid="save-basket-history-btn"');

    const empty = render({
      onSaveBasket: () => undefined,
      recommendation: sampleRecommendation({ stores: [] }),
    });
    expect(empty).not.toContain('data-testid="save-basket-history-btn"');
  });

  it.each(BANNED_PATTERNS)("never uses %s", (_name, pattern) => {
    expect(render({ agentRun: sampleAgentRun() })).not.toMatch(pattern);
  });
});

describe("formatStoreHeading (B4)", () => {
  it("drops the chain when the store name already is the chain", () => {
    expect(formatStoreHeading(1, "Alimerka", "Alimerka")).toBe("1. Alimerka");
    expect(formatStoreHeading(2, "Carrefour", "Carrefour")).toBe("2. Carrefour");
  });

  it("keeps both when the name adds something the chain lacks", () => {
    expect(formatStoreHeading(1, "Carrefour", "Espacio León")).toBe("1. Carrefour, Espacio León");
    expect(formatStoreHeading(3, "Mercadona", "Av. de Ordoño II 28")).toBe(
      "3. Mercadona, Av. de Ordoño II 28",
    );
  });

  it("folds case and accents when comparing", () => {
    expect(formatStoreHeading(1, "Alimerka", "ALIMERKA Av. de Ordoño")).toBe(
      "1. ALIMERKA Av. de Ordoño",
    );
    expect(formatStoreHeading(1, "Día", "DIA Ramón y Cajal")).toBe("1. DIA Ramón y Cajal");
  });

  it("falls back to the chain when the name is empty", () => {
    expect(formatStoreHeading(1, "Gadis", "  ")).toBe("1. Gadis");
  });

  it("never joins names with a dash", () => {
    for (const chain of ["Alimerka", "Carrefour", "E.Leclerc"]) {
      expect(formatStoreHeading(1, chain, "Sucursal centro")).not.toMatch(/–|—/);
    }
  });
});

describe("shouldShowBrand (B4)", () => {
  it("hides the brand already inside the product name, insensitive to case and accents", () => {
    expect(shouldShowBrand("Leche semidesnatada Hacendado", "Hacendado")).toBe(false);
    expect(shouldShowBrand("Leche HACENDADO 1 l", "Hacendado")).toBe(false);
    expect(shouldShowBrand("Jamon serrano gran reserva", "Jamón Serrano")).toBe(false);
  });

  it("shows a brand the product name does not carry", () => {
    expect(shouldShowBrand("Leche entera", "Pascual")).toBe(true);
  });

  it("hides an empty brand", () => {
    expect(shouldShowBrand("Leche entera", null)).toBe(false);
    expect(shouldShowBrand("Leche entera", "   ")).toBe(false);
  });
});

describe("formatBoughtLine (B13)", () => {
  it("states the current amount even when a name lacks a weight or still says the old one", () => {
    expect(formatBoughtLine(line({ text: "Uva al peso", quantity_bought: "0.5008", base_unit: "kg" })))
      .toBe("500,8 g");
    expect(formatBoughtLine(line({ text: "1 litro de leche", quantity_bought: "0.75", base_unit: "l" })))
      .toBe("750 ml");
    expect(formatBoughtLine(line({ packs: 2, quantity_bought: "1.004", base_unit: "kg" })))
      .toBe("2 envases · 1,004 kg en total");
    expect(formatBoughtLine(line({ packs: 1, quantity_bought: "12", base_unit: "ud" })))
      .toBe("1 envase · 12 ud en total");
  });

  it("keeps the clean weight text for bulk fruit, without «envase»", () => {
    expect(formatBoughtLine({ text: "1 kg de plátanos", packs: 1, quantity_bought: "1.23" })).toBe(
      "1 kg de plátanos",
    );
    expect(formatBoughtLine({ text: "medio kilo de tomates", packs: 1, quantity_bought: "0.5" })).toBe(
      "medio kilo de tomates",
    );
  });

  it("treats a fractional bought amount as bulk even without a unit in the text", () => {
    expect(formatBoughtLine({ text: "plátanos", packs: 1, quantity_bought: "1.23" })).toBe(
      "plátanos",
    );
  });

  it("counts the packs of packaged products", () => {
    expect(formatBoughtLine({ text: "3 yogures", packs: 2, quantity_bought: "2" })).toBe(
      "2 envases",
    );
    expect(formatBoughtLine({ text: "1 docena de huevos", packs: 1, quantity_bought: "12" })).toBe(
      "1 envase",
    );
    expect(formatBoughtLine({ text: "2 l de leche", packs: 2, quantity_bought: "2" })).toBe(
      "2 envases",
    );
  });

  it("falls back to the bought amount when the text is empty and the line is bulk", () => {
    expect(formatBoughtLine({ text: "", packs: 1, quantity_bought: "1.5" })).toBe("1,5");
  });

  it("treats a missing pack count as a single pack", () => {
    expect(formatBoughtLine({ text: "pan de molde", packs: 0, quantity_bought: "1" })).toBe(
      "1 envase",
    );
  });
});
