import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
import { VitePWA } from "vite-plugin-pwa";

// Mobile-first PWA (decision 0008). In development `/api` is proxied to the backend.
export default defineConfig({
  plugins: [
    tailwindcss(),
    react(),
    VitePWA({
      registerType: "autoUpdate",
      includeAssets: ["favicon.svg", "apple-touch-icon.png"],
      manifest: {
        name: "Smart Basket",
        short_name: "Smart Basket",
        description: "Tu cesta de la compra más barata en León",
        lang: "es",
        start_url: "/",
        scope: "/",
        display: "standalone",
        orientation: "portrait",
        background_color: "#F7F8FA",
        theme_color: "#1D4ED8",
        icons: [
          { src: "pwa-192.png", sizes: "192x192", type: "image/png" },
          { src: "pwa-512.png", sizes: "512x512", type: "image/png" },
          { src: "pwa-maskable-512.png", sizes: "512x512", type: "image/png", purpose: "maskable" },
        ],
      },
      workbox: {
        globPatterns: ["**/*.{js,css,html,woff2,svg}"],
        navigateFallback: "/index.html",
        navigateFallbackDenylist: [/^\/api\//],
        runtimeCaching: [
          {
            // Only the active trip preloads these immutable thumbnails. Fall back to the
            // HTTP cache for every other photo. Never keep a redirect to a chain's origin.
            urlPattern: ({ sameOrigin, url }) => sameOrigin && url.pathname.startsWith("/api/photos/"),
            handler: async ({ request }) => {
              const saved = await caches.match(request, { cacheName: "smart-basket-trip-photos-v1" })
                .catch(() => undefined);
              return saved ?? fetch(request);
            },
          },
          {
            urlPattern: ({ url }) => url.pathname.startsWith("/api/"),
            handler: "NetworkOnly",
          },
        ],
      },
    }),
  ],
  server: {
    proxy: { "/api": process.env.VITE_API_PROXY ?? "http://localhost:8000" },
  },
});
