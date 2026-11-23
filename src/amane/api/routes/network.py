"""来源连通性探测. 不进入任务队列: 结果要立刻回到用户手里, 也不该占用 worker 名额."""

from __future__ import annotations

import structlog
from fastapi import APIRouter, HTTPException

from ...crawlers.connectivity import ConnectivityChecker, SourceCheck
from ...enums import BrowserBackendName
from ...net.backends import BackendProbe, probe_backends, probe_cdp, probe_solver
from ..deps import RuntimeDep
from ..models import (
    BackendEndpointProbeRequest,
    BackendEndpointProbeResponse,
    BrowserBackendItemResponse,
    BrowserBackendReportResponse,
    BrowserInstanceResponse,
    ConnectivityCheckRequest,
    ConnectivityItemResponse,
    ConnectivityReportResponse,
)

router = APIRouter(prefix="/network", tags=["network"])
logger = structlog.get_logger(__name__)

_PEER_TEXT_LIMIT = 200
"""对端文本进日志的长度上限."""


def _sanitize_peer_text(value: str | None) -> str | None:
    """对端可控文本进日志前清洗: 去控制字符 + 限长.

    对端能注入任意文本 (含换行、控制字符); 日志面比 API 响应面更持久 (备份、上传、聚合),
    注入内容会污染日志结构.
    """
    if value is None:
        return None
    cleaned = "".join(ch if ch.isprintable() else " " for ch in value).strip()
    if len(cleaned) > _PEER_TEXT_LIMIT:
        return cleaned[:_PEER_TEXT_LIMIT] + "…"
    return cleaned


def _item(check: SourceCheck) -> ConnectivityItemResponse:
    outcome = check.outcome
    return ConnectivityItemResponse(
        source_id=check.source_id,
        name=check.name,
        kind=check.kind,
        status=outcome.status,
        url=outcome.url,
        http_status=outcome.http_status,
        reason=outcome.reason,
        skip_reason=outcome.skip_reason,
        detail=outcome.detail,
        elapsed_ms=check.elapsed_ms,
    )


def _backend_item(probe: BackendProbe) -> BrowserBackendItemResponse:
    return BrowserBackendItemResponse(
        backend=probe.backend,
        available=probe.available,
        detail=probe.detail,
        version=probe.version,
        browsers=[
            BrowserInstanceResponse(
                instance_id=browser.instance_id,
                name=browser.name,
                extension_version=browser.extension_version,
                unresponsive=browser.unresponsive,
            )
            for browser in probe.browsers
        ],
    )


@router.get("/browser", response_model=BrowserBackendReportResponse)
async def browser_backends(runtime: RuntimeDep) -> BrowserBackendReportResponse:
    """探测各浏览器后端是否可用于本实例.

    结论就是响应体, 端点始终 200; ``selected`` 由当前热配置给出, 界面据此标出「已选但不可用」.
    """
    browser = runtime.config.hot.network.browser
    probes = await probe_backends(
        solver_url=browser.solver_url,
        bsk_path=browser.bsk_path,
        cdp_endpoint=browser.cdp_endpoint,
    )
    return BrowserBackendReportResponse(
        selected=browser.backend,
        items=[_backend_item(probe) for probe in probes],
    )


@router.post("/backend/probe", response_model=BackendEndpointProbeResponse)
async def probe_backend_endpoint(req: BackendEndpointProbeRequest) -> BackendEndpointProbeResponse:
    """探测一个地址型后端 (solver / cdp), **不读也不写**已保存的配置.

    设置页填完地址即可先试再存: 探测的是请求里的 url, 与热配置无关.
    只支持带地址的后端 —— patchright / camoufox 是本机模块, bsk 是本机 CLI, 它们的可用性
    由 ``GET /api/network/browser`` 一次性给出.
    """
    if req.backend == BrowserBackendName.SOLVER:
        probe = await probe_solver(req.url)
    elif req.backend == BrowserBackendName.CDP:
        probe = await probe_cdp(req.url)
    else:
        raise HTTPException(
            status_code=400,
            detail="该后端不是地址型, 请用「网络 → 浏览器渲染」面板的可用性列表查看.",
        )
    # 对端应答原文只进服务端日志, 不回显到响应体: 本端点可被编程调用, 回显等于
    # 提供一条批量读取"任意地址回了什么"的通道 (含对端注入的任意文本).
    logger.info(
        "backend endpoint probed",
        backend=str(probe.backend),
        available=probe.available,
        detail=_sanitize_peer_text(probe.detail),
    )
    # `version` 同样取自对端 (CDP 的 Browser 字段), 属对端可控文本 —— 不回显.
    return BackendEndpointProbeResponse(
        backend=probe.backend,
        available=probe.available,
        detail=None if probe.available else "不可用, 详见服务日志",
        version=None,
    )


@router.post("/check", response_model=ConnectivityReportResponse)
async def check_connectivity(
    runtime: RuntimeDep,
    req: ConnectivityCheckRequest | None = None,
) -> ConnectivityReportResponse:
    """探测来源连通性.

    单个来源失败只体现在自己的条目里, 端点始终 200 — 与 ``GET /api/system/release`` 同一取向:
    探测结果本身就是响应体, 用 5xx 表达「上游不通」会让前端无法展示逐来源原因.
    """
    checker = ConnectivityChecker(runtime.factory, runtime.config.hot, runtime.plugin_manager)
    checks = await checker.check(req.source_ids if req is not None else None)
    return ConnectivityReportResponse(items=[_item(check) for check in checks])
