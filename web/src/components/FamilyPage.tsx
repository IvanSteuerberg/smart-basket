import { useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  describeError,
  getCanonicals,
  getFamilyNav,
  peekCanonicals,
  peekFamilyNav,
  type ActiveChain,
  type BrandCount,
  type CanonicalCard as CanonicalCardData,
  type CanonicalsPage,
  type CatalogSection,
  type Facet,
  type FamilyNav,
  type NavSection,
  type TravelMode,
} from "../api";
import { viewLine, type CartLine, type ViewLineInput } from "../cart";
import {
  familyListingQuery,
  familyPageQuery,
  filterQuery,
  rememberPages,
  restoreListing,
} from "../catalogQuery";
import type { UnifiedLine } from "../listStore";
import { useNearViewport } from "../prefetch";
import {
  catalogHash,
  replaceHash,
  type CatalogFilters as Filters,
  type CatalogView,
} from "../router";
import type { StoredOrigin } from "../storage";
import {
  CANONICAL_SORT_OPTIONS,
  FAMILY_ACTIVE_FILTERS,
  FAMILY_ADDED,
  FAMILY_ADDED_NOTICE,
  FAMILY_ADD_ANY,
  FAMILY_ALL_SECTIONS,
  FAMILY_BRANDS,
  FAMILY_BREADCRUMB,
  FAMILY_BREADCRUMB_LABEL,
  FAMILY_CLEAR_ALL,
  FAMILY_CLEAR_FILTERS,
  FAMILY_COUNT,
  FAMILY_EMPTY,
  FAMILY_LESS_FILTERS,
  FAMILY_LOADING,
  FAMILY_MORE,
  FAMILY_MORE_FILTERS,
  FAMILY_OTHER_FILTERS,
  FAMILY_RETRY,
  FAMILY_SEARCH,
  FAMILY_SECTIONS_LABEL,
  FAMILY_SEE_LESS,
  FAMILY_SEE_LESS_VALUES,
  FAMILY_SEE_MORE,
  FAMILY_SEE_MORE_VALUES,
  FAMILY_VIEW_COUNT,
} from "../texts";
import { CanonicalCard, PRIORITY_CARDS } from "./CanonicalCard";
import {
  activeFilterChips,
  CatalogFilters,
  clearedFilters,
  type FilterPatch,
} from "./CatalogFilters";
import { isOwnCopy, ProductImage } from "./ProductImage";
import { changeLineQuantity, findCanonicalLine, lineQuantity } from "./ProductCard";

export { familyListingQuery };

const FOCUS =
  "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent-primary)]";
const SKELETON =
  "animate-pulse rounded-xl bg-[var(--surface-elevated)] motion-reduce:animate-none";
const CHIP =
  "inline-flex min-h-11 shrink-0 items-center gap-2 whitespace-nowrap rounded-xl border px-3 " +
  "text-[0.9375rem] font-semibold " +
  FOCUS;
const CHIP_ON =
  "border-[var(--accent-primary)] bg-[var(--accent-primary)] text-[var(--accent-on-primary)]";
const CHIP_OFF =
  "border-[var(--border-subtle)] bg-[var(--surface-card)] text-[var(--ink-primary)] " +
  "hover:border-[var(--accent-primary)]";
const LINK = `min-h-11 inline-flex items-center rounded-xl px-1 text-[0.8125rem] font-semibold text-[var(--accent-primary)] underline ${FOCUS}`;
const SECONDARY =
  "inline-flex min-h-11 items-center rounded-xl border border-[var(--border-subtle)] " +
  "bg-[var(--surface-card)] px-4 text-[0.9375rem] font-semibold text-[var(--accent-primary)] " +
  "hover:border-[var(--accent-primary)] " +
  FOCUS;
const PRIMARY =
  "inline-flex min-h-11 items-center justify-center rounded-xl bg-[var(--accent-primary)] px-4 " +
  "text-[0.9375rem] font-bold text-[var(--accent-on-primary)] " +
  "transition-colors hover:bg-[var(--accent-primary-hover)] disabled:cursor-not-allowed disabled:opacity-50 " +
  FOCUS;

/** Values shown before «Ver más» in a row of chips. */
export const VISIBLE_VALUES = 12;
/** Keystrokes pause before the search inside the family is written to the URL. */
export const SEARCH_DELAY_MS = 300;
/** How long the notice confirms the view was added before it goes away. */
export const ADDED_MS = 2500;

