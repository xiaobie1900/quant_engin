/**
 * Dual-theme manager (Obsidian Pro Dark / Crisp Studio Light / System)
 * with localStorage persistence and live lightweight-charts palette sync.
 */

const STORAGE_KEY = "qe_studio_theme_mode";
const listeners = new Set();
let currentMode = "dark"; // "dark" | "light" | "system"
const mediaQuery = window.matchMedia("(prefers-color-scheme: dark)");

export function resolveTheme(mode = currentMode) {
  if (mode === "system") {
    return mediaQuery.matches ? "dark" : "light";
  }
  return mode === "light" ? "light" : "dark";
}

export function getThemeMode() {
  return currentMode;
}

export function getChartPalette(resolved = resolveTheme()) {
  if (resolved === "light") {
    return {
      layout: {
        background: { color: "#ffffff" },
        textColor: "#334155",
      },
      grid: {
        vertLines: { color: "#f1f5f9" },
        horzLines: { color: "#f1f5f9" },
      },
      timeScale: { borderColor: "#e2e8f0" },
      rightPriceScale: { borderColor: "#e2e8f0" },
      candles: {
        upColor: "#089981",
        downColor: "#e11d48",
        borderVisible: false,
        wickUpColor: "#089981",
        wickDownColor: "#e11d48",
      },
      colors: {
        bull: "#089981",
        bear: "#e11d48",
        accent: "#2563eb",
        warn: "#d97706",
        muted: "#64748b",
        resZone: "rgba(225, 29, 72, 0.52)",
        supZone: "rgba(8, 153, 129, 0.52)",
      },
    };
  }
  return {
    layout: {
      background: { color: "#11151f" },
      textColor: "#94a3b8",
    },
    grid: {
      vertLines: { color: "rgba(148, 163, 184, 0.07)" },
      horzLines: { color: "rgba(148, 163, 184, 0.07)" },
    },
    timeScale: { borderColor: "rgba(148, 163, 184, 0.16)" },
    rightPriceScale: { borderColor: "rgba(148, 163, 184, 0.16)" },
    candles: {
      upColor: "#089981",
      downColor: "#f23645",
      borderVisible: false,
      wickUpColor: "#089981",
      wickDownColor: "#f23645",
    },
    colors: {
      bull: "#089981",
      bear: "#f23645",
      accent: "#3b82f6",
      warn: "#f59e0b",
      muted: "#8b95a5",
      resZone: "rgba(242, 54, 69, 0.55)",
      supZone: "rgba(8, 153, 129, 0.55)",
    },
  };
}

function applyTheme() {
  const resolved = resolveTheme();
  document.documentElement.dataset.theme = resolved;
  document.querySelectorAll("[data-theme-mode]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.themeMode === currentMode);
  });
  const palette = getChartPalette(resolved);
  for (const fn of listeners) {
    try {
      fn(resolved, palette);
    } catch (err) {
      console.error("Theme listener error:", err);
    }
  }
}

export function setThemeMode(mode) {
  currentMode = ["dark", "light", "system"].includes(mode) ? mode : "dark";
  try {
    localStorage.setItem(STORAGE_KEY, currentMode);
  } catch (_) {
    // ignore storage quota errors
  }
  applyTheme();
}

export function onThemeChange(callback) {
  listeners.add(callback);
  return () => listeners.delete(callback);
}

export function initTheme() {
  try {
    const saved = localStorage.getItem(STORAGE_KEY);
    if (saved && ["dark", "light", "system"].includes(saved)) {
      currentMode = saved;
    }
  } catch (_) {
    currentMode = "dark";
  }

  document.querySelectorAll("[data-theme-mode]").forEach((btn) => {
    btn.addEventListener("click", () => setThemeMode(btn.dataset.themeMode));
  });

  mediaQuery.addEventListener("change", () => {
    if (currentMode === "system") {
      applyTheme();
    }
  });

  applyTheme();
}
