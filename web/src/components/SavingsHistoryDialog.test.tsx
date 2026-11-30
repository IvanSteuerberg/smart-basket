import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { AcceptedBasket } from "../savingsHistory";
import {
  SAVINGS_HISTORY_EMPTY,
  SavingsHistoryDialog,
  type SavingsHistoryDialogProps,
} from "./SavingsHistoryDialog";

function basket(overrides: Partial<AcceptedBasket> = {}): AcceptedBasket {
  return {
    recommendation_id: "1",
    accepted_at: "2026-11-20T10:00:00.000Z",
    total_cost: 10,
    reference_cost: 12,
    savings: 2,
    minutes: 12,
    items_count: 3,
    stores: [{ chain: "Alimerka", name: "Alimerka Centro", subtotal: 10 }],
    ...overrides,
  };
}

function render(overrides: Partial<SavingsHistoryDialogProps> = {}): string {
  return renderToStaticMarkup(
    <SavingsHistoryDialog
      open={false}
      onClose={() => undefined}
      baskets={[basket()]}
      onRemove={() => undefined}
      onClear={() => undefined}
      {...overrides}
    />,
  );
}

describe("SavingsHistoryDialog", () => {
  it("is a native dialog labelled by its heading, without redundant ARIA", () => {
    const html = render();
    expect(html).toMatch(/^<dialog /);
    expect(html).toContain('data-testid="savings-history-dialog"');
    const labelledBy = /aria-labelledby="([^"]+)"/.exec(html)?.[1];
    expect(labelledBy).toBeTruthy();
    expect(html).toContain(`<h2 id="${labelledBy}"`);
    expect(html).toContain("Historial de ahorro");
    expect(html).not.toContain('role="dialog"');
    expect(html).not.toContain("aria-modal");
  });

  it("explains an empty history without KPIs or actions", () => {
    const html = render({ baskets: [] });
    expect(html).toContain(SAVINGS_HISTORY_EMPTY);
    expect(html).toContain("Todavía no has guardado ninguna compra");
    expect(html).not.toContain('data-testid="savings-kpi-total-saved"');
    expect(html).not.toContain('data-testid="savings-history-clear"');
    expect(html).toContain(">Cerrar<");
  });

  it("shows the three KPIs for the saved baskets", () => {
    const html = render({
      baskets: [
        basket({ recommendation_id: "1", total_cost: 10, savings: 2 }),
        basket({
          recommendation_id: "2",
          total_cost: 5.5,
          savings: 1.5,
          stores: [{ chain: "Carrefour", name: "Carrefour León", subtotal: 5.5 }],
        }),
      ],
    });

    expect(html).toMatch(
      /data-testid="savings-kpi-total-saved"[^>]*>.*?3,50 €/s,
    );
    expect(html).toMatch(
      /data-testid="savings-kpi-total-spent"[^>]*>.*?15,50 €/s,
    );
    expect(html).toMatch(/data-testid="savings-kpi-count"[^>]*>.*?>2</s);
  });

  it("breaks the spend down by chain, highest first", () => {
    const html = render({
      baskets: [
        basket({ recommendation_id: "1", stores: [{ chain: "Carrefour", name: "Carrefour León", subtotal: 4 }] }),
        basket({ recommendation_id: "2", stores: [{ chain: "Alimerka", name: "Alimerka Centro", subtotal: 9 }] }),
      ],
    });

    expect(html).toContain("Gasto por cadena");
    expect(html.indexOf("Alimerka")).toBeLessThan(html.indexOf("Carrefour"));
  });

  it("lists the baskets with a per-basket delete and the clear action", () => {
    const html = render({
      baskets: [basket({ recommendation_id: "1" }), basket({ recommendation_id: "2" })],
    });

    expect(html.match(/>Eliminar</g)).toHaveLength(2);
    expect(html).toContain("Vaciar historial");
    expect(html).toContain('data-testid="savings-history-clear"');
    expect(html).toContain("Ahorro");
    expect(html).toContain("10,00 €");
    expect(html).toContain("2,00 €");
  });

  it("keeps every control at least 44px tall", () => {
    const html = render();
    const buttons = html.match(/<button[^>]*>/g) ?? [];
    expect(buttons.length).toBeGreaterThan(0);
    for (const button of buttons) expect(button).toContain("min-h-11");
  });
});
