"""任务可观测会话 / 导出 表测试."""

import json
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
import structlog

from amane.config import HotSettings
from amane.config.manager import NotificationEndpoint
from amane.crawlers.block import FailureReason
from amane.db.models import Task, TaskStatus, TaskType
from amane.enums import SiteName
from amane.net import reset_skip_http_body, set_skip_http_body
from amane.observability.export import build_record_zip
from amane.observability.models import (
    OUTCOME_DETAIL_LIMIT,
    SECRETS_HOT_FILENAME,
    CaptureReason,
    SiteOutcomeKind,
)
from amane.observability.recorder import Recorder, _LogOnly, task_dir_for


@pytest.fixture
def task() -> Task:
    return Task(
        id=42,
        type=TaskType.SCRAPE,
        status=TaskStatus.RUNNING,
        payload={"number": "SSIS-497", "content_type": "censored"},
        priority=0,
    )


def test_recorder_failure_keeps_http(tmp_path: Path, task: Task):
    hot = HotSettings()
    hot.scraping.site_config[SiteName.JAVDB].cookie = {"session": "secret"}
    rec = Recorder.begin(tmp_path, task, hot)
    rec.update_summary(eligible_sites=["javdb"], sites_queried=["javdb"])
    rec.record_site_outcome(site="javdb", outcome=SiteOutcomeKind.FAILED, reason=FailureReason.NO_USABLE_METADATA)
    structlog.contextvars.bind_contextvars(site="javdb")
    try:
        rec.record_http(
            method="GET",
            url="https://example.com/search",
            status=200,
            error=None,
            content_type="text/html",
            body=b"<html>ok</html>",
            elapsed_ms=12,
        )
    finally:
        structlog.contextvars.unbind_contextvars("site")
    task.status = TaskStatus.FAILED
    task.error = "No metadata found"
    rec.finalize(task, success=False, error=task.error, debug_capture=False)

    root = task_dir_for(tmp_path, 42)
    manifest = json.loads((root / "manifest.json").read_text())
    assert manifest["http_captured"] is True
    assert manifest["capture_reason"] == CaptureReason.FAILURE
    assert manifest["redacted"] is True
    assert (root / "http" / "index.jsonl").is_file()
    idx = json.loads((root / "http" / "index.jsonl").read_text().splitlines()[0])
    assert idx["site"] == "javdb"
    assert (root / "task.log").is_file()
    cfg = json.loads((root / "config.hot.json").read_text())
    assert "watcher" not in cfg
    assert "worker" not in cfg
    assert cfg["scraping"]["site_config"]["javdb"]["cookie"]["session"] == "***"
    secrets = json.loads((root / SECRETS_HOT_FILENAME).read_text())
    assert secrets["scraping"]["site_config"]["javdb"]["cookie"]["session"] == "secret"
    summary = json.loads((root / "summary.json").read_text())
    assert "error" not in summary
    assert "number" not in summary
    assert summary["sites_queried"] == ["javdb"]
    assert summary["outcomes"]["javdb"]["outcome"] == "failed"
    assert summary["outcomes"]["javdb"]["reason"] == "no_usable_metadata"


def test_recorder_omits_secrets_when_none(tmp_path: Path, task: Task):
    rec = Recorder.begin(tmp_path, task, HotSettings())
    task.status = TaskStatus.FAILED
    rec.finalize(task, success=False, error="boom", debug_capture=False)
    root = task_dir_for(tmp_path, 42)
    assert not (root / SECRETS_HOT_FILENAME).exists()
    cfg = json.loads((root / "config.hot.json").read_text())
    assert set(cfg.keys()) == {"scraping", "network", "llm", "r18", "plugins"}


