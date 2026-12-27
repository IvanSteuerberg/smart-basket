// E2E flows of the Iteration 17 web rework: the conversational agent (questions, accumulated
// changes, «Sin asistente»), the plan view, the native dialogs (Cambiar, Ajustes, saved lists)
// and the mobile layout guarantees. Every test runs under the page guard of `mock.ts`: any
// console error, page error or unexpected /api failure fails the test.

import { type Page } from "@playwright/test";
import type {
  AgentRunResponse,
  CanonicalDetail,
  CategoriesResponse,
  ChainsResponse,
  Health,
  InterpretResponse,
  Product,
  ProductDetail,
  Recommendation,
  SectionsResponse,
} from "../src/api";
import {
  blockUnmocked,
  countAgentRunResponses,
  expect,
  expectNoHorizontalOverflow,
  mockJson,
  test,
  TRANSPARENT_1X1_PNG,
} from "./mock";

const ORIGIN = { lat: 42.5987, lon: -5.5671, label: "Plaza Mayor, 24003 León" };

const mockHealth: Health = {
  status: "ok",
  version: "0.1.0",
  engine_version: "0.1.0",
  database: "ok",
};

const mockSections: SectionsResponse = {
  sections: [{ key: "lacteos", name: "Lácteos", products: 2, image_url: null }],
};

const mockChains: ChainsResponse = {
  chains: [
    {
      code: "mercadona",
      name: "Mercadona",
      store_count: 3,
      product_count: 120,
      last_price_at: null,
    },
  ],
};

const interpretResolved: InterpretResponse = {
  items: [
    {
      line: 1,
      text: "2 l de leche",
      item: "leche",
      quantity: "2",
      unit: "l",
      category_key: "leche-entera",
      category_name: "Leche entera",
      brand: null,
      alternatives: [],
      resolved: true,
      needs_llm: false,
      exact_only: false,
      image_url: null,
      options: [],
    },
  ],
  llm_used: false,
  degraded: false,
};

/** The plan on screen: one Mercadona store selling one line of milk, route of two points. */
const baseRecommendation: Recommendation = {
  id: "rec-1",
  data_as_of: "2026-11-20T12:00:00Z",
  engine_version: "0.1.0",
  stores: [
    {
      store_id: "store-1",
      name: "Mercadona Palomera",
      chain: "Mercadona",
      address: "Av. de Portugal, 12",
      lat: 42.6001,
      lon: -5.565,
      position: 1,
      lines: [
        {
          line_id: 0,
          text: "2 l de leche",
          product_id: 101,
          canonical_id: 201,
          exact_only: false,
          product_name: "Leche entera Pascual 1L",
          brand: "Pascual",
          image_url: null,
          packs: 2,
          quantity_bought: "2",
          cost: "1.90",
        },
      ],
      subtotal: "1.90",
    },
  ],
  total_cost: "1.90",
  minutes: "14.28",
  missing: [],
  route: [
    [42.5987, -5.5671],
    [42.6001, -5.565],
  ],
  explanation: "Tu cesta en Mercadona ahorra 2,30 € respecto a la segunda opción.",
  degraded: false,
  flex_savings: null,
};

/** One generic milk line, as the draft keeps it in localStorage. */
function lecheDraftItem(): Record<string, unknown> {
  return {
    id: "line-1",
    text: "2 l de leche",
    categoryKey: "leche-entera",
    categoryName: "Leche entera",
    quantity: "2",
    unit: "l",
    brand: "",
    privateLabelOk: true,
  };
}

/** Fills localStorage with an origin, route options and the given draft. */
async function seedStore(
  page: Page,
  options: { draftItems?: Record<string, unknown>[]; draftText?: string } = {},
): Promise<void> {
  // The init script runs on every load; the flag makes it seed only the first one, so a
  // reload within the test keeps what the app has written since (M12).
  await page.addInitScript(
    (payload) => {
      if (localStorage.getItem("smart-basket.e2e-seeded")) return;
      localStorage.setItem("smart-basket.e2e-seeded", "1");
      localStorage.setItem("smart-basket.lists", JSON.stringify(payload.store));
    },
    {
      store: {
        schema_version: 4,
        lists: [],
        cart: [],
        draftText: options.draftText ?? "",
        draftItems: options.draftItems ?? [],
        origin: { lat: 42.5987, lon: -5.5671, label: "Plaza Mayor, 24003 León" },
        options: { mode: "walk", maxStores: 2, priority: "balanced", returnToOrigin: true },
      },
    },
  );
}

/** A completed agent run, with the fields the plan view reads. */
function agentRun(overrides: Partial<AgentRunResponse> = {}): AgentRunResponse {
  return {
    run_id: "run-1",
    recommendation_id: "rec-1",
    status: "completed",
    policy_name: "Agente ahorrador",
    model_name: "gpt-oss-120b",
    steps_count: 0,
    total_latency_ms: 12,
    buyer_summary: null,
    pending_question: null,
    alternatives_shown: [],
    mode: "walk",
    excluded_chains: [],
    recommendation: null,
    steps: [],
    ...overrides,
  };
}

/** The plan request bodies, in order, from a route that always answers the same plan. */
async function mockRecommendations(
  page: Page,
  recommendation: Recommendation,
): Promise<unknown[]> {
  const bodies: unknown[] = [];
  await page.route("**/api/recommendations", (route) => {
    bodies.push(route.request().postDataJSON());
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(recommendation),
    });
  });
  return bodies;
}

