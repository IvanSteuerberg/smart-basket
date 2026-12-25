import type { FamilySummary } from "../api";
import { catalogHash, type CatalogView } from "../router";
import { FAMILIES_TITLE, FAMILY_COUNT } from "../texts";
import { ProductImage } from "./ProductImage";

const FOCUS =
  "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent-primary)]";
const SKELETON =
  "animate-pulse rounded-xl bg-[var(--surface-elevated)] motion-reduce:animate-none";
const TILE =
  "flex min-w-0 flex-col overflow-hidden rounded-xl border border-[var(--border-subtle)] " +
  "bg-[var(--surface-card)] transition-colors hover:border-[var(--accent-primary)] " +
  FOCUS;

export interface FamilyTilesProps {
  families: FamilySummary[];
  /** Section the families belong to, to build their links. */
  section: string | null;
  view?: CatalogView;
  /** Photos and names arrive in their own request: skeleton tiles keep the space meanwhile. */
  loading?: boolean;
}

/** The families of a section: two columns on a phone, four on a desktop. */
export function FamilyTiles({
  families,
  section,
  view = "product",
  loading = false,
}: FamilyTilesProps) {
  if (loading) {
    return (
      <div
        data-testid="families-skeleton"
        aria-busy="true"
        aria-label={FAMILIES_TITLE}
        className="grid grid-cols-2 gap-3 md:grid-cols-4"
      >
        {Array.from({ length: 8 }, (_, index) => (
          <div key={index} className={SKELETON + " h-40"} />
        ))}
      </div>
    );
  }
  if (families.length === 0) return null;

  return (
    <nav aria-label={FAMILIES_TITLE} className="min-w-0">
      <ul className="grid grid-cols-2 gap-3 md:grid-cols-4">
        {families.map((family, index) => (
          <li key={family.key} className="min-w-0">
            <a href={catalogHash(section, view, {}, { family: family.key })} className={TILE}>
              <ProductImage
                src={family.image_url}
                alt={family.name}
                priority={index < 4}
                className="bg-[var(--surface-elevated)]"
              />
              <span className="flex flex-col gap-0.5 p-3">
                <span className="text-[0.9375rem] font-bold leading-snug">{family.name}</span>
                <span className="tabular-nums text-[0.8125rem] text-[var(--ink-secondary)]">
                  {FAMILY_COUNT(family.count)}
                </span>
              </span>
            </a>
          </li>
        ))}
      </ul>
    </nav>
  );
}
