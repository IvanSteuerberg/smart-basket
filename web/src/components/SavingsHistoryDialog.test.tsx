import type { ReactElement, ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { AcceptedBasket } from "../savingsHistory";
import {
  ClearHistoryActions,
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