/** Calculates the seeded list and waits for the plan view. */
async function calculatePlan(page: Page): Promise<void> {
  await page.goto("/#/lista");
  await page.getByRole("button", { name: "Calcular plan", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Tu plan de compra" })).toBeVisible();
}

/** Reads the stored profile from IndexedDB, so the test waits for the real write. */
async function profileHas(page: Page, needle: string): Promise<boolean> {
  return page.evaluate(async (text) => {
    try {
      const database = await new Promise<IDBDatabase>((resolve, reject) => {
        const request = indexedDB.open("smart-basket");
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
      });
      const stored = await new Promise<unknown>((resolve, reject) => {
        const transaction = database.transaction("profile", "readonly");
        const request = transaction.objectStore("profile").get("profile");
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
      });
      database.close();
      return JSON.stringify(stored ?? null).includes(text);
    } catch {
      return false;
    }
  }, needle);
}

/** True when the only open dialog is a native <dialog> shown with showModal. */
async function isOpenNativeDialog(page: Page): Promise<boolean> {
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  return dialog.evaluate((element) => element instanceof HTMLDialogElement && element.open);
}

test.beforeEach(async ({ page }) => {
  await blockUnmocked(page);
  await page.route(/tile\.openstreetmap\.org/, (route) =>
    route.fulfill({ status: 200, contentType: "image/png", body: TRANSPARENT_1X1_PNG }),
  );
  await mockJson(page, "**/api/health", mockHealth);
  await mockJson(page, "**/api/categories", { sections: [] } satisfies CategoriesResponse);
  await mockJson(page, "**/api/chains", mockChains);
  await mockJson(page, "**/api/price-alerts", { items: [] });
  await mockJson(page, "**/api/sections", mockSections);
  await mockJson(page, "**/api/families?*", { families: [] });
  await mockJson(page, "**/api/geocode*", { results: [] });
  // The catalog the overflow sweep and «Elegir en el catálogo» open.
  await mockJson(page, "**/api/canonicals?*", { items: [], total: 0, page: 1, size: 24 });
  // The app always asks the agent to review a fresh plan; it may answer nothing new.
  await mockJson(page, "**/api/agent/runs", agentRun());
});

for (const width of [375, 1280]) {
  test(`shopping progress, shelf replacement and receipts survive reload at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 812 });
    await seedStore(page, { draftItems: [
      lecheDraftItem(),
      { ...lecheDraftItem(), id: "bread", text: "Pan", categoryKey: "pan", categoryName: "Pan", quantity: "1", unit: "ud" },
    ] });
    const shop = baseRecommendation.stores[0];
    const milk = shop.lines[0];
    const bread = { ...milk, line_id: 1, product_id: 102, canonical_id: 202, text: "Pan",
      product_name: "Pan del día", packs: 1, cost: "1.00" };
    const plan = {
      ...baseRecommendation, total_cost: "2.90", reference_cost: "3.50", savings: "0.60",
      stores: [
        { ...shop, store_id: 1 },
        { ...shop, store_id: 2, position: 2, chain: "Dia", name: "Dia", subtotal: "1.00", lines: [bread] },
      ],
    };
    const after = { ...plan, id: "rec-changed", total_cost: "3.00", savings: "0.50",
      preview_key: "c".repeat(64), stores: [
        { ...plan.stores[0], subtotal: "2.00", lines: [{ ...milk, product_name: "Leche de León", product_id: 321, cost: "2.00" }] },
        plan.stores[1],
      ] };
    await page.route("**/api/recommendations", (route) =>
      route.fulfill({ json: route.request().postDataJSON().replacement ? after : plan }));
    await calculatePlan(page);
    await page.getByRole("button", { name: "Empezar compra" }).click();
    const breadCheck = page.getByRole("checkbox", { name: /En el carro · Pan/ });
    await breadCheck.check();
    const breadReceipt = page.getByRole("textbox", { name: /ticket de Dia/ });
    await breadReceipt.fill("1,11");
    if (width === 375) {
      const saved = await page.evaluate(() => {
        sessionStorage.clear();
        return JSON.parse(localStorage.getItem("smart-basket.shopping-trip")!);
      });
      expect(saved.request).not.toHaveProperty("origin");
      expect(saved.plan.route).toEqual([]);
      expect(saved.plan.explanation).toBe("");
      await page.goto("/");
      await page.reload();
      await page.getByRole("button", { name: "Retomar compra en tienda" }).click();
    } else {
      await page.reload();
    }
    await expect(breadCheck).toBeChecked();
    await expect(breadReceipt).toHaveValue("1,11");
    await page.getByRole("button", { name: "No lo encuentro" }).first().click();
    await page.getByRole("button", { name: "Aplicar cambios" }).click();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await expect(breadCheck).toBeChecked();
    await expect(breadReceipt).toHaveValue("1,11");
    await page.getByRole("checkbox", { name: /En el carro · Leche de León/ }).check();
    const milkReceipt = page.getByRole("textbox", { name: /ticket de Mercadona/ });
    await milkReceipt.fill("2,003");
    const finish = page.getByRole("button", { name: "Finalizar compra" });
    await expect(finish).toBeDisabled();
    await milkReceipt.fill("2.10");
    await expect(page.getByText("0,21 € más de lo previsto.")).toBeVisible();
    await expectNoHorizontalOverflow(page);
    await page.getByRole("checkbox", { name: /Usar mis elecciones/ }).check();
    await finish.click();
    await expect(page.getByText(/Compra finalizada · 3,21/)).toBeVisible();
    await expect.poll(() => profileHas(page, "purchase/rec-changed/0")).toBe(true);
    await page.reload();
    await page.getByRole("button", { name: "Ver historial", exact: true }).click();
    await expect(page.getByTestId("savings-kpi-paid")).toContainText("3,21");
    await expect(page.getByTestId("savings-kpi-budget")).toContainText("3,00");
    const history = page.getByTestId("savings-history-dialog");
    await history.getByRole("button", { name: "Corregir tickets" }).click();
    const ticket = history.getByRole("textbox", { name: /Ticket de Mercadona/ });
    await ticket.fill("-1");
    await expect(history.getByRole("button", { name: "Confirmar cambios" })).toBeDisabled();
    await history.getByRole("button", { name: "Cancelar" }).click();
    await expect(page.getByTestId("savings-kpi-paid")).toContainText("3,21");
    await history.getByRole("button", { name: "Corregir tickets" }).click();
    await ticket.fill("2,01");
    await expectNoHorizontalOverflow(page);
    await history.getByRole("button", { name: "Confirmar cambios" }).click();
    await expect(history.getByText("Tickets actualizados.")).toBeVisible();
    await expect(page.getByTestId("savings-kpi-paid")).toContainText("3,12");
    await expect(page.getByTestId("savings-kpi-budget")).toContainText("3,00");
    await history.getByRole("button", { name: "Cerrar" }).click();
    await page.reload();
    await expect(page.getByText(/Compra finalizada · 3,12/)).toBeVisible();
    await expect(page.getByTestId("single-store-savings")).toHaveCount(0);
    await page.getByRole("button", { name: "Ver historial", exact: true }).click();
    await history.getByRole("button", { name: /Eliminar la compra/ }).click();
    await expect.poll(() => profileHas(page, "purchase/rec-changed/0")).toBe(false);
    await expectNoHorizontalOverflow(page);
  });

  test(`Sunday shelf changes are previewed, persisted and reversible at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 812 });
    await page.clock.setFixedTime(new Date("2026-12-26T23:15:00Z"));
    await seedStore(page, { draftItems: [
      lecheDraftItem(),
      { ...lecheDraftItem(), id: "line-2", text: "Pan", categoryKey: "pan", categoryName: "Pan", quantity: "1", unit: "ud" },
    ] });
    const store = baseRecommendation.stores[0];
    const milk = { ...store.lines[0], price_seen_at: "2026-12-23T09:00:00Z" };
    const bread = {
      ...milk, product_id: 205, line_id: 1, product_name: "Pan de pueblo", text: "Pan",
      cost: "1.00", packs: 1, brand: null, price_seen_at: "2026-12-25T12:00:00Z",
    };
    const original: Recommendation = {
      ...baseRecommendation, shopping_date: "2026-12-27", total_cost: "2.90",
      stores: [
        { ...store, store_id: 1, lines: [milk], opening_status: "open", opening_hours: ["09:00–14:00"] },
        { ...store, store_id: 2, position: 2, chain: "Dia", name: "Dia", address: "Calle Mayor", lines: [bread], subtotal: "1.00", opening_status: "unknown" },
      ],
    };
    const replacement = {
      ...milk, product_name: "Leche entera Dia", brand: "Dia", product_id: 202, cost: "2.20",
    };
    const changed: Recommendation = {
      ...original, id: "rec-2", total_cost: "3.20", minutes: "10.00", preview_key: "a".repeat(64),
      stores: [{ ...original.stores[1], position: 1, lines: [replacement, bread], subtotal: "3.20" }],
      explanation: "Tu cesta en Dia.",
    };
    await mockJson(page, "**/api/canonicals/201", { id: 201, name: "Leche", products: [] });
    const calls: { trial: boolean; body: Record<string, unknown> }[] = [];
    await page.route("**/api/recommendations", (route) => {
      const body = route.request().postDataJSON();
      const trial = route.request().headers()["x-smart-basket-trial"] === "true";
      calls.push({ trial, body });
      if (width === 375 && body.expected_plan) {
        return route.fulfill({ json: { ...changed, preview_key: "b".repeat(64), minutes: "11.00" } });
      }
      return route.fulfill({ json: body.excluded_products?.length ? changed : original });
    });
    await page.goto("/#/lista");
    await expect(page.getByLabel("Día de compra")).toHaveCount(0);
    await page.getByRole("button", { name: "Calcular plan", exact: true }).click();
    await expect(page.getByText("domingo 27 de diciembre")).toHaveCount(0);
    await expect(page.getByText(/Horario desconocido|Horario habitual|variar en festivos/)).toHaveCount(0);
    await expect(page.getByText(/Sin actualizar/)).toBeVisible();
    await expect(page.getByText(/Comprobado el/)).toBeVisible();
    const dialog = page.getByRole("dialog");
    const apply = dialog.getByRole("button", { name: "Aplicar cambios" });
    for (const cancel of [true, false]) {
      await page.getByRole("button", { name: "Cambiar", exact: true }).first().click();
      await dialog.getByRole("button", { name: "No lo encuentro" }).click();
      await expect(dialog.getByText(/Leche entera Dia/)).toBeVisible();
      await expect(dialog.getByText(/3,20 € · 10 min/)).toBeVisible();
      await expectNoHorizontalOverflow(page);
      if (cancel) {
        await dialog.getByRole("button", { name: "Cancelar" }).click();
        await expect(page.getByText("Productos que no encontraste", { exact: false })).toHaveCount(0);
      } else {
        await apply.click();
        if (width === 375) {
          await expect(dialog.getByText(/El plan ha cambiado/)).toBeVisible();
          await expect(dialog.getByText(/3,20 € · 11 min/)).toBeVisible();
          await apply.click();
          expect(calls[4].body.expected_plan).toBe("b".repeat(64));
        }
      }
    }
    await expect(dialog).toHaveCount(0);
    expect(calls.map((call) => call.trial)).toEqual(
      width === 375 ? [false, true, true, false, false] : [false, true, true, false],
    );
    expect(calls[3].body).toMatchObject({
      expected_plan: "a".repeat(64),
      items: calls[0].body.items, shopping_date: "2026-12-27",
      excluded_products: [{ store_id: 1, product_id: 101 }],
      replacement: { line_id: 0, store_id: 1, route_store_ids: [1, 2],
        kept_lines: [{ line_id: 1, store_id: 2, product_ids: [205] }] },
    });
    await page.reload();
    await expect(page.getByText("Leche entera Dia", { exact: true })).toBeVisible();
    await expect(page.getByText("Pan de pueblo", { exact: true })).toBeVisible();
    await expect(page.getByText("domingo 27 de diciembre")).toHaveCount(0);
    const chat = page.waitForRequest("**/api/agent/runs");
    await page.getByLabel("Pide un cambio").fill("¿Cuánto tardo?");
    await page.getByRole("button", { name: "Pedir", exact: true }).click();
    const continued = (await chat).postDataJSON();
    expect(continued).toMatchObject({
      recommendation_id: "rec-2",
      request: { shopping_date: "2026-12-27", excluded_products: [{ store_id: 1, product_id: 101 }] },
    });
    expect(continued.request).not.toHaveProperty("replacement");
    await page.getByText("Productos que no encontraste (1)").click();
    await page.getByRole("button", { name: "Deshacer", exact: true }).click();
    await apply.click();
    await expect(dialog).toHaveCount(0);
    await expect(page.getByRole("article").getByText("Leche entera Pascual 1L", { exact: true })).toBeVisible();
    expect(calls.at(-1)?.body.excluded_products).toEqual([]);
    await expectNoHorizontalOverflow(page);
  });
}

