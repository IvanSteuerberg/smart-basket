// Thin client of the HTTP API, the only contract with the backend (decision 0008).

import { RequestCache } from "./requestCache";

export type Unit = "ud" | "kg" | "g" | "l" | "ml";
export type SearchKind = "leaf" | "group";
export type TravelMode = "walk" | "car";
export type PriorityMode = "savings" | "balanced" | "time";
export type MissingReason = "not_available" | "separate_stop" | "unreachable";

/** Decimal amounts may travel as JSON strings or numbers. */
export type Decimal = string | number;

export interface Health {
  status: "ok" | "degraded";
  version: string;
  engine_version: string;
  database: "ok" | "unavailable";
}

export interface LeafCategory {
  key: string;
  name: string;
  base_unit: string;
  products: number;
  /** Active products the catalog lists under it; the filters hide a category with none. */
  listed: number;
}

export interface GroupCategory {
  key: string;
  name: string;
  vague: boolean;
  products: number;
  listed: number;
  children: LeafCategory[];
}

export interface SectionCategory {
  key: string;
  name: string;
  children: GroupCategory[];
}

export interface CategoriesResponse {
  sections: SectionCategory[];
}

export interface SearchResult {
  key: string;
  name: string;
  kind: SearchKind;
  path: string;
  /** Only concrete products are bought here (shades): a list line for it needs a product. */
  exact_only: boolean;
}

export interface SearchResponse {
  results: SearchResult[];
}

export interface InterpretedItem {
  line: number;
  text: string;
  item: string | null;
  quantity: string;
  unit: Unit;
  category_key: string | null;
  category_name: string | null;
  brand: string | null;
  alternatives: unknown[];
  resolved: boolean;
  needs_llm: boolean;
  /** Only concrete products are bought in this category (shades): the user picks a product. */
  exact_only: boolean;
  /** Photo of the cheapest product per unit of its category, if any. */
  image_url: string | null;
  /**
   * The line names a general product ("yogur"): any canonical below its category is accepted;
   * `options` stay as refinements.
   */
  generic?: boolean;
  /** What the bare word buys when it has a usual meaning («queso» → «Queso en lonchas»). */
  usual_names?: string[];
  /** Choices for a vague term ("pollo", "fruta"); empty when the line is not vague. */
  options: InterpretOption[];
}

/** One choice offered for a vague line, shown as a chip with a photo. */
export interface InterpretOption {
  category_key: string;
  name: string;
  image_url: string | null;
  from_unit_price: Decimal | null;
  price_seen_at?: string | null;
  base_unit: BaseUnit;
  /** Only concrete products are bought here (shades): choosing it still needs a product. */
  exact_only: boolean;
}

export interface InterpretResponse {
  items: InterpretedItem[];
  llm_used: boolean;
  degraded: boolean;
}

/** Base unit the price per unit is expressed in, as the catalog returns it. */
export type BaseUnit = "kg" | "l" | "ud";
export type ProductSort = "unit_price" | "price" | "name";
export type CanonicalSort = "relevance" | "popular" | "unit_price" | "price" | "name";

/** The catalog product a product is an option of. */
export interface CanonicalProduct {
  id: number;
  name: string;
  category_key: string;
  category_name: string;
  /** Products with shades: never swapped for another one of the canonical product. */
  exact_only: boolean;
}

export interface Product {
  id: number;
  name: string;
  brand: string | null;
  private_label: boolean;
  packaging: string | null;
  image_url: string | null;
  chain: string;
  price: Decimal;
  /** Last check of this price in the shopping zone, including unchanged prices. */
  price_seen_at?: string | null;
  /** Null when the supermarket gives no size to compute it from. */
  unit_price: Decimal | null;
  base_unit: BaseUnit | null;
  base_quantity: Decimal | null;
  /** Full content in base units, including every piece of a multipack. Older replies omit it. */
  pack_quantity?: Decimal | null;
  /** Count inside a pack, including labelled multipacks sold by weight or volume. */
  pack_pieces?: number | null;
  canonical: CanonicalProduct | null;
  /** Dietary claims the supermarket makes in the product name (e.g. "sin_gluten"). */
  dietary_tags?: string[];
  on_promo?: boolean;
}

