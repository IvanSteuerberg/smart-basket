import type { ReactElement, ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { AcceptedBasket } from "../savingsHistory";
import {
  ClearHistoryActions,
  ReceiptEditor,
  SAVINGS_HISTORY_EMPTY,
  SavingsHistoryDialog,
  type SavingsHistoryDialogProps,
} from "./SavingsHistoryDialog";

interface TestElementProps {
  children?: ReactNode;
  "data-testid"?: string;
  onClick?: () => void;
}

/** Walks a returned element tree (no DOM needed) until the element with that test id. */
function findElement(
  node: ReactNode,
  testId: string,
): ReactElement<TestElementProps> | undefined {
  if (Array.isArray(node)) {
    for (const child of node) {
      const found = findElement(child, testId);
      if (found) return found;
    }
    return undefined;
  }
  if (node !== null && typeof node === "object" && "props" in node) {
    const element = node as ReactElement<TestElementProps>;
    if (element.props["data-testid"] === testId) return element;
    return findElement(element.props.children, testId);
  }
  return undefined;
}

function clickTestId(tree: ReactNode, testId: string): void {
  const element = findElement(tree, testId);
  expect(element, `missing element with data-testid="${testId}"`).toBeDefined();
  element!.props.onClick!();
}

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

describe("repeating a purchase", () => {
  const paid = basket({ items_count: 1, paid_total: 10, completed_at: "2026-12-27T09:00:00Z",
    stores: [{ chain: "Dia", name: "Dia", subtotal: 10, paid: 10 }] });
  const purchase = { ...paid, repeat_items: [{
    text: "Pan", category_key: "pan", quantity: "1", unit: "ud" as const,
    brand: null, private_label_ok: true,
  }] };

  it("offers a fresh calculation only for receipts with line details", () => {
    const onRepeat = vi.fn();
    expect(render({ onRepeat, baskets: [basket(), paid] })).not.toContain("Repetir lo comprado");
    const html = render({ onRepeat, baskets: [purchase] });
    expect(html).toContain("Repetir lo comprado");
    expect(html).toContain("precios actuales");
    expect(html).not.toContain("Sustituir lista");
  });

  it("blocks a repeat while another trip is unfinished", () => {
    const html = render({ hasTrip: true, onRepeat: vi.fn(), baskets: [purchase] });
    expect(html).toMatch(/<button[^>]*disabled[^>]*>Repetir lo comprado/);
    expect(html).toContain("Termina o descarta la compra en curso");
  });

  it("does not round the original quantity when previewing what a repeat will request", () => {
    const item = { ...purchase.repeat_items[0], text: "Café", quantity: "0.0625", unit: "kg" as const };
    const html = render({ onRepeat: vi.fn(), baskets: [{ ...paid, repeat_items: [item] }] });
    expect(html).toContain("0,0625 kg");
  });

  it("previews the requested amounts before replacing a draft", () => {
    const item = { ...purchase.repeat_items[0], text: "Pan integral", quantity: "0.5", unit: "kg" as const };
    const html = render({ onRepeat: vi.fn(), baskets: [{ ...paid, repeat_items: [item] }] });
    expect(html).toContain("Ver lista para repetir");
    expect(html).toContain("Pan integral");
    expect(html).toContain("0,5 kg");
    expect(render({ onRepeat: vi.fn(), baskets: [paid] })).not.toContain("Ver lista para repetir");
  });
});

describe("ClearHistoryActions", () => {
  function renderActions(confirming: boolean): string {
    return renderToStaticMarkup(
      <ClearHistoryActions
        confirming={confirming}
        onAsk={() => undefined}
        onConfirm={() => undefined}
        onCancel={() => undefined}
      />,
    );
  }

  it("asks before confirming, without showing the confirmation controls", () => {
    const html = renderActions(false);
    expect(html).toContain('data-testid="savings-history-clear"');
    expect(html).toContain("Vaciar historial");
    expect(html).not.toContain("savings-history-clear-confirm");
    expect(html).not.toContain("savings-history-clear-cancel");
    expect(html).not.toContain("Cancelar");
  });

  it("shows the confirmation and cancel controls instead of the ask button", () => {
    const html = renderActions(true);
    expect(html).toContain('data-testid="savings-history-clear-confirm"');
    expect(html).toContain("Confirmar vaciado");
    expect(html).toContain('data-testid="savings-history-clear-cancel"');
    expect(html).toContain("Cancelar");
    expect(html).not.toContain('data-testid="savings-history-clear"');
  });

  it("asks to confirm from the first button", () => {
    const onAsk = vi.fn();
    const tree = ClearHistoryActions({
      confirming: false,
      onAsk,
      onConfirm: vi.fn(),
      onCancel: vi.fn(),
    });

    clickTestId(tree, "savings-history-clear");
    expect(onAsk).toHaveBeenCalledTimes(1);
  });

  it("confirms without canceling", () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    const tree = ClearHistoryActions({
      confirming: true,
      onAsk: vi.fn(),
      onConfirm,
      onCancel,
    });

    clickTestId(tree, "savings-history-clear-confirm");
    expect(onConfirm).toHaveBeenCalledTimes(1);
    expect(onCancel).not.toHaveBeenCalled();
  });

  it("cancels without clearing the history", () => {
    const onCancel = vi.fn();
    const onClear = vi.fn();
    const tree = ClearHistoryActions({
      confirming: true,
      onAsk: vi.fn(),
      onConfirm: onClear,
      onCancel,
    });

    clickTestId(tree, "savings-history-clear-cancel");
    expect(onCancel).toHaveBeenCalledTimes(1);
    expect(onClear).not.toHaveBeenCalled();
  });

  it("keeps every control at least 44px tall", () => {
    for (const confirming of [false, true]) {
      const buttons = renderActions(confirming).match(/<button[^>]*>/g) ?? [];
      expect(buttons.length).toBeGreaterThan(0);
      for (const button of buttons) expect(button).toContain("min-h-11");
    }
  });
});

