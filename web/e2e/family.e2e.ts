import { blockUnmocked, expect, mockJson, test } from "./mock";

test.beforeEach(async ({ page }) => {
  await blockUnmocked(page);
  await mockJson(page, "**/api/health", { status: "ok" });
  await mockJson(page, "**/api/categories", { sections: [] });
  await mockJson(page, "**/api/chains", { chains: [] });
  await mockJson(page, "**/api/price-alerts", { items: [] });
  await mockJson(page, "**/api/sections", { sections: [] });
  await mockJson(page, "**/api/families?*", []);
  await mockJson(page, "**/api/families/leches", {
    key: "leches",
    name: "Leche",
    section_key: "lacteos",
    section_name: "Lácteos",
    count: 0,
    image_url: null,
    sections: [],
    facets: [],
  });
  await mockJson(page, "**/api/canonicals?*", { items: [], total: 0, page: 1, size: 24 });
});

test("a pause after a word does not join it to the next one", async ({ page }) => {
  await page.goto("/#/catalogo/lacteos/leches");
  const search = page.locator("#family-search");
  await search.pressSequentially("leche ");
  await expect(page).toHaveURL(/q=leche/);
  await search.pressSequentially("entera");
  await expect(search).toHaveValue("leche entera");
});
