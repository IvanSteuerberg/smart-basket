import { blockUnmocked, expect, mockJson, test } from "./mock";

const DROP = {
  kind: "drop",
  product_id: 901,
  canonical_id: 90,
  name: "Leche semidesnatada",
  chain: "Dia",
  image_url: null,
  price: "0.95",
  signal: {
    drop: { previous_price: "1.20", changed_on: "2026-12-23" },
    lowest_since: null,
    offer_ends_on: null,
    upcoming: null,
  },
};

test.beforeEach(async ({ page }) => {
  await blockUnmocked(page);
  await mockJson(page, "**/api/health", { status: "ok" });
  await mockJson(page, "**/api/categories", { sections: [] });
  await mockJson(page, "**/api/chains", { chains: [] });
  await mockJson(page, "**/api/sections", { sections: [] });
  await mockJson(page, "**/api/families?*", []);
  await mockJson(page, "**/api/products?*", { items: [], total: 0, page: 1, size: 24 });
  await mockJson(page, "**/api/canonicals?*", { items: [], total: 0, page: 1, size: 24 });
  await page.addInitScript(() => {
    const items = [{ canonical_id: 90, product_id: 901, times: 1, last: "2026-12-20" }];
    localStorage.setItem("smart-basket.usual", JSON.stringify({ schema_version: 1, items }));
  });
});

test("the alerts of yesterday are asked again in a tab that stayed open", async ({ page }) => {
  await page.clock.install({ time: new Date("2026-12-24T10:00:00") });
  await mockJson(page, "**/api/price-alerts", { items: [DROP] });
  await page.goto("/");
  await expect(page.getByTestId("price-alerts")).toContainText("Leche semidesnatada");

  await mockJson(page, "**/api/price-alerts", { items: [] });
  await page.goto("/#/catalogo");
  await expect(page.getByRole("heading", { name: "Catálogo" })).toBeVisible();
  // Back in a moment, they are painted at once.
  await page.goto("/#/");
  await expect(page.getByTestId("price-alerts")).toBeVisible();

  await page.goto("/#/catalogo");
  await expect(page.getByRole("heading", { name: "Catálogo" })).toBeVisible();
  await page.clock.fastForward("24:00:00");
  await page.goto("/#/");
  await expect(page.getByRole("heading", { name: "Tu compra más barata en León" })).toBeVisible();
  await expect(page.getByTestId("price-alerts")).toHaveCount(0);
});