export interface VarietyChoice {
  key: string;
  label: string;
  name: string;
  image_url: string | null;
  canonical: CanonicalProduct | null;
}

export interface ProductDetail extends Product {
  /** Reviewed choices are independent of the gallery and share the offer's product id. */
  variety_choices?: VarietyChoice[];
  /** Photos of alternative varieties in the same offer. */
  variant_photos?: { label: string; image_url: string }[];
  /** One advertised package in the ECI flyer, separate from the zone price. */
  advertised_price?: {
    price: string;
    valid_from: string;
    valid_until: string;
    page: number;
    url: string;
  } | null;
  /** The photo as its chain publishes it, for the page of the product. */
  image_full_url?: string | null;
  /** Public item page, offered on demand if neither photo loads. */
  retailer_url?: string | null;
  /** Source of an offer without an individual photo. Never use as an image. */
  flyer_url?: string | null;
  flyer_page?: number | null;
  /** Other products of the same canonical, cheapest per unit first. */
  alternatives: Product[];
  /** What the recorded prices say of it today; absent in an answer of an older server. */
  price_signal?: PriceSignal;
}

/** A cheaper price a chain has announced and that has not started. */
export interface UpcomingOffer {
  price: Decimal;
  starts_on: string;
  ends_on: string | null;
  requires_loyalty: boolean;
}

/** What the prices of the chain did when earlier offers were over (FR-45). */
export interface OfferEnds {
  cases: number;
  rose: number;
  /** Mean change of all the cases, in whole per cent. */
  average_change: number;
  /** Big campaigns measured, whose prices move together. */
  campaigns: number;
}

/** What the recorded prices say of a product (FR-43); null where nothing can be said. */
export interface PriceSignal {
  drop: { previous_price: Decimal; changed_on: string } | null;
  /** The price is the lowest since this day, the first one with a price. */
  lowest_since: string | null;
  /** Last day of the offer, only when the chain publishes it. */
  offer_ends_on: string | null;
  /** Only with enough offers of the chain seen to end. */
  after_offer?: OfferEnds | null;
  upcoming: UpcomingOffer | null;
}

export interface PriceAlert {
  kind: "drop" | "upcoming" | "ending";
  product_id: number;
  canonical_id: number | null;
  name: string;
  chain: string;
  image_url: string | null;
  price: Decimal;
  price_seen_at?: string | null;
  signal: PriceSignal;
}

/** A top-level section of the catalog, with a representative photo. */
export interface CatalogSection {
  key: string;
  name: string;
  products: number;
  image_url: string | null;
}

export interface SectionsResponse {
  sections: CatalogSection[];
}

export interface ProductsPage {
  items: Product[];
  total: number;
  page: number;
  size: number;
}

/** A family (level-2 category) of a section, as a tile of the navigation. */
export interface FamilySummary {
  key: string;
  name: string;
  /** Canonicals of the family. */
  count: number;
  image_url: string | null;
}

/** The families of a section, when the server wraps the listing like the other ones. */
export interface FamiliesResponse {
  families: FamilySummary[];
}

/** Filters shared by the product and canonical listings. */
export interface CatalogFilterQuery {
  chains?: string[];
  brand?: string | null;
  private_label?: boolean | null;
  dietary?: string[];
  on_promo?: boolean | null;
  min_price?: number | null;
  max_price?: number | null;
  near_lat?: number | null;
  near_lon?: number | null;
  mode?: TravelMode | null;
}

export interface ProductsQuery extends CatalogFilterQuery {
  section?: string | null;
  category?: string | null;
  q?: string | null;
  sort?: ProductSort | CanonicalSort;
  page?: number;
  size?: number;
}

/** A generic product (canonical) as a catalog card: no brand or size. */
export interface CanonicalCard {
  id: number;
  name: string;
  category_key: string;
  category_name: string;
  /** Photo of one of the products that pass the current filters. */
  image_url: string | null;
  image_from_alternative?: boolean;
  /** Null when the selected products have no price confirmed for León. */
  from_price: Decimal | null;
  from_unit_price: Decimal | null;
  /** Observation of the product behind the unit price, which can differ from the cheapest pack. */
  price_seen_at?: string | null;
  price_chain?: string;
  base_unit: BaseUnit;
  /** Number of concrete products of this canonical. */
  product_count: number;
  /** Chain codes that sell it, e.g. "mercadona". */
  chains: string[];
  /** Products with shades: never compared as generic, only a concrete product is bought. */
  exact_only: boolean;
  /** True when at least one listed product of this canonical has an active promotion today. */
  on_promo?: boolean;
}

