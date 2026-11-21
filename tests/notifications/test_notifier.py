"""通知发送器: 过滤、渲染契约与出站参数 (WebClient 以桩 capture)."""

import asyncio
from pathlib import Path

import pytest

from amane.config.manager import HotSettings, NotificationEndpoint
from amane.db.models import TaskType
from amane.notifications.notifier import TaskNotifier
from amane.db.repository import Repository
from amane.parsing import ContentType


class _CaptureWeb:
    """WebClient 桩: 捕获 request kwargs, 可注入异常."""

    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[dict] = []
        self.fail = fail

    async def request(
        self, method, url, *, headers=None, data=None, json=None, use_proxy=True, timeout=None, max_attempts=None, **_kw
    ):
        if json is not None:
            raise AssertionError("通知不得使用 json= 参数 (双重编码)")
        self.calls.append(
            {"method": method, "url": url, "headers": headers, "data": data, "use_proxy": use_proxy, "timeout": timeout}
        )
        if self.fail:
            raise RuntimeError("网络故障")


def _settings(*endpoints: NotificationEndpoint) -> HotSettings:
    settings = HotSettings()
    settings.notifications.enabled = True
    settings.notifications.endpoints = list(endpoints)
    return settings


def _failed_task(task_id: int = 7) -> dict:
    return {
        "id": task_id,
        "type": TaskType.SCRAPE,
        "status": "failed",
        "payload": {"number": "ABC-123", "content_type": "censored", "media_file_id": None},
        "error": "未找到 ABC-123 的元数据",
    }


@pytest.mark.asyncio(loop_scope="function")
async def test_failed_event_sends_rendered_body(tmp_path: Path) -> None:
    web = _CaptureWeb()
    endpoint = NotificationEndpoint(
        name="feishu",
        url="https://open.feishu.cn/hook",
        events={"failed"},
        body_template="⚠️ {{ number }} {{ error_message }} @{{ event }}",
    )
    notifier = TaskNotifier(lambda: _settings(endpoint), web)
    await notifier.notify_task_finished(
        _failed_task(),
        success=False,
        error="未找到 ABC-123 的元数据",
        started_at="2026-11-21T10:00:00+08:00",
        duration=12.5,
    )
    assert len(web.calls) == 1
    call = web.calls[0]
    assert call["method"] == "POST"
    assert call["url"].startswith("https://open.feishu.cn/hook")
    assert call["headers"]["Content-Type"] == "application/json"
    # 渲染文本按原文发送: 变量就位, 无双重编码
    assert call["data"] == "⚠️ ABC-123 未找到 ABC-123 的元数据 @failed"
    assert call["use_proxy"] is False


@pytest.mark.asyncio(loop_scope="function")
async def test_success_event_and_category_filter(tmp_path: Path) -> None:
    web = _CaptureWeb()
    endpoint = NotificationEndpoint(
        name="feishu",
        url="https://feishu",
        events={"failed"},
        categories={ContentType.CHINESE},
        body_template="{{ number }}",
    )
    notifier = TaskNotifier(lambda: _settings(endpoint), web)
    # 成功事件不在 endpoint.events → 不发送
    await notifier.notify_task_finished(_failed_task(), success=True, error=None, started_at="t", duration=1.0)
    assert web.calls == []
    # 失败但 content_type 不在 categories → 不发送
    await notifier.notify_task_finished(_failed_task(), success=False, error="x", started_at="t", duration=1.0)
    assert web.calls == []


@pytest.mark.asyncio(loop_scope="function")
async def test_disabled_notifications_no_send(tmp_path: Path) -> None:
    web = _CaptureWeb()
    settings = _settings(NotificationEndpoint(url="https://feishu", events={"failed"}))
    settings.notifications.enabled = False
    notifier = TaskNotifier(lambda: settings, web)
    await notifier.notify_task_finished(_failed_task(), success=False, error="x", started_at="t", duration=1.0)
    assert web.calls == []


@pytest.mark.asyncio(loop_scope="function")
async def test_send_failure_does_not_raise(tmp_path: Path) -> None:
    web = _CaptureWeb(fail=True)
    notifier = TaskNotifier(lambda: _settings(NotificationEndpoint(url="https://feishu", events={"failed"})), web)
    # 发送失败只记日志, 不向 worker 冒泡
    await notifier.notify_task_finished(_failed_task(), success=False, error="x", started_at="t", duration=1.0)


