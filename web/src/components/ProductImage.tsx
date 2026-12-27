import { useEffect, useState, type ReactNode } from "react";

function ShoppingBagIcon() {
  return (
    <svg
      aria-hidden="true"
      viewBox="0 0 24 24"
      className="h-10 w-10"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.5}
    >
      <path d="M5 8h14l-1 12H6L5 8Z" strokeLinejoin="round" />
      <path d="M9 8V6a3 3 0 0 1 6 0v2" strokeLinecap="round" />
    </svg>
  );
}

export interface ProductImageProps {
  src: string | null;
  alt: string;
  /** Extra classes for the aspect box (rounding, margins). */
  className?: string;
  /** On the first screen: requested at once and before the rest. */
  priority?: boolean;
  /** The large photo, laid over the small one once it has loaded. */
  full?: string | null;
  /** A tiny picture inside a button: almost no margin around the photo. */
  thumb?: boolean;
  /** Cards and detail pages have room to explain a missing or failed photo. */
  showStatus?: boolean;
  /** A verified source link on product details, after both photo sizes fail. */
  fallback?: ReactNode;
  /** Generic catalog cards may show a different product from the unit-price winner. */
  alternative?: boolean;
}

/** Whether the app serves its own small copy of a photo; the chains' originals may be megabytes. */
export function isOwnCopy(src: string | null): src is string {
  return src !== null && src.startsWith("/api/photos/");
}

/**
 * Square product photo with lazy loading and an inline fallback when it fails. Supermarket photos
 * are cut out on white, so the frame stays light in dark mode too (`--logo-plate`).
 */
export function ProductImage(props: ProductImageProps) {
  // Reset the decode state only when the sources change. A cached image can finish
  // loading before the first effect, so resetting that state on mount loses its photo.
  return <Photo key={JSON.stringify([props.src, props.full])} {...props} />;
}

/** A combined purchase stays on one list row, even when it needed two products. */
export function PurchaseThumbnail({ second, ...props }: ProductImageProps & { second?: string | null }) {
  if (!props.src || !second || props.src === second) {
    return <ProductImage {...props} src={props.src || second || null} />;
  }
  return (
    <span className={`relative block aspect-square ${props.className ?? "h-full w-full"}`}
      role={props.alt ? "img" : undefined} aria-label={props.alt ? `${props.alt} · Dos referencias` : undefined}>
      <span className="absolute left-0 top-0 h-3/5 w-3/5">
        <ProductImage src={props.src} alt="" className="h-full w-full rounded-md" thumb />
      </span>
      <span className="absolute bottom-0 right-0 h-3/5 w-3/5">
        <ProductImage src={second} alt="" className="h-full w-full rounded-md" thumb />
      </span>
    </span>
  );
}

function Photo({
  src: small, alt, className = "", priority = false, full = null, thumb = false, showStatus = false,
  alternative = false, fallback,
}: ProductImageProps) {
  const src = small || full || null;
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const [failedFull, setFailedFull] = useState<string | null>(null);
  const [loadedSrc, setLoadedSrc] = useState<string | null>(null);
  const [loadedFull, setLoadedFull] = useState<string | null>(null);
  const box = `block aspect-square overflow-hidden ${className}`;

  useEffect(() => {
    if (!failedSrc && !failedFull) return;
    const retry = () => {
      setFailedSrc(null);
      setFailedFull(null);
    };
    window.addEventListener("online", retry);
    return () => window.removeEventListener("online", retry);
  }, [failedSrc, failedFull]);

  const hasFull = Boolean(full && full !== src && failedFull !== full);
  if (src === null || (failedSrc === src && !hasFull)) {
    if (fallback) return <>{fallback}</>;
    const message = src === null ? "Sin foto" : "No se pudo cargar la foto";
    return (
      <span
        role={alt ? "img" : undefined}
        aria-hidden={!alt || undefined}
        aria-label={alt && showStatus ? `${alt} · ${message}` : alt || undefined}
        className={`${box} flex flex-col items-center justify-center gap-1 bg-[var(--surface-elevated)] text-[var(--ink-secondary)]`}
      >
        <ShoppingBagIcon />
        {showStatus && !thumb && (
          <span className="px-2 text-center text-xs font-medium leading-snug">{message}</span>
        )}
      </span>
    );
  }

  return (
    <span className={`${box} relative border border-[var(--border-subtle)] bg-[var(--logo-plate,#ffffff)]`}>
      {loadedSrc !== src && (!hasFull || loadedFull !== full) && !thumb && (
        // Only a photo that takes its time shows it: the class waits before it appears.
        <span
          aria-hidden="true"
          className="late-photo absolute inset-0 flex items-center justify-center text-[var(--ink-secondary)]"
        >
          <ShoppingBagIcon />
        </span>
      )}
      {failedSrc !== src && (
        <img
          src={src}
          alt={alt}
          loading={priority ? "eager" : "lazy"}
          fetchPriority={priority ? "high" : undefined}
          decoding="async"
          referrerPolicy="no-referrer"
          className={`relative h-full w-full object-contain ${thumb ? "p-0.5" : "p-2"}`}
          onLoad={() => setLoadedSrc(src)}
          onError={() => setFailedSrc(src)}
        />
      )}
      {full && hasFull && (
        <img
          key={full}
          src={full}
          alt={failedSrc === src ? alt : ""}
          decoding="async"
          referrerPolicy="no-referrer"
          className={`absolute inset-0 h-full w-full bg-[var(--logo-plate,#ffffff)] object-contain p-2 transition-opacity ${
            loadedFull === full ? "opacity-100" : "opacity-0"
          }`}
          onLoad={() => setLoadedFull(full)}
          onError={() => setFailedFull(full)}
        />
      )}
      {alternative && (loadedSrc === src || (hasFull && loadedFull === full)) && (
        <span className="absolute inset-x-0 bottom-0 bg-[var(--surface-card)]/95 px-2 py-1 text-center text-xs font-medium text-[var(--ink-secondary)]">
          Foto de otra opción
        </span>
      )}
    </span>
  );
}
