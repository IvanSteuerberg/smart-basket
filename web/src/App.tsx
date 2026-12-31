import { Suspense, useEffect, useLayoutEffect, useReducer, useRef, useState } from "react";
import {
  answerAgentRun,
  ApiError,
  describeError,
  getChains,
  getHealth,
  getSections,
  interpretText,
  isChoiceRequired,
  requestRecommendation,
  sendAgentMessage,
  startAgentRun,
  type ActiveChain,
  type AgentAnswerRequest,
  type AgentRunRequest,
  type AgentRunResponse,
  type CanonicalCard,
  type CatalogSection,
  type HabitInput,
  type Health,
  type InterpretOption,
  type PriorityMode,
  type Product,
  type Recommendation,
  type RecommendationRequest,
} from "./api";
import { canonicalLine, genericLine, specificLine, type CartLine } from "./cart";
import {
  applyUsualChoice,
  chooseAny,
  chooseGenericOption,
  draftFromInterpreted,
  toRequestItem,
  type UsualChoice,
} from "./draft";
import {
  conflictingOffers,
  listReducer,
  migrateCartToUnified,
  toDraftItems,
  unifiedLineCount,
  varietyLine,
  type UnifiedLine,
  withProduct,
} from "./listStore";
import {
  appendEvent,
  emptyProfile,
  exportProfile,
  importProfile,
  indexedDbProfileStore,
  livePreferences,
  removePreference,
  setPreference,
  uuidv7,
  type Profile,
  type ProfileStore,
} from "./profile";
import {
  BASKET_HASH,
  CATALOG_HASH,
  catalogHash,
  LIST_HASH,
  navigate,
  parseRoute,
  replaceHash,
  useRoute,
  type Route,
} from "./router";
import {
  clearLastPlan,
  createSavedList,
  deleteSavedList,
  loadCart,
  loadDraft,
  loadLastPlan,
  loadLists,
  loadOptions,
  loadOrigin,
  renameSavedList,
  saveCart,
  saveDraft,
  saveLastPlan,
  saveLists,
  saveOptions,
  saveOrigin,
  upsertSavedList,
  type SavedList,
  type StoredOrigin,
} from "./storage";
import { CanonicalPage } from "./components/CanonicalPage";
import { CartDrawer, isLineResolved } from "./components/CartDrawer";
import { CatalogPage } from "./components/CatalogPage";
import { CHAINS } from "./components/ChainLogo";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { HomePage } from "./components/HomePage";
import { LazyMapView } from "./components/LazyMap";
import type { ListNotice } from "./components/ListStep";
import { type RouteOptions } from "./components/OriginStep";
import { shoppingDay } from "./format";
import { ProductPage } from "./components/ProductPage";
import { SiteHeader } from "./components/SiteHeader";
import { lazyScreen, whenIdle } from "./lazyScreen";
import { effectiveRequest, exclusions, loadReports, saveReports, type ShelfChange } from "./notFound";
import {
  loadTripDraft, rememberPurchase, saveTripDraft, SHOPPING_TRIP_KEY, type TripDraft,
} from "./shoppingTrip";
import { installPrefetch, savesData } from "./prefetch";
import { syncTripPhotos, type TripPhotoStatus } from "./tripPhotos";
import { readRepeatItems, repeatDraft, withPurchasePreviews } from "./repeatPurchase";
import { swapPreview } from "./productSwap";
import { useOffline } from "./useOffline";
import {
  ACCEPTED_BASKETS_KEY,
  clearAcceptedBaskets,
  completePurchase,
  correctReceipts,
  loadAcceptedBaskets,
  removeAcceptedBasket,
  saveAcceptedBasket,
  type AcceptedBasket,
} from "./savingsHistory";
import { alertSubjects, forgetUsual, loadUsual, rememberPlan, type UsualProduct } from "./usual";

// The home and the catalog travel in the first download; the rest waits for an idle moment.
const ListStep = lazyScreen(() =>
  import("./components/ListStep").then((module) => ({ default: module.ListStep })),
);
const BasketStep = lazyScreen(() =>
  import("./components/BasketStep").then((module) => ({ default: module.BasketStep })),
);
const AgentActions = lazyScreen(() =>
  import("./components/AgentActions").then((module) => ({ default: module.AgentActions })),
);
const PreferencesDialog = lazyScreen(() =>
  import("./components/PreferencesDialog").then((module) => ({
    default: module.PreferencesDialog,
  })),
);
const SavingsHistoryDialog = lazyScreen(() =>
  import("./components/SavingsHistoryDialog").then((module) => ({
    default: module.SavingsHistoryDialog,
  })),
);
const LAZY_SCREENS = [
  ListStep,
  BasketStep,
  AgentActions,
  PreferencesDialog,
  SavingsHistoryDialog,
  LazyMapView,
];

type Overlay = "preferences" | "cart" | "history";

/** Identity of a screen for scroll bookkeeping: catalog URLs keep their filters. */
function routeKey(route: Route): string {
  switch (route.name) {
    case "catalog":
      return catalogHash(route.section, route.view, route.filters, {
        family: route.family,
        nav: route.nav,
        values: route.values,
      });
    case "canonical":
    case "product":
      return `${route.name}/${route.id}`;
    default:
      return route.name;
  }
}

/** The part of the identity that, when it changes, starts the screen at the top. */
function topKey(route: Route): string {
  return route.name === "catalog"
    ? catalogHash(route.section, route.view, route.filters, { family: route.family })
    : routeKey(route);
}

/** Navigates only when the hash differs, so a no-op never adds a history entry. */
function goTo(hash: string): void {
  if (window.location.hash !== hash) navigate(hash);
}

/**
 * Keeps the drawn route (the Leaflet polyline of E4/E5) when a follow-up run returns the same
 * stores without one: the plan did not move, so the line on the map should not disappear.
 */
function runWithKeptRoute(
  run: AgentRunResponse,
  previous: Recommendation | null,
): AgentRunResponse {
  const next = run.recommendation;
  if (!next || !previous) return run;
  if (Array.isArray(next.route) && next.route.length > 0) return run;
  if (!Array.isArray(previous.route) || previous.route.length === 0) return run;
  const sameStores =
    previous.stores.length === next.stores.length &&
    previous.stores.every(
      (store, index) => String(store.store_id) === String(next.stores[index].store_id),
    );
  if (!sameStores) return run;
  return { ...run, recommendation: { ...next, route: previous.route } };
}

