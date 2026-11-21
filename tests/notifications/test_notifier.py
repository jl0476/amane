"""通知发送器: 过滤、渲染契约与出站参数 (WebClient 以桩 capture)."""

import asyncio
import json
from pathlib import Path

import pytest
import structlog
from structlog.contextvars import bind_contextvars, reset_contextvars

from amane.config.manager import HotSettings, NotificationEndpoint
from amane.db.models import TaskType
from amane.db.repository import Repository
from amane.net.errors import RequestError
from amane.net.recording import NOTIFICATION_SITE_TAG
from amane.notifications.notifier import TaskNotifier
from amane.observability.recorder import Recorder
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
            {
                "method": method,
                "url": url,
                "headers": headers,
                "data": data,
                "use_proxy": use_proxy,
                "timeout": timeout,
                "max_attempts": max_attempts,
            }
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
    """出站失败不影响其余端点; 缺变量渲染空串 (MDC Undefined 语义).

    渲染期失败 (而非出站失败) 的隔离由 test_one_endpoint_render_failure_does_not_block_others
    与 test_bad_url_template_does_not_block_others 覆盖.
    """
    web = _CaptureWeb(fail=True)
    bad = NotificationEndpoint(name="bad", url="https://bad", events={"failed"}, body_template="{{ never_defined }}")
    good = NotificationEndpoint(name="good", url="https://good", events={"failed"}, body_template="{{ number }}")
    notifier = TaskNotifier(lambda: _settings(bad, good), web)
    await notifier.notify_task_finished(_failed_task(), success=False, error="x", started_at="t", duration=1.0)
    # 两个端点都被请求 (出站异常逐个吞掉), 且缺变量未抛错
    assert [call["url"] for call in web.calls] == ["https://bad", "https://good"]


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


@pytest.mark.asyncio(loop_scope="function")
async def test_events_filter_independent_of_categories() -> None:
    """N-06(1): events 过滤须独立可测 —— 不带 categories 时 finished 端点不得收到 failed."""
    web = _CaptureWeb()
    endpoint = NotificationEndpoint(url="https://feishu", events={"finished"}, body_template="{{ number }}")
    notifier = TaskNotifier(lambda: _settings(endpoint), web)
    await notifier.notify_task_finished(_failed_task(), success=False, error="x", started_at="t", duration=1.0)
    assert web.calls == []  # 只有 events 过滤能解释这个空结果


@pytest.mark.asyncio(loop_scope="function")
async def test_send_uses_single_attempt() -> None:
    """N-06(2): 通知不重试 —— max_attempts 必须是 1."""
    web = _CaptureWeb()
    notifier = TaskNotifier(
        lambda: _settings(NotificationEndpoint(url="https://feishu", events={"failed"}, body_template="{{ number }}")),
        web,
    )
    await notifier.notify_task_finished(_failed_task(), success=False, error="x", started_at="t", duration=1.0)
    assert web.calls[0]["max_attempts"] == 1


@pytest.mark.asyncio(loop_scope="function")
async def test_get_with_body_template_still_omits_body() -> None:
    """N-06(3): GET 即使配了 body_template 也不发 body (守卫须真实存在)."""
    web = _CaptureWeb()
    endpoint = NotificationEndpoint(
        url="https://example.com/ping", method="GET", events={"failed"}, body_template="{{ number }}"
    )
    notifier = TaskNotifier(lambda: _settings(endpoint), web)
    await notifier.notify_task_finished(_failed_task(), success=False, error="x", started_at="t", duration=1.0)
    assert web.calls[0]["data"] is None


@pytest.mark.asyncio(loop_scope="function")
async def test_one_endpoint_render_failure_does_not_block_others() -> None:
    """N-02 回归: 前一个端点渲染抛错时, 后续端点仍被请求."""
    web = _CaptureWeb()
    bad = NotificationEndpoint(name="bad", url="https://bad", events={"failed"}, body_template="{{ number / 0 }}")
    good = NotificationEndpoint(name="good", url="https://good", events={"failed"}, body_template="{{ number }}")
    notifier = TaskNotifier(lambda: _settings(bad, good), web)
    await notifier.notify_task_finished(_failed_task(), success=False, error="x", started_at="t", duration=1.0)
    assert [call["url"] for call in web.calls] == ["https://good"]


@pytest.mark.asyncio(loop_scope="function")
async def test_bad_url_template_does_not_block_others() -> None:
    """N-02 回归: 坏 URL 模板同样不阻断其余端点."""
    web = _CaptureWeb()
    bad = NotificationEndpoint(
        name="bad", url="https://bad/{{ number / 0 }}", events={"failed"}, body_template="{{ number }}"
    )
    good = NotificationEndpoint(name="good", url="https://good", events={"failed"}, body_template="{{ number }}")
    notifier = TaskNotifier(lambda: _settings(bad, good), web)
    await notifier.notify_task_finished(_failed_task(), success=False, error="x", started_at="t", duration=1.0)
    assert [call["url"] for call in web.calls] == ["https://good"]


