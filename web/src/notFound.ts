import type { AgentRunResponse, BasketLine, BasketStore, ExcludedProduct, Recommendation, RecommendationRequest } from "./api";
import { isId } from "./storage";
import { packDetails } from "./packDetails";

const KEY = "smart-basket.not-found";
const MAX_REPORTS = 500;

export interface ShelfReport extends ExcludedProduct {
  product: string;
  store: string;
}

export function storeLabel(store: BasketStore): string {
  return [store.name || store.chain, store.address].filter(Boolean).join(" · ");
}

export function shelfReports(store: BasketStore, line: BasketLine): ShelfReport[] {
  const ids = line.product_ids?.length ? line.product_ids : [line.product_id];
  return ids.map((id, index) => ({
    store_id: Number(store.store_id),
    product_id: id,
    product: line.product_names?.[index] ?? line.product_name,
    store: storeLabel(store),
  }));
}

function sameReport(a: ExcludedProduct, b: ExcludedProduct): boolean {
  return a.product_id === b.product_id && a.store_id === b.store_id;
}

export function loadReports(): ShelfReport[] {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(KEY) ?? "[]");
    if (!Array.isArray(value)) return [];
    return value.filter((row) =>
      isId(row?.store_id) && isId(row.product_id) &&
      typeof row.product === "string" && typeof row.store === "string",
    ).slice(0, MAX_REPORTS);
  } catch {
    return [];
  }
}

export function saveReports(reports: ShelfReport[]): boolean {
  try {
    localStorage.setItem(KEY, JSON.stringify(reports));
    return true;
  } catch {
    return false;
  }
}

export function exclusions(reports: ShelfReport[]): ExcludedProduct[] {
  return reports.map(({ store_id, product_id }) => ({ store_id, product_id }));
}

export interface ShelfChange {
  reports: ShelfReport[];
  request: RecommendationRequest;
  report: ShelfReport;
  undo: boolean;
}

export interface ShelfActions {
  reports: ShelfReport[];
  request: RecommendationRequest;
  activeChains: string[];
  apply: (change: ShelfChange, result: Recommendation) => void;
}

/** Keep the effective items and constraints, without keeping the conversation. */
export function effectiveRequest(
  request: RecommendationRequest,
  activeChains: string[],
  run: AgentRunResponse | null,
): RecommendationRequest {
  let chains = run?.allowed_chains?.length ? run.allowed_chains : request.chains;
  if (run?.excluded_chains?.length) {
    chains = (chains?.length ? chains : activeChains).filter((code) => !run.excluded_chains.includes(code));
    if (!chains.length) throw new Error("No hay cadenas disponibles con tus filtros.");
  }
  const items = run?.plan_items?.map(({ index: _index, ...item }) => item) ?? request.items;
  return {
    ...request, items, chains,
    mode: run?.mode === "walk" || run?.mode === "car" ? run.mode : request.mode,
    max_stores: run?.max_stores ?? request.max_stores,
    priority_mode: run?.priority ?? request.priority_mode,
  };
}

export function shelfChange(
  { reports, request, activeChains }: ShelfActions,
  plan: Recommendation,
  run: AgentRunResponse | null,
  report: ShelfReport,
  lineId?: number,
): ShelfChange {
  const others = reports.filter((entry) => !sameReport(entry, report));
  const undo = lineId === undefined;
  if (!undo && others.length >= MAX_REPORTS) {
    throw new Error("Deshaz una incidencia anterior para guardar otra.");
  }
  const next = undo ? others : [report, ...others];
  const stores = [...plan.stores].sort((a, b) => a.position - b.position);
  const effective = effectiveRequest(request, activeChains, run);
  const { items } = effective;
  if (!items.length || (!undo && !items[lineId])) {
    throw new Error("Vuelve a calcular el plan desde la lista.");
  }
  return {
    report,
    undo,
    reports: next,
    request: {
      ...effective,
      excluded_products: exclusions(next),
      replacement: undo ? undefined : {
        store_id: report.store_id,
        line_id: lineId,
        route_store_ids: stores.map((store) => Number(store.store_id)),
        kept_lines: stores.flatMap((store) => store.lines
          .filter((line) => line.line_id !== lineId)
          .map((line) => ({
            line_id: line.line_id,
            store_id: Number(store.store_id),
            product_ids: line.product_ids?.length ? line.product_ids : [line.product_id],
          }))),
      },
    },
  };
}

/** A second calculation can pick up a new price. Only apply the plan the shopper saw. */
export function sameShoppingPlan(a: Recommendation, b: Recommendation): boolean {
  const signature = (plan: Recommendation) => JSON.stringify([
    plan.shopping_date, plan.total_cost, plan.minutes,
    plan.stores.map((store) => [
      store.store_id, store.position, store.subtotal,
      store.lines.map((line) => [
        line.line_id, line.product_id, line.variety_key, line.product_ids, line.packs, line.quantity_bought, line.cost,
        line.price_basis, line.lacks, line.quantity_requested, line.base_unit,
        packDetails(line).map((part) => [part.product_id, part.packs, part.quantity_bought, part.cost]),
      ]),
    ]),
    plan.missing.map((item) => [item.line_id, item.reason]),
  ]);
  return signature(a) === signature(b);
}