export interface CanonicalDetail extends CanonicalCard {
  /** The photo as its chain publishes it, for the page of the article. */
  image_full_url?: string | null;
  /** Its concrete products, cheapest per unit first. */
  products: Product[];
}

/** A navigation section of a family: a view over its leaves, values and names. */
export interface NavSection {
  key: string;
  name: string;
  count: number;
  image_url: string | null;
}

export interface FacetValue {
  key: string;
  label: string;
  count: number;
}

/** A characteristic shown as one-tap buttons: "pick" lists its values, "flag" is one of them. */
export interface Facet {
  key: string;
  label: string;
  kind: "pick" | "flag";
  values: FacetValue[];
}

export interface BrandCount {
  name: string;
  count: number;
}

/** The navigation of a family: the open section and the sections and facets around it. */
export interface FamilyNav {
  key: string;
  name: string;
  section_key: string;
  section_name: string;
  count: number;
  image_url: string | null;
  sections: NavSection[];
  facets: Facet[];
}

export interface CanonicalsPage {
  items: CanonicalCard[];
  total: number;
  page: number;
  size: number;
  /** Buttons of the family being navigated; absent until the listing is opened by navigation. */
  facets?: Facet[];
  /** Brands of the listed canonicals, most common first. */
  brands?: BrandCount[];
  /** How many canonicals each section of the family lists with the filters in force. */
  section_counts?: Record<string, number> | null;
  /** The same over the whole family, for «Todo». */
  family_count?: number | null;
}

export interface CanonicalsQuery extends CatalogFilterQuery {
  section?: string | null;
  category?: string | null;
  q?: string | null;
  chain?: string | null;
  sort?: ProductSort | CanonicalSort;
  page?: number;
  size?: number;
  /** Family being browsed and its open navigation section. */
  family?: string | null;
  nav?: string | null;
  /** Facet values the shopper tapped, each one "característica:valor". */
  values?: string[];
}

export interface GeocodeResult {
  label: string;
  lat: number;
  lon: number;
}

export interface GeocodeResponse {
  results: GeocodeResult[];
}

export interface LatLon {
  lat: number;
  lon: number;
}

/**
 * "exact": that product; "equivalent": any product of its canonical; "any": any product below
 * the vague category of a generic line (`category_key` names that category).
 */
export type Accept = "exact" | "equivalent" | "any";

/**
 * A list line. It carries either `category_key` (generic) or `product_id`
 * (concrete), never both. With `product_id`, `quantity` is the number of packs
 * and `unit` is "ud". A generic line accepts "equivalent" (or "any" when
 * `category_key` is the vague node and the shopper accepts whatever hangs below it).
 */
export interface RecommendationItemRequest {
  text: string;
  category_key?: string | null;
  product_id?: number | null;
  variety_key?: string;
  accept?: Accept;
  /** Variant keys (e.g. "sin_lactosa"); when absent the server reads them from `text`. */
  variants?: string[] | null;
  quantity: string;
  unit: Unit;
  brand: string | null;
  private_label_ok: boolean;
  /** Canonical of the catalog card the line came from: any product of it, and only of it. */
  canonical_id?: number;
  /** Family of a view line: it accepts any product of the view; absent for other lines. */
  family?: string;
  /** Open navigation section of that family; null shows all of them. */
  nav?: string | null;
  /** Facet values in force, each "característica:valor". */
  values?: string[];
}

export interface ExcludedProduct {
  store_id: number;
  product_id: number;
}

export interface RecommendationRequest {
  shopping_date?: string;
  items: RecommendationItemRequest[];
  origin: LatLon;
  mode: TravelMode;
  max_stores: number;
  priority_mode: PriorityMode;
  return_to_origin: boolean;
  degraded: boolean;
  /** Chain codes to shop in ("Comprar solo en..."); absent or empty means every chain. */
  chains?: string[] | null;
  /** Chain codes whose card or app the shopper holds («Mis tarjetas»): their prices apply. */
  loyalty_chains?: string[] | null;
  excluded_products?: ExcludedProduct[];
  dietary_rules?: string[];
  expected_plan?: string;
  replacement?: {
    line_id: number;
    store_id: number;
    route_store_ids: number[];
    kept_lines: { line_id: number; store_id: number; product_ids: number[] }[];
  };
}

