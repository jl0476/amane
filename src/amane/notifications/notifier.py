"""任务终态通知发送器: worker 终态挂钩调用, 发送失败不影响任务状态."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import structlog
from jinja2 import Environment, Undefined

from ..config.manager import HotSettings
from ..db.models import TaskType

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

_ENV = Environment(undefined=Undefined)
"""通知模板环境: 未定义变量渲染为空字符串 (MDC 语义). 非 autoescape —— body 由模板自行组织 JSON."""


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
        for endpoint in hot.notifications.endpoints:
            if event not in endpoint.events:
                continue
            if endpoint.categories and variables.get("content_type") not in endpoint.categories:
                continue
            await self._send_one(endpoint, variables)

    async def _send_one(self, endpoint, variables: dict[str, object]) -> None:
        url = self._render(endpoint.url, variables)
        headers = {"Content-Type": "application/json", **endpoint.headers}
        body: str | None = None
        if endpoint.method != "GET" and endpoint.body_template is not None:
            body = self._render(endpoint.body_template, variables)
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
        except Exception as exc:
            logger.warning("notification endpoint failed", name=endpoint.name, error=str(exc))
            return
        logger.info("notification sent", name=endpoint.name, url=url)

    def _render(self, template: str, variables: Mapping[str, object]) -> str:
        return _ENV.from_string(template).render(**variables)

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
        }
        media_file_id = payload.get("media_file_id")
        if self._repo is not None and isinstance(media_file_id, int):
            try:
                media = await self._repo.get_media_file(media_file_id)
                if media is not None:
                    variables["source_path"] = media.path
                    variables["number"] = variables["number"] or media.number or ""
            except Exception:
                logger.debug("notification media lookup failed", media_file_id=media_file_id)
        return variables