def test_recorder_success_discards_http_unless_debug(tmp_path: Path, task: Task):
    rec = Recorder.begin(tmp_path, task, HotSettings())
    rec.record_http(
        method="GET",
        url="https://example.com/a",
        status=200,
        error=None,
        content_type="text/html",
        body=b"<html/>",
        elapsed_ms=1,
    )
    task.status = TaskStatus.DONE
    rec.finalize(task, success=True, error=None, debug_capture=False)
    root = task_dir_for(tmp_path, 42)
    manifest = json.loads((root / "manifest.json").read_text())
    assert manifest["http_captured"] is False
    assert not (root / "http").exists()


def test_recorder_success_keeps_http_with_debug(tmp_path: Path, task: Task):
    rec = Recorder.begin(tmp_path, task, HotSettings())
    rec.record_http(
        method="GET",
        url="https://example.com/a",
        status=200,
        error=None,
        content_type="text/html",
        body=b"<html/>",
        elapsed_ms=1,
    )
    task.status = TaskStatus.DONE
    rec.finalize(task, success=True, error=None, debug_capture=True)
    root = task_dir_for(tmp_path, 42)
    manifest = json.loads((root / "manifest.json").read_text())
    assert manifest["http_captured"] is True
    assert manifest["capture_reason"] == CaptureReason.DEBUG_FLAG


def test_build_record_zip_redacted_by_default(tmp_path: Path, task: Task):
    task.type = TaskType.ORGANIZE  # 非 scrape 切片保留 subtitle 节, 使 cookie 进入记录配置
    hot = HotSettings()
    hot.llm.api_key = "sk-secret"
    hot.subtitle.sources[0].cookie = "PHPSESSID=secret"
    rec = Recorder.begin(tmp_path, task, hot)
    task.status = TaskStatus.FAILED
    rec.finalize(task, success=False, error="boom", debug_capture=False)

    data = build_record_zip(tmp_path, 42, include_secrets=False)
    with zipfile.ZipFile(BytesIO(data)) as zf:
        names = zf.namelist()
        assert all(SECRETS_HOT_FILENAME not in n for n in names)
        raw = zf.read("task-42/config.hot.json")
        assert b"PHPSESSID=secret" not in raw
        cfg = json.loads(raw)
        assert cfg["llm"]["api_key"] == "***"
        assert cfg["subtitle"]["sources"][0]["cookie"] == "***"
        man = json.loads(zf.read("task-42/manifest.json"))
        assert man["redacted"] is True


def test_build_record_zip_include_secrets(tmp_path: Path, task: Task):
    task.type = TaskType.ORGANIZE  # 非 scrape 切片保留 subtitle 节, 使 cookie 进入记录配置
    hot = HotSettings()
    hot.llm.api_key = "sk-secret"
    hot.subtitle.sources[0].cookie = "PHPSESSID=secret"
    rec = Recorder.begin(tmp_path, task, hot)
    task.status = TaskStatus.FAILED
    rec.finalize(task, success=False, error="boom", debug_capture=False)

    data = build_record_zip(tmp_path, 42, include_secrets=True)
    with zipfile.ZipFile(BytesIO(data)) as zf:
        cfg = json.loads(zf.read("task-42/config.hot.json"))
        assert cfg["llm"]["api_key"] == "sk-secret"
        assert cfg["subtitle"]["sources"][0]["cookie"] == "PHPSESSID=secret"
        man = json.loads(zf.read("task-42/manifest.json"))
        assert man["redacted"] is False


def test_record_http_skip_body(tmp_path: Path, task: Task):
    rec = Recorder.begin(tmp_path, task, HotSettings())
    token = set_skip_http_body(True)
    try:
        rec.record_http(
            method="GET",
            url="https://cdn.example/img.jpg",
            status=200,
            error=None,
            content_type="image/jpeg",
            body=b"\xff\xd8" + b"\x00" * 100,
            elapsed_ms=5,
        )
    finally:
        reset_skip_http_body(token)
    assert rec._exchanges[0].body is None
    assert rec._exchanges[0].meta.body_file is None
    rec.close()