export interface PackDetail {
  product_id: number;
  product_name: string;
  image_url: string | null;
  packs: number;
  /** Total content and price of these packs together. */
  quantity_bought: Decimal;
  cost: Decimal;
}

export interface BasketLine {
  /** Present when this purchase uses the selected offer itself. */
  variety_key?: string | null;
  /** Shared catalog category of the packs. Older plans have no breakdown. */
  category_name?: string | null;
  product_ids?: number[];
  product_names?: string[];
  /** Only present for mixed lines in recent plans. */
  pack_details?: PackDetail[];
  price_basis?: "observed" | "announced" | "regular";
  /** Index of the line in the request `items`. */
  line_id: number;
  text: string;
  product_id: number;
  canonical_id: number | null;
  /** The product has shades: it is never swapped, so the line offers no "Cambiar". */
  exact_only: boolean;
  product_name: string;
  brand: string | null;
  image_url: string | null;
  packs: number;
  quantity_bought: Decimal;
  /** Comparable package content. Older plans and inferred amounts lack a target. */
  quantity_requested?: Decimal | null;
  base_unit?: BaseUnit | null;
  cost: Decimal;
  /** Oldest check of the packs used, absent in plans saved before I25. */
  price_seen_at?: string | null;
  /** The offer the cost includes beyond the shelf price («loyalty_price», «second_unit»…). */
  offer_kind?: string | null;
  /** How that offer reads: the card («Club Dia») or the multi-buy («2ª UD AL 50% DTO.»). */
  offer?: string | null;
  /** What the line says and this product does not («finos»): the closest one the shop has. */
  lacks?: string | null;
}

export interface BasketStore {
  opening_status?: "open" | "unknown";
  opening_hours?: string[];
  store_id: string | number;
  name: string;
  chain: string;
  address: string | null;
  lat: number;
  lon: number;
  position: number;
  lines: BasketLine[];
  subtotal: Decimal;
}

export interface MissingStop {
  store_id: string | number;
  name: string;
  cost: Decimal;
  extra_minutes: Decimal;
  exceeds_max_stores: boolean;
}

export interface MissingItem {
  line_id: number;
  text: string;
  reason: MissingReason;
  stop: MissingStop | null;
}

/** Contents for the same line in the displayed plan and in one specific alternative. */
export interface QuantityChange {
  line_id: number;
  current: Decimal;
  alternative: Decimal;
  base_unit: BaseUnit;
  alternative_unit?: BaseUnit;
}

export interface Recommendation {
  preview_key?: string | null;
  shopping_date?: string | null;
  id: string | number;
  /** Null when there was nothing to buy; there is no price date then. */
  data_as_of: string | null;
  engine_version: string;
  stores: BasketStore[];
  total_cost: Decimal;
  minutes: Decimal;
  missing: MissingItem[];
  route: [number, number][];
  explanation: string;
  degraded: boolean;
  /** What the basket would save with every "exact" line as "equivalent"; null when nothing. */
  flex_savings: FlexSavings | null;
  /** Cost of the cheapest single-store basket for the same list (FR-17/FR-29); null when absent. */
  reference_cost?: Decimal | null;
  reference_quantity_changes?: QuantityChange[];
  /** Amount saved against that single-store basket (FR-17/FR-29); null when absent. */
  savings?: Decimal | null;
  /** A cheaper plan with more minutes (the «ahorro» priority), for the shopper to choose. */
  cheaper?: CheaperPlan | null;
  /** Cards the shopper has not marked that would make this list cheaper, best first. */
  card_savings?: CardSaving[];
  /** What waiting for an announced offer would save on the whole list; null when too little. */
  wait?: WaitSaving | null;
}

/** The plan from the day some announced offers start (FR-44). */
export interface WaitSaving {
  quantity_changes?: QuantityChange[];
  starts_on: string;
  total_cost: Decimal;
  savings: Decimal;
  items: {
    line_id: number;
    product_id: number;
    product_name: string;
    chain: string;
    price: Decimal;
    ends_on: string | null;
  }[];
}

