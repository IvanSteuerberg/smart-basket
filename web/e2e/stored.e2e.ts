// What an older version, a half-written tab or another extension may have left in the browser.
import { blockUnmocked, expect, mockJson, test } from "./mock";

test.beforeEach(async ({ page }) => {
  await blockUnmocked(page);
  await mockJson(page, "**/api/health", { status: "ok" });
  await mockJson(page, "**/api/categories", { sections: [] });
  await mockJson(page, "**/api/chains", { chains: [] });
  await mockJson(page, "**/api/price-alerts", { items: [] });
  await mockJson(page, "**/api/sections", { sections: [] });
  await mockJson(page, "**/api/families?*", []);
});

test("a stored plan that is not one does not leave the page blank", async ({ page }) => {
  await page.addInitScript(() => {
    sessionStorage.setItem("smart-basket.last-plan", JSON.stringify({ recommendation: {}, agentRun: null }));
  });
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Tu compra más barata en León" })).toBeVisible();
});