def test_record_site_outcome_merge_keeps_specific_reason(tmp_path: Path, task: Task):
    """拦截原因先行上报后, 引擎后续上报不覆盖具体 reason / outcome 只升级不降级."""
    rec = Recorder.begin(tmp_path, task, HotSettings())
    # 拦截检测先行: 具体原因
    rec.record_site_outcome(
        site="javdb",
        outcome=SiteOutcomeKind.FAILED,
        reason=FailureReason.CLOUDFLARE_CHALLENGE,
        http_status=None,
        detail="https://javdb.com/search",
    )
    # 引擎后续上报: 无可用元数据 (不应覆盖具体原因)
    rec.record_site_outcome(site="javdb", outcome=SiteOutcomeKind.FAILED, reason=FailureReason.NO_USABLE_METADATA)
    # 缓存命中先于失败? 不可能 — 命中不调 fetch; 这里验证 failed 不会被后续 ok 降级
    rec.record_site_outcome(site="javdb", outcome=SiteOutcomeKind.OK)

    out = rec.summary.outcomes["javdb"]
    assert out.outcome == SiteOutcomeKind.FAILED
    assert out.reason == FailureReason.CLOUDFLARE_CHALLENGE
    assert out.detail == "https://javdb.com/search"
    rec.close()


def test_record_site_outcome_cache_then_failed_upgrades(tmp_path: Path, task: Task):
    """同站点结果合并: cache_hit < ok < failed, 后上报的更差结果升级 outcome."""
    rec = Recorder.begin(tmp_path, task, HotSettings())
    rec.record_site_outcome(site="dmm", outcome=SiteOutcomeKind.CACHE_HIT)
    assert rec.summary.outcomes["dmm"].outcome == SiteOutcomeKind.CACHE_HIT
    rec.record_site_outcome(site="dmm", outcome=SiteOutcomeKind.OK)
    assert rec.summary.outcomes["dmm"].outcome == SiteOutcomeKind.OK
    rec.record_site_outcome(site="dmm", outcome=SiteOutcomeKind.FAILED, reason=FailureReason.TIMEOUT)
    out = rec.summary.outcomes["dmm"]
    assert out.outcome == SiteOutcomeKind.FAILED
    assert out.reason == FailureReason.TIMEOUT
    rec.close()


def test_recorder_begin_discards_stale_summary(tmp_path: Path):
    """任务 id 复用时 begin 丢弃目录里残留的刮削摘要, 避免 ORGANIZE 读到旧 summary.json."""
    leftover = Task(id=7, type=TaskType.ORGANIZE, status=TaskStatus.RUNNING, payload={"library_id": 1})
    root = task_dir_for(tmp_path, 7)
    root.mkdir(parents=True)
    (root / "summary.json").write_text(
        json.dumps(
            {
                "sites_queried": ["javdb"],
                "outcomes": {"javdb": {"site": "javdb", "outcome": "ok"}},
            }
        ),
        encoding="utf-8",
    )
    rec = Recorder.begin(tmp_path, leftover, HotSettings())
    rec.close()
    assert not (root / "summary.json").is_file()


@pytest.mark.parametrize(
    ("queried", "recorded", "expected"),
    [
        # 按查询顺序, 未查询的站点不出现.
        (["javdb", "dmm"], ["dmm", "javdb"], ["javdb", "dmm"]),
        (["javdb"], ["javdb", "dmm"], ["javdb"]),
        (["javdb", "dmm"], ["javdb"], ["javdb"]),
        ([], ["javdb"], []),
        (["javdb"], [], []),
    ],
)
def test_site_outcomes_follows_queried_order(
    tmp_path: Path, task: Task, queried: list[str], recorded: list[str], expected: list[str]
):
    rec = Recorder.begin(tmp_path, task, HotSettings())
    try:
        rec.update_summary(sites_queried=queried)
        for site in recorded:
            rec.record_site_outcome(site=site, outcome=SiteOutcomeKind.FAILED, reason=FailureReason.NOT_FOUND)
        assert [record.site for record in rec.site_outcomes()] == expected
    finally:
        rec.close()