test("a shopper can finish yesterday's trip after midnight without updating yesterday's prices", async ({ page }) => {
  await page.clock.setFixedTime(new Date("2026-12-26T22:40:00Z"));
  await seedStore(page, { draftItems: [lecheDraftItem()] });
  const requests = await mockRecommendations(page, {
    ...baseRecommendation, shopping_date: "2026-12-26",
  });
  await calculatePlan(page);
  await page.getByRole("button", { name: "Empezar compra" }).click();
  await page.getByRole("checkbox", { name: /En el carro ·/ }).check();
  await page.getByRole("textbox", { name: /ticket de Mercadona/ }).fill("2,01");
  await page.getByRole("button", { name: "Ver plan", exact: true }).click();
  await page.clock.setFixedTime(new Date("2026-12-26T23:10:00Z"));
  await page.reload();
  await expect(page.getByText(/Este plan es de un día anterior/)).toHaveCount(0);
  await expect(page.getByRole("button", { name: "No lo encuentro" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Ver plan", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "Finalizar compra" }).click();
  await expect(page.getByText(/Tus tickets están en el historial/)).toBeVisible();
  await page.getByRole("button", { name: "Ver historial", exact: true }).click();
  await expect(page.getByTestId("savings-kpi-paid")).toContainText("2,01");
  expect(requests).toHaveLength(1);
});

test("discarding progress requires confirmation and leaves the original plan intact", async ({ page }) => {
  await seedStore(page, { draftItems: [lecheDraftItem()] });
  await mockRecommendations(page, baseRecommendation);
  await calculatePlan(page);
  const start = page.getByRole("button", { name: "Empezar compra" });
  const line = page.getByRole("checkbox", { name: /En el carro ·/ });
  await start.click();
  await line.check();
  await page.getByRole("button", { name: "Descartar progreso", exact: true }).click();
  await page.getByRole("button", { name: "Cancelar", exact: true }).click();
  await expect(line).toBeChecked();
  await page.getByRole("button", { name: "Descartar progreso", exact: true }).click();
  await page.getByRole("button", { name: "Sí, descartar progreso" }).click();
  await page.reload();
  await start.click();
  await expect(line).not.toBeChecked();
});

test("a full local history never gives a false confirmation or loses the ticket", async ({ page }) => {
  await seedStore(page, { draftItems: [lecheDraftItem()] });
  await mockRecommendations(page, baseRecommendation);
  await calculatePlan(page);
  await page.evaluate(() => {
    const write = Storage.prototype.setItem;
    Storage.prototype.setItem = function(key, value) {
      if (key === "smart-basket.accepted-baskets") throw new DOMException("Full", "QuotaExceededError");
      write.call(this, key, value);
    };
  });
  await page.getByTestId("save-basket-history-btn").click();
  await expect(page.getByText(/No se pudo guardar el plan/)).toBeVisible();
  await page.getByRole("button", { name: "Empezar compra" }).click();
  await page.getByRole("checkbox", { name: /En el carro ·/ }).check();
  await page.getByRole("button", { name: "Coincide con lo previsto" }).click();
  await page.getByRole("button", { name: "Finalizar compra" }).click();
  await expect(page.getByText(/No se ha podido guardar la compra/)).toBeVisible();
  await page.reload();
  await expect(page.getByRole("textbox", { name: /ticket de Mercadona/ })).toHaveValue("1,90");
  await page.getByRole("button", { name: "Finalizar compra" }).click();
  await expect(page.getByText(/Compra finalizada · 1,90/)).toBeVisible();
});

test("checkout without coverage keeps only purchased products, stores and habits", async ({ page, context }) => {
  await seedStore(page, { draftItems: [lecheDraftItem()] });
  const shop = baseRecommendation.stores[0];
  const bread = { ...shop.lines[0], line_id: 1, product_id: 202, text: "Pan",
    category_name: "Pan", product_name: "Pan del día", cost: "1.00" };
  await mockRecommendations(page, {
    ...baseRecommendation, total_cost: "3.90", reference_cost: "5.00", savings: "1.10",
    stores: [
      { ...shop, store_id: 1, lines: [{ ...shop.lines[0], category_name: "Leche" }, bread], subtotal: "2.90" },
      { ...shop, store_id: 2, position: 2, chain: "Dia", name: "Dia",
        subtotal: "1.00", lines: [{ ...bread, product_name: "Pan de molde", line_id: 2 }] },
    ],
  });
  await calculatePlan(page);
  await page.getByRole("button", { name: "Empezar compra" }).click();
  await context.setOffline(true);
  await expect(page.getByText(/Sin conexión. Puedes marcar/)).toBeVisible();
  await expect(page.getByRole("button", { name: "No lo encuentro" }).first()).toBeDisabled();
  await page.getByRole("checkbox", { name: /En el carro · Leche/ }).check();
  await page.getByRole("button", { name: "Comprar solo lo marcado" }).click();
  await expect(page.getByText(/Sin compra en esta tienda/)).toBeVisible();
  await expect(page.getByText(/Compra parcial · 1 de 3 productos/)).toBeVisible();
  await page.getByRole("button", { name: "Coincide con lo previsto" }).click();
  await context.setOffline(false);
  await page.reload();
  await expect(page.getByRole("textbox", { name: /ticket de Mercadona/ })).toHaveValue("1,90");
  await page.getByRole("checkbox", { name: /Usar mis elecciones/ }).check();
  await page.getByRole("button", { name: "Finalizar compra" }).click();
  await expect(page.getByText(/Compra parcial · 1 de 3 productos del plan/)).toBeVisible();
  await expect.poll(() => profileHas(page, "purchase/rec-1/0")).toBe(true);
  expect(await profileHas(page, "purchase/rec-1/1")).toBe(false);
  await page.getByRole("button", { name: "Ver historial", exact: true }).click();
  const dialog = page.getByTestId("savings-history-dialog");
  await expect(dialog.getByTestId("savings-kpi-paid")).toContainText("1,90");
  await expect(dialog.getByTestId("savings-kpi-budget")).toContainText("1,90");
  await expect(dialog.getByText(/Compra parcial · 1 de 3 productos/)).toBeVisible();
  await expect(dialog.getByText(/Referencia estimada/)).toHaveCount(0);
  await expect(dialog.getByText(/Dia/)).toHaveCount(0);
});

test("a mixed line shows both photos and repeats one request after checkout", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await seedStore(page, { draftItems: [lecheDraftItem()] });
  const bottle = "/api/photos/ab/" + "ab".repeat(16) + ".webp";
  const carton = "/api/photos/cd/" + "cd".repeat(16) + ".webp";
  await page.route("**/api/photos/*/*.webp", (route) =>
    route.fulfill({ contentType: "image/png", body: TRANSPARENT_1X1_PNG }));
  const shop = baseRecommendation.stores[0];
  const mixed = {
    ...shop.lines[0], product_name: "Botella + Brik", product_ids: [101, 202],
    product_names: ["Botella", "Brik"], packs: 3, base_unit: "l" as const, quantity_requested: "2",
    pack_details: [
      { product_id: 101, product_name: "Botella", image_url: bottle,
        packs: 1, quantity_bought: "1", cost: "0.90" },
      { product_id: 202, product_name: "Brik", image_url: carton,
        packs: 2, quantity_bought: "1", cost: "1.00" },
    ],
  };
  await mockRecommendations(page, {
    ...baseRecommendation, stores: [{ ...shop, store_id: 1, lines: [mixed] }],
  });
  await calculatePlan(page);
  const details = page.getByRole("list", { name: "Envases de este producto" });
  await expect(details).toContainText("1 × Botella");
  await expect(details).toContainText("2 × Brik");
  await expect(details.getByRole("img", { name: "Botella" })).toHaveAttribute("src", bottle);
  await expect(details.getByRole("img", { name: "Brik" })).toHaveAttribute("src", carton);
  await page.getByRole("button", { name: "Empezar compra" }).click();
  await expect(page.getByRole("button", { name: /No encuentro .*ref\./ })).toHaveCount(2);
  const check = page.getByRole("checkbox", { name: /En el carro · 1 × Botella \+ 2 × Brik/ });
  await check.check();
  await expectNoHorizontalOverflow(page);
  await page.reload();
  await expect(check).toBeChecked();
  await expect(details).toContainText("1 l · 1,00 €");
  await page.getByRole("button", { name: "Coincide con lo previsto" }).click();
  await page.getByRole("button", { name: "Finalizar compra" }).click();
  await expect(page.getByText(/Compra finalizada · 1,90/)).toBeVisible();
  const saved = await page.evaluate(() =>
    JSON.parse(localStorage.getItem("smart-basket.accepted-baskets")!).baskets[0]);
  expect(saved.repeat_items).toHaveLength(1);
  expect(saved.repeat_items[0]).toMatchObject({ text: "2 l de leche", quantity: "2", unit: "l" });
  expect(saved.repeat_items[0]).not.toHaveProperty("pack_details");
  expect(saved.repeat_packs).toEqual([{ product_id: 101, packs: 3, quantity_bought: 2,
    base_unit: "l", image_url: bottle, second_image_url: carton }]);
  await page.getByRole("button", { name: "Ver historial", exact: true }).click();
  const history = page.getByTestId("savings-history-dialog");
  await history.getByText("Ver lista para repetir").click();
  await expect(history.locator('table img[src^="/api/photos/"]')).toHaveCount(2);
  await history.getByRole("button", { name: "Repetir lo comprado" }).click();
  await history.getByRole("button", { name: "Sustituir lista" }).click();
  await expect(history).not.toBeVisible();
  await page.reload();
  await expect(page.locator('main li img[src^="/api/photos/"]')).toHaveCount(2);
  await expect(page.locator("main")).toContainText("Compra anterior · 3 envases · 2 l");
  await expectNoHorizontalOverflow(page);
  await page.getByRole("button", { name: /Historial de ahorro/ }).click();
  await history.getByRole("button", { name: /Eliminar la compra del/ }).click();
  await history.getByRole("button", { name: "Cerrar" }).click();
  await expect(page.locator('main li img[src^="/api/photos/"]')).toHaveCount(0);
  await page.reload();
  await expect(page.locator("main")).toContainText("2 l de leche");
  await expect(page.locator("main")).not.toContainText("Compra anterior");
  await expect(page.locator('main li img[src^="/api/photos/"]')).toHaveCount(0);
});

test("repeat a partial purchase with fresh prices and only the requested quantities", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  const bread = { ...lecheDraftItem(), id: "bread", text: "Pan", categoryKey: "pan",
    categoryName: "Pan", quantity: "1", unit: "ud" };
  await seedStore(page, { draftItems: [bread, lecheDraftItem()] });
  const shop = baseRecommendation.stores[0];
  const milk = shop.lines[0];
  const old = {
    ...baseRecommendation, total_cost: "2.90",
    stores: [{ ...shop, store_id: 1, subtotal: "2.90", lines: [
      { ...milk, product_name: "Pan de hogaza", text: "Pan", packs: 1, cost: "1.00", product_id: 990 },
      { ...milk, line_id: 1, quantity_bought: "3" },
    ] }],
  };
  const current = {
    ...baseRecommendation, id: "rec-new", total_cost: "2.40",
    stores: [{ ...shop, store_id: 1, subtotal: "2.40",
      lines: [{ ...milk, product_name: "Leche de hoy", cost: "2.40" }] }],
  };
  const requests: { items: unknown[] }[] = [];
  await page.route("**/api/recommendations", (route) => {
    requests.push(route.request().postDataJSON());
    return route.fulfill({ json: requests.length === 1 ? old : current });
  });
  await calculatePlan(page);
  await page.getByRole("button", { name: "Empezar compra" }).click();
  await page.getByRole("checkbox", { name: /En el carro · Leche/ }).check();
  await page.getByRole("button", { name: "Comprar solo lo marcado" }).click();
  await page.getByRole("textbox", { name: /ticket de Mercadona/ }).fill("1,97");
  await page.getByRole("button", { name: "Finalizar compra" }).click();
  await expect(page.getByText(/Compra finalizada · 1,97/)).toBeVisible();
  await page.reload();
  await page.getByRole("button", { name: "Ver historial", exact: true }).click();
  const history = page.getByTestId("savings-history-dialog");
  const repeat = history.getByRole("button", { name: "Repetir lo comprado" });
  await history.getByText("Ver lista para repetir").click();
  const preview = history.getByRole("table").filter({ hasText: "Línea original" });
  await expect(preview.getByRole("row")).toHaveCount(2);
  await expect(preview.getByRole("cell", { name: "2 l", exact: true })).toBeVisible();
  await expect(preview).not.toContainText("Pan");
  await repeat.click();
  await history.getByRole("button", { name: "Cancelar" }).click();
  await expect(history.getByTestId("savings-kpi-paid")).toContainText("1,97");
  await repeat.click();
  await expectNoHorizontalOverflow(page);
  await history.getByRole("button", { name: "Sustituir lista" }).click();
  await expect(history).not.toBeVisible();
  await expect(page.getByRole("button", { name: "Calcular plan", exact: true })).toBeVisible();
  await page.reload();
  expect(requests).toHaveLength(1);
  await page.getByRole("button", { name: "Calcular plan", exact: true }).click();
  await expect(page.getByText(/Leche de hoy · Pascual/)).toBeVisible();
  await expect(page.getByRole("region", { name: "Tu plan de compra" })).toContainText("2,40 €");
  expect(requests).toHaveLength(2);
  expect(requests[1].items).toEqual([requests[0].items[1]]);
  expect(requests[1].items[0]).toMatchObject({ text: "2 l de leche", quantity: "2", unit: "l" });
  await expectNoHorizontalOverflow(page);
});

test("the product photo distinguishes no source, a failed source and a working original", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  const details: CanonicalDetail = {
    id: 501, name: "Arroz", category_key: "arroz", category_name: "Arroz",
    from_price: "1.20", from_unit_price: "1.20", base_unit: "kg", image_url: null,
    product_count: 1, chains: ["mercadona"], exact_only: false, products: [],
  };
  await mockJson(page, "**/api/canonicals/501", details);
  const broken = { ...details, image_url: "/api/photos/ab/unreadable.webp" };
  await mockJson(page, "**/api/canonicals/502", { ...broken, id: 502 });
  await mockJson(page, "**/api/canonicals/503", {
    ...broken, id: 503, image_full_url: "/original.png", image_from_alternative: true,
  });
  await page.route("**/api/photos/ab/unreadable.webp", route =>
    route.fulfill({ contentType: "image/webp", body: "invalid" }));
  await page.route("**/original.png", route =>
    route.fulfill({ contentType: "image/png", body: TRANSPARENT_1X1_PNG }));
  await page.goto("/#/generico/501");
  await expect(page.getByRole("img", { name: "Arroz · Sin foto" })).toHaveText("Sin foto");
  await page.goto("/#/generico/502");
  await expect(page.getByText("No se pudo cargar la foto")).toBeVisible();
  await page.goto("/#/generico/503");
  const original = page.getByRole("img", { name: "Arroz", exact: true });
  await expect(original).toHaveAttribute("src", "/original.png");
  await expect(original).toHaveCSS("opacity", "1");
  await expect(page.getByText("Foto de otra opción")).toBeVisible();
  await expect(page.getByText("No se pudo cargar la foto")).toHaveCount(0);
  await expectNoHorizontalOverflow(page);
});