export interface FamilyPageProps {
  section: string | null;
  family: string;
  /** Open navigation section of the family; null shows all of them. */
  nav: string | null;
  /** Facet values in force, each one "característica:valor". */
  values: string[];
  /** Search inside the family, from the `q` of the URL. */
  query: string;
  view: CatalogView;
  filters: Filters;
  sections: CatalogSection[];
  activeChains: ActiveChain[];
  origin: StoredOrigin | null;
  mode: TravelMode;
  lines: UnifiedLine[];
  onAddCanonical: (card: CanonicalCardData) => void;
  /** Adds the view on screen as a line: any product of it, the cheapest per kilo. */
  onAddView: (line: CartLine) => void;
  onUpdateLineQuantity: (id: string, quantity: string) => void;
  onRemoveLine: (id: string) => void;
}

/** Everything the URLs of a family screen are built from. */
export interface FamilyLocation {
  section: string | null;
  family: string;
  nav: string | null;
  values: string[];
  view: CatalogView;
  filters: Filters;
}

function locationHash(
  location: FamilyLocation,
  filters: Filters,
  nav: string | null,
  values: string[],
): string {
  return catalogHash(
    location.section,
    location.view,
    { ...filters, page: 1 },
    { family: location.family, nav, values },
  );
}

/** The URL of a family with the section the server named; null when it already matches. */
export function familySectionHash(location: FamilyLocation, sectionKey: string): string | null {
  if (location.section === sectionKey) return null;
  return catalogHash(sectionKey, location.view, location.filters, {
    family: location.family,
    nav: location.nav,
    values: location.values,
  });
}

/** «Todo» or any section of the family strip. */
export function sectionHash(location: FamilyLocation, nav: string | null): string {
  return locationHash(location, location.filters, nav, location.values);
}

/** A tap on a value: it enters the filters in force, or leaves them. */
export function valueHash(location: FamilyLocation, value: string): string {
  return locationHash(
    location,
    location.filters,
    location.nav,
    toggleValue(location.values, value),
  );
}

/** A tap on a brand: it replaces the brand filter, or clears it when it was the same one. */
export function brandHash(location: FamilyLocation, brand: string): string {
  const current = location.filters.brand.trim();
  const filters = { ...location.filters, brand: current === brand ? "" : brand };
  return locationHash(location, filters, location.nav, location.values);
}

/** A change in the filters shared by every catalog screen (sorting, chains, diet…). */
export function filtersHash(location: FamilyLocation, patch: FilterPatch): string {
  return locationHash(location, { ...location.filters, ...patch }, location.nav, location.values);
}

/** The search inside the family; the caller waits for the typing to pause. */
export function searchHash(location: FamilyLocation, query: string): string {
  return locationHash(location, { ...location.filters, q: query }, location.nav, location.values);
}

/** «Quitar todo»: no values and no filters, keeping the search and the sorting. */
export function clearedFamilyHash(location: FamilyLocation): string {
  return locationHash(location, clearedFilters(location.filters), location.nav, []);
}

/**
 * The strip of sections with what each one lists under the filters in force. One left without
 * canonicals goes away, except the open one; before the first answer the plain counts stand.
 */
export function countedSections(
  sections: NavSection[],
  counts: Record<string, number> | null,
  nav: string | null,
): NavSection[] {
  if (counts === null) return sections;
  return sections
    .map((section) => ({ ...section, count: counts[section.key] ?? 0 }))
    .filter((section) => section.count > 0 || section.key === nav);
}

/** A value of the URL, "característica:valor", split in its two halves. */
export function splitValue(value: string): { key: string; value: string } {
  const at = value.indexOf(":");
  if (at < 0) return { key: value, value };
  return { key: value.slice(0, at), value: value.slice(at + 1) };
}

/** Adds a value, or takes it out when it was already in force. */
export function toggleValue(values: string[], value: string): string[] {
  return values.includes(value)
    ? values.filter((candidate) => candidate !== value)
    : [...values, value];
}

export interface ValueChip {
  /** "característica:valor", as it travels in the URL. */
  key: string;
  label: string;
}

/** The values in force, labelled with the facet and the value they name. */
export function activeValueChips(facets: Facet[], values: string[]): ValueChip[] {
  return values.map((value) => {
    const parts = splitValue(value);
    const facet = facets.find((candidate) => candidate.key === parts.key);
    const label = facet?.values.find((candidate) => candidate.key === parts.value)?.label;
    return {
      key: value,
      label: facet === undefined || label === undefined ? value : `${facet.label}: ${label}`,
    };
  });
}

