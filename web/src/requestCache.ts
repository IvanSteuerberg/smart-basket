// In-memory cache of the catalog GETs, so going back or to a visited section needs no request.
// Lives as long as the page; nothing is written to disk.

import { shoppingDay } from "./format";

/** Younger than this, an answer is used as it is. */
export const FRESH_MS = 5 * 60_000;
/** Older than FRESH_MS but younger than this, it is shown while a new one is requested. */
export const STALE_MS = 30 * 60_000;
export const MAX_ENTRIES = 80;

interface Entry {
  body: unknown;
  at: number;
}

interface Flight {
  promise: Promise<unknown>;
  controller: AbortController;
  /** Callers still waiting; the request is cancelled when the last one leaves. */
  waiting: number;
}

export type Loader = (path: string, signal: AbortSignal) => Promise<unknown>;

export class RequestCache {
  // A Map keeps insertion order, so the first key is the least recently used one.
  private readonly entries = new Map<string, Entry>();
  private readonly flights = new Map<string, Flight>();
  private readonly load: Loader;
  private readonly now: () => number;
  private readonly maxEntries: number;
  private day: string;

  constructor(load: Loader, now: () => number = Date.now, maxEntries = MAX_ENTRIES) {
    this.load = load;
    this.now = now;
    this.maxEntries = maxEntries;
    this.day = shoppingDay(undefined, now());
  }

  /** The stored answer, if it can still be shown. */
  peek<T>(path: string): T | undefined {
    const now = this.now();
    const day = shoppingDay(undefined, now);
    if (day !== this.day) {
      // The next offer period starts at midnight in León, regardless of the phone's clock.
      this.clear();
      this.day = day;
    }
    const entry = this.entries.get(path);
    if (entry === undefined) return undefined;
    if (now - entry.at >= STALE_MS) {
      this.entries.delete(path);
      return undefined;
    }
    this.entries.delete(path);
    this.entries.set(path, entry);
    return entry.body as T;
  }

  /** The stored answer (renewing an old one in the background) or the one of the server. */
  get<T>(path: string, signal?: AbortSignal): Promise<T> {
    if (signal?.aborted) return Promise.reject(signal.reason);
    const body = this.peek<T>(path);
    if (body !== undefined) {
      const entry = this.entries.get(path);
      if (entry !== undefined && this.now() - entry.at >= FRESH_MS) {
        // The old answer stays if the renewal fails.
        this.join(path).catch(() => undefined);
      }
      return Promise.resolve(body);
    }
    return this.join(path, signal) as Promise<T>;
  }

  clear(): void {
    this.entries.clear();
    this.flights.clear();
  }

  private join(path: string, signal?: AbortSignal): Promise<unknown> {
    const flight = this.flights.get(path) ?? this.start(path);
    flight.waiting += 1;
    if (signal === undefined) return flight.promise;
    return new Promise((resolve, reject) => {
      const onAbort = () => {
        flight.waiting -= 1;
        if (flight.waiting === 0) {
          if (this.flights.get(path) === flight) this.flights.delete(path);
          flight.controller.abort();
        }
        reject(signal.reason);
      };
      signal.addEventListener("abort", onAbort, { once: true });
      flight.promise
        .then(resolve, reject)
        .finally(() => signal.removeEventListener("abort", onAbort));
    });
  }

  private start(path: string): Flight {
    const requestedDay = this.day;
    const controller = new AbortController();
    const flight: Flight = { promise: this.load(path, controller.signal), controller, waiting: 0 };
    this.flights.set(path, flight);
    const settle = () => {
      const current = this.flights.get(path) === flight;
      if (current) this.flights.delete(path);
      return current;
    };
    // Only answers are stored: a failed request is asked again the next time.
    flight.promise = flight.promise.then(
      (body) => {
        if (requestedDay !== shoppingDay(undefined, this.now())) {
          settle();
          return this.get(path);
        }
        if (settle()) this.store(path, body);
        return body;
      },
      (error: unknown) => {
        settle();
        throw error;
      },
    );
    return flight;
  }

  private store(path: string, body: unknown): void {
    this.entries.delete(path);
    this.entries.set(path, { body, at: this.now() });
    while (this.entries.size > this.maxEntries) {
      const oldest = this.entries.keys().next().value;
      if (oldest === undefined) break;
      this.entries.delete(oldest);
    }
  }
}
