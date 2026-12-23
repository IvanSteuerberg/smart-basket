import { lazy, type ComponentType, type LazyExoticComponent } from "react";

const RELOADED_KEY = "smart-basket:chunk-reload";

/** Runs once per tab session: a second failure is a real error, not an old deployment. */
function reloadOnce(): boolean {
  try {
    if (window.sessionStorage.getItem(RELOADED_KEY) !== null) return false;
    window.sessionStorage.setItem(RELOADED_KEY, "1");
  } catch {
    return false;
  }
  window.location.reload();
  return true;
}

// Same constraint as `React.lazy`: the props are inferred from the component.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
type AnyComponent = ComponentType<any>;

export type LazyScreen<C extends AnyComponent> = LazyExoticComponent<C> & {
  preload: () => Promise<unknown>;
};

/**
 * `React.lazy` with a `preload`. A tab opened before a deployment asks for a file that no longer
 * exists, so a failed load reloads the page once to get the new names.
 */
export function lazyScreen<C extends AnyComponent>(
  load: () => Promise<{ default: C }>,
): LazyScreen<C> {
  const screen = lazy(() =>
    load().catch((error: unknown) => {
      if (reloadOnce()) return new Promise<never>(() => undefined);
      throw error;
    }),
  );
  return Object.assign(screen, { preload: () => load().catch(() => undefined) }) as LazyScreen<C>;
}

/** Runs `task` when the browser has nothing better to do (Safari has no requestIdleCallback). */
export function whenIdle(task: () => void): () => void {
  if (typeof window.requestIdleCallback === "function") {
    const id = window.requestIdleCallback(task, { timeout: 4000 });
    return () => window.cancelIdleCallback(id);
  }
  const id = window.setTimeout(task, 1500);
  return () => window.clearTimeout(id);
}