/** The values in force with the label of the value itself, as the view line reads them. */
export function viewValueChips(facets: Facet[], values: string[]): ValueChip[] {
  return values.map((value) => {
    const parts = splitValue(value);
    const facet = facets.find((candidate) => candidate.key === parts.key);
    const label = facet?.values.find((candidate) => candidate.key === parts.value)?.label;
    return { key: value, label: label ?? parts.value };
  });
}

/** Adds the view on screen to the list through `onAddView`; returns the line it added. */
export function addView(input: ViewLineInput, onAddView: (line: CartLine) => void): CartLine {
  const line = viewLine(input);
  onAddView(line);
  return line;
}

export interface AddViewButtonProps {
  /** Cards of the view: what the button would add. */
  total: number;
  /** Name of the line just added; null while there is nothing to confirm. */
  added: string | null;
  onAdd: () => void;
}

/** «Añadir cualquiera a la lista (320 productos)», with its brief confirmation. */
export function AddViewButton({ total, added, onAdd }: AddViewButtonProps) {
  return (
    <>
      <button type="button" onClick={onAdd} disabled={total === 0} className={PRIMARY}>
        {added !== null ? FAMILY_ADDED : `${FAMILY_ADD_ANY} (${FAMILY_VIEW_COUNT(total)})`}
      </button>
      <p
        role="status"
        aria-live="polite"
        className={
          added !== null
            ? "mt-1 text-center text-[0.8125rem] font-semibold text-[var(--accent-primary)]"
            : "sr-only"
        }
      >
        {added !== null ? FAMILY_ADDED_NOTICE(added) : ""}
      </p>
    </>
  );
}

interface Chip {
  key: string;
  label: string;
  count?: number;
  active: boolean;
  onClick: () => void;
}

function chipClass(active: boolean): string {
  return `${CHIP} ${active ? CHIP_ON : CHIP_OFF}`;
}

/** One row of one-tap chips: scrolls on a phone and is cut after `VISIBLE_VALUES`. */
function ChipRow({ label, chips }: { label: string; chips: Chip[] }) {
  const [expanded, setExpanded] = useState(false);
  if (chips.length === 0) return null;
  const visible = expanded ? chips : chips.slice(0, VISIBLE_VALUES);
  return (
    <div className="min-w-0">
      <p className="text-[0.8125rem] font-semibold text-[var(--ink-secondary)]">{label}</p>
      <div role="group" aria-label={label} className={`mt-1 flex gap-2 pb-1 ${expanded ? "flex-wrap" : "overflow-x-auto"}`}>
        {visible.map((chip) => (
          <button
            key={chip.key}
            type="button"
            aria-pressed={chip.active}
            onClick={chip.onClick}
            className={chipClass(chip.active)}
          >
            <span>{chip.label}</span>
            {chip.count !== undefined && (
              <span className="tabular-nums text-[0.8125rem] opacity-80">({chip.count})</span>
            )}
            {chip.active && <span aria-hidden="true">✕</span>}
          </button>
        ))}
        {chips.length > VISIBLE_VALUES && (
          <button
            type="button"
            aria-expanded={expanded}
            aria-label={`${expanded ? FAMILY_SEE_LESS_VALUES : FAMILY_SEE_MORE_VALUES} ${label}`}
            onClick={() => setExpanded(!expanded)}
            className={SECONDARY + " shrink-0"}
          >
            {expanded ? FAMILY_SEE_LESS : FAMILY_SEE_MORE}
          </button>
        )}
      </div>
    </div>
  );
}

/** One group of one-tap filters: a facet, the flags or the brands. */
export interface FilterGroup {
  key: string;
  label: string;
  /** The group holds a chosen value, so a phone always shows it. */
  active: boolean;
  chips: Chip[];
}

/** On a phone only the first two groups show; the rest wait behind «Más filtros». */
export function filterGroupClass(index: number, expanded: boolean, active: boolean): string {
  return index < 2 || expanded || active ? "" : "hidden md:block";
}

export interface FilterGroupsProps {
  groups: FilterGroup[];
  expanded: boolean;
  onToggle: () => void;
}

