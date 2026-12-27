import { expect, test } from "@playwright/test";

// Exercise the same 30-line shopping list as scripts/check_shopping_trip.py --large.
const groceries = [
  "2 litros de leche semidesnatada", "1 kg de arroz redondo", "500 g de yogur natural",
  "1 kg de garbanzos", "1 kg de lentejas", "500 g de espaguetis", "500 g de macarrones",
  "1 kg de harina de trigo", "1 kg de azúcar blanco", "1 kg de sal fina", "500 g de café molido",
  "1 litro de aceite de oliva virgen extra", "1 litro de aceite de girasol", "1 litro de vinagre de vino",
  "500 g de tomate frito", "1 litro de zumo de naranja", "2 litros de agua mineral", "1 kg de patatas",
  "1 kg de cebollas", "1 kg de zanahorias", "1 kg de manzanas", "1 kg de plátanos", "1 kg de naranjas",
  "2 lechugas", "12 huevos", "250 g de mantequilla", "500 g de pan de molde", "200 g de queso rallado",
  "4 latas de atún", "200 g de chocolate negro",
];

// This test persists recommendations. Opt in with an isolated, seeded API.
const sizes = process.env.E2E_TRIP_LARGE === "1" ? [3, 30] : [3];
for (const size of sizes) test(`shop a real León basket of ${size} items, reopen it and record a receipt`, async ({ page, context }, info) => {
  test.skip(!process.env.E2E_TRIP_API, "Needs a disposable local catalog");
  test.setTimeout(150_000);
  const viewport = { width: size === 3 ? 375 : 360, height: 812 };
  await page.setViewportSize(viewport);
  await context.route("**/*", (route) =>
    new URL(route.request().url()).hostname === "127.0.0.1" ? route.continue() : route.abort());
  await page.goto("/");
  await page.evaluate(() => localStorage.setItem("smart-basket.lists", JSON.stringify({
    schema_version: 4, lists: [], cart: [], draftItems: [], draftText: "",
    origin: { lat: 42.5987, lon: -5.5671, label: "Plaza Mayor, León" },
    options: { mode: "car", maxStores: 2, priority: "balanced", returnToOrigin: true },
  })));
  await page.reload();
  await page.goto("/#/lista");
  await page.getByRole("textbox", { name: "Escribe tu lista" })
    .fill(groceries.slice(0, size).join("\n"));
  const firstPlan = page.waitForResponse((response) =>
    response.url().endsWith("/api/recommendations") && response.request().method() === "POST",
    { timeout: 60_000 },
  );
  await page.getByRole("button", { name: "Calcular plan", exact: true }).click();
  const response = await firstPlan;
  expect(response.ok()).toBe(true);
  const original = response.request().postDataJSON();
  const plan = await response.json();
  let unavailable: string | undefined;
  if (size === 30 && process.env.E2E_TRIP_OFFLINE === "1") {
    // Drop one local thumbnail until reconnection. The checklist must remain usable.
    const photo = plan.stores[0].lines[0].image_url;
    expect(photo).toMatch(/^\/api\/photos\/[0-9a-f]{2}\/[0-9a-f]{32}\.webp$/);
    unavailable = new URL(photo, page.url()).href;
    await context.route(unavailable, (route) => route.fulfill({ status: 404 }));
  }
  await page.getByRole("button", { name: "Empezar compra" }).click({ timeout: 60_000 });
  const lines = page.getByRole("checkbox", { name: /En el carro ·/ });
  await expect(lines).toHaveCount(size);
  await lines.last().check();
  if (size === 3) {
    await page.getByRole("button", { name: "No lo encuentro" }).first().click();
    await page.getByRole("button", { name: "Aplicar cambios" }).click({ timeout: 30_000 });
    await expect(page.getByRole("dialog")).toHaveCount(0, { timeout: 30_000 });
  }
  const progress = `1 de ${size} en el carro`;
  const saved = `Fotos guardadas para usar sin conexión · ${size} de ${size}`;
  await expect(page.getByText(progress)).toBeVisible();
  if (process.env.E2E_TRIP_OFFLINE === "1") {
    await page.evaluate(async () => { await navigator.serviceWorker.ready; });
    if (unavailable) {
      await expect(page.getByText("Fotos guardadas para usar sin conexión · 29 de 30")).toBeVisible({ timeout: 15_000 });
      await context.setOffline(true);
      await lines.first().check();
      await expect(page.getByText("2 de 30 en el carro")).toBeVisible();
      await lines.first().uncheck();
      await context.unroute(unavailable);
      await context.setOffline(false);
    }
    await expect(page.getByText(saved)).toBeVisible({ timeout: 15_000 });
    expect(await page.evaluate(async () => {
      const cache = await caches.open("smart-basket-trip-photos-v1");
      const images = [...document.querySelectorAll<HTMLImageElement>('article img[src^="/api/photos/"]')];
      return (await Promise.all(images.map((img) => cache.match(img.src)))).filter(Boolean).length;
    })).toBe(size);
    await context.setOffline(true);
  }
  await page.close();

  const reopened = await context.newPage();
  await reopened.setViewportSize(viewport);
  await reopened.goto("/");
  if (process.env.E2E_TRIP_OFFLINE === "1") {
    expect(await reopened.evaluate(() => navigator.onLine)).toBe(false);
  }
  await reopened.getByRole("button", { name: "Retomar compra en tienda" }).click();
  await expect(reopened.getByText(progress)).toBeVisible();
  if (process.env.E2E_TRIP_OFFLINE === "1") {
    await expect(reopened.getByText(saved)).toBeVisible();
    const photos = reopened.locator('article img[src^="/api/photos/"]');
    await expect(photos).toHaveCount(size);
    for (const photo of await photos.all()) {
      await photo.scrollIntoViewIfNeeded();
      await expect.poll(() => photo.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBeGreaterThan(0);
    }
    await expect(photos).toHaveCount(size);
  }
  await reopened.evaluate(() => window.scrollTo({ top: 0, behavior: "instant" }));
  await reopened.screenshot({ path: info.outputPath("trip.png"), fullPage: true });
  for (const item of await reopened.getByRole("checkbox", { name: /En el carro ·/ }).all()) {
    await item.check();
  }
  for (const useEstimate of await reopened.getByRole("button", { name: "Coincide con lo previsto" }).all()) {
    await useEstimate.click();
  }
  await expect(reopened.getByText("Coincide con lo previsto.", { exact: true })).toBeVisible();
  expect(await reopened.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(viewport.width);
  await reopened.getByRole("button", { name: "Finalizar compra" }).click();
  const paid = await reopened.getByText(/Compra finalizada ·/).innerText();
  const receipt = await reopened.evaluate(() => localStorage.getItem("smart-basket.accepted-baskets"));
  const [recorded] = JSON.parse(receipt!).baskets;
  expect(recorded.repeat_items).toEqual(original.items);
  if (size === 30) expect(recorded.paid_total).toBe(Number(plan.total_cost));
  expect(await reopened.evaluate(() => localStorage.getItem("smart-basket.shopping-trip"))).toBeNull();
  if (process.env.E2E_TRIP_OFFLINE === "1") {
    await expect.poll(() => reopened.evaluate(() => caches.has("smart-basket-trip-photos-v1"))).toBe(false);
  }
  await reopened.reload();
  await expect(reopened.getByText(paid)).toBeVisible();
  await reopened.getByRole("button", { name: "Ver historial", exact: true }).click();
  const amount = paid.match(/[\d.,]+\s*€/)?.[0];
  expect(amount).toBeTruthy();
  await expect(reopened.getByTestId("savings-kpi-paid")).toContainText(amount!);
  await expect(reopened.getByTestId("savings-kpi-budget")).toContainText(amount!);
  const categories = reopened.getByTestId("savings-history-dialog").locator("details")
    .filter({ hasText: "Previsto por categoría" });
  await categories.locator("summary").click();
  await expect(categories).toContainText(/leche/i);
  await expect(categories).toContainText(/arroz/i);
  await expect(categories).toContainText(/yogur/i);
  await expect(categories).not.toContainText(/Sin desglose|Categoría desconocida/);
  await reopened.screenshot({ path: info.outputPath("history.png") });

  // Even offline the receipt can seed an editable list. Only a fresh calculation
  // can give the shopper a new price, and it must not send the old ticket.
  await reopened.getByRole("button", { name: "Repetir lo comprado" }).click();
  await reopened.getByRole("button", { name: "Sustituir lista" }).click();
  const calculate = reopened.getByRole("button", { name: "Calcular plan", exact: true });
  await expect(calculate).toBeVisible();
  await expect(reopened.getByRole("textbox", { name: "Escribe tu lista" })).toHaveValue("");
  if (process.env.E2E_TRIP_OFFLINE === "1") {
    await expect(calculate).toBeDisabled();
    await expect(reopened.getByText(/Sin conexión. Puedes editar la lista/)).toBeVisible();
    await expect(reopened.getByText("No se puede contactar con el servidor")).toHaveCount(0);
    await reopened.reload();
    await expect(calculate).toBeDisabled();
  }
  await reopened.screenshot({ path: info.outputPath("repeat.png"), fullPage: true });
  await context.setOffline(false);
  await expect(calculate).toBeEnabled();
  await expect(reopened.getByText("Servidor: Funcionando")).toBeVisible();
  const result = reopened.waitForResponse((response) =>
    response.url().endsWith("/api/recommendations") && response.request().method() === "POST",
  );
  await calculate.click();
  const repeated = await result;
  expect(repeated.ok()).toBe(true);
  const sent = repeated.request().postDataJSON();
  expect(sent.items).toHaveLength(size);
  expect(sent.items).toEqual(original.items);
  expect(JSON.stringify(sent)).not.toMatch(/paid_total|category_budgets|repeat_items|completed_at|replacement|expected_plan/);
  const again = await repeated.json();
  expect(again.id).not.toBe(recorded.recommendation_id);
  expect(again.missing).toEqual([]);
  await expect(reopened.getByRole("button", { name: "Empezar compra" })).toBeVisible();
  await expect(reopened.getByText(/Compra finalizada ·/)).toHaveCount(0);
  expect(await reopened.evaluate(() => localStorage.getItem("smart-basket.accepted-baskets"))).toBe(receipt);
});
