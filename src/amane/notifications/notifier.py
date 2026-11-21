"""任务终态通知发送器: worker 终态挂钩调用, 发送失败不影响任务状态."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import structlog
from jinja2 import Undefined
from jinja2.sandbox import SandboxedEnvironment
from structlog.contextvars import bind_contextvars, reset_contextvars

from ..config.manager import HotSettings
from ..db.models import TaskType
from ..net.recording import NOTIFICATION_SITE_TAG
from ..organize.template import resolve_metadata_category
from ..parsing import parse_file_info

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any, Protocol

    from ..db.repository import Repository

    class _RequestClient(Protocol):
        """通知只需一个能发 HTTP 请求的对象 (生产传 WebClient, 测试传桩).

        签名与 `WebClient.request` 的前缀对齐 (额外参数由实现自带默认值), 因此 WebClient
        结构性满足本协议; 桩只需实现通知实际用到的参数.
        """

        async def request(
            self,
            method: Any,
            url: str,
            *,
            headers: dict[str, str] | None = None,
            data: Any = None,
            timeout: float | None = None,
            use_proxy: bool = True,
            max_attempts: int | None = None,
        ) -> Any: ...


logger = structlog.get_logger()


def _build_environment() -> SandboxedEnvironment:
    """通知模板环境: 沙箱执行, 未定义变量渲染为空字符串 (MDC 语义), 非 autoescape —— body 由模板自行组织 JSON."""
    return SandboxedEnvironment(undefined=Undefined)


class TaskNotifier:
    """按 `notifications` 热配置向各端点发送任务终态通知.

    发送 best-effort: 渲染与出站失败仅记 warning, 不得影响任务终态 —— worker 在
    终态落库**之后**调用本发送器.
    """

    def __init__(
        self,
        get_hot: Callable[[], HotSettings],
        web: _RequestClient,
        *,
        repo: Repository | None = None,
    ) -> None:
        self._get_hot = get_hot
        self._web = web
        self._repo = repo
        self._env = _build_environment()

    async def notify_task_finished(
        self,
        task: Mapping[str, object],
        *,
        success: bool,
        error: str | None,
        started_at: str,
        duration: float,
    ) -> None:
        """向匹配的端点发送任务终态通知; 静默吞掉全部自身异常."""
        try:
            await self._notify(task, success=success, error=error, started_at=started_at, duration=duration)
        except Exception:
            logger.exception("notification send failed", task_id=task.get("id"))

    async def _notify(
        self,
        task: Mapping[str, object],
        *,
        success: bool,
        error: str | None,
        started_at: str,
        duration: float,
    ) -> None:
        hot = self._get_hot()
        if not hot.notifications.enabled:
            return
        if task.get("type") != TaskType.SCRAPE:
            return
        event = "finished" if success else "failed"
        variables = await self._build_variables(
            task, success=success, error=error, started_at=started_at, duration=duration
        )
        for index, endpoint in enumerate(hot.notifications.endpoints):
            if event not in endpoint.events:
                continue
            if endpoint.categories and variables.get("content_type") not in endpoint.categories:
                continue
            # 每个 endpoint 独立成败: 渲染与出站任一环节出错都只影响本端点.
            # 失败日志的 URL 剥离必须以**本次实际请求**的 URL 为基准: url 可能是模板,
            # RequestError 里带的却是渲染后的地址 (P2-06). 渲染失败则不请求该端点.
            try:
                requested = self._render(endpoint.url, variables)
            except Exception as exc:
                logger.warning(
                    "notification endpoint url render failed",
                    name=endpoint.name,
                    index=index,
                    error=type(exc).__name__,
                )
                continue
            try:
                await self._send_one(endpoint, requested, variables)
            except Exception as exc:
                # RequestError.__init__ 把 f"{url}: {message}" 塞进 str(exc), 首段即完整 URL;
                # hook URL 的路径段是凭据, 故只记 host 与剥掉 URL 的异常摘要 (P2-01).
                logger.warning(
                    "notification endpoint failed",
                    name=endpoint.name,
                    host=_host_of(requested),
                    error=_strip_url(exc, requested),
                )

    async def _send_one(self, endpoint, url: str, variables: dict[str, object]) -> None:
        """`url` 已由调用方渲染: 失败日志需要同一个实际请求地址."""
        headers = {"Content-Type": "application/json", **endpoint.headers}
        body: str | None = None
        if endpoint.method != "GET" and endpoint.body_template is not None:
            body = self._render(endpoint.body_template, variables)
        # site 标签让 Recorder 在 http/index.jsonl 里脱敏该请求的 URL (P2-01):
        # 通知端点 URL 的路径段是凭据, 而爬虫 URL 需原样留证.
        tokens = bind_contextvars(site=NOTIFICATION_SITE_TAG)
        try:
            await self._web.request(
                endpoint.method,
                url,
                headers=headers,
                data=body,
                timeout=endpoint.timeout,
                use_proxy=endpoint.use_proxy,
                max_attempts=1,
            )
        finally:
            reset_contextvars(**tokens)
        # 只记 host 与端点名: 自定义机器人 URL 的路径段即凭据, 不落日志 (N-07).
        logger.info("notification sent", name=endpoint.name, host=_host_of(url))

    def _render(self, template: str, variables: Mapping[str, object]) -> str:
        return self._env.from_string(template).render(**variables)

    async def _build_variables(
        self,
        task: Mapping[str, object],
        *,
        success: bool,
        error: str | None,
        started_at: str,
        duration: float,
    ) -> dict[str, object]:
        raw_payload = task.get("payload")
        payload: Mapping[str, object] = raw_payload if isinstance(raw_payload, Mapping) else {}
        variables: dict[str, object] = {
            "event": "finished" if success else "failed",
            "timestamp": datetime.now(UTC).isoformat(),
            "started_at": started_at,
            "task_id": task.get("id"),
            "duration": duration,
            "error_message": error or "",
            "number": payload.get("number", ""),
            "content_type": payload.get("content_type", ""),
            "source_path": "",
            "target_path": "",
            "title": "",
            "actor": "",
            "first_actor": "",
            "tags": "",
            "outline": "",
            "category": "",
            "subtitle": "",
            "mosaic": "",
            "resolution": "",
        }
        number = str(variables["number"] or "")
        media_file_id = payload.get("media_file_id")
        source_path: str | None = None
        if self._repo is not None and isinstance(media_file_id, int):
            try:
                media = await self._repo.get_media_file(media_file_id)
                if media is not None:
                    source_path = media.path
                    variables["source_path"] = media.path
                    number = number or media.number or ""
                    variables["number"] = number
            except Exception:
                logger.debug("notification media lookup failed", media_file_id=media_file_id)

        # 相位字段 (设计 §3.3): 有源路径时按文件路径解析, 否则只按番号文本解析.
        try:
            info = parse_file_info(source_path, text=number) if source_path else parse_file_info(text=number)
            variables["subtitle"] = "C" if info.has_subtitle else ""
            variables["mosaic"] = info.mosaic.value if info.mosaic else ""
            variables["resolution"] = info.definition or ""
        except Exception:
            logger.debug("notification parse failed", number=number)

        if self._repo is not None and number:
            try:
                meta = await self._repo.get_metadata_by_number(number)
                if meta is not None:
                    variables["title"] = meta.title or ""
                    variables["first_actor"] = (meta.actors[0] if meta.actors else "") or ""
                    variables["actor"] = variables["first_actor"]
                    variables["tags"] = ",".join(meta.tags or [])
                    variables["outline"] = meta.plot or ""
                    # {category} 经**全局** naming 的 category_rules + category_mapping 解析
                    # (库级覆盖不参与, 见 docs/user/notifications.md), 缺映射回退枚举值 (P2-02).
                    naming = self._get_hot().naming
                    variables["category"] = resolve_metadata_category(
                        meta,
                        Path(source_path) if source_path else None,
                        rules=naming.category_rules,
                        mapping=naming.category_mapping,
                    )
            except Exception:
                logger.debug("notification metadata lookup failed", number=number)
        return variables


def _host_of(url: str) -> str:
    """URL 的 scheme+hostname(+port), 用于日志 (路径段与 userinfo 都可能含凭据).

    永不抛错: 端点 URL 的书写错误 (全角冒号 / 未闭合 IPv6) 不得让本端点以外的东西失败.
    """
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return "(invalid url)"
    if host is None:
        return "(invalid url)"
    return f"{parts.scheme}://{host if port is None else f'{host}:{port}'}"


def _strip_url(exc: BaseException, url: str) -> str:
    """异常摘要剥掉 URL 路径 (RequestError 的 str() 首段即完整 URL)."""
    text = str(exc)
    if url and url in text:
        text = text.replace(url, _host_of(url))
    return text