/** The groups of filters, collapsed on a phone and all open on a desktop. */
export function FilterGroups({ groups, expanded, onToggle }: FilterGroupsProps) {
  // A group with a chosen value already shows on a phone, so it is not one of the hidden ones.
  const hiddenCount = groups.filter((group, index) => index >= 2 && !group.active).length;
  return (
    <>
      <div className="flex flex-col gap-3">
        {groups.map((group, index) => (
          <div
            key={group.key}
            data-filter-group={group.key}
            className={filterGroupClass(index, expanded, group.active)}
          >
            <ChipRow label={group.label} chips={group.chips} />
          </div>
        ))}
      </div>
      {groups.length > 2 && (hiddenCount > 0 || expanded) && (
        <button
          type="button"
          aria-expanded={expanded}
          onClick={onToggle}
          className={`${SECONDARY} mt-3 md:hidden`}
        >
          {expanded ? FAMILY_LESS_FILTERS : FAMILY_MORE_FILTERS(hiddenCount)}
        </button>
      )}
    </>
  );
}

export interface FamilyViewProps {
  section: string | null;
  family: string;
  /** Name of the family, once the server has said it. */
  name: string;
  sectionName: string | null;
  nav: string | null;
  values: string[];
  query: string;
  view: CatalogView;
  filters: Filters;
  activeChains: ActiveChain[];
  hasOrigin: boolean;
  lines: UnifiedLine[];
  sections: NavSection[];
  /** Canonicals of the whole family, for the «Todo» of the strip. */
  familyCount: number;
  total: number;
  facets: Facet[];
  brands: BrandCount[];
  cards: CanonicalCardData[];
  loading: boolean;
  loadingMore: boolean;
  error: string | null;
  navError: string | null;
  onToggleValue: (value: string) => void;
  onToggleBrand: (brand: string) => void;
  onFiltersChange: (patch: FilterPatch) => void;
  onSearch: (query: string) => void;
  onClearAll: () => void;
  onRetry: () => void;
  onLoadMore: () => void;
  /** The foot of the list is about a screen away. */
  onNearEnd?: () => void;
  onAddCanonical: (card: CanonicalCardData) => void;
  onAddView: (line: CartLine) => void;
  onUpdateLineQuantity: (id: string, quantity: string) => void;
  onRemoveLine: (id: string) => void;
}

