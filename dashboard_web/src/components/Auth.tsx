import { ReactNode, useCallback, useEffect, useState } from "react";
import { apiGet, apiPost, onUnauthorized } from "@/lib/api";
import { showToast } from "@/lib/stores";

type AuthState = "loading" | "ok" | "login";

export async function logout() {
  try {
    await apiPost("/api/auth/logout", {});
  } finally {
    window.location.reload();
  }
}

/** 内网访问令牌登录闸：未配置令牌(本机回环)时直接放行；401 时自动回到登录页。 */
export function AuthGate({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>("loading");
  const [token, setToken] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const check = useCallback(async () => {
    try {
      const st = await apiGet<{ required: boolean; authenticated: boolean }>("/api/auth/status");
      setState(!st.required || st.authenticated ? "ok" : "login");
    } catch {
      // 状态接口不可用(旧后端)时放行，由具体接口自行报错
      setState("ok");
    }
  }, []);

  useEffect(() => {
    void check();
    return onUnauthorized(() => setState("login"));
  }, [check]);

  if (state === "loading") return <div className="login-screen"><span className="muted">加载中…</span></div>;
  if (state === "ok") return <>{children}</>;

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      await apiPost("/api/auth/login", { token: token.trim() });
      showToast("登录成功", "success");
      window.location.reload();
    } catch (err: any) {
      setError(err.message || "登录失败");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login-screen">
      <form className="card login-card" onSubmit={submit}>
        <div className="brand"><span className="brand-mark">QE</span><span>Quant Engine Studio</span></div>
        <div className="muted">该工作台已启用访问令牌，请输入后继续(令牌见启动命令 --token 或 QE_DASHBOARD_TOKEN)。</div>
        <input
          type="password"
          autoFocus
          autoComplete="current-password"
          placeholder="访问令牌"
          value={token}
          onChange={(e) => setToken(e.target.value)}
        />
        {error && <div className="login-error">{error}</div>}
        <button className="btn btn-primary" disabled={busy || !token.trim()} type="submit">
          {busy ? "验证中…" : "登录"}
        </button>
      </form>
    </div>
  );
}