/** What the plan would save with a chain's card or app. */
export interface CardSaving {
  quantity_changes?: QuantityChange[];
  chain: string;
  program: string;
  savings: Decimal;
  /** Oldest price in either plan, including shops outside the current route. */
  price_seen_at?: string | null;
}

/** Asking again with the «ahorro» priority gives this plan. */
export interface CheaperPlan {
  quantity_changes?: QuantityChange[];
  store_names: string[];
  total_cost: Decimal;
  minutes: Decimal;
  savings: Decimal;
  extra_minutes: Decimal;
}

export interface FlexSavings {
  quantity_changes?: QuantityChange[];
  total: Decimal;
  lines: { line_id: number; savings: Decimal }[];
}

export interface AgentObservation {
  kind: string;
  summary: string;
  line_index?: number | null;
  details?: Record<string, unknown>;
}

export interface AgentCandidate {
  key: string;
  kind: string;
  label: string;
  args?: Record<string, unknown>;
}

export interface AgentStepResult {
  summary?: string | null;
  overridden?: boolean;
}

export interface AgentStep {
  step_number: number;
  observation: AgentObservation | null;
  candidates: AgentCandidate[];
  chosen_action: string;
  action_args: Record<string, unknown>;
  confidence: number | null;
  probabilities: Record<string, number> | null;
  retries: number;
  used_default: boolean;
  result: AgentStepResult;
  latency_ms: number;
  error: string | null;
}

export interface AgentPendingOption {
  label: string;
  canonical_id?: number;
  [k: string]: unknown;
}

export interface AgentPendingQuestion {
  line_index?: number | null;
  prompt: string;
  options?: AgentPendingOption[];
}

export type AgentRunStatus = "running" | "waiting_shopper" | "completed" | "failed" | "timed_out";

export interface AgentRunResponse {
  plan_items?: (RecommendationItemRequest & { index: number })[] | null;
  priority?: PriorityMode | null;
  max_stores?: number | null;
  allowed_chains?: string[];
  run_id: string;
  recommendation_id: string | null;
  status: AgentRunStatus;
  policy_name: string;
  model_name: string | null;
  steps_count: number;
  total_latency_ms: number;
  buyer_summary: string | null;
  pending_question: AgentPendingQuestion | null;
  alternatives_shown: Array<Record<string, unknown>>;
  mode: string;
  excluded_chains: string[];
  recommendation: Recommendation | null;
  steps: AgentStep[];
}

export interface HabitInput {
  term: string;
  canonical_id?: number | null;
  canonical_name: string;
  count: number;
  total: number;
}

export interface AgentRunRequest {
  request: RecommendationRequest;
  recommendation_id?: string | null;
  shopper_message?: string | null;
  habits?: Record<string, HabitInput>;
  dietary_rules?: string[];
  policy?: string | null;
  /** The earlier run this one refines, so the agent keeps its context. */
  previous_run_id?: string | null;
}

/** A supermarket chain with active prices, for the catalog chain filter. */
export interface ActiveChain {
  code: string;
  name: string;
  store_count: number;
  product_count: number;
  last_price_at: string | null;
  /** ISO weekdays when every known branch is normally closed. */
  closed_weekdays?: number[];
  /** The chain's card or app whose member prices apply once marked; null without one. */
  loyalty_program?: string | null;
}

export interface ChainsResponse {
  chains: ActiveChain[];
}

export interface AgentAnswerRequest {
  option_index?: number | null;
  choice_label?: string | null;
  canonical_id?: number | null;
  message?: string | null;
}

/**
 * `detail` of a 422 when a generic line needs the user to choose first: `VAGUE_LINE` when the
 * category is too vague to buy, `EXACT_ONLY` when only a concrete product can be bought (shades).
 */
export interface ChoiceRequiredDetail {
  code: "VAGUE_LINE" | "EXACT_ONLY";
  line_id: number;
  category_key: string;
  message: string;
}

/** Error raised when the API answers with a non-2xx status and a `detail` message. */
export class ApiError extends Error {
  readonly status: number;
  /** The raw `detail` of the response body, when it had one (e.g. a ChoiceRequiredDetail). */
  readonly detail: unknown;