def test_site_outcomes_truncates_detail(tmp_path: Path, task: Task):
    """任务结果里的 detail 截断; 记录中仍是完整文本."""
    rec = Recorder.begin(tmp_path, task, HotSettings())
    try:
        long_detail = "x" * (OUTCOME_DETAIL_LIMIT + 50)
        rec.update_summary(sites_queried=["javdb", "dmm"])
        rec.record_site_outcome(site="javdb", outcome=SiteOutcomeKind.FAILED, detail=long_detail)
        rec.record_site_outcome(site="dmm", outcome=SiteOutcomeKind.FAILED, detail="x" * OUTCOME_DETAIL_LIMIT)

        truncated = rec.site_outcomes()[0]
        assert truncated.detail == "x" * OUTCOME_DETAIL_LIMIT
        assert truncated.detail_truncated is True
        assert rec.summary.outcomes["javdb"].detail == long_detail
        assert rec.summary.outcomes["javdb"].detail_truncated is False
        assert rec.site_outcomes()[1].detail_truncated is False  # 恰好等于上限不算截断
    finally:
        rec.close()


def test_site_outcomes_include_unqueried(tmp_path: Path, task: Task):
    """抓取中崩掉时站点已上报、调度顺序还没写: 补交要把它们带上, 排在已查询站点之后."""
    rec = Recorder.begin(tmp_path, task, HotSettings())
    try:
        rec.update_summary(eligible_sites=["dmm", "javdb"])
        rec.record_site_outcome(site="javdb", outcome=SiteOutcomeKind.FAILED, reason=FailureReason.NOT_FOUND)
        rec.record_site_outcome(site="dmm", outcome=SiteOutcomeKind.OK)

        assert rec.site_outcomes() == []
        assert [row.site for row in rec.site_outcomes(include_unqueried=True)] == ["javdb", "dmm"]

        rec.update_summary(sites_queried=["dmm"])
        assert [row.site for row in rec.site_outcomes()] == ["dmm"]
        assert [row.site for row in rec.site_outcomes(include_unqueried=True)] == ["dmm", "javdb"]
    finally:
        rec.close()


def test_site_outcomes_without_recorder_is_empty():
    """无 begin 时 (回放等) 的空壳没有站点结果."""
    assert _LogOnly(structlog.get_logger()).site_outcomes() == []


def test_recorder_begin_rolls_back_on_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """P2-04 回归: begin 中途抛错必须回收已装的 handler 与 contextvar.

    否则每次失败都在 amane logger 上叠一个打开的 task.log, 且后续日志写进永不 finalize 的
    Recorder (任务目录缺 manifest.json, `GET /api/tasks/{id}/record` 报 record not found).
    """
    import logging

    from amane.observability.recorder import _recorder_ctx, _task_id_ctx

    task = Task(id=99, type=TaskType.ORGANIZE, status=TaskStatus.RUNNING, payload={"library_id": 1})
    root_logger = logging.getLogger("amane")
    # 相对断言: 同文件其余用例不一定 finalize/close, 全局 contextvar 可能已被污染.
    before_handlers = len(root_logger.handlers)
    before_recorder = _recorder_ctx.get()
    before_task_id = _task_id_ctx.get()

    def _boom(*_a, **_kw):
        raise ValueError("Port out of range 0-65535")

    monkeypatch.setattr(Recorder, "_write_json", _boom)
    with pytest.raises(ValueError):
        Recorder.begin(tmp_path, task, HotSettings())

    assert len(root_logger.handlers) == before_handlers, "handler 泄漏"
    assert _recorder_ctx.get() is before_recorder, "recorder contextvar 未回滚到 begin 前的值"
    assert _task_id_ctx.get() == before_task_id, "task_id contextvar 未回滚到 begin 前的值"


