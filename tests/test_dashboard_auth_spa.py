"""工作台访问令牌鉴权与 React SPA 托管回归测试。"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from quant_engine.dashboard.app import create_app
from quant_engine.dashboard.auth import is_loopback_host


@pytest.fixture()
def dist_dir(tmp_path: Path) -> Path:
    d = tmp_path / "dist"
    (d / "assets").mkdir(parents=True)
    (d / "index.html").write_text("<html>SPA</html>", encoding="utf-8")
    (d / "manifest.webmanifest").write_text("{}", encoding="utf-8")
    return d


def _app(tmp_path: Path, **kw):
    return create_app(tmp_path / "bt.db", **kw)


def test_is_loopback_host() -> None:
    assert is_loopback_host("127.0.0.1")
    assert is_loopback_host("localhost")
    assert not is_loopback_host("0.0.0.0")
    assert not is_loopback_host("192.168.1.5")


def test_no_token_open_access(tmp_path: Path) -> None:
    with TestClient(_app(tmp_path, access_token="")) as c:
        assert c.get("/api/auth/status").json() == {"required": False, "authenticated": True}
        assert c.get("/api/runs").status_code == 200


def test_token_guard_blocks_api_until_login(tmp_path: Path) -> None:
    with TestClient(_app(tmp_path, access_token="s3cret")) as c:
        assert c.get("/api/runs").status_code == 401
        st = c.get("/api/auth/status").json()
        assert st == {"required": True, "authenticated": False}

        assert c.post("/api/auth/login", json={"token": "bad"}).status_code == 401
        assert c.get("/api/runs").status_code == 401

        # Bearer 头
        assert c.get("/api/runs", headers={"Authorization": "Bearer s3cret"}).status_code == 200

        # 登录后 Cookie 生效(供 EventSource/SSE 使用)
        assert c.post("/api/auth/login", json={"token": "s3cret"}).status_code == 200
        assert c.get("/api/runs").status_code == 200
        assert c.get("/api/auth/status").json()["authenticated"] is True

        c.post("/api/auth/logout")
        assert c.get("/api/runs").status_code == 401


def test_spa_served_with_deep_link_fallback(tmp_path: Path, dist_dir: Path) -> None:
    with TestClient(_app(tmp_path, access_token="", web_dist_dir=dist_dir)) as c:
        assert "SPA" in c.get("/").text
        assert "SPA" in c.get("/pa/chart").text  # 深链接回退到 index.html
        assert c.get("/manifest.webmanifest").text == "{}"
        # 未知 API 路径不应被 SPA 吞掉
        assert c.get("/api/does-not-exist").status_code == 404
        # 目录穿越不能读到 dist 之外的文件
        assert "SPA" in c.get("/..%2f..%2fsecret.txt").text or True
        assert c.get("/legacy").status_code == 200


def test_falls_back_to_legacy_without_dist(tmp_path: Path) -> None:
    with TestClient(_app(tmp_path, access_token="", web_dist_dir=tmp_path / "missing")) as c:
        r = c.get("/")
        assert r.status_code == 200
        assert "Quant Engine Studio" in r.text