test("the retailer page is optional when both individual photos fail", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  const url = "https://www.alimerkaonline.es/10032768.html";
  const product: ProductDetail = {
    id: 518, name: "Vino rosado", brand: "Piccolo Napoli", private_label: false,
    packaging: "75 cl", image_url: "/bad-copy.webp", image_full_url: "/bad-original.png",
    chain: "Alimerka", price: "1.90", unit_price: "2.53", base_unit: "l", base_quantity: "0.75",
    canonical: null, alternatives: [], retailer_url: url,
  };
  let visits = 0;
  await page.route(url, route => { visits++; return route.abort(); });
  await page.route("**/bad-*", route => route.fulfill({ status: 404 }));
  await page.route("**/good.png", route =>
    route.fulfill({ contentType: "image/png", body: TRANSPARENT_1X1_PNG }));
  await mockJson(page, "**/api/products/518", product);
  await mockJson(page, "**/api/products/519", { ...product, id: 519, image_full_url: "/good.png" });
  await mockJson(page, "**/api/products/520", {
    ...product, id: 520, image_url: null, image_full_url: null, chain: "Lupa",
    retailer_url: "https://www.lupaonline.com/santander/atun-027023",
  });
  await mockJson(page, "**/api/products/521", {
    ...product, id: 521, image_url: null, image_full_url: null, chain: "Lupa",
  });
  await page.goto("/#/producto/518");
  const link = page.getByRole("link", { name: /Ver ficha en/ });
  await expect(link).toHaveAttribute("href", url);
  await expect(link).toHaveAttribute("rel", "noopener noreferrer");
  await expect(link).toHaveAttribute("target", "_blank");
  await expect(page.getByText("No se pudo cargar la foto")).toBeVisible();
  await expectNoHorizontalOverflow(page);
  await page.goto("/#/producto/519");
  await expect(page.locator('img[src="/good.png"]')).toHaveCSS("opacity", "1");
  await expect(link).toHaveCount(0);
  await page.goto("/#/producto/520");
  await expect(page.getByText(/tienda de Santander/)).toBeVisible();
  await expect(link).toHaveAttribute("href", /lupaonline\.com\/santander\//);
  await expectNoHorizontalOverflow(page);
  await page.goto("/#/producto/521");
  await expect(page.getByText("Sin foto", { exact: true })).toBeVisible();
  await expect(link).toHaveCount(0);
  expect(visits).toBe(0);
});

