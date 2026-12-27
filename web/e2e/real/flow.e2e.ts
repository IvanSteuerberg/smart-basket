import { expect, test } from "@playwright/test";

// No mocks: the frontend talks to the live backend, LLM and routing included.
test("full flow against the real backend", async ({ page }) => {
  test.setTimeout(180_000);
  await page.goto("/#/lista");

  await page
    .getByRole("textbox", { name: "Escribe tu lista" })
    .fill("2 l de leche\npan de molde\npollo");
  const calculate = page.getByRole("button", { name: "Calcular plan", exact: true });
  await calculate.click();

  // The interpreter may wait for the LLM. Without a remembered origin the plan asks for it.
  await expect(page.getByText("Indica desde dónde sales")).toBeVisible({ timeout: 60_000 });
  // Narrow the milk explicitly. Chicken may already default to breast in this catalog.
  const milk = page.getByRole("group", { name: /Afinar .*leche/i });
  const dairy = milk.getByRole("button", { name: "Leche de vaca", exact: true });
  await dairy.click({ timeout: 10_000 });
  await expect(dairy).toHaveAttribute("aria-pressed", "true");
  const chicken = page.getByRole("group", { name: "Afinar Cualquier pollo" });
  const breast = chicken.getByRole("button", { name: /^(Lo corriente: )?pechuga de pollo$/i }).first();
  await breast.click({ timeout: 10_000 });
  await expect(breast).toHaveAttribute("aria-pressed", "true");

  // The map has no accessible role.
  await page.locator(".map").click();
  await calculate.click();

  // Routing and the optimizer may take a few seconds.
  await expect(page.getByRole("heading", { name: "Tu plan de compra" })).toBeVisible({
    timeout: 90_000,
  });
  await expect(page.getByRole("region", { name: "Tu plan de compra" }).locator("header"))
    .toContainText(/\d+,\d{2}\s*€/);
  const product = page.getByRole("article").getByRole("img", { name: /pechuga/i }).first();
  await expect(product).toBeVisible();
  await expect(product).not.toHaveAccessibleName(/delicias|nuggets|empanad|rebozad|villaroy/i);
  await expect(page.locator(".map path.leaflet-interactive").first()).toBeVisible();
});
