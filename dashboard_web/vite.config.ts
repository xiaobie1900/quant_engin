import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { VitePWA } from "vite-plugin-pwa";

// 开发期把 /api 代理到本地 FastAPI(默认 8000)，生产由 FastAPI 直接托管 dist/
const API_TARGET = process.env.QE_API_TARGET ?? "http://127.0.0.1:8000";

export default defineConfig({
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  plugins: [
    react(),
    tailwindcss(),
    VitePWA({
      registerType: "autoUpdate",
      // 仅缓存应用壳；API / SSE 一律走网络，避免陈旧行情与实盘状态
      workbox: {
        navigateFallbackDenylist: [/^\/api\//, /^\/legacy/, /^\/static\//],
        globPatterns: ["**/*.{js,css,html,svg,png,woff2}"],
      },
      manifest: {
        name: "Quant Engine Studio",
        short_name: "QE Studio",
        description: "本地量化工作台 (PA 永续 / EC 事件合约)",
        theme_color: "#090b10",
        background_color: "#090b10",
        display: "standalone",
        start_url: "/",
        icons: [{ src: "/icon.svg", sizes: "any", type: "image/svg+xml", purpose: "any maskable" }],
      },
    }),
  ],
  server: {
    host: true,
    proxy: { "/api": { target: API_TARGET, changeOrigin: true } },
  },
  build: {
    outDir: "dist",
    sourcemap: false, // 视图经 React.lazy 按需分包，图表库随图表视图单独成块
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test-setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
    globals: true,
  },
});