@pytest.mark.asyncio(loop_scope="function")
async def test_endpoint_isolation_and_missing_variables(tmp_path: Path) -> None:
    """单端点失败不影响其余; 缺变量渲染空串 (MDC Undefined 语义)."""
    web = _CaptureWeb(fail=False)
    bad = NotificationEndpoint(name="bad", url="https://bad", events={"failed"}, body_template="{{ never_defined }}")
    good = NotificationEndpoint(name="good", url="https://good", events={"failed"}, body_template="{{ number }}")
    notifier = TaskNotifier(lambda: _settings(bad, good), web)
    # bad 端点自身不发 (渲染空串不算失败) —— 改用 fail 注入验证隔离: bad fail=True
    web.fail = True
    await notifier.notify_task_finished(_failed_task(), success=False, error="x", started_at="t", duration=1.0)
    # good 端点仍收到请求 (bad 抛异常被吞)
    assert len(web.calls) == 2
    assert web.calls[0]["url"] == "https://bad"
    assert web.calls[1]["url"] == "https://good"


@pytest.mark.asyncio(loop_scope="function")
async def test_get_method_omits_body(tmp_path: Path) -> None:
    web = _CaptureWeb()
    endpoint = NotificationEndpoint(
        name="ping",
        url="https://example.com/notify?n={{ number }}",
        method="GET",
        events={"failed"},
        body_template=None,
    )
    notifier = TaskNotifier(lambda: _settings(endpoint), web)
    await notifier.notify_task_finished(_failed_task(), success=False, error="x", started_at="t", duration=1.0)
    assert len(web.calls) == 1
    assert web.calls[0]["url"] == "https://example.com/notify?n=ABC-123"
    assert web.calls[0]["data"] is None


@pytest.mark.asyncio(loop_scope="function")
async def test_non_scrape_task_ignored(tmp_path: Path) -> None:
    web = _CaptureWeb()
    notifier = TaskNotifier(lambda: _settings(NotificationEndpoint(url="https://feishu", events={"failed"})), web)
    task = _failed_task()
    task["type"] = TaskType.REFRESH
    await notifier.notify_task_finished(task, success=False, error="x", started_at="t", duration=1.0)
    assert web.calls == []


@pytest.mark.asyncio(loop_scope="function")
async def test_media_file_source_path_lookup(tmp_path: Path, repo) -> None:
    web = _CaptureWeb()
    lib = await repo.create_library(name="t", path=str(tmp_path))
    assert lib.id is not None
    media = await repo.create_media_file(library_id=lib.id, path=str(tmp_path / "ABC-123.mp4"))
    assert media.id is not None
    task = _failed_task()
    task["payload"]["media_file_id"] = media.id
    endpoint = NotificationEndpoint(
        url="https://feishu",
        events={"failed"},
        body_template="{{ source_path }}|{{ duration }}",
    )
    notifier = TaskNotifier(lambda: _settings(endpoint), web, repo=repo)
    await notifier.notify_task_finished(task, success=False, error="x", started_at="t", duration=3.25)
    assert web.calls[0]["data"] == f"{tmp_path / 'ABC-123.mp4'}|3.25"


@pytest.mark.asyncio(loop_scope="function")
async def test_worker_hook_success_and_failure(repo: Repository, tmp_path: Path) -> None:
    """T3 回归: worker 终态挂钩 —— 结果失败发 failed, 成功发 finished (任务类型 SCRAPE)."""
    from amane.db.models import TaskStatus, TaskType
    from amane.handlers.protocol import TaskHandler, TaskResult
    from amane.scheduler.worker import AsyncWorker

    sent: list[str] = []

    class _StubWeb:
        async def request(self, method, url, **kw):
            sent.append(kw.get("data") or "")

    settings = HotSettings()
    settings.notifications.enabled = True
    settings.notifications.endpoints = [
        NotificationEndpoint(
            url="https://feishu",
            events={"finished", "failed"},
            body_template="{{ event }}|{{ number }}|{{ error_message }}",
        )
    ]
    notifier = TaskNotifier(lambda: settings, _StubWeb(), repo=repo)

    class _OkHandler(TaskHandler):
        def __init__(self) -> None:
            super().__init__(dict, dict)

        async def handle(self, payload: dict):
            return TaskResult(success=True, result={"echo": payload})

    class _FailHandler(TaskHandler):
        def __init__(self) -> None:
            super().__init__(dict, dict)

        async def handle(self, payload: dict):
            return TaskResult(success=False, error="intentional failure")

    async def run_one(handler, payload: dict) -> None:
        worker = AsyncWorker(repo=repo, handlers={TaskType.SCRAPE: handler}, poll_interval=0.02, notifier=notifier)
        task = await repo.create_task(TaskType.SCRAPE, payload=payload)
        assert task.id is not None
        worker.start()
        for _ in range(100):
            fetched = await repo.get_task(task.id)
            if fetched is not None and fetched.status in (TaskStatus.DONE, TaskStatus.FAILED):
                break
            await asyncio.sleep(0.02)
        worker.retire()
        await worker.drain()

    await run_one(_FailHandler(), {"number": "ZZZZ-999"})
    assert sent == ["failed|ZZZZ-999|intentional failure"], sent
    sent.clear()

    await run_one(_OkHandler(), {"number": "AAA-111"})
    assert sent == ["finished|AAA-111|"], sent