describe("SavingsHistoryDialog", () => {
  it("shows only planned amounts by category alongside actual receipts and old plans", () => {
    const html = render({ baskets: [
      basket(),
      basket({
        recommendation_id: "2",
        paid_total: 25,
        completed_at: "2026-12-27T18:00:00Z",
        stores: [{ chain: "Alimerka", name: "Alimerka Centro", subtotal: 10, paid: 25 }],
        category_budgets: [{ name: "Fruta", cents: 701 }, { name: null, cents: 299 }],
      }),
    ] });
    const sections = html.match(/<details.*?<\/details>/gs)!;
    expect(sections).toHaveLength(2);
    expect(sections[0]).toContain("Previsto por categoría");
    expect(sections[0]).toContain("Los tickets solo indican el total pagado en cada tienda");
    expect(sections[0]).toContain("Fruta");
    expect(sections[0]).toContain("7,01 €");
    expect(sections[0]).toContain("Categoría desconocida");
    expect(sections[0]).toContain("2,99 €");
    expect(sections[0]).not.toContain("25,00 €");
    expect(sections[1]).toContain("Sin desglose (1 plan)");
    expect(sections[1]).toContain("10,00 €");
    expect(sections[1]).toContain("planes antiguos");
  });

  it("does not count unsupported savings from an older plan without a reference", () => {
    const html = render({ baskets: [basket({ reference_cost: null, savings: 8.25 })] });
    expect(html).toContain("Sin referencia para comparar");
    expect(html).not.toContain("8,25 €");
  });

  it("keeps ECI tickets and estimates without comparing prices from an unknown zone", () => {
    const store = { chain: "El Corte Inglés", name: "Centro", subtotal: 10 };
    const legacy = basket({ accepted_at: "2027-01-03T10:00:00Z", stores: [store] });
    const paid = basket({ recommendation_id: "paid", paid_total: 9,
      completed_at: legacy.accepted_at, stores: [{ ...store, paid: 9 }],
      paid_reference_difference: 3 });
    const html = render({ baskets: [legacy, paid] });
    expect(html).toContain("Sin referencia para comparar");
    expect(html).toContain("Ticket 9,00 €");
    expect(html).toContain("Previsto 10,00 €");
    expect(html).not.toContain("Ahorro estimado 2,00 €");
    expect(html).not.toContain("Referencia estimada 12,00 €");
    expect(html).not.toContain("Has pagado 3,00 € menos");
  });

  it("offers correction for paid purchases only and preloads every receipt in euros", () => {
    const completed = basket({
      recommendation_id: "2",
      completed_at: "2026-12-27T18:00:00Z",
      paid_total: 11.05,
      stores: [
        { chain: "Alimerka", name: "Alimerka Centro", subtotal: 5, paid: 11.05 },
        { chain: "Dia", name: "", subtotal: 5, paid: 0 },
      ],
    });
    const html = render({ baskets: [basket(), completed], onCorrectReceipts: vi.fn() });
    expect(html.match(/>Corregir tickets</g)).toHaveLength(1);
    expect(html).not.toContain("Confirmar cambios");
    const form = renderToStaticMarkup(
      <ReceiptEditor basket={completed} onConfirm={vi.fn()} onCancel={vi.fn()} />,
    );
    expect(form).toContain("Ticket de Alimerka Centro (€)");
    expect(form).toContain("Ticket de Dia (€)");
    expect(form).toContain('value="11,05"');
    expect(form).toContain('value="0,00"');
    expect(form).toContain("Nuevo total 11,05 €");
    expect(form).toContain("Confirmar cambios");
    expect(form).toContain("Cancelar");
    for (const control of form.match(/<(input|button)[^>]*>/g) ?? []) {
      expect(control).toContain("min-h-11");
    }
  });

  it("marks an incomplete receipt as invalid and prevents confirmation", () => {
    const form = renderToStaticMarkup(
      <ReceiptEditor basket={basket()} onConfirm={vi.fn()} onCancel={vi.fn()} />,
    );
    expect(form).toContain('aria-invalid="true"');
    expect(form).toContain('role="alert"');
    expect(form).toMatch(/type="submit"[^>]*disabled/);
  });

  it("compares receipts with their own budgets separately from v1 plans", () => {
    const html = render({ baskets: [basket(), basket({
      recommendation_id: "2",
      paid_total: 13.05,
      paid_reference_difference: -1.05,
      completed_at: "2026-12-27T18:00:00Z",
      stores: [{ chain: "Alimerka", name: "Alimerka Centro", subtotal: 10, paid: 13.05 }],
    })] });
    expect(html).toContain("Compras con ticket (1)");
    expect(html).toContain("Planes sin ticket");
    expect(html).toContain("Ticket 13,05 € · Previsto 10,00 €");
    expect(html).toContain("Referencia estimada 12,00 € · Has pagado 1,05 € más");
    expect(html).not.toContain("23,05 €");
    expect(html).not.toContain("20,00 €");
  });

  it("keeps a zero receipt and hides the comparison without a valid reference", () => {
    const html = render({ baskets: [basket({
      paid_total: 0,
      completed_at: "2026-12-27T18:00:00Z",
      stores: [{ chain: "Alimerka", name: "Alimerka Centro", subtotal: 10, paid: 0 }],
    })] });
    expect(html).toContain("Pagado 0,00 €");
    expect(html).not.toContain("Ahorro estimado");
    expect(html).not.toContain("Referencia estimada");
    expect(html).not.toContain("Planes sin ticket");
  });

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
