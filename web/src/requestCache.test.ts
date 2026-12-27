import { describe, expect, it, vi } from "vitest";
import { FRESH_MS, RequestCache, STALE_MS } from "./requestCache";

function setup(maxEntries?: number) {
  const clock = { now: 0 };
  let answer = 0;
  const load = vi.fn((path: string, _signal: AbortSignal): Promise<unknown> => {
    answer += 1;
    return Promise.resolve(`${path}#${answer}`);
  });
  return { clock, load, cache: new RequestCache(load, () => clock.now, maxEntries) };
}

describe("RequestCache", () => {
  it.each(["2026-12-27T23:00:00Z", "2026-07-26T22:00:00Z"])(
    "drops even fresh listings at León midnight (%s)", async (midnight) => {
      const { cache, clock } = setup();
      clock.now = Date.parse(midnight) - 1000;
      expect(await cache.get("/a")).toBe("/a#1");
      clock.now += 1000;
      expect(cache.peek("/a")).toBeUndefined();
      expect(await cache.get("/a")).toBe("/a#2");
    },
  );

  it("does not restore yesterday's response when it finishes after today's one", async () => {
    const { cache, clock, load } = setup();
    let finish!: (body: string) => void;
    load.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    clock.now = Date.parse("2026-12-27T22:59:59Z");
    const previous = cache.get("/a");
    clock.now += 2000;
    expect(await cache.get("/a")).toBe("/a#1");
    finish("old offer");
    expect(await previous).toBe("/a#1");
    expect(cache.peek("/a")).toBe("/a#1");
    expect(load).toHaveBeenCalledTimes(2);
  });

  it("answers from memory while fresh", async () => {
    const { cache, load } = setup();
    expect(cache.peek("/a")).toBeUndefined();
    await cache.get("/a");
    expect(cache.peek("/a")).toBe("/a#1");
    expect(await cache.get("/a")).toBe("/a#1");
    expect(load).toHaveBeenCalledTimes(1);
  });

  it("shows an old answer and renews it, and forgets one too old", async () => {
    const { cache, load, clock } = setup();
    await cache.get("/a");
    clock.now = FRESH_MS;
    expect(await cache.get("/a")).toBe("/a#1");
    await vi.waitFor(() => expect(cache.peek("/a")).toBe("/a#2"));
    expect(load).toHaveBeenCalledTimes(2);
    clock.now += STALE_MS;
    expect(cache.peek("/a")).toBeUndefined();
  });

  it("shares a request in flight", async () => {
    const { cache, load } = setup();
    expect(await Promise.all([cache.get("/a"), cache.get("/a")])).toEqual(["/a#1", "/a#1"]);
    expect(load).toHaveBeenCalledTimes(1);
  });

  it("cancels the request only when nobody waits for it", async () => {
    const { cache, load } = setup();
    const signals: AbortSignal[] = [];
    load.mockImplementation((_path, signal) => {
      signals.push(signal);
      return new Promise(() => undefined);
    });
    const first = new AbortController();
    const second = new AbortController();
    const waits = [cache.get("/a", first.signal), cache.get("/a", second.signal)];
    first.abort();
    await expect(waits[0]).rejects.toBe(first.signal.reason);
    expect(signals[0].aborted).toBe(false);
    second.abort();
    await expect(waits[1]).rejects.toBe(second.signal.reason);
    expect(signals[0].aborted).toBe(true);
    void cache.get("/a");
    expect(load).toHaveBeenCalledTimes(2);
  });

  it("does not keep errors", async () => {
    const { cache, load } = setup();
    load.mockRejectedValueOnce(new Error("boom"));
    await expect(cache.get("/a")).rejects.toThrow("boom");
    expect(await cache.get("/a")).toBe("/a#1");
  });

  it("drops the least recently used entry", async () => {
    const { cache } = setup(2);
    await cache.get("/a");
    await cache.get("/b");
    cache.peek("/a");
    await cache.get("/c");
    expect(cache.peek("/b")).toBeUndefined();
    expect(cache.peek("/a")).toBeDefined();
  });
});