@pytest.mark.asyncio(loop_scope="function")
async def test_sent_log_keeps_credentials_out(capsys: pytest.CaptureFixture[str]) -> None:
    """N-07 回归: 发送日志只记 scheme+host, hook 路径段 (凭据) 不得进日志.

    structlog 走 PrintLogger (stdout), caplog 抓不到, 故用 capsys.
    """
    secret = "https://open.feishu.cn/open-apis/bot/v2/hook/AAAA-BBBB-SECRET-TOKEN"
    web = _CaptureWeb()
    notifier = TaskNotifier(lambda: _settings(NotificationEndpoint(name="feishu", url=secret, events={"failed"})), web)
    await notifier.notify_task_finished(_failed_task(), success=False, error="x", started_at="t", duration=1.0)
    text = capsys.readouterr().out
    assert "AAAA-BBBB-SECRET-TOKEN" not in text
    assert "https://open.feishu.cn" in text


@pytest.mark.asyncio(loop_scope="function")
async def test_send_failure_log_keeps_credentials_out(capsys: pytest.CaptureFixture[str]) -> None:
    """P2-01 回归: 出站失败日志同样不得含 hook 路径 (真实 RequestError 会把 URL 拼进 str)."""
    secret = "https://open.feishu.cn/open-apis/bot/v2/hook/AAAA-BBBB-SECRET-TOKEN"

    class _FailingWeb:
        async def request(self, method, url, **_kw):
            raise RequestError(url, "HTTP 400")

    notifier = TaskNotifier(
        lambda: _settings(NotificationEndpoint(name="feishu", url=secret, events={"failed"})), _FailingWeb()
    )
    await notifier.notify_task_finished(_failed_task(), success=False, error="x", started_at="t", duration=1.0)
    text = capsys.readouterr().out
    assert "AAAA-BBBB-SECRET-TOKEN" not in text
    assert "https://open.feishu.cn" in text


def test_notification_http_exchange_url_redacted(tmp_path: Path) -> None:
    """P2-01 回归: site=notification 的 http 交换落盘时 URL 与 error 都只留 scheme+host."""
    secret = "https://open.feishu.cn/open-apis/bot/v2/hook/AAAA-BBBB-SECRET-TOKEN"
    recorder = Recorder(tmp_path, task_id=1)
    tokens = bind_contextvars(site=NOTIFICATION_SITE_TAG)
    try:
        recorder.record_http(
            method="POST",
            url=secret,
            status=None,
            error=f"{secret}: HTTP 400",
            content_type=None,
            body=None,
            elapsed_ms=1,
        )
    finally:
        reset_contextvars(**tokens)
    recorder._flush_http(tmp_path / "http")
    line = (tmp_path / "http" / "index.jsonl").read_text(encoding="utf-8").strip()
    assert "AAAA-BBBB-SECRET-TOKEN" not in line
    assert json.loads(line)["url"].startswith("https://open.feishu.cn")


def test_non_notification_http_exchange_url_kept(tmp_path: Path) -> None:
    """对照: 爬虫交换的 URL 必须原样留证, 不得被通知脱敏波及."""
    recorder = Recorder(tmp_path, task_id=1)
    recorder.record_http(
        method="GET",
        url="https://www.javbus.com/search/ABC-123",
        status=200,
        error=None,
        content_type="text/html",
        body=None,
        elapsed_ms=1,
    )
    recorder._flush_http(tmp_path / "http")
    line = (tmp_path / "http" / "index.jsonl").read_text(encoding="utf-8").strip()
    assert json.loads(line)["url"] == "https://www.javbus.com/search/ABC-123"


@pytest.mark.asyncio(loop_scope="function")
async def test_notifier_binds_notification_site_tag() -> None:
    """P2-01 回归 (端到端): notifier 发出的请求必须带 site=notification, 否则 Recorder 无从脱敏."""
    seen: list[str | None] = []

    class _TagCapturingWeb:
        async def request(self, method, url, **_kw):
            seen.append(structlog.contextvars.get_contextvars().get("site"))

    notifier = TaskNotifier(
        lambda: _settings(NotificationEndpoint(name="feishu", url="https://open.feishu.cn/hook/X", events={"failed"})),
        _TagCapturingWeb(),
    )
    await notifier.notify_task_finished(_failed_task(), success=False, error="x", started_at="t", duration=1.0)
    assert seen == [NOTIFICATION_SITE_TAG]
    # 发送后标签必须还原, 不得泄漏到后续请求 (任务内还有别的出站).
    assert structlog.contextvars.get_contextvars().get("site") != NOTIFICATION_SITE_TAG