def test_recorder_begin_rolls_back_when_handler_install_fails(tmp_path: Path):
    """P2-07 回归: `_install_log_handler` 失败 (task.log 被目录占位) 也必须回滚 contextvar."""
    from amane.observability.recorder import _recorder_ctx, _task_id_ctx, get_recorder

    task = Task(id=31, type=TaskType.ORGANIZE, status=TaskStatus.RUNNING, payload={"library_id": 1})
    root = task_dir_for(tmp_path, 31)
    (root / "task.log").mkdir(parents=True)  # FileHandler 打开会 IsADirectoryError
    before_recorder = _recorder_ctx.get()
    before_task_id = _task_id_ctx.get()

    with pytest.raises(OSError):
        Recorder.begin(tmp_path, task, HotSettings())

    assert get_recorder() is before_recorder, "recorder contextvar 残留"
    assert _task_id_ctx.get() == before_task_id, "task_id contextvar 残留"


def test_recorder_begin_tolerates_unparsable_notification_url(tmp_path: Path):
    """P2-05 回归: 通知 URL 的书写错误 (urlsplit 拒绝) 不得让非 SCRAPE 任务失去记录."""
    hot = HotSettings()
    hot.notifications.enabled = True
    hot.notifications.endpoints = [
        NotificationEndpoint(name="bad", url="https://open.feishu.cn：8080/hook/SECRET", events={"failed"})
    ]
    task = Task(id=77, type=TaskType.ORGANIZE, status=TaskStatus.RUNNING, payload={"library_id": 1})
    rec = Recorder.begin(tmp_path, task, hot)
    task.status = TaskStatus.DONE
    rec.finalize(task, success=True, error=None, debug_capture=False)
    root = task_dir_for(tmp_path, 77)
    assert (root / "manifest.json").is_file()
    cfg = json.loads((root / "config.hot.json").read_text(encoding="utf-8"))
    assert "SECRET" not in json.dumps(cfg, ensure_ascii=False)


def test_recorder_begin_tolerates_unparsable_proxy(tmp_path: Path):
    """O-15 回归: 畸形 `network.proxy` 不得让任务丢记录 (含不走代理的任务)."""
    hot = HotSettings()
    hot.network.proxy = "http://u:p@host：8080"
    task = Task(id=91, type=TaskType.ORGANIZE, status=TaskStatus.RUNNING, payload={"library_id": 1})
    rec = Recorder.begin(tmp_path, task, hot)
    task.status = TaskStatus.DONE
    rec.finalize(task, success=True, error=None, debug_capture=False)
    assert (task_dir_for(tmp_path, 91) / "manifest.json").is_file()


def test_build_record_zip_strips_site_proxy_password(tmp_path: Path, task: Task):
    """站点代理的口令不得进**默认**导出 zip.

    `redact_hot` 此前只处理 `network["proxy"]`, 漏了 `scraping.site_config[*]["proxy"]` ——
    站点代理的口令因此明文进 `config.hot.json`, 并随默认导出分发.
    """
    hot = HotSettings()
    hot.scraping.site_config["dmm"].proxy = "http://user:SITE-SECRET-PW@site.proxy.example.com:3128"
    rec = Recorder.begin(tmp_path, task, hot)
    task.status = TaskStatus.FAILED
    rec.finalize(task, success=False, error="boom", debug_capture=False)

    data = build_record_zip(tmp_path, 42, include_secrets=False)
    with zipfile.ZipFile(BytesIO(data)) as zf:
        raw = zf.read("task-42/config.hot.json")
        assert b"SITE-SECRET-PW" not in raw
        cfg = json.loads(raw)
        assert cfg["scraping"]["site_config"]["dmm"]["proxy"] == "http://***@site.proxy.example.com:3128"