  constructor(message: string, status: number, detail: unknown = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

export function isChoiceRequired(
  error: unknown,
): error is ApiError & { detail: ChoiceRequiredDetail } {
  if (!(error instanceof ApiError) || error.detail === null || typeof error.detail !== "object") {
    return false;
  }
  const code = (error.detail as { code?: unknown }).code;
  return code === "VAGUE_LINE" || code === "EXACT_ONLY";
}

const NETWORK_ERROR_MESSAGE =
  "No hemos podido conectar con el servidor. Inténtalo en unos segundos.";

/** Spanish text for an HTTP status the backend answered without a readable `detail`. */
function describeStatus(status: number): string | null {
  switch (status) {
    case 404:
      return "No hemos encontrado lo que buscas.";
    case 429:
      return "Demasiadas peticiones seguidas. Espera unos segundos e inténtalo de nuevo.";
    case 500:
      return "Algo ha fallado en el servidor. Inténtalo de nuevo en unos minutos.";
    case 502:
    case 503:
    case 504:
      return "El servicio no responde en este momento. Inténtalo de nuevo.";
    default:
      return null;
  }
}

const GENERIC_HTTP_ERROR_MESSAGE = "No hemos podido completar la petición. Inténtalo de nuevo.";

/** A message safe to show: never a raw «HTTP 502» or «Failed to fetch». */
export function describeError(error: unknown): string {
  if (error instanceof ApiError) {
    const detailMessage = messageOf(error.detail);
    if (detailMessage !== null) return detailMessage;
    return describeStatus(error.status) ?? GENERIC_HTTP_ERROR_MESSAGE;
  }
  if (error instanceof TypeError) return NETWORK_ERROR_MESSAGE;
  if (error instanceof Error && error.message) return error.message;
  return String(error);
}

async function errorOf(response: Response): Promise<ApiError> {
  let detail: unknown = null;
  try {
    const body: unknown = await response.json();
    if (body !== null && typeof body === "object" && "detail" in body) {
      detail = (body as { detail: unknown }).detail;
    }
  } catch {
    // The body was not JSON; fall back to the status code.
  }
  return new ApiError(messageOf(detail) ?? `HTTP ${response.status}`, response.status, detail);
}

function messageOf(detail: unknown): string | null {
  if (typeof detail === "string" && detail) return detail;
  if (detail !== null && typeof detail === "object" && !Array.isArray(detail)) {
    const message = (detail as { message?: unknown }).message;
    if (typeof message === "string" && message) return message;
  }
  if (Array.isArray(detail)) {
    const messages = detail.map((entry) => {
      if (entry !== null && typeof entry === "object" && "msg" in entry) {
        return String((entry as { msg: unknown }).msg);
      }
      return String(entry);
    });
    if (messages.length > 0) return messages.join(". ");
  }
  return null;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  headers.set("Accept", "application/json");
  const response = await fetch(path, { ...init, headers });
  if (!response.ok) {
    throw await errorOf(response);
  }
  return (await response.json()) as T;
}

export async function getHealth(signal?: AbortSignal): Promise<Health> {
  const response = await fetch("/api/health", {
    signal,
    headers: { Accept: "application/json" },
  });
  if (!response.ok && response.status !== 503) {
    throw await errorOf(response);
  }
  return (await response.json()) as Health;
}

const catalogCache = new RequestCache((path, signal) => request<unknown>(path, { signal }));

/** Only for the catalog reads: never the profile, the health, the plans or anything personal. */
function cachedRequest<T>(path: string, signal?: AbortSignal): Promise<T> {
  return catalogCache.get<T>(path, signal);
}

export function clearCatalogCache(): void {
  catalogCache.clear();
}

let categoriesRequest: Promise<CategoriesResponse> | null = null;

/**
 * The category tree is large (about 700 kB) and only changes with a deployment, so it is
 * requested once per page load and shared by every caller. A failed request is forgotten, so the
 * next call asks again. `signal` only stops waiting: it never cancels the shared request.
 */
export function getCategories(signal?: AbortSignal): Promise<CategoriesResponse> {
  if (categoriesRequest === null) {
    const pending = request<CategoriesResponse>("/api/categories");
    pending.catch(() => {
      if (categoriesRequest === pending) categoriesRequest = null;
    });
    categoriesRequest = pending;
  }
  const shared = categoriesRequest;
  if (signal === undefined) return shared;
  return new Promise<CategoriesResponse>((resolve, reject) => {
    if (signal.aborted) {
      reject(signal.reason);
      return;
    }
    signal.addEventListener("abort", () => reject(signal.reason), {
      once: true,
    });
    shared.then(resolve, reject);
  });
}

export function searchProducts(query: string, signal?: AbortSignal): Promise<SearchResult[]> {
  const path = `/api/search?q=${encodeURIComponent(query)}`;
  return cachedRequest<SearchResponse>(path, signal).then((body) => body.results);
}

export function interpretText(text: string, signal?: AbortSignal): Promise<InterpretResponse> {
  return request<InterpretResponse>("/api/interpret", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text }),
    signal,
  });
}

