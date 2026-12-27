"""Dashboard access-token guard (LAN / private-network exposure protection).

设计意图(Why):
- 工作台含启动/停止实盘守护进程等高危操作；当服务绑定到非回环地址(手机经内网访问)时，
  必须启用访问令牌，避免同网段任意设备越权操作。
- 令牌可通过 ``Authorization: Bearer``、HttpOnly Cookie(``qe_token``，供 EventSource/SSE 使用，
  浏览器原生 EventSource 无法自定义 Header) 或 ``?token=`` 查询参数传入。
- 仅保护 ``/api/*``；前端静态壳无敏感数据，登录页需要能先加载。
"""

from __future__ import annotations

import hmac
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

AUTH_COOKIE = "qe_token"
_PUBLIC_API_PREFIXES = ("/api/auth/",)
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def is_loopback_host(host: str) -> bool:
    """Return True when ``host`` only accepts local connections."""
    return host.strip().lower() in _LOOPBACK_HOSTS


def _extract_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    cookie = request.cookies.get(AUTH_COOKIE)
    if cookie:
        return cookie
    return request.query_params.get("token", "")


def _token_ok(expected: str, provided: str) -> bool:
    return bool(provided) and hmac.compare_digest(expected.encode(), provided.encode())


def install_token_guard(app: FastAPI, access_token: str | None) -> None:
    """Register auth endpoints and (when a token is configured) the ``/api`` guard."""
    expected = (access_token or "").strip()

    @app.get("/api/auth/status")
    def auth_status(request: Request) -> dict[str, bool]:
        authed = (not expected) or _token_ok(expected, _extract_token(request))
        return {"required": bool(expected), "authenticated": authed}

    @app.post("/api/auth/login")
    async def auth_login(request: Request, response: Response) -> Any:
        if not expected:
            return {"required": False, "authenticated": True}
        try:
            body = await request.json()
        except Exception:
            body = {}
        provided = str((body or {}).get("token", "")).strip()
        if not _token_ok(expected, provided):
            return JSONResponse({"detail": "访问令牌无效"}, status_code=401)
        resp = JSONResponse({"required": True, "authenticated": True})
        resp.set_cookie(
            AUTH_COOKIE,
            provided,
            httponly=True,
            samesite="strict",
            max_age=30 * 24 * 3600,
        )
        return resp

    @app.post("/api/auth/logout")
    def auth_logout() -> Any:
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(AUTH_COOKIE)
        return resp

    if not expected:
        return

    @app.middleware("http")
    async def token_guard(request: Request, call_next: Any) -> Any:
        path = request.url.path
        if path.startswith("/api/") and not path.startswith(_PUBLIC_API_PREFIXES):
            if not _token_ok(expected, _extract_token(request)):
                return JSONResponse({"detail": "未授权：请先输入访问令牌"}, status_code=401)
        return await call_next(request)