@pytest.mark.asyncio(loop_scope="function")
async def test_scrape_metadata_variables_populated(repo: Repository, tmp_path: Path) -> None:
    """N-05 回归: 设计 §3.3 声明的 metadata 与相位变量实际有值."""
    web = _CaptureWeb()
    lib = await repo.create_library(name="t", path=str(tmp_path))
    assert lib.id is not None
    media = await repo.create_media_file(library_id=lib.id, path=str(tmp_path / "ABC-123-破解-C-1080p.mp4"))
    assert media.id is not None
    await repo.upsert_metadata(
        number="ABC-123",
        content_type=ContentType.CENSORED,
        title="作品名",
        actors=["演员甲"],
        tags=["标签一", "标签二"],
        plot="简介文本",
    )
    task = _failed_task()
    task["payload"]["media_file_id"] = media.id
    endpoint = NotificationEndpoint(
        url="https://feishu",
        events={"failed"},
        body_template=(
            "{{ title }}|{{ actor }}|{{ first_actor }}|{{ tags }}|{{ outline }}|"
            "{{ category }}|{{ subtitle }}|{{ mosaic }}|{{ resolution }}"
        ),
    )
    notifier = TaskNotifier(lambda: _settings(endpoint), web, repo=repo)
    await notifier.notify_task_finished(task, success=False, error="x", started_at="t", duration=1.0)
    body = web.calls[0]["data"]
    assert body == "作品名|演员甲|演员甲|标签一,标签二|简介文本|censored|C|cracked|1080p", body


@pytest.mark.asyncio(loop_scope="function")
async def test_category_follows_naming_mapping(repo: Repository, tmp_path: Path) -> None:
    """P2-02 回归: {category} 经全局 naming 的 category_mapping 解析 (不是英文枚举)."""
    web = _CaptureWeb()
    lib = await repo.create_library(name="t", path=str(tmp_path))
    assert lib.id is not None
    await repo.upsert_metadata(number="ABC-123", content_type=ContentType.CENSORED, title="作品名")
    settings = _settings(NotificationEndpoint(url="https://feishu", events={"failed"}, body_template="{{ category }}"))
    settings.naming.category_mapping = {"censored": "日本有码"}
    notifier = TaskNotifier(lambda: settings, web, repo=repo)
    await notifier.notify_task_finished(_failed_task(), success=False, error="x", started_at="t", duration=1.0)
    assert web.calls[0]["data"] == "日本有码", web.calls[0]["data"]


@pytest.mark.asyncio(loop_scope="function")
async def test_category_falls_back_to_enum_without_mapping(repo: Repository, tmp_path: Path) -> None:
    """映射缺键时回退枚举值 (与命名管线 resolve_category 的既有行为一致)."""
    web = _CaptureWeb()
    lib = await repo.create_library(name="t", path=str(tmp_path))
    assert lib.id is not None
    await repo.upsert_metadata(number="ABC-123", content_type=ContentType.CENSORED, title="作品名")
    settings = _settings(NotificationEndpoint(url="https://feishu", events={"failed"}, body_template="{{ category }}"))
    settings.naming.category_mapping = {"uncensored": "日本无码"}
    notifier = TaskNotifier(lambda: settings, web, repo=repo)
    await notifier.notify_task_finished(_failed_task(), success=False, error="x", started_at="t", duration=1.0)
    assert web.calls[0]["data"] == "censored", web.calls[0]["data"]


@pytest.mark.asyncio(loop_scope="function")
async def test_worker_hook_on_handler_crash(repo: Repository, tmp_path: Path) -> None:
    """N-01 回归: handler 抛异常 (崩溃形态) 也必须发 failed 通知."""
    from amane.db.models import TaskStatus, TaskType
    from amane.handlers.protocol import TaskHandler
    from amane.scheduler.worker import AsyncWorker

    sent: list[str] = []

    class _StubWeb:
        async def request(self, method, url, **kw):
            sent.append(kw.get("data") or "")

    settings = HotSettings()
    settings.notifications.enabled = True
    settings.notifications.endpoints = [
        NotificationEndpoint(
            url="https://feishu", events={"finished", "failed"}, body_template="{{ event }}|{{ error_message }}"
        )
    ]
    notifier = TaskNotifier(lambda: settings, _StubWeb(), repo=repo)

    class _CrashHandler(TaskHandler):
        def __init__(self) -> None:
            super().__init__(dict, dict)

        async def handle(self, payload: dict):
            raise RuntimeError("handler exploded")

    worker = AsyncWorker(repo=repo, handlers={TaskType.SCRAPE: _CrashHandler()}, poll_interval=0.02, notifier=notifier)
    task = await repo.create_task(TaskType.SCRAPE, payload={"number": "ZZZZ-999"})
    assert task.id is not None
    worker.start()
    for _ in range(100):
        fetched = await repo.get_task(task.id)
        if fetched is not None and fetched.status in (TaskStatus.DONE, TaskStatus.FAILED):
            break
        await asyncio.sleep(0.02)
    worker.retire()
    await worker.drain()

    assert sent == ["failed|handler exploded"], sent