export function geocode(query: string, signal?: AbortSignal): Promise<GeocodeResult[]> {
  const path = `/api/geocode?q=${encodeURIComponent(query)}`;
  return request<GeocodeResponse>(path, { signal }).then((body) => body.results);
}

export function getSections(signal?: AbortSignal): Promise<SectionsResponse> {
  return request<SectionsResponse>("/api/sections", { signal });
}

function familiesPath(section: string): string {
  return `/api/families?section=${encodeURIComponent(section)}`;
}

/** The families of a section, with their photo and how many canonicals each one groups. */
export async function getFamilies(section: string, signal?: AbortSignal): Promise<FamilySummary[]> {
  const path = familiesPath(section);
  // The listing is a bare array; a wrapped one is accepted too, like the rest of the catalog.
  const body = await cachedRequest<FamilySummary[] | FamiliesResponse>(path, signal);
  return Array.isArray(body) ? body : body.families;
}

/** The families already in memory, to paint them without a skeleton. */
export function peekFamilies(section: string): FamilySummary[] | undefined {
  const body = catalogCache.peek<FamilySummary[] | FamiliesResponse>(familiesPath(section));
  return body === undefined || Array.isArray(body) ? body : body.families;
}

/** The sections and the filters of a family, for its navigation screen. */
export function getFamilyNav(key: string, signal?: AbortSignal): Promise<FamilyNav> {
  return cachedRequest<FamilyNav>(familyNavPath(key), signal);
}

function familyNavPath(key: string): string {
  return `/api/families/${encodeURIComponent(key)}`;
}

export function peekFamilyNav(key: string): FamilyNav | undefined {
  return catalogCache.peek<FamilyNav>(familyNavPath(key));
}

/** Serializes the filters shared by the product and canonical listings. */
function setFilterParams(params: URLSearchParams, query: CatalogFilterQuery): void {
  if (query.chains && query.chains.length > 0) params.set("chains", query.chains.join(","));
  if (query.brand) params.set("brand", query.brand);
  if (query.private_label !== undefined && query.private_label !== null) {
    params.set("private_label", String(query.private_label));
  }
  if (query.dietary && query.dietary.length > 0) params.set("dietary", query.dietary.join(","));
  if (query.on_promo !== undefined && query.on_promo !== null) {
    params.set("on_promo", String(query.on_promo));
  }
  if (query.min_price !== undefined && query.min_price !== null) {
    params.set("min_price", String(query.min_price));
  }
  if (query.max_price !== undefined && query.max_price !== null) {
    params.set("max_price", String(query.max_price));
  }
  if (query.near_lat !== undefined && query.near_lat !== null) {
    params.set("near_lat", String(query.near_lat));
  }
  if (query.near_lon !== undefined && query.near_lon !== null) {
    params.set("near_lon", String(query.near_lon));
  }
  if (query.mode) params.set("mode", query.mode);
}

export function getChains(signal?: AbortSignal): Promise<ChainsResponse> {
  return request<ChainsResponse>("/api/chains", { signal });
}

function productsPath(query: ProductsQuery): string {
  const params = new URLSearchParams();
  if (query.section) params.set("section", query.section);
  if (query.category) params.set("category", query.category);
  if (query.q) params.set("q", query.q);
  if (query.sort) params.set("sort", query.sort);
  setFilterParams(params, query);
  if (query.page !== undefined) params.set("page", String(query.page));
  if (query.size !== undefined) params.set("size", String(query.size));
  const search = params.toString();
  return `/api/products${search === "" ? "" : `?${search}`}`;
}