/** The family screen, mobile first: strip of sections, chips, search and cards. */
export function FamilyView({
  section,
  family,
  name,
  sectionName,
  nav,
  values,
  query,
  view,
  filters,
  activeChains,
  hasOrigin,
  lines,
  sections,
  familyCount,
  total,
  facets,
  brands,
  cards,
  loading,
  loadingMore,
  error,
  navError,
  onToggleValue,
  onToggleBrand,
  onFiltersChange,
  onSearch,
  onClearAll,
  onRetry,
  onLoadMore,
  onNearEnd,
  onAddCanonical,
  onAddView,
  onUpdateLineQuantity,
  onRemoveLine,
}: FamilyViewProps) {
  const location: FamilyLocation = { section, family, nav, values, view, filters };
  const [search, setSearch] = useState(query);
  const footRef = useNearViewport(() => onNearEnd?.());
  // Name of the line just added, while the notice confirms it.
  const [added, setAdded] = useState<string | null>(null);
  const [filtersExpanded, setFiltersExpanded] = useState(false);
  const addedTimer = useRef<number | null>(null);
  useEffect(
    () => () => {
      if (addedTimer.current !== null) window.clearTimeout(addedTimer.current);
    },
    [],
  );
  // The URL is the source of truth: follow it when a chip, a section or «Quitar todo» changes it.
  // The URL keeps no space at the end, and taking it out of the box would join the next word.
  useEffect(() => {
    setSearch((current) => (current.trim() === query.trim() ? current : query));
  }, [query]);
  // Another family starts with its filters closed and without the notice of the previous one.
  useEffect(() => {
    setFiltersExpanded(false);
    setAdded(null);
    if (addedTimer.current !== null) {
      window.clearTimeout(addedTimer.current);
      addedTimer.current = null;
    }
  }, [family]);
  useEffect(() => {
    if (search.trim() === query.trim()) return;
    const timer = window.setTimeout(() => onSearch(search.trim()), SEARCH_DELAY_MS);
    return () => window.clearTimeout(timer);
  }, [search, query, onSearch]);

  // The open section, once the server has named it; the key stands in until then.
  const navSection = sections.find((candidate) => candidate.key === nav) ?? null;

  function handleAddView() {
    const line = addView(
      {
        family,
        familyName: name,
        nav,
        navName: nav === null ? null : (navSection?.name ?? nav),
        values: viewValueChips(facets, values),
        brand: filters.brand.trim() || null,
        imageUrl: navSection?.image_url ?? null,
      },
      onAddView,
    );
    setAdded(line.name);
    if (addedTimer.current !== null) window.clearTimeout(addedTimer.current);
    addedTimer.current = window.setTimeout(() => setAdded(null), ADDED_MS);
  }

  const picks = facets.filter((facet) => facet.kind === "pick");
  const flags = facets.filter((facet) => facet.kind === "flag");

  const valueChips = (facet: Facet): Chip[] =>
    facet.values.map((value) => {
      const key = `${facet.key}:${value.key}`;
      return {
        key,
        label: value.label,
        count: value.count,
        active: values.includes(key),
        onClick: () => onToggleValue(key),
      };
    });

  const flagChips: Chip[] = flags.flatMap((facet) =>
    facet.values.map((value) => {
      const key = `${facet.key}:${value.key}`;
      return {
        key,
        label: facet.label,
        count: value.count,
        active: values.includes(key),
        onClick: () => onToggleValue(key),
      };
    }),
  );

  const brandChips: Chip[] = brands.map((brand) => ({
    key: brand.name,
    label: brand.name,
    count: brand.count,
    active: filters.brand.trim() === brand.name,
    onClick: () => onToggleBrand(brand.name),
  }));

  const removals: { key: string; label: string; remove: () => void }[] = [
    ...activeValueChips(facets, values).map((chip) => ({
      key: `value-${chip.key}`,
      label: chip.label,
      remove: () => onToggleValue(chip.key),
    })),
    ...activeFilterChips(filters, [], activeChains).map((chip) => ({
      key: chip.key,
      label: chip.label,
      remove: () => onFiltersChange(chip.patch),
    })),
  ];

  const filterGroups: FilterGroup[] = [
    ...picks.map((facet) => {
      const chips = valueChips(facet);
      return {
        key: `facet:${facet.key}`,
        label: facet.label,
        // The value may be missing from the answer; it is still in force in the URL.
        active: values.some((value) => splitValue(value).key === facet.key),
        chips,
      };
    }),
    ...(flagChips.length > 0
      ? [
          {
            key: "flags",
            label: FAMILY_OTHER_FILTERS,
            active: flagChips.some((chip) => chip.active),
            chips: flagChips,
          },
        ]
      : []),
    ...(brandChips.length > 0
      ? [
          {
            key: "brands",
            label: FAMILY_BRANDS,
            active: filters.brand.trim() !== "",
            chips: brandChips,
          },
        ]
      : []),
  ];

  const empty = !loading && error === null && cards.length === 0;

  return (
    <main className="mx-auto max-w-6xl px-4 pt-6 pb-28 lg:pb-6">
      <nav aria-label={FAMILY_BREADCRUMB_LABEL} className="mb-2">
        <ol className="flex flex-wrap items-center gap-1 text-[0.8125rem] text-[var(--ink-secondary)]">
          <li>
            <a href={catalogHash(null, view)} className={LINK}>
              {FAMILY_BREADCRUMB}
            </a>
          </li>
          {section !== null && (
            <>
              <li aria-hidden="true">›</li>
              <li>
                <a href={catalogHash(section, view)} className={LINK}>
                  {sectionName ?? section}
                </a>
              </li>
            </>
          )}
          <li aria-hidden="true">›</li>
          <li>
            <span aria-current="page" className="font-semibold text-[var(--ink-primary)]">
              {name}
            </span>
          </li>
        </ol>
      </nav>

      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="flex min-w-0 flex-wrap items-end gap-3">
          <div className="min-w-0">
            <h1 className="text-[1.375rem] font-extrabold text-[var(--ink-primary)]">{name}</h1>
            <p className="text-[0.8125rem] tabular-nums text-[var(--ink-secondary)]">
              {loading ? FAMILY_LOADING : FAMILY_COUNT(total)}
            </p>
          </div>
          {/* Next to the title on a desktop; a fixed bar at the bottom of a phone. */}
          <div className="max-lg:fixed max-lg:inset-x-0 max-lg:bottom-0 max-lg:z-30 max-lg:border-t max-lg:border-[var(--border-subtle)] max-lg:bg-[var(--surface-card)] max-lg:px-4 max-lg:py-3">
            <AddViewButton total={total} added={added} onAdd={handleAddView} />
          </div>
        </div>
        <label className="flex items-center gap-2 text-[0.9375rem] text-[var(--ink-secondary)]">
          <span className="whitespace-nowrap">Ordenar por</span>
          <select
            value={filters.sort}
            onChange={(event) => onFiltersChange({ sort: event.target.value as Filters["sort"] })}
            className={`h-11 w-auto min-w-0 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-card)] px-3 py-2 text-[0.9375rem] leading-normal text-[var(--ink-primary)] ${FOCUS}`}
          >
            {CANONICAL_SORT_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </label>
      </div>

      {navError && (
        <p role="alert" className="mt-3 text-[0.9375rem] font-semibold text-[var(--danger-fg)]">
          {navError}
        </p>
      )}

      {sections.length > 0 && (
        <nav aria-label={FAMILY_SECTIONS_LABEL} className="mt-3 min-w-0">
          <div className="flex gap-2 overflow-x-auto pb-2">
            <a
              href={sectionHash(location, null)}
              aria-current={nav === null ? "true" : undefined}
              className={chipClass(nav === null)}
            >
              <span>{FAMILY_ALL_SECTIONS}</span>
              <span className="tabular-nums text-[0.8125rem] opacity-80">({familyCount})</span>
            </a>
            {sections.map((candidate) => (
              <a
                key={candidate.key}
                href={sectionHash(location, candidate.key)}
                aria-current={nav === candidate.key ? "true" : undefined}
                className={chipClass(nav === candidate.key)}
              >
                {isOwnCopy(candidate.image_url) && (
                  <ProductImage
                    src={candidate.image_url}
                    alt=""
                    thumb
                    className="h-8 w-8 shrink-0 rounded-lg"
                  />
                )}
                <span>{candidate.name}</span>
                <span className="tabular-nums text-[0.8125rem] opacity-80">
                  ({candidate.count})
                </span>
              </a>
            ))}
          </div>
        </nav>
      )}

      <form
        role="search"
        onSubmit={(event) => {
          event.preventDefault();
          onSearch(search.trim());
        }}
        className="mt-3"
      >
        <label htmlFor="family-search" className="sr-only">
          {FAMILY_SEARCH(name)}
        </label>
        <input
          id="family-search"
          type="search"
          value={search}
          placeholder={FAMILY_SEARCH(name)}
          autoComplete="off"
          enterKeyHint="search"
          onChange={(event) => setSearch(event.target.value)}
          className={`min-h-11 w-full min-w-0 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-card)] px-3 text-[0.9375rem] text-[var(--ink-primary)] placeholder:text-[var(--ink-secondary)] ${FOCUS}`}
        />
      </form>

      <div className="mt-4 lg:flex lg:gap-6">
        <div className="min-w-0 lg:w-64 lg:shrink-0">
          <CatalogFilters
            section={section}
            filters={filters}
            categories={[]}
            chains={activeChains}
            hasOrigin={hasOrigin}
            showSubcategory={false}
            onChange={onFiltersChange}
            onClear={onClearAll}
          />
        </div>

        <div className="mt-4 min-w-0 flex-1 lg:mt-0">
          <FilterGroups
            groups={filterGroups}
            expanded={filtersExpanded}
            onToggle={() => setFiltersExpanded((current) => !current)}
          />

          {removals.length > 0 && (
            <ul
              aria-label={FAMILY_ACTIVE_FILTERS}
              className="mt-3 flex flex-wrap items-center gap-2"
            >
              {removals.map((chip) => (
                <li key={chip.key}>
                  <button
                    type="button"
                    onClick={chip.remove}
                    aria-label={`Quitar filtro: ${chip.label}`}
                    className={`inline-flex min-h-11 items-center gap-2 rounded-xl bg-[var(--accent-soft)] px-3 text-[0.9375rem] font-semibold text-[var(--accent-primary)] ${FOCUS}`}
                  >
                    <span className="min-w-0 truncate">{chip.label}</span>
                    <span aria-hidden="true">✕</span>
                  </button>
                </li>
              ))}
              <li>
                <button type="button" onClick={onClearAll} className={LINK}>
                  {FAMILY_CLEAR_ALL}
                </button>
              </li>
            </ul>
          )}

          {error && (
            <div
              role="alert"
              className="mt-4 flex flex-col items-start gap-3 rounded-2xl border border-[var(--danger-fg)] bg-[var(--danger-bg)] p-4 text-[var(--danger-fg)]"
            >
              <p className="text-[0.9375rem] font-semibold">{error}</p>
              <button type="button" onClick={onRetry} className={SECONDARY}>
                {FAMILY_RETRY}
              </button>
            </div>
          )}

          {empty && (
            <div className="mt-6 flex flex-col items-start gap-3">
              <p className="text-[0.9375rem] text-[var(--ink-secondary)]">{FAMILY_EMPTY}</p>
              <button type="button" onClick={onClearAll} className={SECONDARY}>
                {FAMILY_CLEAR_FILTERS}
              </button>
            </div>
          )}

          {loading && cards.length === 0 ? (
            <div
              data-testid="family-skeleton"
              aria-busy="true"
              aria-label={FAMILY_LOADING}
              className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-4"
            >
              {Array.from({ length: 8 }, (_, index) => (
                <div key={index} className={SKELETON + " h-64"} />
              ))}
            </div>
          ) : (
            <div
              aria-busy={loading}
              className={`mt-4 grid min-w-0 grid-cols-2 gap-3 transition-opacity sm:grid-cols-3 xl:grid-cols-4 ${loading ? "opacity-60" : ""}`}
            >
              {cards.map((card, index) => (
                <CanonicalCard
                  key={card.id}
                  card={card}
                  priority={index < PRIORITY_CARDS}
                  onAdd={onAddCanonical}
                  quantityInList={lineQuantity(findCanonicalLine(lines, card))}
                  onQuantityChange={(target, quantity) => {
                    const line = findCanonicalLine(lines, target);
                    if (line) changeLineQuantity(line, quantity, onUpdateLineQuantity, onRemoveLine);
                  }}
                />
              ))}
            </div>
          )}

          {cards.length > 0 && cards.length < total && (
            <div ref={footRef} className="mt-6 flex justify-center">
              <button
                type="button"
                onClick={onLoadMore}
                disabled={loadingMore}
                className={SECONDARY}
              >
                {loadingMore ? FAMILY_LOADING : FAMILY_MORE}
              </button>
            </div>
          )}
        </div>
      </div>
    </main>
  );
}

/**
 * A family of the catalog: loads its navigation and its canonicals and hands both to the view.
 * Every tap rewrites the URL, which is the single source of truth of the screen.
 */
export function FamilyPage({
  section,
  family,
  nav: navKey,
  values,
  query,
  view,
  filters,
  sections,
  activeChains,
  origin,
  mode,
  lines,
  onAddCanonical,
  onAddView,
  onUpdateLineQuantity,
  onRemoveLine,
}: FamilyPageProps) {
  const [nav, setNav] = useState<FamilyNav | null>(null);
  const [navError, setNavError] = useState<string | null>(null);
  const [cards, setCards] = useState<CanonicalCardData[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // The filters come from the last answer of the listing and, until it arrives, from the family.
  const [listingFacets, setListingFacets] = useState<Facet[] | null>(null);
  const [listingBrands, setListingBrands] = useState<BrandCount[] | null>(null);
  const [sectionCounts, setSectionCounts] = useState<Record<string, number> | null>(null);
  const [familyTotal, setFamilyTotal] = useState<number | null>(null);
  const [attempt, setAttempt] = useState(0);

  const trimmedQuery = query.trim();
  const apiFilters = filterQuery(filters, origin, mode);
  // `section` is absent: the family implies it, and the URL may even name the wrong one.
  const requestKey = JSON.stringify([
    family,
    navKey,
    values,
    trimmedQuery,
    filters.sort,
    apiFilters,
    attempt,
  ]);

  // Another family starts from scratch: the sections, the filters and the cards of the previous
  // one say nothing of it, and showing them under the new name would be a lie. These are layout
  // effects so that what is already in memory is painted at once, without a skeleton in between.
  useLayoutEffect(() => {
    setNav(peekFamilyNav(family) ?? null);
    setListingFacets(null);
    setListingBrands(null);
    setSectionCounts(null);
    setFamilyTotal(null);
    setCards([]);
    setTotal(0);
    setLoading(true);
  }, [family]);

  useEffect(() => {
    const controller = new AbortController();
    setNavError(null);
    getFamilyNav(family, controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) setNav(result);
      })
      .catch((cause: unknown) => {
        // Without the sections the family still lists, searches and filters.
        if (!controller.signal.aborted) setNavError(describeError(cause));
      });
    return () => controller.abort();
  }, [family, attempt]);

  // The navigation answer names the section of the family: an address with another one is put
  // right in place, without a history entry and without asking the listing again.
  useEffect(() => {
    // A navigation answer of the previous family says nothing of this one.
    if (nav === null || nav.key !== family) return;
    const corrected = familySectionHash(
      { section, family, nav: navKey, values, view, filters },
      nav.section_key,
    );
    if (corrected !== null) replaceHash(corrected);
    // `requestKey` stands for every input of the corrected URL.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nav, family, section, requestKey]);

  const firstPage = familyPageQuery(family, navKey, values, query, filters, origin, mode);
  const listingRef = useRef(requestKey);

  useLayoutEffect(() => {
    const controller = new AbortController();
    listingRef.current = requestKey;
    setError(null);
    setLoadingMore(false);
    function show(result: CanonicalsPage) {
      setCards(result.items);
      setTotal(result.total);
      setPage(result.page);
      if (result.facets !== undefined) setListingFacets(result.facets);
      if (result.brands !== undefined) setListingBrands(result.brands);
      setSectionCounts(result.section_counts ?? null);
      setFamilyTotal(result.family_count ?? null);
    }
    const stored = restoreListing(requestKey, (page) => peekCanonicals({ ...firstPage, page }));
    if (stored !== undefined) {
      show(stored);
      setLoading(false);
      // Renews an old answer for the next visit; a recent one makes no request.
      getCanonicals(firstPage).catch(() => undefined);
      return;
    }
    setLoading(true);
    getCanonicals(firstPage, controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) show(result);
      })
      .catch((cause: unknown) => {
        if (controller.signal.aborted) return;
        setError(describeError(cause));
        setCards([]);
        setTotal(0);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
    // `requestKey` stands for every request input, so the effect runs once per real change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [requestKey]);

  const location: FamilyLocation = { section, family, nav: navKey, values, view, filters };

  async function loadMore() {
    setLoadingMore(true);
    try {
      const result = await getCanonicals({ ...firstPage, page: page + 1 });
      // A filter changed meanwhile: these cards belong to the previous listing.
      if (listingRef.current !== requestKey) return;
      rememberPages(requestKey, result.page);
      setCards((current) => [...current, ...result.items]);
      setTotal(result.total);
      setPage(result.page);
    } catch (cause) {
      if (listingRef.current === requestKey) setError(describeError(cause));
    } finally {
      if (listingRef.current === requestKey) setLoadingMore(false);
    }
  }

  return (
    <FamilyView
      section={section}
      family={family}
      name={nav?.name ?? family}
      sectionName={
        nav?.section_name ?? sections.find((candidate) => candidate.key === section)?.name ?? null
      }
      nav={navKey}
      values={values}
      query={query}
      view={view}
      filters={filters}
      activeChains={activeChains}
      hasOrigin={origin !== null}
      lines={lines}
      sections={countedSections(nav?.sections ?? [], sectionCounts, navKey)}
      familyCount={familyTotal ?? nav?.count ?? total}
      total={total}
      facets={listingFacets ?? nav?.facets ?? []}
      brands={listingBrands ?? []}
      cards={cards}
      loading={loading}
      loadingMore={loadingMore}
      error={error}
      navError={navError}
      onToggleValue={(value) => replaceHash(valueHash(location, value))}
      onToggleBrand={(brand) => replaceHash(brandHash(location, brand))}
      onFiltersChange={(patch) => replaceHash(filtersHash(location, patch))}
      onSearch={(text) => replaceHash(searchHash(location, text))}
      onClearAll={() => replaceHash(clearedFamilyHash(location))}
      onRetry={() => setAttempt((current) => current + 1)}
      onLoadMore={() => {
        void loadMore();
      }}
      onNearEnd={() => {
        if (!loading) getCanonicals({ ...firstPage, page: page + 1 }).catch(() => undefined);
      }}
      onAddCanonical={onAddCanonical}
      onAddView={onAddView}
      onUpdateLineQuantity={onUpdateLineQuantity}
      onRemoveLine={onRemoveLine}
    />
  );
}
