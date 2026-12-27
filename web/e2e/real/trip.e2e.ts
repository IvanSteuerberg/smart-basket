import { expect, test } from "@playwright/test";

// This test persists recommendations. Opt in with an isolated, seeded API.
test("shop a real León basket, reopen it and record a receipt", async ({ page, context }, info) => {
  test.skip(!process.env.E2E_TRIP_API, "Needs a disposable local catalog");
  test.setTimeout(150_000);
  const viewport = { width: 375, height: 812 };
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
    .fill("2 litros de leche semidesnatada\n1 kg de arroz redondo\n500 g de yogur natural");
  await page.getByRole("button", { name: "Calcular plan", exact: true }).click();
  await page.getByRole("button", { name: "Empezar compra" }).click({ timeout: 60_000 });
  const lines = page.getByRole("checkbox", { name: /En el carro ·/ });
  await expect(lines).toHaveCount(3);
  await lines.last().check();
  await page.getByRole("button", { name: "No lo encuentro" }).first().click();
  await page.getByRole("button", { name: "Aplicar cambios" }).click({ timeout: 30_000 });
  await expect(page.getByRole("dialog")).toHaveCount(0, { timeout: 30_000 });
  await expect(page.getByText("1 de 3 en el carro")).toBeVisible();
  if (process.env.E2E_TRIP_OFFLINE === "1") {
    await page.evaluate(async () => { await navigator.serviceWorker.ready; });
    await expect.poll(() => page.evaluate(async () => {
      const cache = await caches.open("smart-basket-trip-photos-v1");
      const images = [...document.querySelectorAll<HTMLImageElement>('article img[src^="/api/photos/"]')];
      return images.length === 3 && (await Promise.all(images.map((img) => cache.match(img.src)))).every(Boolean);
    }), { timeout: 15_000 }).toBe(true);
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
  await expect(reopened.getByText("1 de 3 en el carro")).toBeVisible();
  if (process.env.E2E_TRIP_OFFLINE === "1") {
    const photos = reopened.locator('article img[src^="/api/photos/"]');
    await expect(photos).toHaveCount(3);
    for (const photo of await photos.all()) {
      await photo.scrollIntoViewIfNeeded();
      await expect.poll(() => photo.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBeGreaterThan(0);
    }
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
});
