import { defineConfig, devices } from "@playwright/test";

// Optional opt-in for a local development frontend and a disposable catalog API.
const trial = process.env.E2E_TRIP_API;
if (trial && !/^http:\/\/127\.0\.0\.1:\d+$/.test(trial)) {
  throw new Error("E2E_TRIP_API must be a loopback URL with a port");
}
const port = Number(process.env.E2E_PORT ?? 5288);
const local = `http://127.0.0.1:${port}`;
const preview = process.env.E2E_TRIP_OFFLINE === "1";
// A disposable Caddy instance can serve both the compiled frontend and the API.
const bundled = trial && trial === process.env.E2E_BASE_URL;

// End-to-end suite against the real stack; the orchestrator starts it and sets E2E_BASE_URL.
export default defineConfig({
  testDir: "e2e/real",
  testMatch: "**/*.e2e.ts",
  retries: 0,
  use: {
    baseURL: trial && !bundled ? local : process.env.E2E_BASE_URL ?? "http://127.0.0.1:8080",
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"], channel: process.env.PLAYWRIGHT_CHANNEL || undefined },
    },
  ],
  webServer: trial && !bundled ? {
    command: `npm run ${preview ? "preview" : "dev"} -- --host 127.0.0.1 --port ${port} --strictPort`,
    url: local,
    env: { VITE_API_PROXY: trial },
    reuseExistingServer: false,
  } : undefined,
});
