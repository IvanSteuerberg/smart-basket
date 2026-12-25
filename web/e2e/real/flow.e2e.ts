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
  // "pollo" is generic: it accepts any and offers to narrow it.
  const chicken = page.getByRole("group", { name: "Afinar Cualquier pollo" });
  await chicken.getByRole("button", { name: "Pechuga de pollo", exact: true }).click();

  // The map has no accessible role.
  await page.locator(".map").click();
  await calculate.click();

  // Routing and the optimizer may take a few seconds.
  await expect(page.getByRole("heading", { name: "Tu plan de compra" })).toBeVisible({
    timeout: 90_000,
  });
  await expect(page.getByText(/Total: \d/)).toBeVisible();
  await expect(page.getByText(/pechuga/i).first()).toBeVisible();
  await expect(page.locator(".map path.leaflet-interactive").first()).toBeVisible();
});