test("the ECI flyer stays separate from the unverified local price", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  await page.clock.setFixedTime(new Date("2026-12-27T12:00:00Z"));
  const url = "https://viewer.ipaper.io/el-corte-ingles/2026/eci/gc/ofertivos/supermercado/1216/ecisupermercado1226q2/?page=30";
  const product: ProductDetail = {
    id: 522, name: "Café molido", brand: null, private_label: false,
    packaging: "250 g", image_url: null, chain: "El Corte Inglés", price: "3.20",
    unit_price: "12.8", base_unit: "kg", base_quantity: "0.25", canonical: null,
    alternatives: [], price_seen_at: "2026-12-23T12:00:00Z",
    advertised_price: { price: "2.45", valid_from: "2026-12-16", valid_until: "2026-12-31", page: 30, url },
  };
  await mockJson(page, "**/api/products/522", product);
  await page.goto("/#/producto/522");
  await expect(page.getByText("3,20 €", { exact: true })).toBeVisible();
  await expect(page.getByText(/Precio de referencia · 23\/12\/2026/)).toBeVisible();
  await expect(page.getByText(/Folleto · 2,45 € por envase/)).toBeVisible();
  await expect(page.getByText(/sin confirmar|Sin actualizar/)).toHaveCount(0);
  const link = page.getByRole("link", { name: /Ver folleto · hasta el 31 de diciembre/ });
  await expect(link).toHaveAttribute("href", url);
  await expect(link).toHaveAttribute("rel", "noopener noreferrer");
  await expect(link).toHaveAttribute("target", "_blank");
  await expectNoHorizontalOverflow(page);
});

test("a flyer is an optional source link, never a product photo", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  const url = "https://radarsuper.com/img/s/chain-leaflets/carrefour/8157/page-019.jpg?width=1200&quality=80";
  const product: ProductDetail = {
    id: 511, name: "Vino tinto", brand: "Bardesano", private_label: false,
    packaging: "1 ud", image_url: null, chain: "carrefour", price: "2.25",
    unit_price: "2.25", base_unit: "ud", base_quantity: "1", canonical: null,
    alternatives: [], flyer_url: url, flyer_page: 19,
  };
  await mockJson(page, "**/api/products/511", product);
  await mockJson(page, "**/api/products/512", {
    ...product, id: 512, flyer_url: "https://radarsuper.com.invalid/folleto",
  });
  await page.goto("/#/producto/511");
  const link = page.getByRole("link", { name: /Ver página 19 del folleto/ });
  await expect(link).toHaveAttribute("href", url);
  await expect(link).toHaveAttribute("rel", "noopener noreferrer");
  await expect(link).toHaveAttribute("target", "_blank");
  await expect(page.locator("img[src*='chain-leaflets']")).toHaveCount(0);
  await expectNoHorizontalOverflow(page);
  await page.goto("/#/producto/512");
  await expect(page.getByText("Sin foto", { exact: true })).toBeVisible();
  await expect(link).toHaveCount(0);
});

