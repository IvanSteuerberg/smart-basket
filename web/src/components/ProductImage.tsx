import { useEffect, useState } from "react";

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
}

/** Whether the app serves its own small copy of a photo; the chains' originals may be megabytes. */
export function isOwnCopy(src: string | null): src is string {
  return src !== null && src.startsWith("/api/photos/");
}

/**
 * Square product photo with lazy loading and an inline fallback when it fails. Supermarket photos
 * are cut out on white, so the frame stays light in dark mode too (`--logo-plate`).
 */
export function ProductImage({ src, alt, className = "", priority = false, full = null, thumb = false }: ProductImageProps) {
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const [loadedSrc, setLoadedSrc] = useState<string | null>(null);
  const [loadedFull, setLoadedFull] = useState<string | null>(null);
  const box = `block aspect-square overflow-hidden ${className}`;

  // A new photo gets a fresh chance even if the previous one failed.
  useEffect(() => {
    setFailedSrc(null);
  }, [src]);

  useEffect(() => {
    if (!failedSrc || !isOwnCopy(failedSrc)) return;
    const retry = () => setFailedSrc(null);
    window.addEventListener("online", retry);
    return () => window.removeEventListener("online", retry);
  }, [failedSrc]);

  if (src === null || failedSrc === src) {
    return (
      <span
        role="img"
        aria-label={alt}
        className={`${box} flex items-center justify-center bg-[var(--surface-elevated)] text-[var(--ink-secondary)]`}
      >
        <ShoppingBagIcon />
      </span>
    );
  }

  return (
    <span className={`${box} relative border border-[var(--border-subtle)] bg-[var(--logo-plate,#ffffff)]`}>
      {loadedSrc !== src && !thumb && (
        // Only a photo that takes its time shows it: the class waits before it appears.
        <span
          aria-hidden="true"
          className="late-photo absolute inset-0 flex items-center justify-center text-[var(--ink-secondary)]"
        >
          <ShoppingBagIcon />
        </span>
      )}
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
      {full !== null && full !== src && (
        <img
          src={full}
          alt=""
          decoding="async"
          referrerPolicy="no-referrer"
          className={`absolute inset-0 h-full w-full bg-[var(--logo-plate,#ffffff)] object-contain p-2 transition-opacity ${
            loadedFull === full ? "opacity-100" : "opacity-0"
          }`}
          onLoad={() => setLoadedFull(full)}
        />
      )}
    </span>
  );
}
