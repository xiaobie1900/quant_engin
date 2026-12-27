/** 时间/文本格式化工具(移植自旧版 jobs.js，行为保持一致)。 */

export function fmtTsUtc(ms?: number | null): string {
  if (!ms) return "-";
  return new Date(ms).toISOString().replace("T", " ").slice(0, 16) + " UTC";
}

/** 表格/提示统一显示北京时间；API 与 SQLite 仍保持 UTC epoch ms 以保证 K 线对齐。 */
export function fmtTs(ms?: number | null): string {
  if (!ms) return "-";
  return new Date(ms + 8 * 3600_000).toISOString().replace("T", " ").slice(0, 16) + " CST";
}

export function fmtClock(ms?: number | null): string {
  if (!ms) return "--:--:--";
  return new Date(ms).toTimeString().slice(0, 8);
}

/**
 * Lightweight Charts 数值时间戳恒按 UTC 解释；这里仅在十字线与坐标轴上格式化为北京时间，
 * 不改变底层 epoch 秒(保证 marker 与 API 数据对齐)。
 */
export function makeCstChartTimeOptions(timeScaleExtra: Record<string, unknown> = {}) {
  const toCstIso = (time: any): string | null => {
    if (typeof time === "number") return new Date((time + 8 * 3600) * 1000).toISOString();
    if (time && typeof time === "object" && "year" in time) {
      const mm = String(time.month).padStart(2, "0");
      const dd = String(time.day).padStart(2, "0");
      return `${time.year}-${mm}-${dd}T00:00:00.000Z`;
    }
    return null;
  };
  return {
    localization: {
      timeFormatter: (time: any) => {
        const iso = toCstIso(time);
        return iso ? `${iso.slice(0, 10)} ${iso.slice(11, 16)} CST` : String(time ?? "");
      },
    },
    timeScale: {
      ...timeScaleExtra,
      tickMarkFormatter: (time: any, tickMarkType: number) => {
        const iso = toCstIso(time);
        if (!iso) return String(time ?? "");
        if (tickMarkType === 0) return iso.slice(0, 4);
        if (tickMarkType === 1) return iso.slice(0, 7);
        if (tickMarkType === 2) return iso.slice(5, 10);
        if (tickMarkType === 4) return iso.slice(11, 19);
        return iso.slice(11, 16);
      },
    },
  } as any;
}

/** 复制文本；非安全上下文(内网 HTTP)下 clipboard API 不可用，回退 execCommand。 */
export async function copyToClipboard(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch {
      ok = false;
    }
    ta.remove();
    return ok;
  }
}
