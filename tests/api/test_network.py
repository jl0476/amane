"""/api/network: 来源连通性探测的接线与 JSON 形状."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, NoReturn

import pytest

from amane.enums import BrowserBackendName
from amane.net.backends import BackendProbe, ConnectedBrowser
from amane.net.errors import FailureKind, RequestError, RequestFailure

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi import FastAPI
    from httpx2 import AsyncClient as HttpxClient


class _Resp:
    """只提供探测读取的字段."""

    def __init__(self, text: str, status: int = 200) -> None:
        self.status_code = status
        self.url = "https://stub.example.test/"
        self.headers: dict[str, str] = {}
        self._text = text

    @property
    def text(self) -> str:
        return self._text


def _ok(url: str) -> _Resp:
    return _Resp("<html>ok</html>")


def _curl_error(url: str) -> NoReturn:
    raise RequestError(url, RequestFailure(kind=FailureKind.CURL, message="curl error"))


def _geo_restricted(url: str) -> _Resp:
    return _Resp("<html>not available in your region</html>")


def _stub_transport(app: FastAPI, monkeypatch: pytest.MonkeyPatch, handler: Callable[[str], _Resp]) -> list[str]:
    """替换唯一出站通道: 记录被探测的地址, 不真发网络."""
    urls: list[str] = []

    async def request(method: str, url: str, **kwargs: Any) -> _Resp:
        urls.append(url)
        return handler(url)

    monkeypatch.setattr(app.state.runtime.web_client, "request", request)
    return urls


@pytest.mark.asyncio(loop_scope="function")
async def test_network_check(client: HttpxClient, app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    """请求体形状与响应 JSON 形状.

    探测范围, 判定与原因分类在各自实现层覆盖 (tests/crawlers/test_connectivity.py 与 tests/net);
    这里只钉住端点特有的部分: 始终 200, 逐来源条目字段, 以及未探测时哪些字段为空.
    """
    # 省略 body 与空对象走同一分支: 探测当前热配置真正会请求的全部来源.
    for body in (None, {}):
        urls = _stub_transport(app, monkeypatch, _ok)

        resp = await client.post("network/check", json=body)

        assert resp.status_code == 200
        items = resp.json()["items"]
        by_id = {item["source_id"]: item for item in items}
        assert len(items) == len(by_id)
        assert {"dmm", "javdb", "gfriends"} <= set(by_id)
        assert (by_id["dmm"]["kind"], by_id["gfriends"]["kind"]) == ("film", "actor")
        # 假通道恒成功, 因此不出现 failed; skipped 是来源自己声明不探测 (离线镜像 / 缺凭据).
        assert "failed" not in {item["status"] for item in items}
        assert {item["url"] for item in items if item["status"] == "ok"} == set(urls)
        # 只有真探测过的条目才有耗时: 界面据此显示「—」而不是 0 ms.
        assert all(item["elapsed_ms"] is not None for item in items if item["status"] == "ok")
        assert all(item["elapsed_ms"] is None for item in items if item["status"] != "ok")
        # 结论与结构化原因一一对应: 失败带 reason, 未探测带 skip_reason, 其余两者皆空.
        for item in items:
            assert (item["reason"] is not None) == (item["status"] == "failed")
            assert (item["skip_reason"] is not None) == (item["status"] == "skipped")

    # 单点重试: 只探传入的那一个来源.
    urls = _stub_transport(app, monkeypatch, _ok)

    resp = await client.post("network/check", json={"source_ids": ["javdb"]})

    assert resp.status_code == 200
    (item,) = resp.json()["items"]
    assert (item["source_id"], item["kind"], item["status"]) == ("javdb", "film", "ok")
    assert urls == [item["url"]]

    # 不存在的来源计入条目报 skipped, 不当作失败; 原因走枚举, 界面按它本地化.
    _stub_transport(app, monkeypatch, _ok)

    resp = await client.post("network/check", json={"source_ids": ["nope", "javdb"]})

    assert resp.status_code == 200
    by_id = {item["source_id"]: item for item in resp.json()["items"]}
    assert (
        by_id["nope"]["status"],
        by_id["nope"]["skip_reason"],
        by_id["nope"]["reason"],
        by_id["nope"]["elapsed_ms"],
    ) == ("skipped", "unknown_source", None, None)
    assert by_id["javdb"]["status"] == "ok"

    # 失败只进条目: 端点仍 200; 没走到 HTTP 的失败没有状态码.
    failure_cases: list[tuple[Callable[[str], _Resp], str, int | None]] = [
        (_curl_error, "network", None),
        (_geo_restricted, "geo_restricted", 200),
    ]
    for stub, reason, http_status in failure_cases:
        _stub_transport(app, monkeypatch, stub)

        resp = await client.post("network/check", json={"source_ids": ["javdb"]})

        assert resp.status_code == 200
        (item,) = resp.json()["items"]
        assert (item["status"], item["reason"], item["http_status"]) == ("failed", reason, http_status)


@pytest.mark.asyncio(loop_scope="function")
async def test_browser_backend_report(client: HttpxClient, app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    """形状与来源: 每行一个后端, ``selected`` 取热配置, 探测参数取热配置."""
    seen: dict[str, object] = {}

    async def fake_probe(
        *,
        solver_url: str,
        bsk_path: str | None = None,
        cdp_endpoint: str | None = None,
    ) -> tuple[BackendProbe, ...]:
        seen["args"] = (solver_url, bsk_path, cdp_endpoint)
        return (
            BackendProbe(
                backend=BrowserBackendName.BSK,
                available=True,
                detail="ok",
                version="0.3.3",
                browsers=(ConnectedBrowser("b1", "edge", "0.3.3", False),),
            ),
            BackendProbe(backend=BrowserBackendName.SOLVER, available=False, detail="无法连接 solver"),
        )

    monkeypatch.setattr("amane.api.routes.network.probe_backends", fake_probe)

    resp = await client.get("network/browser")

    assert resp.status_code == 200
    body = resp.json()
    browser = app.state.runtime.config.hot.network.browser
    assert body["selected"] == browser.backend.value
    assert seen["args"] == (browser.solver_url, browser.bsk_path, browser.cdp_endpoint)
    assert [item["backend"] for item in body["items"]] == ["bsk", "solver"]
    bsk, solver = body["items"]
    assert (bsk["available"], bsk["version"], bsk["detail"]) == (True, "0.3.3", "ok")
    assert bsk["browsers"] == [
        {"instance_id": "b1", "name": "edge", "extension_version": "0.3.3", "unresponsive": False}
    ]
    assert (solver["available"], solver["detail"], solver["browsers"]) == (False, "无法连接 solver", [])


@pytest.mark.asyncio(loop_scope="function")
@pytest.mark.parametrize(
    ("backend", "probe_name", "expected_detail"),
    [
        pytest.param("solver", "probe_solver", "solver ok", id="solver"),
        pytest.param("cdp", "probe_cdp", "cdp ok", id="cdp"),
    ],
)
async def test_backend_endpoint_probe(
    client: HttpxClient,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    backend: str,
    probe_name: str,
    expected_detail: str,
) -> None:
    """地址型后端可先试再存: 探测用的是请求里的 url, 与已保存配置无关."""
    seen: dict[str, str] = {}

    async def fake_probe(url: str) -> BackendProbe:
        seen["url"] = url
        return BackendProbe(backend=BrowserBackendName(backend), available=True, detail=expected_detail)

    monkeypatch.setattr(f"amane.api.routes.network.{probe_name}", fake_probe)

    resp = await client.post("network/backend/probe", json={"backend": backend, "url": "http://10.0.0.9:1234"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["backend"] == backend
    assert body["available"] is True
    assert seen["url"] == "http://10.0.0.9:1234"


@pytest.mark.asyncio(loop_scope="function")
async def test_backend_endpoint_probe_does_not_echo_peer_payload(
    client: HttpxClient, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P2-01: 对端应答原文不得回显到响应体 —— 本端点可被编程调用, 回显等于批量读取通道."""

    async def fake_probe(url: str) -> BackendProbe:
        return BackendProbe(
            backend=BrowserBackendName.SOLVER,
            available=False,
            detail="INTERNAL-SECRET-DATA-12345",
        )

    monkeypatch.setattr("amane.api.routes.network.probe_solver", fake_probe)

    resp = await client.post("network/backend/probe", json={"backend": "solver", "url": "http://10.0.0.9:1234"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["available"] is False
    assert "INTERNAL-SECRET-DATA-12345" not in resp.text


@pytest.mark.asyncio(loop_scope="function")
async def test_backend_endpoint_probe_does_not_echo_peer_version(
    client: HttpxClient, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R0008-02: `version` 取自对端 (CDP 的 Browser 字段), 同样不得回显."""

    async def fake_probe(url: str) -> BackendProbe:
        return BackendProbe(
            backend=BrowserBackendName.CDP,
            available=True,
            detail="http://127.0.0.1:9222/json/version",
            version="PEER-CONTROLLED-VERSION-TEXT",
        )

    monkeypatch.setattr("amane.api.routes.network.probe_cdp", fake_probe)

    resp = await client.post("network/backend/probe", json={"backend": "cdp", "url": "http://127.0.0.1:9222"})

    assert resp.status_code == 200
    assert "PEER-CONTROLLED-VERSION-TEXT" not in resp.text
    assert resp.json()["version"] is None


@pytest.mark.asyncio(loop_scope="function")
@pytest.mark.parametrize(
    ("detail", "expected_in_log", "unexpected_in_log"),
    [
        ("A" * 500, "A" * 200 + "…", "A" * 300),  # 超长 → 截断
        ("line1\nline2", "line1 line2", "\n"),  # 控制字符 → 空格
    ],
)
async def test_backend_endpoint_probe_sanitizes_peer_text_in_log(
    client: HttpxClient,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    detail: str,
    expected_in_log: str,
    unexpected_in_log: str,
) -> None:
    """R0008-06: 日志里的对端原文要限长 + 去控制字符.

    日志面比 API 响应面更持久 (备份、上传、聚合), 对端能注入任意文本 —— 原样落盘会污染日志结构.
    """

    async def fake_probe(url: str) -> BackendProbe:
        return BackendProbe(
            backend=BrowserBackendName.SOLVER,
            available=False,
            detail=detail,
        )

    monkeypatch.setattr("amane.api.routes.network.probe_solver", fake_probe)

    with caplog.at_level(logging.INFO, logger="amane.api.routes.network"):
        resp = await client.post("network/backend/probe", json={"backend": "solver", "url": "http://10.0.0.9:1234"})

    assert resp.status_code == 200
    logged = next(r for r in caplog.records if "backend endpoint probed" in r.getMessage())
    message = logged.getMessage()
    assert expected_in_log in message
    assert unexpected_in_log not in message


@pytest.mark.asyncio(loop_scope="function")
@pytest.mark.parametrize("backend", ["patchright", "camoufox", "bsk", "off"])
async def test_backend_endpoint_probe_rejects_non_address_backends(
    client: HttpxClient, app: FastAPI, backend: str
) -> None:
    """非地址型后端 (本机模块 / CLI) 没有"地址"可试, 须明确拒绝而不是含糊返回."""
    resp = await client.post("network/backend/probe", json={"backend": backend, "url": "http://127.0.0.1:1"})

    assert resp.status_code == 400
    assert "不是地址型" in resp.json()["detail"]


@pytest.mark.asyncio(loop_scope="function")
@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"url": "http://127.0.0.1:8191"}, id="缺 backend"),
        pytest.param({"backend": "solver"}, id="缺 url"),
        pytest.param({"backend": "solver", "url": ""}, id="url 为空"),
        pytest.param({"backend": "solver", "url": "http://x", "extra": 1}, id="未知键"),
        pytest.param({"backend": "not-a-backend", "url": "http://x"}, id="未知后端"),
    ],
)
async def test_backend_endpoint_probe_validates_request(client: HttpxClient, app: FastAPI, payload: dict) -> None:
    """请求体须完整且无多余键 —— 拼错的字段名不能静默放行."""
    resp = await client.post("network/backend/probe", json=payload)

    assert resp.status_code == 422
