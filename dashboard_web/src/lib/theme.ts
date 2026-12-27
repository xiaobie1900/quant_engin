import { create } from "zustand";
import { useEffect } from "react";

export type ThemeMode = "dark" | "light" | "system";
export type ResolvedTheme = "dark" | "light";
const STORAGE_KEY = "qe_studio_theme_mode";

function readSaved(): ThemeMode {
  try {
    const v = localStorage.getItem(STORAGE_KEY);
    if (v === "dark" || v === "light" || v === "system") return v;
  } catch {
    /* ignore */
  }
  return "dark";
}

const mq = typeof window !== "undefined" && window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

export function resolveTheme(mode: ThemeMode): ResolvedTheme {
  if (mode === "system") return mq?.matches ? "dark" : "light";
  return mode === "light" ? "light" : "dark";
}

interface ThemeState {
  mode: ThemeMode;
  resolved: ResolvedTheme;
  setMode: (m: ThemeMode) => void;
  refresh: () => void;
}

export const useThemeStore = create<ThemeState>((set, get) => {
  const mode = readSaved();
  return {
    mode,
    resolved: resolveTheme(mode),
    setMode: (m) => {
      try {
        localStorage.setItem(STORAGE_KEY, m);
      } catch {
        /* ignore */
      }
      set({ mode: m, resolved: resolveTheme(m) });
    },
    refresh: () => set({ resolved: resolveTheme(get().mode) }),
  };
});

/** 挂载一次：同步 <html data-theme>、theme-color，并监听系统主题变化。 */
export function useThemeSync() {
  const resolved = useThemeStore((s) => s.resolved);
  useEffect(() => {
    document.documentElement.dataset.theme = resolved;
    document
      .querySelector('meta[name="theme-color"]')
      ?.setAttribute("content", resolved === "dark" ? "#090b10" : "#f8fafc");
  }, [resolved]);
  useEffect(() => {
    if (!mq) return;
    const fn = () => useThemeStore.getState().refresh();
    mq.addEventListener("change", fn);
    return () => mq.removeEventListener("change", fn);
  }, []);
}

/** Lightweight Charts 调色板(移植自旧版 theme.js)。 */
export function getChartPalette(resolved: ResolvedTheme) {
  if (resolved === "light") {
    return {
      layout: { background: { color: "#ffffff" }, textColor: "#334155" },
      grid: { vertLines: { color: "#f1f5f9" }, horzLines: { color: "#f1f5f9" } },
      timeScale: { borderColor: "#e2e8f0" },
      rightPriceScale: { borderColor: "#e2e8f0" },
      candles: {
        upColor: "#089981", downColor: "#e11d48", borderVisible: false,
        wickUpColor: "#089981", wickDownColor: "#e11d48",
      },
      colors: {
        bull: "#089981", bear: "#e11d48", accent: "#2563eb", warn: "#d97706", muted: "#64748b",
        resZone: "rgba(225, 29, 72, 0.52)", supZone: "rgba(8, 153, 129, 0.52)",
      },
    };
  }
  return {
    layout: { background: { color: "#11151f" }, textColor: "#94a3b8" },
    grid: {
      vertLines: { color: "rgba(148, 163, 184, 0.07)" },
      horzLines: { color: "rgba(148, 163, 184, 0.07)" },
    },
    timeScale: { borderColor: "rgba(148, 163, 184, 0.16)" },
    rightPriceScale: { borderColor: "rgba(148, 163, 184, 0.16)" },
    candles: {
      upColor: "#089981", downColor: "#f23645", borderVisible: false,
      wickUpColor: "#089981", wickDownColor: "#f23645",
    },
    colors: {
      bull: "#089981", bear: "#f23645", accent: "#3b82f6", warn: "#f59e0b", muted: "#8b95a5",
      resZone: "rgba(242, 54, 69, 0.55)", supZone: "rgba(8, 153, 129, 0.55)",
    },
  };
}
export type ChartPalette = ReturnType<typeof getChartPalette>;

export function useChartPalette(): { resolved: ResolvedTheme; palette: ChartPalette } {
  const resolved = useThemeStore((s) => s.resolved);
  return { resolved, palette: getChartPalette(resolved) };
}