/** Derives per-term habit counts from the local browser profile for the agent. */
function deriveHabitsFromProfile(profile: Profile): Record<string, HabitInput> {
  const habits: Record<string, HabitInput> = {};
  const explicitByTerm = new Map<string, { canonicalId: number | null; canonicalName: string }>();

  for (const pref of livePreferences(profile)) {
    if (pref.kind !== "term_choice" || pref.scope_kind !== "term") continue;
    const key = pref.scope_key.trim().toLowerCase();
    if (!key) continue;
    let canonicalId: number | null = null;
    let canonicalName = "";
    if (typeof pref.value === "string") {
      canonicalName = pref.value.trim();
    } else if (pref.value !== null && typeof pref.value === "object") {
      const record = pref.value as Record<string, unknown>;
      if (typeof record.canonical_id === "number") canonicalId = record.canonical_id;
      if (typeof record.canonical_name === "string") canonicalName = record.canonical_name.trim();
      else if (typeof record.name === "string") canonicalName = record.name.trim();
    }
    if (canonicalName) {
      explicitByTerm.set(key, { canonicalId, canonicalName });
    }
  }

  const grouped = new Map<
    string,
    {
      term: string;
      total: number;
      byCanonical: Map<number, { count: number; label: string }>;
    }
  >();

  for (const event of profile.events) {
    if (event.action === "removed" || event.canonical_id === null) continue;
    const key = event.term.trim().toLowerCase();
    if (!key) continue;
    let bucket = grouped.get(key);
    if (!bucket) {
      bucket = { term: event.term.trim(), total: 0, byCanonical: new Map() };
      grouped.set(key, bucket);
    }
    bucket.total += 1;
    const prev = bucket.byCanonical.get(event.canonical_id);
    const label =
      explicitByTerm.get(key)?.canonicalName ??
      (event.brand ? `${event.term.trim()} (${event.brand})` : event.term.trim());
    bucket.byCanonical.set(event.canonical_id, {
      count: (prev?.count ?? 0) + 1,
      label: prev?.label ?? label,
    });
  }

  for (const [key, bucket] of grouped.entries()) {
    let topId: number | null = null;
    let topCount = 0;
    let topLabel = bucket.term;
    for (const [canonicalId, info] of bucket.byCanonical.entries()) {
      if (info.count > topCount) {
        topId = canonicalId;
        topCount = info.count;
        topLabel = info.label;
      }
    }
    if (topId !== null && topCount > 0) {
      habits[key] = {
        term: bucket.term,
        canonical_id: topId,
        canonical_name: topLabel,
        count: topCount,
        total: bucket.total,
      };
    }
  }

  for (const [key, pref] of explicitByTerm.entries()) {
    if (!habits[key] || habits[key].canonical_id !== pref.canonicalId) {
      habits[key] = {
        term: key,
        canonical_id: pref.canonicalId,
        canonical_name: pref.canonicalName,
        count: 1,
        total: 1,
      };
    }
  }

  return habits;
}

/** Extracts active dietary rule keys from the local browser profile. */
function deriveDietaryRulesFromProfile(profile: Profile): string[] {
  const rules: string[] = [];
  for (const pref of livePreferences(profile)) {
    if (pref.kind !== "dietary_rule") continue;
    const rule =
      typeof pref.value === "string" && pref.value.trim()
        ? pref.value.trim()
        : pref.scope_key.trim();
    if (rule && !rules.includes(rule)) rules.push(rule);
  }
  return rules;
}

/**
 * The usual choice the shopper made for a term («yogur»), read from the profile with the same
 * lowercased key. Only the explicit `{category_key, name}` value is used.
 */
function usualChoiceOf(profile: Profile, term: string): UsualChoice | null {
  const key = term.trim().toLowerCase();
  if (!key) return null;
  for (const pref of livePreferences(profile)) {
    if (pref.kind !== "term_choice" || pref.scope_kind !== "term") continue;
    if (pref.scope_key.trim().toLowerCase() !== key) continue;
    if (pref.value === null || typeof pref.value !== "object") continue;
    const record = pref.value as Record<string, unknown>;
    if (typeof record.category_key === "string" && typeof record.name === "string") {
      return { category_key: record.category_key, name: record.name };
    }
  }
  return null;
}

function HealthFooter() {
  const [health, setHealth] = useState<Health | null>(null);
  const [failed, setFailed] = useState(false);
  const offline = useOffline();

  useEffect(() => {
    if (offline) {
      setHealth(null);
      setFailed(false);
      return;
    }
    const controller = new AbortController();
    getHealth(controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) setHealth(value);
      })
      .catch(() => {
        if (!controller.signal.aborted) setFailed(true);
      });
    return () => controller.abort();
  }, [offline]);

  if (offline) return null;
  return (
    <footer className="py-4 text-center text-[0.8125rem] text-[var(--ink-secondary)]" aria-live="polite">
      {failed
        ? "No se puede contactar con el servidor"
        : health
          ? `Servidor: ${health.status === "ok" ? "Funcionando" : "Con problemas"}`
          : "Comprobando…"}
    </footer>
  );
}