test("an unavailable exact reference stays missing until the shopper undoes the report", async ({ page }) => {
  await seedStore(page, { draftItems: [lecheDraftItem()] });
  const store = baseRecommendation.stores[0];
  const original = {
    ...baseRecommendation,
    stores: [{ ...store, store_id: 11, chain: "El Corte Inglés",
      lines: [{ ...store.lines[0], exact_only: true, price_seen_at: null }] }],
  };
  const missing: Recommendation = {
    ...baseRecommendation, id: "empty", total_cost: "0", minutes: "0", stores: [], route: [],
    missing: [{ line_id: 0, text: "2 l de leche", reason: "not_available", stop: null }],
    explanation: "Falta la leche.",
  };
  await page.route("**/api/recommendations", (route) =>
    route.fulfill({ json: route.request().postDataJSON().excluded_products?.length ? missing : original }),
  );
  await calculatePlan(page);
  await page.getByRole("button", { name: "No lo encuentro" }).click();
  await expect(page.getByText("Sin cubrir: 2 l de leche")).toBeVisible();
  await page.getByRole("button", { name: "Aplicar cambios" }).click();
  await expect(page.getByText("No incluido")).toBeVisible();
  await page.getByRole("button", { name: "Volver a la lista" }).click();
  await page.reload();
  const recalculation = page.waitForRequest("**/api/recommendations");
  await page.getByRole("button", { name: "Calcular plan", exact: true }).click();
  expect((await recalculation).postDataJSON().excluded_products).toEqual([{ store_id: 11, product_id: 101 }]);
  await page.getByText("Productos que no encontraste (1)").click();
  await page.getByRole("button", { name: "Deshacer", exact: true }).click();
  await expect(page.getByRole("dialog").getByText("Leche entera Pascual 1L", { exact: true })).toBeVisible();
  await expect(page.getByRole("dialog").getByText(/sin confirmar/)).toHaveCount(0);
  await page.getByRole("button", { name: "Aplicar cambios" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByRole("article").getByText("Leche entera Pascual 1L", { exact: true })).toBeVisible();
});

test("a waiting agent question offers clickable options and applies the answer", async ({
  page,
}) => {
  await seedStore(page, { draftItems: [lecheDraftItem()] });

  const waiting = agentRun({
    status: "waiting_shopper",
    pending_question: {
      line_index: 0,
      prompt: "¿Qué leche compras normalmente?",
      options: [
        { label: "Leche entera", canonical_id: 201, price: "1.05" },
        { label: "Leche sin lactosa", canonical_id: 202, price: "1.15" },
      ],
    },
  });
  await mockJson(page, "**/api/recommendations", baseRecommendation);
  await mockJson(page, "**/api/agent/runs", waiting);

  const answeredRecommendation: Recommendation = {
    ...baseRecommendation,
    stores: [
      {
        ...baseRecommendation.stores[0],
        lines: [
          {
            ...baseRecommendation.stores[0].lines[0],
            product_id: 999,
            product_name: "Leche entera Hacendado 1L",
            brand: "Hacendado",
            cost: "1.05",
          },
        ],
        subtotal: "1.05",
      },
    ],
    total_cost: "1.05",
  };
  let answerBody: unknown = null;
  await page.route("**/api/agent/runs/*/answer", (route) => {
    answerBody = route.request().postDataJSON();
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(
        agentRun({
          buyer_summary: "He cambiado la leche por la que has elegido.",
          recommendation: answeredRecommendation,
        }),
      ),
    });
  });

  await calculatePlan(page);

  // The question box with its priced options.
  await expect(page.getByText("¿Qué leche compras normalmente?")).toBeVisible();
  const entera = page.getByRole("button", { name: /Leche entera.*1,05 €/ });
  await expect(entera).toBeVisible();
  await expect(page.getByRole("button", { name: /Leche sin lactosa.*1,15 €/ })).toBeVisible();

  await entera.click();

  // The click answers the run with the option it stands for.
  await expect.poll(() => answerBody).toEqual({
    option_index: 0,
    choice_label: "Leche entera",
    canonical_id: 201,
  });
  // The plan takes the product of the chosen option, and the question is gone.
  await expect(page.getByText("Leche entera Hacendado 1L")).toBeVisible();
  await expect(page.getByText("He cambiado la leche por la que has elegido.")).toBeVisible();
  await expect(page.getByText("¿Qué leche compras normalmente?")).toHaveCount(0);
});

test("follow-up chips keep the conversation on one run and one summary (C2, M5)", async ({
  page,
}) => {
  await seedStore(page, { draftItems: [lecheDraftItem()] });
  await mockJson(page, "**/api/recommendations", baseRecommendation);

  const firstSummary = "He revisado tu cesta: todo en Mercadona por 1,90 €.";
  const withoutLidl = "He quitado Lidl del plan.";
  const oneStore = "Ahora compras todo en una sola tienda.";
  await mockJson(
    page,
    "**/api/agent/runs",
    agentRun({ buyer_summary: firstSummary, recommendation: baseRecommendation }),
  );

  const messages: { url: string; body: unknown }[] = [];
  let followUps = 0;
  await page.route("**/api/agent/runs/*/message", (route) => {
    followUps += 1;
    messages.push({ url: route.request().url(), body: route.request().postDataJSON() });
    const run =
      followUps === 1
        ? agentRun({
            buyer_summary: withoutLidl,
            excluded_chains: ["lidl"],
            recommendation: {
              ...baseRecommendation,
              explanation: "Sin Lidl, el plan se queda como estaba.",
            },
          })
        : agentRun({
            buyer_summary: oneStore,
            recommendation: {
              ...baseRecommendation,
              explanation: "Con una sola tienda, el plan es este.",
            },
          });
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(run),
    });
  });

  await calculatePlan(page);

  // One summary (M5): the agent's confirmation, never the engine explanation next to it.
  await expect(page.getByText(firstSummary)).toBeVisible();
  await expect(page.getByText(baseRecommendation.explanation)).toHaveCount(0);

  // «Sin Lidl» and then «Solo 1 tienda», as quick chips.
  await page.getByRole("button", { name: "Sin Lidl", exact: true }).click();
  await expect(page.getByText(withoutLidl)).toBeVisible();
  await expect(page.getByText("Sin Lidl, el plan se queda como estaba.")).toHaveCount(0);

  await page.getByRole("button", { name: "Solo 1 tienda", exact: true }).click();
  await expect(page.getByText(oneStore)).toBeVisible();
  await expect(page.getByText("Con una sola tienda, el plan es este.")).toHaveCount(0);

  // Both changes travelled as messages of the same run, with the origin.
  expect(messages).toHaveLength(2);
  expect(messages[0].url).toContain("/api/agent/runs/run-1/message");
  expect(messages[1].url).toContain("/api/agent/runs/run-1/message");
  expect(messages[0].body).toEqual({
    message: "Sin Lidl",
    origin: { lat: ORIGIN.lat, lon: ORIGIN.lon },
  });
  expect(messages[1].body).toEqual({
    message: "Solo 1 tienda",
    origin: { lat: ORIGIN.lat, lon: ORIGIN.lon },
  });
});

test("«Sin asistente» recalculates with the default policy and disables the changes", async ({
  page,
}) => {
  await seedStore(page, { draftItems: [lecheDraftItem()] });
  await mockJson(page, "**/api/recommendations", baseRecommendation);

  const runs: Record<string, unknown>[] = [];
  const agentRunsDone = countAgentRunResponses(page);
  await page.route("**/api/agent/runs", (route) => {
    runs.push(route.request().postDataJSON() as Record<string, unknown>);
    const run =
      runs.length === 1
        ? agentRun({ buyer_summary: "He revisado tu cesta con el asistente." })
        : agentRun({ policy_name: "default", buyer_summary: null });
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(run),
    });
  });

  await calculatePlan(page);
  await expect(page.getByText("He revisado tu cesta con el asistente.")).toBeVisible();

  const toggle = page.getByRole("switch", { name: "Sin asistente" });
  await expect(toggle).toHaveAttribute("aria-checked", "false");
  await toggle.click();

  // The recalculation asks for the default policy, with no agent summary on top.
  await expect(toggle).toHaveAttribute("aria-checked", "true");
  await expect.poll(() => runs.length).toBe(2);
  expect(runs[0]).not.toHaveProperty("policy");
  expect(runs[1]).toMatchObject({ policy: "default" });
  await expect(page.getByText("He revisado tu cesta con el asistente.")).toHaveCount(0);
  await expect(page.getByText(baseRecommendation.explanation)).toBeVisible();

  // «Pide un cambio» and its chips are disabled, with a clear notice.
  await expect(page.getByLabel("Pide un cambio")).toBeDisabled();
  await expect(page.getByRole("button", { name: "Sin Lidl", exact: true })).toBeDisabled();
  await expect(
    page.getByText(
      "El asistente de compra está desactivado. Desactiva «Sin asistente» para pedir cambios con texto libre.",
    ),
  ).toBeVisible();
  // Both agent reviews (plan and default-policy comparison) have answered.
  await expect.poll(agentRunsDone).toBe(2);
});