def test_notification_credentials_redacted_in_exports() -> None:
    """N-07 回归: 通知端点凭据 (hook URL 路径 / headers) 在脱敏与导出判据里被处理."""
    from amane.observability.redact import hot_slice_for_task, needs_secrets_file, redact_hot

    hot = HotSettings().model_dump(mode="json")
    hot["notifications"] = {
        "enabled": True,
        "endpoints": [
            {
                "name": "feishu",
                "method": "POST",
                "url": "https://open.feishu.cn/open-apis/bot/v2/hook/SECRET-TOKEN-1234",
                "events": ["failed"],
                "categories": [],
                "headers": {"Authorization": "Bearer secret-value"},
                "body_template": None,
                "timeout": 10.0,
                "use_proxy": False,
            }
        ],
    }
    # organize 任务切片保留 notifications → redact 后凭据不得是原文
    sliced = hot_slice_for_task(hot, "organize")
    assert "notifications" in sliced
    redacted = redact_hot(sliced)
    endpoint = redacted["notifications"]["endpoints"][0]
    assert "SECRET-TOKEN-1234" not in endpoint["url"]
    assert endpoint["url"].startswith("https://open.feishu.cn")
    assert "secret-value" not in str(endpoint["headers"])

    # 导出判据须识别为含密钥
    assert needs_secrets_file(hot) is True


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        pytest.param("https://open.feishu.cn/hook/S", "https://open.feishu.cn", id="常规"),
        pytest.param("https://user:pass@hooks.example.com/P", "https://hooks.example.com", id="剔除 userinfo"),
        pytest.param("https://hooks.example.com:8443/P", "https://hooks.example.com:8443", id="保留合法端口"),
        pytest.param("https://hooks.example.com:99999/P", "(invalid url)", id="端口越界"),
        pytest.param("http://host:8o80/P", "(invalid url)", id="端口非数字"),
        pytest.param("not a url", "(invalid url)", id="非 URL"),
        pytest.param("https://open.feishu.cn：8080/hook/S", "(invalid url)", id="全角冒号"),
        pytest.param("https://[::1/hook/S", "(invalid url)", id="IPv6 未闭合"),
    ],
)
def test_host_of_drops_credentials(url: str, expected: str) -> None:
    """O-08 / P2-05 回归: host 字段不得含 userinfo, 且 urlsplit 拒绝的 netloc 也不得抛错."""
    from amane.notifications.notifier import _host_of

    assert _host_of(url) == expected


@pytest.mark.asyncio(loop_scope="function")
async def test_malformed_endpoint_url_does_not_skip_others(capsys: pytest.CaptureFixture[str]) -> None:
    """P2-05 回归: 坏端点 (urlsplit 拒绝的 netloc) 不得让后续合格端点被跳过."""
    web = _CaptureWeb()
    bad = NotificationEndpoint(
        name="bad", url="https://open.feishu.cn：8080/hook/SECRET", events={"failed"}, body_template="{{ number }}"
    )
    good = NotificationEndpoint(name="good", url="https://good/hook", events={"failed"}, body_template="{{ number }}")
    notifier = TaskNotifier(lambda: _settings(bad, good), web)
    await notifier.notify_task_finished(_failed_task(), success=False, error="x", started_at="t", duration=1.0)
    assert [call["url"] for call in web.calls] == [bad.url, "https://good/hook"]
    out = capsys.readouterr().out
    assert "SECRET" not in out


@pytest.mark.asyncio(loop_scope="function")
async def test_templated_endpoint_url_failure_strips_rendered_url(capsys: pytest.CaptureFixture[str]) -> None:
    """P2-06 回归: 失败日志须以渲染后的 URL 剥离, 不能拿模板串去匹配."""

    class _FailingWeb:
        async def request(self, method, url, **_kw):
            raise RequestError(url, "HTTP 400")

    endpoint = NotificationEndpoint(
        name="tpl",
        url="https://open.feishu.cn/open-apis/bot/v2/hook/TPL-SECRET-TOKEN?n={{ number }}",
        events={"failed"},
        body_template="{{ number }}",
    )
    notifier = TaskNotifier(lambda: _settings(endpoint), _FailingWeb())
    await notifier.notify_task_finished(_failed_task(), success=False, error="x", started_at="t", duration=1.0)
    out = capsys.readouterr().out
    assert "TPL-SECRET-TOKEN" not in out, out
    assert "open.feishu.cn" in out