export default function App() {
  const route = useRoute();

  // One list for the catalog, the drawer and the list screen (M1). It starts from the saved
  // draft; a cart left by an older session is merged in once (see the effect that clears it).
  const [lines, dispatchList] = useReducer(listReducer, null, () =>
    migrateCartToUnified(loadCart(), loadDraft().draftItems),
  );
  // At most one overlay (cart drawer or preferences dialog) is open; it owns one history entry
  // so the browser Back button closes it instead of leaving the app.
  const [overlay, setOverlay] = useState<Overlay | null>(null);
  const overlayPushedRef = useRef(false);
  const cartOpen = overlay === "cart";
  const [dietaryRules, setDietaryRules] = useState<string[]>([]);
  // Chain codes whose card the shopper holds («Mis tarjetas»); the ref feeds the request built
  // right after a change, before React renders it.
  const [loyaltyCards, setLoyaltyCards] = useState<string[]>([]);
  const loyaltyCardsRef = useRef<string[]>([]);
  // Shopper preferences (decision 0019): the chains to shop in (null = all) and the global
  // "Me da igual la marca" switch. The profile keeps them in the browser between sessions.
  const [chainFilter, setChainFilter] = useState<string[] | null>(null);
  const [anyBrand, setAnyBrand] = useState(false);
  const [store] = useState<ProfileStore>(() => indexedDbProfileStore());
  const profileRef = useRef<Profile>(emptyProfile());
  // Resolves once the saved profile is in `profileRef`; every change waits for it, so a tap
  // made while IndexedDB is still loading neither overwrites nor is overwritten by the load.
  const profileLoaded = useRef<Promise<void>>(Promise.resolve());
  const [catalogSections, setCatalogSections] = useState<CatalogSection[]>([]);
  const [today, setToday] = useState(() => shoppingDay());
  const [catalogSectionsError, setCatalogSectionsError] = useState<string | null>(null);
  const [sectionsLoading, setSectionsLoading] = useState(true);
  const [activeChains, setActiveChains] = useState<ActiveChain[]>([]);
  const [chainsLoading, setChainsLoading] = useState(true);

  const [text, setText] = useState(() => loadDraft().draftText);
  const [listNotice, setListNotice] = useState<ListNotice | null>(null);
  const [degraded, setDegraded] = useState(false);
  const [interpreting, setInterpreting] = useState(false);
  const [interpretError, setInterpretError] = useState<string | null>(null);

  const [lists, setLists] = useState<SavedList[]>(() => loadLists());
  // Baskets the shopper accepted, kept in this browser (FR-30).
  const [acceptedBaskets, setAcceptedBaskets] = useState<AcceptedBasket[]>(() =>
    loadAcceptedBaskets(),
  );
  const [tripDraft, setTripDraft] = useState(() => {
    const saved = loadTripDraft();
    return saved && !acceptedBaskets.some((basket) =>
      basket.recommendation_id === saved.trip.id && basket.completed_at) ? saved : null;
  });
  const [temporaryTrip, setTemporaryTrip] = useState(false);

  const tripPlan = tripDraft?.plan ?? null;
  const [tripPhotos, setTripPhotos] = useState<{ plan: Recommendation; status: TripPhotoStatus } | null>(null);
  useEffect(() => {
    let abort: AbortController | undefined;
    function sync() {
      abort?.abort();
      abort = new AbortController();
      if (!tripPlan) setTripPhotos(null);
      // Only a controlling worker can serve the saved photos during an offline visit.
      if (tripPlan && !navigator.serviceWorker?.controller) return;
      void syncTripPhotos(tripPlan, abort.signal, (status) => {
        if (tripPlan) setTripPhotos({ plan: tripPlan, status });
      });
    }
    sync();
    window.addEventListener("online", sync);
    navigator.serviceWorker?.addEventListener("controllerchange", sync);
    return () => {
      abort?.abort();
      window.removeEventListener("online", sync);
      navigator.serviceWorker?.removeEventListener("controllerchange", sync);
    };
  }, [tripPlan]);

  // One checkout per browser, including a second tab opened on the same device.
  useEffect(() => {
    function syncShopping(event: StorageEvent) {
      if (event.key && event.key !== ACCEPTED_BASKETS_KEY && event.key !== SHOPPING_TRIP_KEY) return;
      const history = loadAcceptedBaskets();
      const saved = loadTripDraft();
      setAcceptedBaskets(history);
      setTripDraft(saved && !history.some((entry) =>
        entry.recommendation_id === saved.trip.id && entry.completed_at) ? saved : null);
      setTemporaryTrip(false);
    }
    window.addEventListener("storage", syncShopping);
    return () => window.removeEventListener("storage", syncShopping);
  }, []);

  function updateTrip(draft: TripDraft | null) {
    setTripDraft(draft);
    setTemporaryTrip(!saveTripDraft(draft));
  }

  // What the plans of this browser buy, to tell when it gets cheaper (FR-43).
  const [usual, setUsual] = useState<UsualProduct[]>(() => loadUsual());

  const [origin, setOrigin] = useState<StoredOrigin | null>(() => loadOrigin());
  const [options, setOptions] = useState<RouteOptions>(() => loadOptions());
  const [originOpen, setOriginOpen] = useState(false);

  const [calculating, setCalculating] = useState(false);
  const [calcError, setCalcError] = useState<string | null>(null);
  // The last plan survives a reload of the tab (F5 on #/cesta).
  function planFromDraft(draft: TripDraft) {
    return {
      recommendation: draft.plan,
      request: draft.request && origin
        ? { ...draft.request, origin: { lat: origin.lat, lon: origin.lon } } : null,
      agentRun: null,
    };
  }
  const [initialPlan] = useState(() => loadLastPlan() ?? (tripDraft ? planFromDraft(tripDraft) : null));
  const [reports, setReports] = useState(loadReports);
  const [recommendation, setRecommendation] = useState<Recommendation | null>(
    initialPlan?.recommendation ?? null,
  );
  const [agentRun, setAgentRun] = useState<AgentRunResponse | null>(initialPlan?.agentRun ?? null);
  const [agentLoading, setAgentLoading] = useState(false);
  const [agentError, setAgentError] = useState<string | null>(null);
  const [withoutAgent, setWithoutAgent] = useState(false);
  const busyRef = useRef(false);
  const lastRecommendationRequestRef = useRef<RecommendationRequest | null>(initialPlan?.request ?? null);
  /** «Ahorro» once the shopper takes the cheaper plan, until a new list or a change of options. */
  const planPriorityRef = useRef<PriorityMode | null>(null);
  const baseRecommendationRef = useRef<Recommendation | null>(initialPlan?.recommendation ?? null);
  const agentAbortRef = useRef<AbortController | null>(null);
  const agentSeqRef = useRef(0);

  useEffect(() => {
    return () => {
      agentAbortRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    getSections(controller.signal)
      .then((response) => {
        if (controller.signal.aborted) return;
        setCatalogSectionsError(null);
        setCatalogSections(response.sections);
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) setCatalogSectionsError(describeError(error));
      })
      .finally(() => {
        if (!controller.signal.aborted) setSectionsLoading(false);
      });
    getChains(controller.signal)
      .then((response) => {
        if (!controller.signal.aborted) setActiveChains(response.chains);
      })
      .catch(() => {
        // The home page falls back to the static chain list.
      })
      .finally(() => {
        if (!controller.signal.aborted) setChainsLoading(false);
      });
    return () => controller.abort();
  }, [today]);

  useEffect(() => {
    if (savesData()) return;
    return whenIdle(() => {
      for (const screen of LAZY_SCREENS) void screen.preload();
    });
  }, []);

  // The prefetch builds the same requests as the pages, «Cerca de mí» included.
  const prefetchContextRef = useRef({ origin, mode: options.mode });
  prefetchContextRef.current = { origin, mode: options.mode };
  useEffect(() => installPrefetch(document, () => prefetchContextRef.current), []);

  // Dialogs load on their first opening and then stay mounted, so closing works as before.
  const [openedDialogs, setOpenedDialogs] = useState({ preferences: false, history: false });
  if ((overlay === "preferences" || overlay === "history") && !openedDialogs[overlay]) {
    setOpenedDialogs({ ...openedDialogs, [overlay]: true });
  }

  // Back button closes the open overlay: popstate without our overlay state means we left it.
  useEffect(() => {
    function onPopState() {
      if (window.history.state?.overlay) return;
      overlayPushedRef.current = false;
      setOverlay(null);
    }
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  // Scroll: a new screen starts at the top; coming back to a catalog URL restores its position.
  const scrollPositionsRef = useRef(new Map<string, number>());
  const lastCatalogHashRef = useRef<string | null>(null);
  const committedKeyRef = useRef<string | null>(null);
  const previousRouteNameRef = useRef<string | null>(null);
  const previousTopKeyRef = useRef<string | null>(null);
  const currentKey = routeKey(route);

  useEffect(() => {
    function onScroll() {
      const live = parseRoute(window.location.hash);
      const key = routeKey(live);
      // Ignore scrolls caused by the screen swap itself (hash already new, effect not yet run).
      if (live.name === "catalog" && key === committedKeyRef.current) {
        scrollPositionsRef.current.set(key, window.scrollY);
      }
    }
    // The browser would move the screen being left before the next one is drawn. It still keeps the
    // position of a reload.
    const keep = () => { window.history.scrollRestoration = "auto"; };
    window.history.scrollRestoration = "manual";
    window.addEventListener("pagehide", keep);
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      window.removeEventListener("pagehide", keep);
      window.removeEventListener("scroll", onScroll);
    };
  }, []);

  // Before the paint: the screen is seen once, already in its place.
  useLayoutEffect(() => {
    const previousName = previousRouteNameRef.current;
    previousRouteNameRef.current = route.name;
    committedKeyRef.current = currentKey;
    if (route.name === "catalog") lastCatalogHashRef.current = currentKey;
    const previousTopKey = previousTopKeyRef.current;
    previousTopKeyRef.current = topKey(route);
    // A new or replaced history entry has no mark, so a marked one is a Back or a Forward.
    const returning = window.history.state?.visited === true;
    window.history.replaceState({ ...window.history.state, visited: true }, "");
    if (previousName === null) return;
    if (previousName === route.name && !returning) {
      // A new search or filter inside the catalog starts at the top of the new results.
      if (route.name === "catalog" && previousTopKey !== topKey(route)) window.scrollTo(0, 0);
      return;
    }
    const savedY = route.name === "catalog" ? scrollPositionsRef.current.get(currentKey) : undefined;
    if (savedY !== undefined) {
      window.scrollTo(0, savedY);
      // A screen still loading was too short to reach the place.
      if (Math.abs(window.scrollY - savedY) > 1) requestAnimationFrame(() => window.scrollTo(0, savedY));
    } else {
      window.scrollTo(0, 0);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentKey]);

  // A reload never loses the list or the text being written (M12). The old cart was merged into
  // the draft on start, so it is emptied to avoid loading its lines twice.
  useEffect(() => {
    saveDraft({ draftText: text, draftItems: toDraftItems(lines) });
  }, [lines, text]);

  useEffect(() => {
    saveCart([]);
  }, []);

  // Load the saved profile once: the padlocks already travel with the cart, this restores
  // the switch and the chains.
  useEffect(() => {
    let cancelled = false;
    profileLoaded.current = store
      .load()
      .then((loaded) => {
        if (cancelled) return;
        profileRef.current = loaded;
        applyPreferences(loaded);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [store]);

  function applyPreferences(profile: Profile) {
    const live = livePreferences(profile);
    const chains = live
      .filter((preference) => preference.kind === "chain_include")
      .map((preference) => preference.scope_key);
    setChainFilter(chains.length === 0 ? null : chains);
    setAnyBrand(
      live.some((preference) => preference.kind === "any_brand" && preference.value === true),
    );
    setDietaryRules(deriveDietaryRulesFromProfile(profile));
    const cards = live
      .filter((preference) => preference.kind === "loyalty_card")
      .map((preference) => preference.scope_key);
    loyaltyCardsRef.current = cards;
    setLoyaltyCards(cards);
  }

  /** Applies a change on top of the loaded profile, saves it and shows its preferences. */
  function commitProfile(change: (profile: Profile) => Profile): Promise<void> {
    return profileLoaded.current.then(() => {
      const next = change(profileRef.current);
      profileRef.current = next;
      applyPreferences(next);
      return store.save(next);
    });
  }

  function handleAnyBrandChange(value: boolean) {
    setAnyBrand(value);
    // The global switch lets every line that is not of shades accept any brand.
    if (value) {
      dispatchList({
        type: "replace",
        lines: lines.map((line) => (line.exactOnly ? line : { ...line, pinBrand: false })),
      });
    }
    const now = new Date();
    const key = { scope_kind: "global", scope_key: "any_brand", kind: "any_brand" } as const;
    commitProfile((profile) =>
      value
        ? setPreference(profile, { ...key, value: true }, now)
        : removePreference(profile, key, now),
    );
  }

  function handleChainFilterChange(chains: string[] | null) {
    setChainFilter(chains);
    const now = new Date();
    commitProfile((current) => {
      let profile = current;
      for (const { code } of CHAINS) {
        const key = { scope_kind: "chain", scope_key: code, kind: "chain_include" } as const;
        profile =
          chains !== null && chains.includes(code)
            ? setPreference(profile, { ...key, value: true }, now)
            : removePreference(profile, key, now);
      }
      return profile;
    });
  }

  /** The single brand control of a line (M2): pins its product or lets any brand do. */
  function handleSetPinBrand(id: string, pinBrand: boolean) {
    const line = lines.find((candidate) => candidate.id === id);
    dispatchList({ type: "setPinBrand", id, pinBrand });
    if (!line || line.exactOnly || line.categoryKey === null) return;

    const now = new Date();
    const key = { scope_kind: "category", scope_key: line.categoryKey, kind: "brand_pin" } as const;
    if (!pinBrand) {
      commitProfile((profile) => removePreference(profile, key, now));
      return;
    }

    commitProfile((profile) =>
      appendEvent(
        setPreference(
          profile,
          { ...key, value: { product_id: line.productId, brand: line.brand } },
          now,
        ),
        {
          id: uuidv7(now.getTime()),
          term: line.categoryName || line.text,
          action: "pinned",
          canonical_id: null,
          product_id: line.productId,
          brand: line.brand,
          chain: null,
          date: now.toISOString(),
        },
      ),
    );
  }

  /**
   * Narrows a generic line to one of its options, or back to «Cualquiera», and remembers the
   * shopper's usual choice for the term. Choosing «Cualquiera» forgets it.
   */
  function handleChooseGeneric(id: string, option: InterpretOption | null) {
    const line = lines.find((candidate) => candidate.id === id);
    if (!line || !line.generic) return;

    dispatchList({
      type: "update",
      id,
      patch: option === null ? chooseAny(line) : chooseGenericOption(line, option),
    });

    const term = line.text.trim().toLowerCase();
    if (!term) return;
    const now = new Date();
    const key = { scope_kind: "term", scope_key: term, kind: "term_choice" } as const;
    if (option === null) {
      void commitProfile((profile) => removePreference(profile, key, now));
      return;
    }
    void commitProfile((profile) =>
      setPreference(
        profile,
        { ...key, value: { category_key: option.category_key, name: option.name } },
        now,
      ),
    );
  }

  function handleToggleDietaryRule(rule: string) {
    const now = new Date();
    const key = { scope_kind: "global", scope_key: rule, kind: "dietary_rule" } as const;
    const active = dietaryRules.includes(rule);
    void commitProfile((profile) =>
      active
        ? removePreference(profile, key, now)
        : setPreference(profile, { ...key, value: rule }, now),
    );
  }

  function handleToggleLoyaltyCard(code: string): Promise<void> {
    const now = new Date();
    const key = { scope_kind: "chain", scope_key: code, kind: "loyalty_card" } as const;
    const active = loyaltyCardsRef.current.includes(code);
    return commitProfile((profile) =>
      active
        ? removePreference(profile, key, now)
        : setPreference(profile, { ...key, value: true }, now),
    );
  }

  /** «Tengo Club Dia» under a plan: marks the card and asks for the plan again with it. */
  async function handleUseCard(code: string) {
    if (busyRef.current || !origin || loyaltyCardsRef.current.includes(code)) return;
    await handleToggleLoyaltyCard(code);
    await executeRecommendation(lines, origin, options, degraded);
  }

  function openOverlay(kind: Overlay) {
    if (!overlayPushedRef.current) {
      window.history.pushState({ overlay: kind }, "");
      overlayPushedRef.current = true;
    }
    setOverlay(kind);
  }

  /** Closes through history.back() so the pushed entry is consumed (popstate then clears it). */
  function closeOverlay() {
    if (overlayPushedRef.current) {
      overlayPushedRef.current = false;
      window.history.back();
    } else {
      setOverlay(null);
    }
  }

  /** Closes the overlay because the app navigates anyway: no history.back(). */
  function dismissOverlayForNavigation() {
    overlayPushedRef.current = false;
    setOverlay(null);
  }

  function handleExportProfile() {
    const blob = new Blob([exportProfile(profileRef.current)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = "smart-basket-preferencias.json";
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }

  function handleImportProfile(json: string): Promise<void> {
    return commitProfile((profile) => importProfile(json, profile));
  }

  function handleOriginChange(next: StoredOrigin) {
    setOrigin(next);
    saveOrigin(next);
    setCalcError(null);
  }

  function handleOptionsChange(patch: Partial<RouteOptions>) {
    planPriorityRef.current = null;
    setOptions((current) => {
      const updated = { ...current, ...patch };
      saveOptions(updated);
      return updated;
    });
    setCalcError(null);
  }

  function handleRemoveLine(id: string) {
    dispatchList({ type: "remove", id });
  }

  function handleSetLineQuantity(id: string, quantity: string) {
    dispatchList({ type: "setQuantity", id, quantity });
  }

  function handleUpdateLine(id: string, patch: Partial<Omit<UnifiedLine, "id">>) {
    dispatchList({ type: "update", id, patch });
  }

  function persistLists(next: SavedList[]) {
    setLists(next);
    saveLists(next);
  }

  function handleSaveList(name: string) {
    persistLists(upsertSavedList(lists, createSavedList(name, text, toDraftItems(lines))));
  }

  function handleRenameList(id: string, name: string) {
    persistLists(renameSavedList(lists, id, name));
  }

  function handleDeleteList(id: string) {
    persistLists(deleteSavedList(lists, id));
  }

  function handleLoadList(id: string) {
    const list = lists.find((candidate) => candidate.id === id);
    if (!list) return;
    openList(list);
  }

  function handleRepeatPurchase(basket: AcceptedBasket) {
    if (busyRef.current || tripDraft || !basket.completed_at || !basket.repeat_items) return;
    clearPlan();
    openList({ text: "", items: repeatDraft(basket.repeat_items, basket.recommendation_id) });
  }

  function openList(list: Pick<SavedList, "text" | "items">) {
    dispatchList({ type: "replace", lines: migrateCartToUnified([], list.items) });
    setText(list.text);
    setDegraded(false);
    setInterpretError(null);
    setCalcError(null);
    setListNotice(null);
    dismissOverlayForNavigation();
    goTo(LIST_HASH);
  }

  /** Asks the list screen to scroll to what is missing before a plan can be calculated. */
  function raiseNotice(kind: ListNotice["kind"]) {
    setListNotice((previous) => ({ kind, tick: (previous?.tick ?? 0) + 1 }));
  }

  function cancelAgentRun() {
    agentSeqRef.current += 1;
    agentAbortRef.current?.abort();
    agentAbortRef.current = null;
    setAgentRun(null);
    setAgentLoading(false);
    setAgentError(null);
  }

  async function runAgentForPlan(
    requestPayload: RecommendationRequest,
    baseResult: Recommendation,
    useDefaultPolicy: boolean,
  ) {
    const seq = agentSeqRef.current + 1;
    agentSeqRef.current = seq;
    agentAbortRef.current?.abort();
    const controller = new AbortController();
    agentAbortRef.current = controller;
    setAgentLoading(true);
    try {
      await profileLoaded.current.catch(() => undefined);
      if (controller.signal.aborted || seq !== agentSeqRef.current) return;
      if (!isCurrentDay(requestPayload.shopping_date)) return;

      const habits = deriveHabitsFromProfile(profileRef.current);
      const dietaryRules = deriveDietaryRulesFromProfile(profileRef.current);
      const body: AgentRunRequest = {
        request: requestPayload,
        recommendation_id:
          baseResult.id !== null && baseResult.id !== undefined ? String(baseResult.id) : null,
        ...(Object.keys(habits).length > 0 ? { habits } : {}),
        ...(dietaryRules.length > 0 ? { dietary_rules: dietaryRules } : {}),
        ...(useDefaultPolicy ? { policy: "default" } : {}),
      };
      const run = await startAgentRun(body, controller.signal);
      if (controller.signal.aborted || seq !== agentSeqRef.current) return;
      setAgentRun(run);
      saveLastPlan({ request: requestPayload, recommendation: run.recommendation ?? baseResult, agentRun: run });
    } catch {
      // Fail gracefully: never break the basket if the agent endpoint is unavailable.
    } finally {
      if (seq === agentSeqRef.current) {
        setAgentLoading(false);
      }
    }
  }

  function buildRequest(
    targetLines: UnifiedLine[],
    targetOrigin: StoredOrigin,
    targetOptions: RouteOptions,
    isDegraded: boolean,
  ): RecommendationRequest {
    return {
      items: toDraftItems(targetLines).map(toRequestItem),
      origin: { lat: targetOrigin.lat, lon: targetOrigin.lon },
      mode: targetOptions.mode,
      shopping_date: shoppingDay(),
      max_stores: targetOptions.maxStores,
      priority_mode: planPriorityRef.current ?? targetOptions.priority,
      return_to_origin: targetOptions.returnToOrigin,
      degraded: isDegraded,
      chains: chainFilter,
      ...(reports.length > 0 ? { excluded_products: exclusions(reports) } : {}),
      ...(dietaryRules.length > 0 ? { dietary_rules: dietaryRules } : {}),
      ...(loyaltyCardsRef.current.length > 0 ? { loyalty_chains: loyaltyCardsRef.current } : {}),
    };
  }

  async function executeRecommendation(
    targetLines: UnifiedLine[],
    targetOrigin: StoredOrigin,
    targetOptions: RouteOptions,
    isDegraded: boolean = degraded,
  ) {
    if (conflictingOffers(targetLines).size) {
      setCalcError("Hay varias líneas para una oferta con variedad. Revisa la cantidad y conserva una sola línea por oferta.");
      return;
    }
    await submitRecommendation(targetLines, buildRequest(targetLines, targetOrigin, targetOptions, isDegraded));
  }

  async function submitRecommendation(
    targetLines: UnifiedLine[],
    requestPayload: RecommendationRequest,
    swap?: { required: number[]; replaceDraft: boolean },
  ) {
    busyRef.current = true;
    setCalculating(true);
    setCalcError(null);
    if (!swap) cancelAgentRun();
    try {
      const result = await requestRecommendation(swap
        ? { ...requestPayload, required_line_ids: swap.required }
        : requestPayload);
      if (swap) {
        // An older API can return an incomplete plan instead of rejecting the change.
        const covered = new Set(result.stores.flatMap((s) => s.lines.map((l) => l.line_id)));
        if (swap.required.some((id) => !covered.has(id))) {
          setCalcError("Con este cambio faltaría algún producto. Se conserva tu plan anterior.");
          return;
        }
        cancelAgentRun();
        if (swap.replaceDraft) dispatchList({ type: "replace", lines: targetLines });
      }
      lastRecommendationRequestRef.current = requestPayload;
      baseRecommendationRef.current = result;
      setRecommendation(result);
      saveLastPlan({ request: requestPayload, recommendation: result, agentRun: null });
      dismissOverlayForNavigation();
      goTo(BASKET_HASH);
      void runAgentForPlan(requestPayload, result, withoutAgent);
    } catch (error) {
      if (!swap && isChoiceRequired(error)) {
        const { line_id: lineId, code, message } = error.detail;
        const marked = targetLines.map((line, index) => {
          if (index !== lineId) return line;
          if (code === "EXACT_ONLY") {
            return { ...line, productId: null, exactOnly: true };
          }
          // A server that does not take «any» falls back to the old vague line.
          return {
            ...line,
            categoryKey: null,
            productId: null,
            options: [],
            generic: false,
            genericKey: null,
            usual: false,
          };
        });
        dispatchList({ type: "replace", lines: marked });
        setCalcError(message);
        raiseNotice("unresolved");
        dismissOverlayForNavigation();
        goTo(LIST_HASH);
      } else {
        setCalcError(describeError(error));
      }
    } finally {
      busyRef.current = false;
      setCalculating(false);
    }
  }

  async function recalculateWithLines(nextLines: UnifiedLine[], isDegraded: boolean = degraded) {
    if (busyRef.current || !origin) return;
    dispatchList({ type: "replace", lines: nextLines });
    await executeRecommendation(nextLines, origin, options, isDegraded);
  }

  /**
   * Interprets the free text and adds its lines to the list. Resolves to the list as it is
   * afterwards, or null when the text could not be interpreted.
   */
  async function addTextToList(): Promise<{ lines: UnifiedLine[]; degraded: boolean } | null> {
    const trimmed = text.trim();
    if (trimmed === "") return { lines, degraded };
    busyRef.current = true;
    setInterpreting(true);
    try {
      const response = await interpretText(trimmed);
      await profileLoaded.current.catch(() => undefined);
      // A generic line starts on the shopper's usual choice for that term, when there is one.
      const items = response.items.map((item) => {
        const draft = draftFromInterpreted(item);
        return draft.generic
          ? applyUsualChoice(draft, usualChoiceOf(profileRef.current, draft.text))
          : draft;
      });
      const added = migrateCartToUnified([], items);
      const next = added.reduce(
        (current, line) => listReducer(current, { type: "add", line }),
        lines,
      );
      dispatchList({ type: "replace", lines: next });
      setText("");
      setDegraded(response.degraded);
      return { lines: next, degraded: response.degraded };
    } catch (error) {
      setInterpretError(describeError(error));
      return null;
    } finally {
      busyRef.current = false;
      setInterpreting(false);
    }
  }

  async function handleAddText() {
    if (busyRef.current || text.trim() === "") return;
    setCalcError(null);
    setInterpretError(null);
    const result = await addTextToList();
    if (result && !result.lines.every(isLineResolved)) raiseNotice("unresolved");
  }

  async function handleCalculate() {
    if (busyRef.current) return;
    setCalcError(null);
    setInterpretError(null);

    const result = await addTextToList();
    if (!result || result.lines.length === 0) return;

    // Lines still vague or unknown: say so and take the user to the first one (A5).
    if (!result.lines.every(isLineResolved)) {
      raiseNotice("unresolved");
      return;
    }
    if (!origin) {
      setOriginOpen(true);
      raiseNotice("origin");
      return;
    }
    await recalculateWithLines(result.lines, result.degraded);
  }

  function clearPlan() {
    cancelAgentRun();
    lastRecommendationRequestRef.current = null;
    planPriorityRef.current = null;
    baseRecommendationRef.current = null;
    setRecommendation(null);
    clearLastPlan();
  }

  function handleNewList() {
    clearPlan();
    setText("");
    dispatchList({ type: "clear" });
    setDegraded(false);
    setInterpretError(null);
    setCalcError(null);
    setListNotice(null);
    goTo(LIST_HASH);
  }

  function handleSearch(query: string) {
    dismissOverlayForNavigation();
    navigate(catalogHash(null, "product", { q: query }));
  }

  /** CatalogPage clears the query through here; the URL stays the source of truth. */
  function handleCatalogQueryChange(query: string) {
    if (route.name === "catalog") {
      replaceHash(
        catalogHash(route.section, route.view, { ...route.filters, q: query }, {
          family: route.family,
          nav: route.nav,
          values: route.values,
        }),
      );
    }
  }

  /** A catalog line (specific or generic) in the shape of the unified list. */
  function addCatalogLine(cartLine: CartLine) {
    dispatchList({ type: "add", line: migrateCartToUnified([cartLine])[0] });
  }

  // With «Me da igual la marca» active, a product added from the catalog is not pinned.
  function handleAddSpecific(product: Product) {
    addCatalogLine(specificLine(product, anyBrand));
  }

  function handleAddCanonical(card: CanonicalCard) {
    addCatalogLine(canonicalLine(card));
  }

  function handleAddGeneric(product: Product) {
    const line = genericLine(product);
    if (line) addCatalogLine(line);
  }

  /** «Calcular plan» of the drawer: straight away when it can, otherwise to the list screen. */
  function handleCalculateFromDrawer() {
    if (lines.length === 0) return;
    dismissOverlayForNavigation();
    if (!lines.every(isLineResolved)) {
      raiseNotice("unresolved");
      goTo(LIST_HASH);
      return;
    }
    if (!origin) {
      setOriginOpen(true);
      raiseNotice("origin");
      goTo(LIST_HASH);
      return;
    }
    goTo(LIST_HASH);
    void recalculateWithLines(lines, false);
  }

  function handleEditList() {
    dismissOverlayForNavigation();
    goTo(LIST_HASH);
  }

  function applyShelfChange(change: ShelfChange, result: Recommendation) {
    cancelAgentRun();
    setReports(change.reports);
    setCalcError(saveReports(change.reports) ? null : "No se pudo guardar el cambio en este navegador. Solo se conserva hasta que recargues la página.");
    // The route constraint only applies to this substitution, not future requests in chat.
    const { replacement: _replacement, ...request } = change.request;
    lastRecommendationRequestRef.current = request;
    baseRecommendationRef.current = result;
    setRecommendation(result);
    saveLastPlan({ request, recommendation: result, agentRun: null });
  }

  function resumeTrip() {
    if (!tripDraft) return;
    cancelAgentRun();
    const restored = planFromDraft(tripDraft);
    lastRecommendationRequestRef.current = restored.request;
    baseRecommendationRef.current = restored.recommendation;
    setRecommendation(restored.recommendation);
    setCalcError(null);
    saveLastPlan(restored);
    updateTrip({ ...tripDraft, trip: { ...tripDraft.trip, active: true } });
    goTo(BASKET_HASH);
  }

  async function handleChangeProduct(lineId: number, product: Product, packs: number) {
    if (busyRef.current) return;
    const request = currentRequest();
    const planLine = displayedRecommendation?.stores.flatMap((s) => s.lines)
      .find((line) => line.line_id === lineId);
    const stale = "El plan ha cambiado. Vuelve a calcularlo desde la lista.";
    if (!request || !planLine || !displayedRecommendation) return setCalcError(stale);
    // Chat edits compact line positions. Use the same items and constraints as the plan
    // on screen, even after a reload or a change that removed an earlier line.
    let active: RecommendationRequest;
    try {
      active = effectiveRequest(request, activeChains.map((chain) => chain.code), agentRun);
    } catch (error) {
      return setCalcError(describeError(error));
    }
    const items = readRepeatItems(active.items, active.items.length);
    const item = items?.[lineId];
    if (!items || !item) return setCalcError(stale);
    if (items.some((entry) => entry.product_id === product.id && entry.variety_key)) {
      return setCalcError("Esta oferta ya tiene una variedad elegida. Cámbiala en la ficha del producto.");
    }
    const preview = swapPreview(item, planLine.packs, product, planLine);
    if (preview.blocked || preview.packs !== packs) return setCalcError(preview.blocked ?? stale);
    // Keep pictures and local choices on untouched lines. A newer draft may have
    // diverged from this session's saved plan and must not be overwritten.
    const saved = readRepeatItems(request.items, request.items.length);
    const current = readRepeatItems(toDraftItems(lines).map(toRequestItem), lines.length);
    const replaceDraft = !lines.length || (saved !== undefined && current !== undefined &&
      JSON.stringify(saved) === JSON.stringify(current));
    const next = migrateCartToUnified([], repeatDraft(items)).map((restored, index) => {
      const source = agentRun?.plan_items?.[index]?.index ?? index;
      return current?.[source] && JSON.stringify(current[source]) === JSON.stringify(items[index])
        ? lines[source] : restored;
    });
    next[lineId] = withProduct(next[lineId], product, packs);
    const selected = toRequestItem(toDraftItems([next[lineId]])[0]);
    const { replacement: _replacement, expected_plan: _expected, ...base } = active;
    await submitRecommendation(next, {
      ...base,
      items: active.items.map((entry, index) => index === lineId ? selected : entry),
    }, {
      required: displayedRecommendation.stores.flatMap((s) => s.lines.map((l) => l.line_id)),
      replaceDraft,
    });
  }

  /**
   * Takes the cheaper plan the recommendation offers: the same list asked again with the «ahorro»
   * priority, which gives that plan. Later changes to this list keep it, so they do not undo the
   * choice; a new list or a change of options goes back to the saved priority.
   */
  async function handleUseCheaper() {
    if (!recommendation?.cheaper || busyRef.current || !origin) return;
    planPriorityRef.current = "savings";
    await executeRecommendation(lines, origin, options, degraded);
  }

  async function handleApplyAnyBrand() {
    await recalculateWithLines(
      lines.map((line) =>
        line.productId !== null && !line.exactOnly ? { ...line, pinBrand: false } : line,
      ),
    );
  }

  /** Catch midnight before the next timer tick, without changing a trip's recorded prices. */
  function isCurrentDay(value?: string | null) {
    const day = shoppingDay();
    if (value && value !== day) setToday(day);
    return !value || value === day;
  }

  /** The request of the plan on screen; after a reload it is rebuilt from the list. */
  function currentRequest(): RecommendationRequest | null {
    if (!isCurrentDay(planDay)) return null;
    if (lastRecommendationRequestRef.current) {
      return { ...lastRecommendationRequestRef.current, shopping_date: shoppingDay() };
    }
    if (!origin || lines.length === 0) return null;
    return buildRequest(lines, origin, options, degraded);
  }

  function handleToggleWithoutAgent(next: boolean) {
    setWithoutAgent(next);
    setAgentError(null);
    const requestPayload = currentRequest();
    if (requestPayload && baseRecommendationRef.current) {
      void runAgentForPlan(requestPayload, baseRecommendationRef.current, next);
    }
  }

  /** Sends the shopper's reply to the agent's pending question and shows the updated run. */
  async function handleAnswerAgentQuestion(answer: AgentAnswerRequest) {
    if (!agentRun || !isCurrentDay(planDay)) return;
    const runId = agentRun.run_id;

    const seq = agentSeqRef.current + 1;
    agentSeqRef.current = seq;
    agentAbortRef.current?.abort();
    const controller = new AbortController();
    agentAbortRef.current = controller;
    setAgentLoading(true);
    setAgentError(null);
    try {
      const run = await answerAgentRun(runId, answer, controller.signal);
      if (controller.signal.aborted || seq !== agentSeqRef.current) return;
      const merged = runWithKeptRoute(run, agentRun?.recommendation ?? recommendation);
      setAgentRun(merged);
      if (merged.recommendation) setRecommendation(merged.recommendation);
      persistPlan(merged);
    } catch (error) {
      if (!controller.signal.aborted && seq === agentSeqRef.current) {
        setAgentError(describeError(error));
      }
    } finally {
      if (seq === agentSeqRef.current) {
        setAgentLoading(false);
      }
    }
  }

  /** Keeps the plan the agent produced, so a reload of the tab shows it again. */
  function persistPlan(run: AgentRunResponse) {
    const plan = run.recommendation ?? baseRecommendationRef.current;
    if (plan) saveLastPlan({ request: lastRecommendationRequestRef.current, recommendation: plan, agentRun: run });
  }

  /**
   * Asks the agent for a change in plain language («¿y si voy en coche?», «sin Lidl»…).
   * A live run receives the message first, so every change so far stays accumulated (C2-B);
   * only when there is no run, or the backend no longer knows it (404), does a new one start
   * from the base plan with `previous_run_id`. Resolves to true when the agent accepted the
   * request, so the form clears its input.
   */
  async function handleRequestAgentChange(message: string): Promise<boolean> {
    const trimmed = message.trim();
    const requestPayload = currentRequest();
    const baseResult = baseRecommendationRef.current;
    if (trimmed === "" || agentLoading || !requestPayload || !baseResult) return false;

    const seq = agentSeqRef.current + 1;
    agentSeqRef.current = seq;
    agentAbortRef.current?.abort();
    const controller = new AbortController();
    agentAbortRef.current = controller;
    setAgentLoading(true);
    setAgentError(null);
    try {
      await profileLoaded.current.catch(() => undefined);
      if (controller.signal.aborted || seq !== agentSeqRef.current) return false;
      if (!isCurrentDay(requestPayload.shopping_date)) return false;

      let run: AgentRunResponse | null = null;
      if (agentRun?.run_id && origin) {
        try {
          run = await sendAgentMessage(agentRun.run_id, trimmed, origin, controller.signal);
        } catch (error) {
          // An old run (e.g. after a backend restart) is gone: start a clean one.
          if (!(error instanceof ApiError) || error.status !== 404) throw error;
        }
      }
      if (run === null) {
        const habits = deriveHabitsFromProfile(profileRef.current);
        const dietaryRules = deriveDietaryRulesFromProfile(profileRef.current);
        const body: AgentRunRequest = {
          request: requestPayload,
          recommendation_id:
            baseResult.id !== null && baseResult.id !== undefined ? String(baseResult.id) : null,
          shopper_message: trimmed,
          previous_run_id: agentRun?.run_id ?? null,
          ...(Object.keys(habits).length > 0 ? { habits } : {}),
          ...(dietaryRules.length > 0 ? { dietary_rules: dietaryRules } : {}),
          ...(withoutAgent ? { policy: "default" } : {}),
        };
        run = await startAgentRun(body, controller.signal);
      }
      if (controller.signal.aborted || seq !== agentSeqRef.current) return false;
      const merged = runWithKeptRoute(run, agentRun?.recommendation ?? recommendation);
      setAgentRun(merged);
      if (merged.recommendation) setRecommendation(merged.recommendation);
      persistPlan(merged);
      return true;
    } catch (error) {
      if (!controller.signal.aborted && seq === agentSeqRef.current) {
        setAgentError(describeError(error));
      }
      return false;
    } finally {
      if (seq === agentSeqRef.current) {
        setAgentLoading(false);
      }
    }
  }

  // A tab may stay open past midnight. Never send yesterday's plan back to the chat.
  useEffect(() => {
    const refresh = () => setToday(shoppingDay());
    const timer = window.setInterval(refresh, 60_000);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, []);
  const plan = agentRun?.recommendation ?? recommendation;
  const planDay = plan?.shopping_date ?? lastRecommendationRequestRef.current?.shopping_date;
  // Older sessions can also contain a plan calculated for a future date.
  const expired = planDay && planDay !== today;
  const inProgress = plan && tripDraft?.trip.id === String(plan.id);
  // A shopper who crossed midnight can still finish entering yesterday's receipts.
  const displayedRecommendation = expired && !inProgress ? null : plan;

  useEffect(() => {
    if (displayedRecommendation && !expired) setUsual(rememberPlan(displayedRecommendation));
  }, [displayedRecommendation, expired]);

  const savedBasket = plan
    ? acceptedBaskets.find((basket) => basket.recommendation_id === String(plan.id))
    : undefined;

  function handleCompletePurchase(receipts: Record<string, number>, remember: boolean, purchase: Recommendation) {
    if (!displayedRecommendation) return;
    const items = tripDraft?.trip.id === String(purchase.id) ? tripDraft.request?.items : undefined;
    const next = completePurchase(purchase, receipts, undefined, items);
    setCalcError(null);
    setAcceptedBaskets(next);
    if (remember) {
      const date = next[0].completed_at!;
      void commitProfile((profile) => rememberPurchase(profile, purchase, date))
        .catch(() => setCalcError("La compra se guardó, pero no se pudieron guardar tus elecciones."));
    }
  }

  function handleSaveBasket() {
    if (!displayedRecommendation) return;
    try {
      setAcceptedBaskets(saveAcceptedBasket(displayedRecommendation));
      setCalcError(null);
    } catch {
      setCalcError("No se pudo guardar el plan. Revisa el almacenamiento del navegador.");
    }
  }

  function handleRemoveAcceptedBasket(recommendationId: string) {
    setAcceptedBaskets(removeAcceptedBasket(recommendationId));
    forgetPurchaseChoices(recommendationId);
  }

  function forgetPurchaseChoices(id?: string) {
    const prefix = id ? `purchase/${id}/` : "purchase/";
    void commitProfile((profile) => ({
      ...profile,
      events: profile.events.filter((event) => !event.id.startsWith(prefix)),
    })).catch(() => setCalcError("No se pudieron eliminar las elecciones del perfil local."));
  }

  function handleClearAcceptedBaskets() {
    setAcceptedBaskets(clearAcceptedBaskets());
    setUsual(forgetUsual());
    forgetPurchaseChoices();
  }

  // On the catalog the URL owns the query; on Home and other routes the search bar resets cleanly.
  const headerQuery = route.name === "catalog" ? route.filters.q : "";

  const displayLines = withPurchasePreviews(lines, acceptedBaskets);
  const flow = (
    <main className="mx-auto grid min-w-0 max-w-xl gap-4 px-4 pt-4 pb-12 text-[var(--ink-primary)]">
      {route.name === "list" && (
        <ListStep
          lines={displayLines}
          anyBrand={anyBrand}
          onAnyBrandChange={handleAnyBrandChange}
          onRemoveLine={handleRemoveLine}
          onUpdateLine={handleUpdateLine}
          onSetPinBrand={handleSetPinBrand}
          onChooseGeneric={handleChooseGeneric}
          onChooseInCatalog={handleSearch}
          text={text}
          onTextChange={setText}
          onAddText={handleAddText}
          onCalculate={handleCalculate}
          calculating={calculating}
          interpreting={interpreting}
          interpretError={interpretError}
          calcError={calcError}
          degraded={degraded}
          notice={listNotice}
          lists={lists}
          onSaveList={handleSaveList}
          onLoadList={handleLoadList}
          onRenameList={handleRenameList}
          onDeleteList={handleDeleteList}
          origin={origin}
          onOriginChange={handleOriginChange}
          options={options}
          onOptionsChange={handleOptionsChange}
          originOpen={originOpen}
          onToggleOriginOpen={() => setOriginOpen((prev) => !prev)}
        />
      )}

      {route.name === "basket" && !displayedRecommendation && (
        <section className="grid gap-3 py-8">
          {savedBasket?.completed_at && (
            <div className="flex flex-wrap items-center gap-3">
              <p role="status">Compra finalizada. Tus tickets están en el historial.</p>
              <button type="button" className="min-h-11 font-semibold underline"
                onClick={() => openOverlay("history")}>Ver historial</button>
            </div>
          )}
          <p className="text-[0.9375rem] text-[var(--ink-primary)]">
            {expired
              ? "Vuelve a tu lista para calcular el plan con los precios de hoy."
              : "Aún no has calculado un plan de compra. Ve a tu lista para calcularlo."}
          </p>
          <div>
            <a
              href={LIST_HASH}
              className="inline-flex min-h-11 items-center rounded-xl bg-[var(--accent-primary)] px-4 text-[0.9375rem] font-bold text-[var(--accent-on-primary)] transition-colors hover:bg-[var(--accent-primary-hover)]"
            >
              Ir a tu lista
            </a>
          </div>
        </section>
      )}

      {route.name === "basket" && displayedRecommendation && (
        <BasketStep
          recommendation={displayedRecommendation}
          previousLines={displayLines}
          origin={origin}
          calculating={calculating}
          calcError={calcError}
          agentRun={agentRun}
          agentLoading={agentLoading}
          withoutAgent={withoutAgent}
          onToggleWithoutAgent={handleToggleWithoutAgent}
          onApplyAlternative={(message) => {
            void handleRequestAgentChange(message);
          }}
          agentSlot={
            <AgentActions
              agentRun={agentRun}
              loading={agentLoading}
              withoutAgent={withoutAgent}
              error={agentError}
              onAnswerQuestion={handleAnswerAgentQuestion}
              onRequestChange={handleRequestAgentChange}
            />
          }
          basketSaved={savedBasket !== undefined}
          paidTotal={savedBasket?.paid_total}
          paidItems={savedBasket?.items_count}
          onComplete={handleCompletePurchase}
          draft={tripDraft}
          temporary={temporaryTrip}
          tripPhotos={tripPhotos?.plan === tripPlan ? tripPhotos.status : undefined}
          onTripChange={updateTrip}
          onResumeTrip={resumeTrip}
          expired={Boolean(expired)}
          onBackToHistory={() => openOverlay("history")}
          onSaveBasket={handleSaveBasket}
          onBack={() => goTo(LIST_HASH)}
          onNewList={handleNewList}
          onApplyAnyBrand={handleApplyAnyBrand}
          onUseCheaper={() => {
            void handleUseCheaper();
          }}
          onUseCard={(code) => {
            void handleUseCard(code);
          }}
          onChangeProduct={handleChangeProduct}
          appliedDietaryRules={lastRecommendationRequestRef.current?.dietary_rules}
          shelf={!expired && lastRecommendationRequestRef.current ? {
            reports,
            request: {
              ...lastRecommendationRequestRef.current,
              shopping_date: today,
              dietary_rules: dietaryRules,
            },
            activeChains: activeChains.map((chain) => chain.code),
            apply: applyShelfChange,
          } : undefined}
        />
      )}

      <HealthFooter />
    </main>
  );

  return (
    <>
      <SiteHeader
        cartCount={unifiedLineCount(lines)}
        query={headerQuery}
        onSearch={handleSearch}
        onOpenCart={() => openOverlay("cart")}
        onOpenPreferences={() => openOverlay("preferences")}
        onOpenHistory={() => openOverlay("history")}
        savedBasketsCount={acceptedBaskets.length}
      />

      <div className="min-h-screen bg-[var(--surface-canvas)] text-[var(--ink-primary)]">
        <ErrorBoundary key={route.name}>
          {route.name === "home" && (
            <HomePage
              key={today}
              onResume={tripDraft ? resumeTrip : undefined}
              sections={catalogSections}
              sectionsError={catalogSectionsError}
              sectionsLoading={sectionsLoading}
              chains={activeChains}
              chainsLoading={chainsLoading}
              alertSubjects={alertSubjects(usual, lines)}
              alertChains={chainFilter}
              onSearch={handleSearch}
              onWriteList={() => undefined}
            />
          )}

          {route.name === "catalog" && (
            <CatalogPage
              key={today}
              section={route.section}
              family={route.family}
              nav={route.nav}
              values={route.values}
              view={route.view}
              filters={route.filters}
              sections={catalogSections}
              sectionsError={catalogSectionsError}
              query={headerQuery}
              activeChains={activeChains}
              origin={origin}
              mode={options.mode}
              lines={lines}
              onQueryChange={handleCatalogQueryChange}
              onAdd={handleAddSpecific}
              onAddCanonical={handleAddCanonical}
              onAddView={addCatalogLine}
              onUpdateLineQuantity={handleSetLineQuantity}
              onRemoveLine={handleRemoveLine}
            />
          )}

          {route.name === "canonical" && (
            <CanonicalPage
              key={today}
              id={route.id}
              backHref={lastCatalogHashRef.current ?? CATALOG_HASH}
              lines={lines}
              onAddGeneric={handleAddCanonical}
              onAddSpecific={handleAddSpecific}
              onUpdateLineQuantity={handleSetLineQuantity}
              onRemoveLine={handleRemoveLine}
            />
          )}

          {route.name === "product" && (
            <ProductPage
              key={today}
              id={route.id}
              backHref={lastCatalogHashRef.current ?? CATALOG_HASH}
              lines={lines}
              onAddSpecific={handleAddSpecific}
              onAddGeneric={handleAddGeneric}
              onChooseVariety={(product, choice, replaceId) => {
                const line = varietyLine(product, choice);
                dispatchList(replaceId
                  ? { type: "changeVariety", id: replaceId, line }
                  : { type: "add", line });
              }}
              onUpdateLineQuantity={handleSetLineQuantity}
              onRemoveLine={handleRemoveLine}
            />
          )}

          {(route.name === "list" || route.name === "basket") && (
            <Suspense fallback={null}>{flow}</Suspense>
          )}
        </ErrorBoundary>
      </div>

      <Suspense fallback={null}>
        {openedDialogs.preferences && (
          <PreferencesDialog
            open={overlay === "preferences"}
            onClose={closeOverlay}
            dietaryRules={dietaryRules}
            onToggleDietaryRule={handleToggleDietaryRule}
            cardChains={activeChains.filter((chain) => chain.loyalty_program)}
            loyaltyCards={loyaltyCards}
            onToggleLoyaltyCard={(code) => {
              void handleToggleLoyaltyCard(code);
            }}
            onExportProfile={handleExportProfile}
            onImportProfile={handleImportProfile}
          />
        )}
      </Suspense>

      <Suspense fallback={null}>
        {openedDialogs.history && (
          <SavingsHistoryDialog
            open={overlay === "history"}
            onClose={closeOverlay}
            baskets={acceptedBaskets}
            onRepeat={handleRepeatPurchase}
            hasDraft={lines.length > 0 || text.trim() !== ""}
            hasTrip={tripDraft !== null}
            busy={calculating || interpreting}
            onCorrectReceipts={(basket, cents) => setAcceptedBaskets(correctReceipts(basket, cents))}
            onRemove={handleRemoveAcceptedBasket}
            onClear={handleClearAcceptedBaskets}
          />
        )}
      </Suspense>

      <CartDrawer
        open={cartOpen}
        lines={displayLines}
        anyBrand={anyBrand}
        chainFilter={chainFilter}
        onClose={closeOverlay}
        onQuantityChange={(id, quantity) => dispatchList({ type: "setQuantity", id, quantity })}
        onSetPinBrand={handleSetPinBrand}
        onAnyBrandChange={handleAnyBrandChange}
        onChainFilterChange={handleChainFilterChange}
        onRemove={handleRemoveLine}
        lists={lists}
        onSaveList={handleSaveList}
        onLoadList={handleLoadList}
        onRenameList={handleRenameList}
        onDeleteList={handleDeleteList}
        onEditList={handleEditList}
        onCalculate={handleCalculateFromDrawer}
      />
    </>
  );
}