test("«Aplicar a toda la lista» recalculates every line for any brand", async ({ page }) => {
  await seedStore(page, {
    draftItems: [
      {
        id: "line-1",
        text: "Leche entera Pascual 1L",
        categoryKey: "leche-entera",
        categoryName: "Leche entera",
        productId: 101,
        quantity: "2",
        unit: "ud",
        brand: "Pascual",
        privateLabelOk: true,
        accept: "exact",
        locked: false,
        exactOnly: false,
      },
    ],
  });
  const withFlex: Recommendation = {
    ...baseRecommendation,
    flex_savings: { total: "0.85", lines: [{ line_id: 0, savings: "0.85" }] },
  };
  const bodies = await mockRecommendations(page, withFlex);
  const agentRunsDone = countAgentRunResponses(page);

  await calculatePlan(page);

  // The banner and the line note both show the possible saving.
  await expect(page.getByText(/Con cualquier marca ahorrarías 0,85\s*€\./)).toBeVisible();
  await expect(page.getByText(/0,85\s*€ menos con cualquier marca/)).toBeVisible();

  await page.getByRole("button", { name: "Aplicar a toda la lista" }).click();

  await expect.poll(() => bodies.length).toBe(2);
  const first = (bodies[0] as { items: Record<string, unknown>[] }).items[0];
  const second = (bodies[1] as { items: Record<string, unknown>[] }).items[0];
  expect(first).toMatchObject({ product_id: 101, accept: "exact" });
  expect(second).toMatchObject({ product_id: 101, accept: "equivalent" });
  // The agent review of the recalculated plan has answered too.
  await expect.poll(agentRunsDone).toBe(2);
});

test("«Cambiar» opens a native dialog, warns about other chains and applies the choice", async ({
  page,
}) => {
  await seedStore(page, { draftItems: [lecheDraftItem()] });
  const bodies = await mockRecommendations(page, baseRecommendation);
  const agentRunsDone = countAgentRunResponses(page);

  const detail: CanonicalDetail = {
    id: 201,
    name: "Leche entera",
    category_key: "leche-entera",
    category_name: "Leche entera",
    image_url: null,
    from_price: "1.05",
    from_unit_price: "1.05",
    base_unit: "l",
    product_count: 2,
    chains: ["mercadona"],
    exact_only: false,
    products: [
      {
        id: 101,
        name: "Leche entera Pascual 1L",
        brand: "Pascual",
        private_label: false,
        packaging: "Botella 1 L",
        image_url: null,
        chain: "Mercadona",
        price: "1.90",
        unit_price: "1.90",
        base_unit: "l",
        base_quantity: "1",
        canonical: {
          id: 201,
          name: "Leche entera",
          category_key: "leche-entera",
          category_name: "Leche entera",
          exact_only: false,
        },
      },
      {
        id: 999,
        name: "Leche entera Hacendado 1L",
        brand: "Hacendado",
        private_label: true,
        packaging: "Brik 1 L",
        image_url: null,
        chain: "Mercadona",
        price: "1.05",
        unit_price: "1.05",
        base_unit: "l",
        base_quantity: "1",
        canonical: {
          id: 201,
          name: "Leche entera",
          category_key: "leche-entera",
          category_name: "Leche entera",
          exact_only: false,
        },
      },
    ],
  };
  await mockJson(page, "**/api/canonicals/201", detail);

  const diaMilk: Product = {
    id: 2,
    name: "Leche entera Dia 1L",
    brand: "Dia",
    private_label: true,
    packaging: "Botella 1 L",
    image_url: null,
    chain: "Dia",
    price: "1.09",
    unit_price: "1.09",
    base_unit: "l",
    base_quantity: "1",
    // Another canonical of the same category: «Otras opciones parecidas» excludes the
    // products of the canonical being changed, so this one only shows there.
    canonical: {
      id: 202,
      name: "Leche entera Dia",
      category_key: "leche-entera",
      category_name: "Leche entera",
      exact_only: false,
    },
  };
  await page.route("**/api/products**", (route) => {
    const url = new URL(route.request().url());
    const items = url.searchParams.get("category") === "leche-entera" ? [diaMilk] : [];
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ items, total: items.length, page: 1, size: 24 }),
    });
  });

  await calculatePlan(page);

  // The line's «Cambiar» opens a native <dialog>, never a window.prompt.
  await page.getByRole("button", { name: "Cambiar", exact: true }).click();
  expect(await isOpenNativeDialog(page)).toBe(true);
  await expect(page.getByRole("heading", { name: "Cambiar: Leche entera" })).toBeVisible();
  // The product already in the plan is marked as such.
  await expect(page.getByText("En tu plan actual")).toBeVisible();

  // The second tab widens the choice to the same category, warning about other chains.
  await page.getByRole("button", { name: "Otras opciones parecidas" }).click();
  const diaOption = page.getByRole("button", { name: /Leche entera Dia 1L/ });
  await expect(diaOption).toBeVisible();
  await expect(
    page.getByText("Otra cadena: puede añadir o cambiar tiendas en tu plan"),
  ).toBeVisible();

  await diaOption.click();

  // Choosing an option closes the dialog and recalculates the plan with it.
  await expect(page.getByRole("dialog")).toBeHidden();
  await expect.poll(() => bodies.length).toBe(2);
  const second = (bodies[1] as { items: Record<string, unknown>[] }).items[0];
  expect(second).toMatchObject({ product_id: 2, accept: "exact" });
  // The agent review of the recalculated plan has answered too.
  await expect.poll(agentRunsDone).toBe(2);
});

test("Ajustes changes the theme, keeps the dietary toggles and exports and imports the profile", async ({
  page,
}) => {
  await seedStore(page);
  await page.goto("/#/lista");

  await page.getByRole("button", { name: "Ajustes" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  expect(await isOpenNativeDialog(page)).toBe(true);

  // The theme selector drives <meta name="color-scheme">.
  const metaContent = () =>
    page.evaluate(
      () =>
        (document.querySelector('meta[name="color-scheme"]') as HTMLMetaElement | null)
          ?.content ?? "",
    );
  await page.getByRole("button", { name: "Oscuro", exact: true }).click();
  await expect.poll(metaContent).toBe("dark");
  await page.getByRole("button", { name: "Claro", exact: true }).click();
  await expect.poll(metaContent).toBe("light");
  await page.getByRole("button", { name: "Sistema", exact: true }).click();
  await expect.poll(metaContent).toBe("light dark");

  // «Sistema» follows the OS: the dark preference renders the dark canvas.
  const canvasColor = () =>
    page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  await page.emulateMedia({ colorScheme: "dark" });
  await expect.poll(canvasColor).toBe("rgb(13, 17, 23)");
  await page.emulateMedia({ colorScheme: "light" });
  await expect.poll(canvasColor).toBe("rgb(247, 248, 250)");

  // FR-42: the dietary toggles reach the browser profile.
  const sinGluten = page.getByRole("checkbox", { name: "Sin gluten" });
  await sinGluten.check();
  await expect(sinGluten).toBeChecked();
  await expect.poll(() => profileHas(page, "sin_gluten")).toBe(true);

  // Export downloads the profile as JSON.
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "Exportar preferencias (JSON)" }).click(),
  ]);
  expect(download.suggestedFilename()).toBe("smart-basket-preferencias.json");

  // Import: a profile that carries the lactose rule turns its toggle on.
  const sinLactosa = page.getByRole("checkbox", { name: "Sin lactosa" });
  await expect(sinLactosa).not.toBeChecked();
  await dialog.locator('input[type="file"]').setInputFiles({
    name: "preferencias.json",
    mimeType: "application/json",
    buffer: Buffer.from(
      JSON.stringify({
        schema_version: 1,
        preferences: [
          {
            id: "pref-1",
            scope_kind: "global",
            scope_key: "sin_lactosa",
            kind: "dietary_rule",
            value: "sin_lactosa",
            origin: "imported",
            consent_ref: null,
            created_at: "2026-11-01T10:00:00.000Z",
            updated_at: "2026-11-01T10:00:00.000Z",
            deleted_at: null,
          },
        ],
        events: [],
      }),
    ),
  });
  await expect(page.getByText("Preferencias importadas.")).toBeVisible();
  await expect(sinLactosa).toBeChecked();

  // Escape closes the native dialog.
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
});

