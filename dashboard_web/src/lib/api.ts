/**
 * API 客户端：与旧版 jobs.js 的 apiGet/apiPost 语义保持一致，
 * 并在 401 时通知鉴权层弹出令牌登录页(内网访问场景)。
 */

export class ApiError extends Error {
  status: number;
  data: any;
  constructor(message: string, status: number, data: any = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.data = data;
  }
}

type UnauthorizedListener = () => void;
const unauthorizedListeners = new Set<UnauthorizedListener>();

export function onUnauthorized(fn: UnauthorizedListener): () => void {
  unauthorizedListeners.add(fn);
  return () => unauthorizedListeners.delete(fn);
}

function formatDetail(data: any, fallback: string): string {
  if (!data) return fallback;
  const d = data.detail;
  if (Array.isArray(d)) return d.map((e: any) => e.msg || JSON.stringify(e)).join("; ");
  if (d && typeof d === "object") return d.message || JSON.stringify(d);
  return d || fallback;
}

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, { credentials: "same-origin", ...init });
  if (!res.ok) {
    let data: any = null;
    try {
      data = await res.json();
    } catch {
      /* 非 JSON 响应 */
    }
    if (res.status === 401 && !url.startsWith("/api/auth/")) {
      unauthorizedListeners.forEach((fn) => fn());
    }
    throw new ApiError(formatDetail(data, `HTTP ${res.status}`), res.status, data);
  }
  return res.json() as Promise<T>;
}

export function apiGet<T = any>(url: string): Promise<T> {
  return request<T>(url);
}

export function apiPost<T = any>(url: string, body: unknown = {}): Promise<T> {
  return request<T>(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

/** 构造查询串，自动忽略 null/undefined/空串。 */
export function qs(params: Record<string, string | number | boolean | null | undefined>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === null || v === undefined || v === "") continue;
    sp.set(k, String(v));
  }
  const s = sp.toString();
  return s ? `?${s}` : "";
}