export function getProducts(
  query: ProductsQuery = {},
  signal?: AbortSignal,
): Promise<ProductsPage> {
  return cachedRequest<ProductsPage>(productsPath(query), signal);
}

export function peekProducts(query: ProductsQuery): ProductsPage | undefined {
  return catalogCache.peek<ProductsPage>(productsPath(query));
}

export function getProduct(id: number, signal?: AbortSignal): Promise<ProductDetail> {
  return cachedRequest<ProductDetail>(`/api/products/${id}`, signal);
}

export function peekProduct(id: number): ProductDetail | undefined {
  return catalogCache.peek<ProductDetail>(`/api/products/${id}`);
}

function canonicalsPath(query: CanonicalsQuery): string {
  const params = new URLSearchParams();
  if (query.section) params.set("section", query.section);
  if (query.category) params.set("category", query.category);
  if (query.family) params.set("family", query.family);
  if (query.nav) params.set("nav", query.nav);
  // One `v` per value: the server reads the repeated parameter as a list.
  for (const value of query.values ?? []) params.append("v", value);
  if (query.q) params.set("q", query.q);
  if (query.chain) params.set("chain", query.chain);
  if (query.sort) params.set("sort", query.sort);
  setFilterParams(params, query);
  if (query.page !== undefined) params.set("page", String(query.page));
  if (query.size !== undefined) params.set("size", String(query.size));
  const search = params.toString();
  return `/api/canonicals${search === "" ? "" : `?${search}`}`;
}

export function getCanonicals(
  query: CanonicalsQuery = {},
  signal?: AbortSignal,
): Promise<CanonicalsPage> {
  return cachedRequest<CanonicalsPage>(canonicalsPath(query), signal);
}

export function peekCanonicals(query: CanonicalsQuery): CanonicalsPage | undefined {
  return catalogCache.peek<CanonicalsPage>(canonicalsPath(query));
}

export function getCanonical(id: number, signal?: AbortSignal): Promise<CanonicalDetail> {
  return cachedRequest<CanonicalDetail>(`/api/canonicals/${id}`, signal);
}

export function peekCanonical(id: number): CanonicalDetail | undefined {
  return catalogCache.peek<CanonicalDetail>(`/api/canonicals/${id}`);
}

export function getPriceAlerts(
  body: { products: number[]; canonicals: number[]; chains: string[] | null },
  signal?: AbortSignal,
): Promise<{ items: PriceAlert[] }> {
  return request<{ items: PriceAlert[] }>("/api/price-alerts", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
}

export function requestRecommendation(
  body: RecommendationRequest & { required_line_ids?: number[] },
  signal?: AbortSignal,
  trial = false,
): Promise<Recommendation> {
  return request<Recommendation>("/api/recommendations", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(trial ? { "X-Smart-Basket-Trial": "true" } : {}),
    },
    body: JSON.stringify(body),
    signal,
  });
}

export function startAgentRun(
  body: AgentRunRequest,
  signal?: AbortSignal,
): Promise<AgentRunResponse> {
  return request<AgentRunResponse>("/api/agent/runs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
}

export function answerAgentRun(
  runId: string,
  body: AgentAnswerRequest,
  signal?: AbortSignal,
): Promise<AgentRunResponse> {
  return request<AgentRunResponse>(`/api/agent/runs/${encodeURIComponent(runId)}/answer`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
}

/**
 * Sends a follow-up shopper message to a live run, keeping its accumulated changes (C2). The
 * origin travels with every message: a resumed run may need to re-optimize the route.
 */
export function sendAgentMessage(
  runId: string,
  message: string,
  origin?: LatLon | null,
  signal?: AbortSignal,
): Promise<AgentRunResponse> {
  return request<AgentRunResponse>(`/api/agent/runs/${encodeURIComponent(runId)}/message`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      message,
      ...(origin ? { origin: { lat: origin.lat, lon: origin.lon } } : {}),
    }),
    signal,
  });
}

export function getAgentRun(runId: string, signal?: AbortSignal): Promise<AgentRunResponse> {
  return request<AgentRunResponse>(`/api/agent/runs/${encodeURIComponent(runId)}`, { signal });
}