test("saved lists live in a native dialog and the list survives a reload (M12)", async ({
  page,
}) => {
  await seedStore(page);
  await mockJson(page, "**/api/interpret", interpretResolved);
  await page.goto("/#/lista");

  // One line from the interpreted text, plus a line still being written.
  await page.getByRole("textbox", { name: "Escribe tu lista" }).fill("2 l de leche");
  await page.getByRole("button", { name: "Añadir a la lista", exact: true }).click();
  await expect(page.getByText("Leche entera", { exact: true })).toBeVisible();
  await page.getByRole("textbox", { name: "Escribe tu lista" }).fill("pan");

  // A reload keeps both the unified list and the text (M12).
  await page.reload();
  await expect(page.getByText("Leche entera", { exact: true })).toBeVisible();
  await expect(page.getByRole("textbox", { name: "Escribe tu lista" })).toHaveValue("pan");

  // Saving goes through the native dialog, with no window.prompt anywhere.
  await page.getByRole("button", { name: "Listas guardadas" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  expect(await isOpenNativeDialog(page)).toBe(true);

  await dialog.getByLabel("Nombre de la lista").fill("Compra semanal");
  await dialog.getByRole("button", { name: "Guardar", exact: true }).click();
  await expect(page.getByText("Lista guardada.")).toBeVisible();
  // The closed drawer also renders its own copy of the dialog, so scope to the open one.
  await expect(dialog.getByText("Compra semanal")).toBeVisible();
  await expect(dialog.getByText("1 producto")).toBeVisible();

  // Renaming, inline in the same dialog.
  await dialog.getByRole("button", { name: "Renombrar" }).click();
  const renameInput = dialog.getByLabel("Nuevo nombre de Compra semanal");
  await renameInput.fill("Compra del lunes");
  await renameInput.locator("xpath=ancestor::form").getByRole("button", { name: "Guardar" }).click();
  await expect(dialog.getByText("Compra del lunes")).toBeVisible();

  // Deleting asks for confirmation inline.
  await dialog.getByRole("button", { name: "Borrar" }).click();
  await dialog.getByRole("button", { name: "Sí, borrar" }).click();
  await expect(dialog.getByText("Todavía no has guardado ninguna lista.")).toBeVisible();

  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
});

test("product back restores the filtered catalog URL and overlays close with Esc and Back", async ({
  page,
}) => {
  const catalogUrl = /#\/catalogo\/lacteos\?vista=super&orden=price$/;
  const milk: Product = {
    id: 2,
    name: "Leche entera 1 L",
    brand: "Dia",
    private_label: true,
    packaging: "Botella 1 L",
    image_url: null,
    chain: "dia",
    price: "1.09",
    unit_price: "1.09",
    base_unit: "l",
    base_quantity: "1",
    canonical: {
      id: 10,
      name: "Leche entera",
      category_key: "leche-entera",
      category_name: "Leche entera",
      exact_only: false,
    },
  };
  await page.route("**/api/products**", (route) => {
    const url = new URL(route.request().url());
    // The product page asks for the detail shape, the catalog for the page shape.
    if (/\/api\/products\/\d+$/.test(url.pathname)) {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ ...milk, alternatives: [] }),
      });
    }
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ items: [milk], total: 1, page: 1, size: 24 }),
    });
  });

  // A4: «Volver al catálogo» returns to the exact URL, filters included.
  await page.goto("/#/catalogo/lacteos?vista=super&orden=price");
  // The card links the photo and the name to the same product page.
  await page.getByRole("link", { name: milk.name }).first().click();
  await expect(page).toHaveURL(/#\/producto\/2$/);
  await page.getByRole("link", { name: "← Volver al catálogo" }).click();
  await expect(page).toHaveURL(catalogUrl);

  // B3: Escape closes the native Ajustes dialog and returns the focus.
  await page.getByRole("button", { name: "Ajustes" }).click();
  const preferences = page.getByRole("dialog");
  await expect(preferences).toBeVisible();
  await expect(page.getByRole("button", { name: "Cerrar", exact: true })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(preferences).toBeHidden();
  await expect(page.getByRole("button", { name: "Ajustes" })).toBeFocused();

  // B3: the Back button closes an open overlay instead of leaving the app.
  const listButton = page.getByRole("button", { name: /^Tu lista \d+$/ });
  await listButton.click();
  const drawer = page.getByRole("dialog");
  await expect(drawer).toBeVisible();
  await page.goBack();
  await expect(drawer).toBeHidden();
  await expect(page).toHaveURL(catalogUrl);

  // Escape closes the overlay too, and the focus comes back to its button.
  await listButton.click();
  await expect(drawer).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(drawer).toBeHidden();
  await expect(listButton).toBeFocused();
});

test("the plan map draws the route as a Leaflet polyline", async ({ page }) => {
  await seedStore(page, { draftItems: [lecheDraftItem()] });
  await mockRecommendations(page, baseRecommendation);
  const agentRunsDone = countAgentRunResponses(page);

  await calculatePlan(page);

  // The mocked route has two points, so the plan draws one interactive path.
  await expect(page.locator(".map path.leaflet-interactive")).toHaveCount(1);
  await expect.poll(agentRunsDone).toBe(1);
});

test("a saved plan on a phone warns when a price passes 48 hours", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.clock.install({ time: new Date("2026-12-26T11:59:30Z") });
  await seedStore(page, { draftItems: [lecheDraftItem()] });
  const plan = structuredClone(baseRecommendation);
  plan.data_as_of = "2026-12-24T12:00:00Z";
  plan.stores[0].lines[0].price_seen_at = plan.data_as_of;
  await page.addInitScript((recommendation) => {
    sessionStorage.setItem(
      "smart-basket.last-plan",
      JSON.stringify({ recommendation, agentRun: null, savedAt: new Date().toISOString() }),
    );
  }, plan);
  await page.goto("/#/cesta");
  await expect(page.getByText(/Comprobado el/)).toBeVisible();
  await expect(page.getByText(/El total puede variar/)).toHaveCount(0);
  await page.clock.fastForward(65_000);
  await expect(page.getByText(/Hay precios de Mercadona/)).toBeVisible();
  await expect(page.getByText(/Sin actualizar ·/)).toBeVisible();
  await expectNoHorizontalOverflow(page);
});

const MOBILE_SCREENS: { width: number; height: number }[] = [
  { width: 375, height: 812 },
  { width: 390, height: 844 },
];

for (const viewport of MOBILE_SCREENS) {
  test(`no horizontal overflow on any screen at ${viewport.width}x${viewport.height}`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport);
    await page.clock.setFixedTime(new Date("2026-12-28T10:00:00Z"));
    await seedStore(page, { draftItems: [lecheDraftItem()] });
    // The last plan lives in the tab session, so #/cesta renders without a new request.
    await page.addInitScript(
      (plan) => {
        sessionStorage.setItem(
          "smart-basket.last-plan",
          JSON.stringify({
            recommendation: plan.recommendation,
            agentRun: plan.agentRun,
            savedAt: new Date().toISOString(),
          }),
        );
      },
      { recommendation: baseRecommendation, agentRun: agentRun() },
    );

    const screens: [string, string][] = [
      ["/", "Tu compra más barata en León"],
      ["/#/catalogo", "Catálogo"],
      ["/#/lista", "Tu lista"],
      ["/#/cesta", "Tu plan de compra"],
    ];
    for (const [hash, heading] of screens) {
      await page.goto(hash);
      await expect(page.getByRole("heading", { name: heading })).toBeVisible();
      await expectNoHorizontalOverflow(page);
    }

    // The plan is what the shopper buys: the home tells when some of it gets cheaper.
    await mockJson(page, "**/api/price-alerts", {
      items: [
        {
          kind: "drop",
          product_id: 901,
          canonical_id: 90,
          name: "Leche semidesnatada de vaca de pastoreo con un nombre largo, brik de 1 litro",
          chain: "El Corte Inglés",
          image_url: null,
          price: "0.95",
          price_seen_at: "2026-12-28T07:30:00Z",
          signal: {
            drop: { previous_price: "1.20", changed_on: "2026-12-23" },
            lowest_since: "2026-11-20",
            offer_ends_on: null,
            upcoming: null,
          },
        },
      ],
    });
    await page.goto("/");
    await page.reload();
    const alerts = page.getByTestId("price-alerts");
    await expect(alerts).toContainText("Ha bajado lo que sueles comprar");
    await expect(alerts).toContainText("−21 %");
    await expectNoHorizontalOverflow(page);
  });
}
