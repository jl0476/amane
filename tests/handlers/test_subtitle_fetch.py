"""SUBTITLE_FETCH handler: 三档候选选择、逐文件落盘与冷却重试.

假源经 ``build_subtitle_sources`` 替换注入, 不出站; 真实 ``download_bounded`` 用例以
stub 会话顶替 WebClient 会话. 覆盖:
- 流程/错误与生效选项 (payload 覆盖配置)
- 三档选择与结果字段赋值表、候选失败回退、翻译分块
- skip 判据 (目标存在 / 视频目录 / 目标目录 discover_subtitles)、overwrite 原子替换、链接模式
- 命名层级 (全局模板 / 库行 template_overrides / ConfigOverride / 插件占位符 / 路径越界)
- 冷却与传输重试 (配额、退避 1s/2s、真实有界下载、校验失败不重试)、refresh consume_path
- AppRuntime 冷却状态跨重建 (reconcile + 同一实例注入)
"""

from __future__ import annotations

import asyncio
import hashlib
import stat
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import pytest
from curl_cffi import CurlError
from structlog.testing import capture_logs

import amane.handlers.subtitle_fetch as subtitle_fetch_module
from amane.app.bootstrap import start_app
from amane.app.proxy_failure_cache import ProxyFailureCache
from amane.app.runtime import AppRuntime, build_network_stack
from amane.config import (
    ColdSettings,
    ConfigManager,
    HotSettings,
    NamingConfig,
    SubtitleConfig,
    SubtitleSourceConfig,
)
from amane.crawlers.subtitle import (
    SubtitleCandidate,
    SubtitleFile,
    SubtitleLanguage,
    SubtitleOrigin,
    SubtitleQuotaExceededError,
    SubtitleSource,
    SubtitleSourceState,
)
from amane.crawlers.subtitle.avsubtitles import AVSubtitlesSource
from amane.crawlers.subtitle.subtitlecat import SubtitleCatSource
from amane.crawlers.subtitle.validator import MAX_SUBTITLE_DOWNLOAD_BYTES, SubtitleValidationError
from amane.db.models import MediaFileStatus, Task, TaskType
from amane.db.parse_rules import ParseRuleProvider
from amane.enums import ActorGender, Language
from amane.events import EventBus
from amane.handlers import SubtitleFetchHandler, SubtitleFetchPayload
from amane.handlers._common import refresh_external_subtitle
from amane.handlers.models import SubtitleFetchResult, SubtitleFileOutcome
from amane.llm import LLMTranslator
from amane.net import FailureKind, RequestError, RequestFailure
from amane.net.http import RateLimiters, WebClient
from amane.observability.recorder import Recorder, task_dir_for
from amane.organize.template import PluginPlaceholder
from amane.release import ReleaseChecker
from amane.scheduler.worker import AsyncWorker

if TYPE_CHECKING:
    from amane.db.models import Library, MediaFile, Metadata
    from amane.db.repository import Repository
    from amane.media import ResourceStore
    from amane.parsing import FileInfo


# --- 构造辅助 ---


def _fast_web() -> WebClient:
    return WebClient(limiters=RateLimiters(default_rate=1000), timeout=5.0)


def _srt(text: str, index: int = 1) -> str:
    return f"{index}\n00:00:01,000 --> 00:00:02,000\n{text}\n"


_SRT_ZH_CN = _srt("简体中文字幕")
_SRT_ZH_TW = _srt("繁體中文字幕")
_SRT_ZH = _srt("中文字幕")
_SRT_JA = _srt("こんにちは")
_SRT_JA_TRANSLATED = _srt("你好")
_SRT_MACHINE = _srt("機械翻訳")


def _candidate(
    language: SubtitleLanguage,
    origin: SubtitleOrigin | None = None,
    *,
    source_id: str = "subtitlecat",
    title: str = "t",
    score: float | None = None,
    raw: str = "",
) -> SubtitleCandidate:
    if origin is None:
        origin = (
            SubtitleOrigin.NATIVE_CHINESE
            if language in (SubtitleLanguage.ZH, SubtitleLanguage.ZH_CN, SubtitleLanguage.ZH_TW)
            else SubtitleOrigin.NATIVE_FOREIGN
        )
    return SubtitleCandidate(
        source_id=source_id,
        language=language,
        raw_language=raw,
        origin=origin,
        title=title,
        score=score,
        ref={"key": title},
    )


def _source(
    id_: Literal["avsubtitles", "subtitlecat"],
    *,
    enabled: bool = True,
    allow_download: bool = True,
    cookie: str | None = None,
    cooldown_seconds: int = 60,
    quota_cooldown_seconds: int = 3600,
    allow_machine_translated: bool = False,
) -> SubtitleSourceConfig:
    return SubtitleSourceConfig(
        id=id_,
        kind=id_,
        name=id_,
        enabled=enabled,
        allow_download=allow_download,
        rate_limit=100.0,
        cooldown_seconds=cooldown_seconds,
        quota_cooldown_seconds=quota_cooldown_seconds,
        cookie=cookie,
        allow_machine_translated=allow_machine_translated,
    )


def _hot(
    *sources: SubtitleSourceConfig,
    translate_foreign: bool = False,
    preference: Literal[Language.ZH_CN, Language.ZH_TW] = Language.ZH_CN,
    existing_policy: Literal["skip", "overwrite"] = "skip",
) -> HotSettings:
    hot = HotSettings()
    hot.subtitle = SubtitleConfig(
        sources=list(sources),
        translate_foreign_subtitles=translate_foreign,
        language_preference=preference,
        existing_policy=existing_policy,
    )
    return hot


class StubTranslator(LLMTranslator):
    """替身翻译器: 只实现 handler 消费的 ``translate_subtitle``, 不构造基类模型."""

    def __init__(self, results: Sequence[str | None] = (), *, fail: bool = False) -> None:
        self._results = list(results)
        self._fail = fail
        self.calls: list[tuple[str, Language]] = []

    async def translate_subtitle(self, text: str, target: Language) -> str | None:
        self.calls.append((text, target))
        if self._fail:
            raise RuntimeError("translator boom")
        if not self._results:
            return None
        return self._results.pop(0)


class FakeSubtitleSource(SubtitleSource):
    """预设 search / download 行为的假源: 不出站, 记录调用."""

    def __init__(
        self,
        config: SubtitleSourceConfig,
        *,
        results: Sequence[SubtitleCandidate] | Exception | None = None,
        downloads: Mapping[str, SubtitleFile | Exception] | Exception | None = None,
        download_fn: Callable[[SubtitleCandidate], Awaitable[SubtitleFile]] | None = None,
    ) -> None:
        super().__init__(_fast_web(), config)
        self.search_calls: list[str] = []
        self.download_calls: list[SubtitleCandidate] = []
        self._results = results
        self._downloads = downloads
        self._download_fn = download_fn

    async def search(self, number: str) -> list[SubtitleCandidate]:
        self.search_calls.append(number)
        if isinstance(self._results, Exception):
            raise self._results
        return list(self._results or [])

    async def download(self, candidate: SubtitleCandidate) -> SubtitleFile:
        self.download_calls.append(candidate)
        if self._download_fn is not None:
            return await self._download_fn(candidate)
        if isinstance(self._downloads, Exception):
            raise self._downloads
        if isinstance(self._downloads, dict):
            preset = self._downloads.get(candidate.title)
            if isinstance(preset, Exception):
                raise preset
            if preset is not None:
                return preset
        raise SubtitleValidationError(f"假源未预设候选 {candidate.title!r} 的下载结果")


async def _failing_download(_candidate: SubtitleCandidate) -> SubtitleFile:
    raise RequestError(
        "https://www.subtitlecat.com/subs/a/b.srt", RequestFailure(kind=FailureKind.CURL, message="curl error")
    )


def _install_sources(monkeypatch: pytest.MonkeyPatch, *sources: FakeSubtitleSource) -> list[list[SubtitleSourceConfig]]:
    """替换 ``build_subtitle_sources``: 按配置顺序返回对应假源, 并记录每次收到的配置."""
    received: list[list[SubtitleSourceConfig]] = []
    by_id = {source.config.id: source for source in sources}

    def fake(web_client: WebClient, configs: Sequence[SubtitleSourceConfig]) -> list[SubtitleSource]:
        received.append(list(configs))
        return [by_id[config.id] for config in configs]

    monkeypatch.setattr(subtitle_fetch_module, "build_subtitle_sources", fake)
    return received


def _handler(
    repo: Repository,
    hot: HotSettings,
    *,
    translator: LLMTranslator | None = None,
    state: SubtitleSourceState | None = None,
    safe_dirs: Sequence[Path] | None = (),
    parse_rules: ParseRuleProvider | None = None,
    placeholder_specs: Callable[[], Mapping[str, PluginPlaceholder]] | None = None,
    web_client: WebClient | None = None,
) -> SubtitleFetchHandler:
    return SubtitleFetchHandler(
        repo,
        hot,
        web_client if web_client is not None else _fast_web(),
        safe_dirs,
        parse_rules=parse_rules,
        translator=translator,
        subtitle_source_state=state,
        placeholder_specs=placeholder_specs,
    )


def _result(result: Any) -> SubtitleFetchResult:
    assert isinstance(result, SubtitleFetchResult)
    return result


def _files(result: Any) -> list[SubtitleFileOutcome]:
    return _result(result).files


async def _scene(
    repo: Repository,
    tmp_path: Path,
    *,
    number: str = "ABC-123",
    filenames: Sequence[str] = ("ABC-123.mp4",),
    actors: Sequence[str] = (),
    genders: Mapping[str, ActorGender] | None = None,
    link_path: str | None = None,
    has_external_subtitle: bool = False,
    **library_kwargs: Any,
) -> tuple[Library, Metadata, list[MediaFile]]:
    """建库 + 元数据 + 真实视频文件与索引行."""
    lib_root = tmp_path / "lib"
    lib_root.mkdir(parents=True, exist_ok=True)
    library = await repo.create_library(name="t", path=str(lib_root), **library_kwargs)
    assert library.id is not None
    metadata = await repo.upsert_metadata(number=number, actors=list(actors), actor_genders=genders)
    assert metadata.id is not None
    medias: list[MediaFile] = []
    for name in filenames:
        video = lib_root / name
        video.write_bytes(b"\x00" * 16)
        media = await repo.create_media_file(
            library.id,
            path=str(video),
            number=number,
            status=MediaFileStatus.SCRAPED,
            metadata_id=metadata.id,
            link_path=link_path,
            has_external_subtitle=has_external_subtitle,
        )
        assert media.id is not None
        medias.append(media)
    return library, metadata, medias


def _patch_sleep(monkeypatch: pytest.MonkeyPatch, delays: list[float]) -> None:
    """记录 handler 的传输退避 (1.0/2.0); 其余 sleep (限速器等) 吞掉不等待."""

    async def fake_sleep(delay: float) -> None:
        if delay in (1.0, 2.0):
            delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)


# --- build_subtitle_sources ---


def test_build_subtitle_sources_filters_and_orders() -> None:
    """仅 enabled && allow_download 参与构造, 顺序与配置一致, kind 分派到内置源."""
    web = _fast_web()
    off = subtitle_fetch_module.build_subtitle_sources(
        web,
        [
            _source("avsubtitles", enabled=False, allow_download=False),
            _source("subtitlecat", enabled=True, allow_download=False),
        ],
    )
    assert off == []

    sources = subtitle_fetch_module.build_subtitle_sources(
        web,
        [
            _source("avsubtitles", enabled=True, allow_download=True),
            _source("subtitlecat", enabled=True, allow_download=True),
        ],
    )
    assert [source.source_id for source in sources] == ["avsubtitles", "subtitlecat"]
    assert isinstance(sources[0], AVSubtitlesSource)
    assert isinstance(sources[1], SubtitleCatSource)


# --- 流程/错误 ---


@pytest.mark.asyncio(loop_scope="function")
async def test_metadata_missing(repo: Repository) -> None:
    handler = _handler(repo, _hot())
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=99))
    assert outcome.success is False
    assert outcome.error == "元数据 99 不存在"
    assert outcome.result is None


@pytest.mark.asyncio(loop_scope="function")
async def test_no_media(repo: Repository, tmp_path: Path) -> None:
    _, metadata, _ = await _scene(repo, tmp_path, filenames=())
    assert metadata.id is not None
    handler = _handler(repo, _hot())
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    assert outcome.error is None
    fetched = _result(outcome.result)
    assert fetched.skipped == "no_media"
    assert fetched.files == []


@pytest.mark.asyncio(loop_scope="function")
async def test_no_enabled_source(repo: Repository, tmp_path: Path) -> None:
    _, metadata, _ = await _scene(repo, tmp_path)
    assert metadata.id is not None
    handler = _handler(repo, _hot())
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is False
    assert outcome.error == "未启用可用字幕源"


@pytest.mark.asyncio(loop_scope="function")
async def test_allow_download_false_not_built_or_called(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """enabled 但未允许下载的源不参与: 不进 build_subtitle_sources, 也不发请求."""
    _, metadata, _ = await _scene(repo, tmp_path)
    assert metadata.id is not None
    av = FakeSubtitleSource(_source("avsubtitles", enabled=True, allow_download=False))
    cat = FakeSubtitleSource(_source("subtitlecat", enabled=False, allow_download=True))
    received = _install_sources(monkeypatch, av, cat)
    handler = _handler(repo, _hot(av.config, cat.config))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is False
    assert outcome.error == "未启用可用字幕源"
    assert received == []
    assert av.search_calls == [] and cat.search_calls == []


@pytest.mark.asyncio(loop_scope="function")
async def test_all_sources_cooling(repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, metadata, _ = await _scene(repo, tmp_path)
    assert metadata.id is not None
    source = FakeSubtitleSource(_source("subtitlecat"))
    _install_sources(monkeypatch, source)
    state = SubtitleSourceState()
    state.cooldown("subtitlecat", 60, cookie=None)
    handler = _handler(repo, _hot(source.config), state=state)
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is False
    assert outcome.error == "字幕源冷却中，请稍后再试或更换/填写 Cookie"
    assert source.search_calls == []


# --- 三档选择 ---


_ZH_TEXTS: dict[str, str] = {"zh_cn": _SRT_ZH_CN, "zh": _SRT_ZH, "zh_tw": _SRT_ZH_TW}


@pytest.mark.asyncio(loop_scope="function")
@pytest.mark.parametrize(
    ("preference", "picked_title", "raw_language", "expected_language"),
    [
        (Language.ZH_CN, "zh_cn", "zh-cn", SubtitleLanguage.ZH_CN),
        (Language.ZH_TW, "zh_tw", "zh-tw", SubtitleLanguage.ZH_TW),
    ],
)
async def test_tier1_prefers_native_chinese_and_zh_preference(
    repo: Repository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    preference: Literal[Language.ZH_CN, Language.ZH_TW],
    picked_title: str,
    raw_language: str,
    expected_language: SubtitleLanguage,
) -> None:
    """档1 原生中文按偏好排序; 语言/来源/翻译标记按 §3.3 赋值表."""
    _library, metadata, medias = await _scene(repo, tmp_path)
    assert metadata.id is not None and medias[0].id is not None
    ja_only = FakeSubtitleSource(
        _source("avsubtitles"), results=[_candidate(SubtitleLanguage.JA, source_id="avsubtitles", title="ja")]
    )
    zh_all = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[
            _candidate(SubtitleLanguage.ZH_TW, title="zh_tw", raw="zh-tw"),
            _candidate(SubtitleLanguage.ZH, title="zh", raw="zh"),
            _candidate(SubtitleLanguage.ZH_CN, title="zh_cn", raw="zh-cn"),
        ],
        downloads={
            "zh_tw": SubtitleFile(name="zh_tw.srt", text=_SRT_ZH_TW),
            "zh": SubtitleFile(name="zh.srt", text=_SRT_ZH),
            "zh_cn": SubtitleFile(name="zh_cn.srt", text=_SRT_ZH_CN),
        },
    )
    _install_sources(monkeypatch, ja_only, zh_all)
    handler = _handler(repo, _hot(ja_only.config, zh_all.config, preference=preference))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True and outcome.error is None
    fetched = _result(outcome.result)
    assert fetched.source == "subtitlecat"
    assert fetched.language is expected_language
    assert fetched.origin is SubtitleOrigin.NATIVE_CHINESE
    assert fetched.translated is False
    assert fetched.raw_language == raw_language
    assert fetched.skipped is None
    target = Path(medias[0].path).parent / "ABC-123.srt"
    assert fetched.files == [SubtitleFileOutcome(media_file_id=medias[0].id, status="written", path=str(target))]
    assert target.read_text("utf-8") == _ZH_TEXTS[picked_title]


@pytest.mark.asyncio(loop_scope="function")
async def test_tier1_zh_accepted_under_any_preference(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """未分简繁的 ``zh`` 在任一偏好下都按原生中文接受并原样落盘."""
    _library, metadata, medias = await _scene(repo, tmp_path)
    assert metadata.id is not None and medias[0].id is not None
    zh_only = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.ZH, title="zh", raw="zh")],
        downloads={"zh": SubtitleFile(name="zh.srt", text=_SRT_ZH)},
    )
    _install_sources(monkeypatch, zh_only)
    handler = _handler(repo, _hot(zh_only.config, preference=Language.ZH_TW))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    fetched = _result(outcome.result)
    assert fetched.language is SubtitleLanguage.ZH
    assert fetched.origin is SubtitleOrigin.NATIVE_CHINESE
    assert fetched.translated is False
    target = Path(medias[0].path).parent / "ABC-123.srt"
    assert target.read_text("utf-8") == _SRT_ZH


@pytest.mark.asyncio(loop_scope="function")
async def test_tier2_translate_foreign(repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """外语原轴经翻译落盘: 结果语言为目标语言, translated True, 不落原轴."""
    _library, metadata, medias = await _scene(repo, tmp_path)
    assert metadata.id is not None and medias[0].id is not None
    ja = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.JA, title="ja", raw="ja")],
        downloads={"ja": SubtitleFile(name="ja.srt", text=_SRT_JA)},
    )
    _install_sources(monkeypatch, ja)
    translator = StubTranslator([_SRT_JA_TRANSLATED])
    handler = _handler(
        repo, _hot(ja.config, translate_foreign=True), translator=translator, parse_rules=ParseRuleProvider(repo)
    )
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True and outcome.error is None
    fetched = _result(outcome.result)
    assert fetched.source == "subtitlecat"
    assert fetched.language is SubtitleLanguage.ZH_CN
    assert fetched.origin is SubtitleOrigin.NATIVE_FOREIGN
    assert fetched.translated is True
    assert fetched.raw_language == "ja"
    video_dir = Path(medias[0].path).parent
    target = video_dir / "ABC-123.srt"
    assert fetched.files == [SubtitleFileOutcome(media_file_id=medias[0].id, status="written", path=str(target))]
    assert target.read_text("utf-8") == _SRT_JA_TRANSLATED
    assert [p.name for p in video_dir.iterdir() if p.suffix == ".srt"] == ["ABC-123.srt"]
    # 分块翻译按渲染后的分块文本送译
    assert translator.calls == [(_SRT_JA, Language.ZH_CN)]


@pytest.mark.asyncio(loop_scope="function")
async def test_llm_unavailable_skips_tier2(repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _library, metadata, _ = await _scene(repo, tmp_path)
    assert metadata.id is not None
    ja = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.JA, title="ja", raw="ja")],
        downloads={"ja": SubtitleFile(name="ja.srt", text=_SRT_JA)},
    )
    _install_sources(monkeypatch, ja)
    handler = _handler(repo, _hot(ja.config, translate_foreign=True))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    fetched = _result(outcome.result)
    assert fetched.skipped == "llm_unavailable"
    assert fetched.files == []
    assert ja.download_calls == []


@pytest.mark.asyncio(loop_scope="function")
async def test_tier3_machine_when_allowed(repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """档3 站点机翻直接落盘: origin MACHINE, translated False."""
    _library, metadata, medias = await _scene(repo, tmp_path)
    assert metadata.id is not None and medias[0].id is not None
    machine = FakeSubtitleSource(
        _source("subtitlecat", allow_machine_translated=True),
        results=[_candidate(SubtitleLanguage.JA, SubtitleOrigin.MACHINE, title="m", raw="ja")],
        downloads={"m": SubtitleFile(name="m.srt", text=_SRT_MACHINE)},
    )
    _install_sources(monkeypatch, machine)
    handler = _handler(repo, _hot(machine.config, translate_foreign=True))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    fetched = _result(outcome.result)
    assert fetched.source == "subtitlecat"
    assert fetched.language is SubtitleLanguage.JA
    assert fetched.origin is SubtitleOrigin.MACHINE
    assert fetched.translated is False
    assert fetched.raw_language == "ja"
    target = Path(medias[0].path).parent / "ABC-123.srt"
    assert target.read_text("utf-8") == _SRT_MACHINE


@pytest.mark.asyncio(loop_scope="function")
async def test_candidate_failure_falls_through_and_no_intermediate_failed(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """首候选校验失败只记 warning, 第二候选成功 → written, 无 failed outcome."""
    _library, metadata, medias = await _scene(repo, tmp_path)
    assert metadata.id is not None and medias[0].id is not None
    source = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[
            _candidate(SubtitleLanguage.ZH_CN, title="bad", raw="zh-cn"),
            _candidate(SubtitleLanguage.ZH_TW, title="good", raw="zh-tw"),
        ],
        downloads={
            "bad": SubtitleValidationError("字幕缺少 SRT 时间码行"),
            "good": SubtitleFile(name="good.srt", text=_SRT_ZH_TW),
        },
    )
    _install_sources(monkeypatch, source)
    handler = _handler(repo, _hot(source.config))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    fetched = _result(outcome.result)
    assert fetched.language is SubtitleLanguage.ZH_TW
    assert fetched.raw_language == "zh-tw"
    target = Path(medias[0].path).parent / "ABC-123.srt"
    assert fetched.files == [SubtitleFileOutcome(media_file_id=medias[0].id, status="written", path=str(target))]


@pytest.mark.asyncio(loop_scope="function")
async def test_translation_failure_falls_through(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """首候选翻译失败落下一候选; 全部候选失败 → 任务失败且各文件 failed."""
    _library, metadata, medias = await _scene(repo, tmp_path)
    assert metadata.id is not None and medias[0].id is not None
    source = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[
            _candidate(SubtitleLanguage.JA, title="ja1", raw="ja"),
            _candidate(SubtitleLanguage.JA, title="ja2", raw="ja"),
        ],
        downloads={
            "ja1": SubtitleFile(name="ja1.srt", text=_SRT_JA),
            "ja2": SubtitleFile(name="ja2.srt", text=_srt("こんにちは2", index=2)),
        },
    )
    _install_sources(monkeypatch, source)
    video_dir = Path(medias[0].path).parent
    target = video_dir / "ABC-123.srt"

    # 首候选翻译返回 None → 下一候选成功 (译文 cue 序号须与候选一致)
    translator = StubTranslator([None, _srt("你好2", index=2)])
    handler = _handler(repo, _hot(source.config, translate_foreign=True), translator=translator)
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    fetched = _result(outcome.result)
    assert fetched.translated is True
    assert target.read_text("utf-8") == _srt("你好2", index=2)
    assert fetched.files == [SubtitleFileOutcome(media_file_id=medias[0].id, status="written", path=str(target))]
    assert len(translator.calls) == 2

    # 全部候选翻译失败 → 任务失败, 各文件 failed, 不落盘
    target.unlink()
    source2 = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.JA, title="ja1", raw="ja")],
        downloads={"ja1": SubtitleFile(name="ja1.srt", text=_SRT_JA)},
    )
    _install_sources(monkeypatch, source2)
    failing = StubTranslator([None])
    handler = _handler(repo, _hot(source2.config, translate_foreign=True), translator=failing)
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is False
    assert outcome.error == "字幕下载或校验全部失败"
    files = _files(outcome.result)
    assert len(files) == 1
    assert files[0].media_file_id == medias[0].id
    assert files[0].status == "failed"
    assert files[0].reason
    assert not target.exists()


@pytest.mark.asyncio(loop_scope="function")
async def test_no_candidates_at_all(repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _library, metadata, _ = await _scene(repo, tmp_path)
    assert metadata.id is not None
    source = FakeSubtitleSource(_source("subtitlecat"), results=[])
    _install_sources(monkeypatch, source)
    handler = _handler(repo, _hot(source.config))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    fetched = _result(outcome.result)
    assert fetched.skipped == "no_candidate"
    assert fetched.files == []


# --- 生效覆盖 ---


@pytest.mark.asyncio(loop_scope="function")
@pytest.mark.parametrize(
    ("config_translate", "payload_translate"),
    [
        (False, True),  # config false、payload True → 生效
        (True, None),  # config true、payload 省略 → 生效
    ],
)
async def test_payload_overrides_config(
    repo: Repository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    config_translate: bool,
    payload_translate: bool | None,
) -> None:
    _library, metadata, medias = await _scene(repo, tmp_path)
    assert metadata.id is not None and medias[0].id is not None
    ja = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.JA, title="ja", raw="ja")],
        downloads={"ja": SubtitleFile(name="ja.srt", text=_SRT_JA)},
    )
    _install_sources(monkeypatch, ja)
    translator = StubTranslator([_SRT_JA_TRANSLATED])
    handler = _handler(repo, _hot(ja.config, translate_foreign=config_translate), translator=translator)
    payload = SubtitleFetchPayload(metadata_id=metadata.id, translate_foreign=payload_translate)
    outcome = await handler.handle(payload)
    assert outcome.success is True
    assert _result(outcome.result).translated is True
    assert (Path(medias[0].path).parent / "ABC-123.srt").read_text("utf-8") == _SRT_JA_TRANSLATED


# --- 写盘/skip/覆盖 ---


@pytest.mark.asyncio(loop_scope="function")
async def test_existing_policy_skip_target_exists(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _library, metadata, medias = await _scene(repo, tmp_path)
    assert metadata.id is not None and medias[0].id is not None
    target = Path(medias[0].path).parent / "ABC-123.srt"
    target.write_text("已有字幕", encoding="utf-8")
    source = FakeSubtitleSource(_source("subtitlecat"), results=[])
    _install_sources(monkeypatch, source)
    handler = _handler(repo, _hot(source.config))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    assert _files(outcome.result) == [
        SubtitleFileOutcome(media_file_id=medias[0].id, status="skipped", reason="existing")
    ]
    assert target.read_text("utf-8") == "已有字幕"
    assert source.search_calls == []


@pytest.mark.asyncio(loop_scope="function")
async def test_shared_dir_a_has_subtitle_b_not_skipped(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同目录 A 已有字幕不连坐 B: skip 只按番号+CD 配对, 不用目录级标记."""
    _library, metadata, medias = await _scene(repo, tmp_path, filenames=("ABC-123-CD1.mp4", "ABC-123-CD2.mp4"))
    assert metadata.id is not None
    cd1, cd2 = medias
    assert cd1.id is not None and cd2.id is not None
    video_dir = Path(cd1.path).parent
    (video_dir / "ABC-123-CD1.srt").write_text(_SRT_ZH_CN, encoding="utf-8")
    await repo.update_media_file(cd1.id, has_external_subtitle=True)
    source = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.ZH_CN, title="zh_cn", raw="zh-cn")],
        downloads={"zh_cn": SubtitleFile(name="zh_cn.srt", text=_SRT_ZH_CN)},
    )
    _install_sources(monkeypatch, source)
    handler = _handler(repo, _hot(source.config))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    fetched = _result(outcome.result)
    assert fetched.files == [
        SubtitleFileOutcome(media_file_id=cd1.id, status="skipped", reason="existing"),
        SubtitleFileOutcome(media_file_id=cd2.id, status="written", path=str(video_dir / "ABC-123-CD2.srt")),
    ]


@pytest.mark.asyncio(loop_scope="function")
async def test_discover_subtitles_in_link_target_dir_skips(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """链接/自定义目标目录已有同视频不同名字幕 → skip."""
    links_root = tmp_path / "links"
    links_root.mkdir()
    link_file = links_root / "ABC-123.mp4"
    link_file.write_bytes(b"\x00" * 16)
    (links_root / "ABC-123-chs.srt").write_text(_SRT_ZH_CN, encoding="utf-8")
    _library, metadata, medias = await _scene(
        repo,
        tmp_path,
        link_path=str(link_file),
        link_template=str(links_root / "{number}.mp4"),
    )
    assert metadata.id is not None and medias[0].id is not None
    source = FakeSubtitleSource(_source("subtitlecat"), results=[])
    _install_sources(monkeypatch, source)
    handler = _handler(repo, _hot(source.config), safe_dirs=[links_root])
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    assert _files(outcome.result) == [
        SubtitleFileOutcome(media_file_id=medias[0].id, status="skipped", reason="existing")
    ]
    assert source.search_calls == []


@pytest.mark.asyncio(loop_scope="function")
async def test_overwrite_replaces_target_atomically_and_leaves_no_tmp(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _library, metadata, medias = await _scene(repo, tmp_path)
    assert metadata.id is not None and medias[0].id is not None
    target = Path(medias[0].path).parent / "ABC-123.srt"
    target.write_text("旧字幕", encoding="utf-8")
    source = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.ZH_CN, title="zh_cn", raw="zh-cn")],
        downloads={"zh_cn": SubtitleFile(name="zh_cn.srt", text=_SRT_ZH_CN)},
    )
    _install_sources(monkeypatch, source)
    handler = _handler(repo, _hot(source.config))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id, existing_policy="overwrite"))
    assert outcome.success is True
    assert target.read_text("utf-8") == _SRT_ZH_CN
    assert list(target.parent.glob(".*.tmp")) == []


@pytest.mark.asyncio(loop_scope="function")
async def test_link_mode_writes_link_dir_and_refreshes_mark(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """链接模式: 字幕落链接目录, refresh 后点亮 ``has_external_subtitle``."""
    links_root = tmp_path / "links"
    links_root.mkdir()
    link_file = links_root / "ABC-123.mp4"
    link_file.write_bytes(b"\x00" * 16)
    _library, metadata, medias = await _scene(
        repo,
        tmp_path,
        link_path=str(link_file),
        link_template=str(links_root / "{number}.mp4"),
    )
    assert metadata.id is not None and medias[0].id is not None
    source = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.ZH_CN, title="zh_cn", raw="zh-cn")],
        downloads={"zh_cn": SubtitleFile(name="zh_cn.srt", text=_SRT_ZH_CN)},
    )
    _install_sources(monkeypatch, source)
    handler = _handler(repo, _hot(source.config), safe_dirs=[links_root])
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    target = links_root / "ABC-123.srt"
    assert _files(outcome.result) == [
        SubtitleFileOutcome(media_file_id=medias[0].id, status="written", path=str(target))
    ]
    assert target.read_text("utf-8") == _SRT_ZH_CN
    refreshed = await repo.get_media_file(medias[0].id)
    assert refreshed is not None and refreshed.has_external_subtitle is True


@pytest.mark.asyncio(loop_scope="function")
async def test_stale_link_path_falls_back_to_video_dir(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """link_path 指向不存在的文件 → 回退视频目录落盘并点亮标记."""
    gone = tmp_path / "links" / "gone.mp4"
    _library, metadata, medias = await _scene(repo, tmp_path, link_path=str(gone))
    assert metadata.id is not None and medias[0].id is not None
    source = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.ZH_CN, title="zh_cn", raw="zh-cn")],
        downloads={"zh_cn": SubtitleFile(name="zh_cn.srt", text=_SRT_ZH_CN)},
    )
    _install_sources(monkeypatch, source)
    handler = _handler(repo, _hot(source.config))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    target = Path(medias[0].path).parent / "ABC-123.srt"
    assert _files(outcome.result) == [
        SubtitleFileOutcome(media_file_id=medias[0].id, status="written", path=str(target))
    ]
    assert target.exists()
    refreshed = await repo.get_media_file(medias[0].id)
    assert refreshed is not None and refreshed.has_external_subtitle is True


@pytest.mark.asyncio(loop_scope="function")
async def test_library_missing_fails_file(repo: Repository, tmp_path: Path) -> None:
    """索引行指向不存在的库 → 该文件 failed."""
    lib_root = tmp_path / "lib"
    lib_root.mkdir()
    metadata = await repo.upsert_metadata(number="ABC-123")
    assert metadata.id is not None
    video = lib_root / "ABC-123.mp4"
    video.write_bytes(b"\x00" * 16)
    media = await repo.create_media_file(
        9999, path=str(video), number="ABC-123", status=MediaFileStatus.SCRAPED, metadata_id=metadata.id
    )
    assert media.id is not None
    handler = _handler(repo, _hot(_source("subtitlecat")))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is False
    assert _files(outcome.result) == [
        SubtitleFileOutcome(media_file_id=media.id, status="failed", reason="媒体库不存在")
    ]


@pytest.mark.asyncio(loop_scope="function")
async def test_global_subtitle_template(repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _library, metadata, medias = await _scene(repo, tmp_path)
    assert metadata.id is not None and medias[0].id is not None
    source = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.ZH_CN, title="zh_cn", raw="zh-cn")],
        downloads={"zh_cn": SubtitleFile(name="zh_cn.srt", text=_SRT_ZH_CN)},
    )
    _install_sources(monkeypatch, source)
    hot = _hot(source.config)
    hot.naming = NamingConfig(subtitle_template="{video_dir}/{video_name}.sub.{ext}")
    handler = _handler(repo, hot)
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    target = Path(medias[0].path).parent / "ABC-123.sub.srt"
    assert _files(outcome.result) == [
        SubtitleFileOutcome(media_file_id=medias[0].id, status="written", path=str(target))
    ]
    assert target.exists()


@pytest.mark.asyncio(loop_scope="function")
async def test_library_subtitle_template_requires_template_overrides(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """库行模板须登记进 template_overrides 才生效; 追加语义, 名单最终恰为新登记字段."""
    library, metadata, medias = await _scene(repo, tmp_path)
    assert library.id is not None and metadata.id is not None and medias[0].id is not None
    source = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.ZH_CN, title="zh_cn", raw="zh-cn")],
        downloads={"zh_cn": SubtitleFile(name="zh_cn.srt", text=_SRT_ZH_CN)},
    )
    _install_sources(monkeypatch, source)
    handler = _handler(repo, _hot(source.config))
    video_dir = Path(medias[0].path).parent
    target = video_dir / "ABC-123.srt"

    await repo.update_library(library.id, subtitle_template="{video_dir}/{video_name}.lib.{ext}")
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    # 未登记: 仍用全局默认模板
    assert _result(outcome.result).files[0].path == str(target)
    assert target.exists()
    target.unlink()

    updated = await repo.update_library(library.id, template_overrides=["subtitle_template"])
    assert updated is not None
    assert updated.template_overrides == ["subtitle_template"]
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    assert _result(outcome.result).files[0].path == str(video_dir / "ABC-123.lib.srt")
    assert (video_dir / "ABC-123.lib.srt").exists()


@pytest.mark.asyncio(loop_scope="function")
async def test_effective_naming_from_config_override(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library, metadata, medias = await _scene(repo, tmp_path)
    assert library.id is not None and metadata.id is not None and medias[0].id is not None
    await repo.upsert_config_override(library.id, "naming", {"subtitle_template": "{video_dir}/{video_name}.ov.{ext}"})
    source = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.ZH_CN, title="zh_cn", raw="zh-cn")],
        downloads={"zh_cn": SubtitleFile(name="zh_cn.srt", text=_SRT_ZH_CN)},
    )
    _install_sources(monkeypatch, source)
    handler = _handler(repo, _hot(source.config))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    target = Path(medias[0].path).parent / "ABC-123.ov.srt"
    assert _result(outcome.result).files[0].path == str(target)


@pytest.mark.asyncio(loop_scope="function")
async def test_plugin_placeholder_reaches_subtitle_template(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """插件占位符值进入字幕模板; actor_genders 来自 repo, file_info 来自 parse_rules."""
    seen: dict[str, Any] = {}

    def plugin_value(metadata: Metadata, file_info: FileInfo) -> str | None:
        seen["number"] = file_info.number
        return "插件值"

    library, metadata, medias = await _scene(
        repo,
        tmp_path,
        actors=("Aria", "Bob"),
        genders={"Aria": ActorGender.FEMALE, "Bob": ActorGender.MALE},
    )
    assert library.id is not None and metadata.id is not None and medias[0].id is not None
    await repo.upsert_config_override(
        library.id, "naming", {"subtitle_template": "{video_dir}/{actresses}.{plugin_field}.{ext}"}
    )
    source = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.ZH_CN, title="zh_cn", raw="zh-cn")],
        downloads={"zh_cn": SubtitleFile(name="zh_cn.srt", text=_SRT_ZH_CN)},
    )
    _install_sources(monkeypatch, source)
    handler = _handler(
        repo,
        _hot(source.config),
        parse_rules=ParseRuleProvider(repo),
        placeholder_specs=lambda: {"plugin_field": PluginPlaceholder(description="d", clip=False, value=plugin_value)},
    )
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    target = Path(medias[0].path).parent / "Aria.插件值.srt"
    assert _result(outcome.result).files[0].path == str(target)
    assert target.exists()
    # file_info 来自按库识别词解析的视频路径
    assert seen["number"] == "ABC-123"
    # actor_genders 来自 repo.get_actors_by_names: male 被排除
    assert "Bob" not in target.name


@pytest.mark.asyncio(loop_scope="function")
async def test_unnumbered_shared_dir_ambiguity(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """无番号视频同目录共用字幕: 两个视频均按既有 _belongs 口径命中而 skip (记录既定行为)."""
    _library, metadata, medias = await _scene(repo, tmp_path, number="MOVIE-A", filenames=("a.mp4", "b.mp4"))
    assert metadata.id is not None
    first, second = medias
    assert first.id is not None and second.id is not None
    video_dir = Path(first.path).parent
    (video_dir / "chs.srt").write_text(_SRT_ZH_CN, encoding="utf-8")
    source = FakeSubtitleSource(_source("subtitlecat"), results=[])
    _install_sources(monkeypatch, source)
    handler = _handler(repo, _hot(source.config))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    assert _files(outcome.result) == [
        SubtitleFileOutcome(media_file_id=first.id, status="skipped", reason="existing"),
        SubtitleFileOutcome(media_file_id=second.id, status="skipped", reason="existing"),
    ]


@pytest.mark.asyncio(loop_scope="function")
async def test_default_parse_rules_none_runs(repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """不注入 parse_rules 也能解析目标并落盘."""
    _library, metadata, medias = await _scene(repo, tmp_path)
    assert metadata.id is not None and medias[0].id is not None
    source = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.ZH_CN, title="zh_cn", raw="zh-cn")],
        downloads={"zh_cn": SubtitleFile(name="zh_cn.srt", text=_SRT_ZH_CN)},
    )
    _install_sources(monkeypatch, source)
    handler = _handler(repo, _hot(source.config))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    assert _result(outcome.result).files[0].status == "written"


@pytest.mark.asyncio(loop_scope="function")
async def test_path_escape_fails_file(repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """越界模板只让该文件 failed, 同任务其它文件不受影响."""
    lib_root = tmp_path / "lib"
    escape_root = tmp_path / "escape"
    lib_root.mkdir()
    escape_root.mkdir()
    lib1 = await repo.create_library(name="a", path=str(lib_root))
    lib2 = await repo.create_library(name="b", path=str(escape_root))
    assert lib1.id is not None and lib2.id is not None
    metadata = await repo.upsert_metadata(number="ABC-123")
    assert metadata.id is not None
    good_video = lib_root / "ABC-123.mp4"
    good_video.write_bytes(b"\x00" * 16)
    bad_video = escape_root / "ABC-123-b.mp4"
    bad_video.write_bytes(b"\x00" * 16)
    good = await repo.create_media_file(
        lib1.id, path=str(good_video), number="ABC-123", status=MediaFileStatus.SCRAPED, metadata_id=metadata.id
    )
    bad = await repo.create_media_file(
        lib2.id, path=str(bad_video), number="ABC-123", status=MediaFileStatus.SCRAPED, metadata_id=metadata.id
    )
    assert good.id is not None and bad.id is not None
    await repo.upsert_config_override(lib2.id, "naming", {"subtitle_template": "../x.srt"})
    source = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.ZH_CN, title="zh_cn", raw="zh-cn")],
        downloads={"zh_cn": SubtitleFile(name="zh_cn.srt", text=_SRT_ZH_CN)},
    )
    _install_sources(monkeypatch, source)
    handler = _handler(repo, _hot(source.config))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    files = {row.media_file_id: row for row in _files(outcome.result)}
    assert files[good.id].status == "written"
    assert files[good.id].path == str(lib_root / "ABC-123.srt")
    assert files[bad.id].status == "failed"
    reason = files[bad.id].reason
    assert reason is not None and "路径越界" in reason


# --- 冷却/重试 ---


@pytest.mark.asyncio(loop_scope="function")
async def test_quota_exception_sets_cooldown_with_quota_seconds(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """配额异常按 quota_cooldown_seconds 冷却; 冷却期内下一任务不再调用该源."""
    ticks = [0.0]
    state = SubtitleSourceState(clock=lambda: ticks[0])
    _library, metadata, _ = await _scene(repo, tmp_path)
    assert metadata.id is not None
    source = FakeSubtitleSource(
        _source("subtitlecat", cooldown_seconds=60, quota_cooldown_seconds=3600),
        results=SubtitleQuotaExceededError("配额用尽"),
    )
    _install_sources(monkeypatch, source)
    handler = _handler(repo, _hot(source.config), state=state)

    first = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert source.search_calls == ["ABC-123"]
    assert state.is_cooling("subtitlecat", cookie=None) is True
    assert first.success is True
    assert _result(first.result).skipped == "no_candidate"

    second = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert source.search_calls == ["ABC-123"]
    assert second.success is False
    assert second.error == "字幕源冷却中，请稍后再试或更换/填写 Cookie"

    # 61s 后仍未冷却: 时长用的是 quota (3600) 而非 transport 冷却 (60)
    ticks[0] += 61
    assert state.is_cooling("subtitlecat", cookie=None) is True
    ticks[0] += 3600
    assert state.is_cooling("subtitlecat", cookie=None) is False


@pytest.mark.asyncio(loop_scope="function")
async def test_transport_retries_then_cooldown(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """RequestError 按 1s/2s 退避重试; 三次失败后按 cooldown_seconds 冷却."""
    ticks = [0.0]
    delays: list[float] = []
    _patch_sleep(monkeypatch, delays)
    state = SubtitleSourceState(clock=lambda: ticks[0])
    _library, metadata, medias = await _scene(repo, tmp_path)
    assert metadata.id is not None and medias[0].id is not None
    target = Path(medias[0].path).parent / "ABC-123.srt"

    attempts = {"n": 0}

    async def flaky_download(_candidate: SubtitleCandidate) -> SubtitleFile:
        attempts["n"] += 1
        if attempts["n"] <= 2:
            raise RequestError(
                "https://www.subtitlecat.com/subs/a/b.srt",
                RequestFailure(kind=FailureKind.CURL, message="curl error"),
            )
        return SubtitleFile(name="b.srt", text=_SRT_ZH_CN)

    source = FakeSubtitleSource(
        _source("subtitlecat", cooldown_seconds=60),
        results=[_candidate(SubtitleLanguage.ZH_CN, title="ja", raw="zh-cn")],
        download_fn=flaky_download,
    )
    _install_sources(monkeypatch, source)
    handler = _handler(repo, _hot(source.config, existing_policy="overwrite"), state=state)

    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    assert delays == [1.0, 2.0]
    assert state.is_cooling("subtitlecat", cookie=None) is False

    # 三次全失败: 退避后抛出 → cooldown_seconds 冷却
    delays.clear()
    source2 = FakeSubtitleSource(
        _source("subtitlecat", cooldown_seconds=60),
        results=[_candidate(SubtitleLanguage.ZH_CN, title="ja", raw="zh-cn")],
        download_fn=_failing_download,
    )
    _install_sources(monkeypatch, source2)
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is False
    assert outcome.error == "字幕下载或校验全部失败"
    assert delays == [1.0, 2.0]
    assert state.is_cooling("subtitlecat", cookie=None) is True
    ticks[0] += 61
    assert state.is_cooling("subtitlecat", cookie=None) is False
    # 阶段1 已写入的内容不被阶段2 的失败破坏
    assert target.read_text("utf-8") == _SRT_ZH_CN


class _FailingSession:
    """替换 ``WebClient._session``: 请求阶段或流读取阶段抛 ``CurlError``, 记录发出次数."""

    def __init__(self, *, fail_stream: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self._fail_stream = fail_stream

    async def request(self, method: str, url: str, **kwargs: Any) -> Any:
        self.calls.append({"method": method, "url": url, **kwargs})
        if self._fail_stream:
            return _StreamFailingResponse()
        raise CurlError("unexpected eof")


class _StreamFailingResponse:
    def __init__(self) -> None:
        self.url = ""
        self.content = b""
        self.status_code = 200
        self.headers: dict[str, str] = {}
        self.quit_now = asyncio.Event()

    async def aiter_content(self) -> AsyncIterator[bytes]:
        yield b"partial"
        raise CurlError("unexpected eof during stream")

    async def aclose(self) -> None:
        return


class _BoundedSource(FakeSubtitleSource):
    """download 经基类 ``_download`` 走真实 ``WebClient.download_bounded``."""

    def __init__(self, config: SubtitleSourceConfig, dest_dir: Path, web: WebClient) -> None:
        super().__init__(config, results=[_candidate(SubtitleLanguage.ZH_CN, title="ja", raw="zh-cn")])
        self._dest_dir = dest_dir
        self._web = web

    async def download(self, candidate: SubtitleCandidate) -> SubtitleFile:
        self.download_calls.append(candidate)
        dest = self._dest_dir / "payload.srt"
        ok = await self._download(
            "https://www.subtitlecat.com/subs/ab/cd-ja.srt", dest, max_bytes=MAX_SUBTITLE_DOWNLOAD_BYTES
        )
        if not ok:
            raise SubtitleValidationError("字幕下载失败或超过大小上限")
        return SubtitleFile(name="cd-ja.srt", text=dest.read_text(encoding="utf-8"))


@pytest.mark.asyncio(loop_scope="function")
async def test_real_download_bounded_failure_retries_once_per_layer_and_cools(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真实 WebClient + 传输中断: download_bounded 每层一次, handler 退避重试后冷却."""
    delays: list[float] = []
    _patch_sleep(monkeypatch, delays)
    web = _fast_web()
    session = _FailingSession()
    monkeypatch.setattr(web, "_session", session)
    _library, metadata, medias = await _scene(repo, tmp_path)
    assert metadata.id is not None and medias[0].id is not None
    source = _BoundedSource(_source("subtitlecat"), tmp_path, web)
    _install_sources(monkeypatch, source)
    state = SubtitleSourceState()
    handler = _handler(repo, _hot(source.config), state=state, web_client=web)

    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is False
    assert outcome.error == "字幕下载或校验全部失败"
    assert len(session.calls) == 3
    assert delays == [1.0, 2.0]
    assert state.is_cooling("subtitlecat", cookie=None) is True
    assert list(tmp_path.glob("payload*")) == []


@pytest.mark.asyncio(loop_scope="function")
async def test_real_download_bounded_stream_failure_retries_and_cools(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """响应头成功但流读取中断 → download_bounded 归一为 RequestError, 同一重试/冷却路径."""
    delays: list[float] = []
    _patch_sleep(monkeypatch, delays)
    web = _fast_web()
    session = _FailingSession(fail_stream=True)
    monkeypatch.setattr(web, "_session", session)
    _library, metadata, medias = await _scene(repo, tmp_path)
    assert metadata.id is not None and medias[0].id is not None
    source = _BoundedSource(_source("subtitlecat"), tmp_path, web)
    _install_sources(monkeypatch, source)
    state = SubtitleSourceState()
    handler = _handler(repo, _hot(source.config), state=state, web_client=web)

    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is False
    assert len(session.calls) == 3
    assert delays == [1.0, 2.0]
    assert state.is_cooling("subtitlecat", cookie=None) is True


@pytest.mark.asyncio(loop_scope="function")
async def test_validation_error_not_retried_and_no_cooldown(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    delays: list[float] = []
    _patch_sleep(monkeypatch, delays)
    _library, metadata, _ = await _scene(repo, tmp_path)
    assert metadata.id is not None
    source = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.ZH_CN, title="bad", raw="zh-cn")],
        downloads={"bad": SubtitleValidationError("字幕内容是 HTML 页面而非字幕")},
    )
    _install_sources(monkeypatch, source)
    state = SubtitleSourceState()
    handler = _handler(repo, _hot(source.config), state=state)
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert delays == []
    assert state.is_cooling("subtitlecat", cookie=None) is False
    assert outcome.success is False
    assert outcome.error == "字幕下载或校验全部失败"
    assert source.download_calls != []


@pytest.mark.asyncio(loop_scope="function")
async def test_refresh_called_with_consume_path(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """每个 written 文件按实际落盘目标刷新标记."""
    calls: list[tuple[int, Path]] = []
    real_refresh = refresh_external_subtitle

    async def spy(r: Any, m: Any, lib: Any, *, consume_path: Path | None = None) -> None:
        assert m.id is not None and consume_path is not None
        calls.append((m.id, consume_path))
        await real_refresh(r, m, lib, consume_path=consume_path)

    monkeypatch.setattr(subtitle_fetch_module, "refresh_external_subtitle", spy)
    _library, metadata, medias = await _scene(repo, tmp_path)
    assert metadata.id is not None and medias[0].id is not None
    source = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.ZH_CN, title="zh_cn", raw="zh-cn")],
        downloads={"zh_cn": SubtitleFile(name="zh_cn.srt", text=_SRT_ZH_CN)},
    )
    _install_sources(monkeypatch, source)
    handler = _handler(repo, _hot(source.config))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    target = Path(medias[0].path).parent / "ABC-123.srt"
    assert calls == [(medias[0].id, target)]
    refreshed = await repo.get_media_file(medias[0].id)
    assert refreshed is not None and refreshed.has_external_subtitle is True


# --- 运行时生命期 ---


@pytest.mark.asyncio(loop_scope="function")
async def test_rebuild_reconciles_cookie_and_keeps_state(
    repo: Repository,
    resource_store: ResourceStore,
    tmp_path: Path,
) -> None:
    """同一冷却状态实例跨重建复用; cookie 变更经 reconcile 清掉匿名冷却."""
    hot = _hot(_source("avsubtitles", cookie="sid=1"))
    stack = build_network_stack(hot)
    runtime = AppRuntime(
        repo=repo,
        config=ConfigManager(cold=ColdSettings(data_dir=tmp_path / "cold"), hot=hot),
        worker=AsyncWorker(repo=repo, handlers={}),
        web_client=stack.web_client,
        http_client=stack.http_client,
        factory=stack.factory,
        event_bus=EventBus(),
        release_checker=ReleaseChecker(),
        resource_store=resource_store,
        proxy_failure_cache=ProxyFailureCache(),
        safe_dirs=[],
    )
    state = runtime.subtitle_source_state
    assert isinstance(state, SubtitleSourceState)
    state.cooldown("avsubtitles", 60, cookie=None)
    assert state.is_cooling("avsubtitles", cookie=None) is True

    runtime._rebuild()

    # 重建用新 hot 的 cookie 对账: 匿名冷却不再命中新指纹
    assert state.is_cooling("avsubtitles", cookie="sid=1") is False
    # 同一实例注入新 worker 的 handler
    handler = runtime.worker._handlers[TaskType.SUBTITLE_FETCH]
    assert isinstance(handler, SubtitleFetchHandler)
    assert handler._state is state


@pytest.mark.asyncio(loop_scope="function")
async def test_start_app_shares_subtitle_state_with_initial_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """bootstrap 创建的冷却状态同时注入初始 worker 与 AppRuntime, 配置重建后冷却仍在."""
    monkeypatch.setenv("AMANE_DATA_DIR", str(tmp_path))
    session = await start_app()
    try:
        runtime = session.runtime
        state = runtime.subtitle_source_state
        assert isinstance(state, SubtitleSourceState)
        initial = runtime.worker._handlers[TaskType.SUBTITLE_FETCH]
        assert isinstance(initial, SubtitleFetchHandler)
        assert initial._state is state
        state.cooldown("avsubtitles", 60, cookie=None)
        assert state.is_cooling("avsubtitles", cookie=None) is True
        runtime._rebuild()
        rebuilt = runtime.worker._handlers[TaskType.SUBTITLE_FETCH]
        assert isinstance(rebuilt, SubtitleFetchHandler)
        assert rebuilt._state is state
        assert state.is_cooling("avsubtitles", cookie=None) is True
    finally:
        await session.aclose()


@pytest.mark.asyncio(loop_scope="function")
async def test_request_error_cooldown_skips_remaining_candidates(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """首候选 RequestError 重试用尽冷却源后, 同源剩余候选不再发起下载."""
    delays: list[float] = []
    _patch_sleep(monkeypatch, delays)
    _library, metadata, _ = await _scene(repo, tmp_path)
    assert metadata.id is not None
    source = FakeSubtitleSource(
        _source("subtitlecat", cooldown_seconds=60),
        results=[
            _candidate(SubtitleLanguage.ZH_CN, title="first", raw="zh-cn"),
            _candidate(SubtitleLanguage.ZH_CN, title="second", raw="zh-cn"),
        ],
        download_fn=_failing_download,
    )
    _install_sources(monkeypatch, source)
    handler = _handler(repo, _hot(source.config))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is False
    assert {candidate.title for candidate in source.download_calls} == {"first"}
    assert len(source.download_calls) == 3
    assert delays == [1.0, 2.0]


@pytest.mark.asyncio(loop_scope="function")
async def test_plan_file_security_error_becomes_failed_outcome(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """模板渲染抛非 ValueError 异常 (Jinja 沙箱 SecurityError) 只让该文件 failed, 不逃出 handler."""
    _library, metadata, medias = await _scene(repo, tmp_path)
    assert metadata.id is not None and medias[0].id is not None
    source = FakeSubtitleSource(_source("subtitlecat"), results=[])
    _install_sources(monkeypatch, source)
    handler = _handler(repo, _hot(source.config))
    handler._hot.naming = NamingConfig(syntax="jinja", subtitle_template='{{ "".__class__.__mro__ }}.srt')
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is False
    files = _files(outcome.result)
    assert len(files) == 1
    assert files[0].media_file_id == medias[0].id
    assert files[0].status == "failed"
    assert files[0].reason is not None and "路径模板禁止读取属性" in files[0].reason


@pytest.mark.asyncio(loop_scope="function")
async def test_write_failure_isolation_for_unexpected_error(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """写盘阶段抛非 OSError 异常也只失败该文件, 不逃出 handler."""
    _library, metadata, medias = await _scene(repo, tmp_path, filenames=("ABC-123-CD1.mp4", "ABC-123-CD2.mp4"))
    assert metadata.id is not None
    assert all(media.id is not None for media in medias)
    source = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.ZH_CN, title="zh_cn", raw="zh-cn")],
        downloads={"zh_cn": SubtitleFile(name="zh_cn.srt", text=_SRT_ZH_CN)},
    )
    _install_sources(monkeypatch, source)
    handler = _handler(repo, _hot(source.config))
    real_replace = Path.replace
    replaced: list[str] = []

    def flaky_replace(self: Path, target: Path) -> Path:
        if self.suffix == ".tmp" and target.name == "ABC-123-CD1.srt":
            raise RuntimeError("boom on first")
        replaced.append(target.name)
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", flaky_replace)
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    files = _files(outcome.result)
    assert [row.status for row in files] == ["failed", "written"]
    assert files[0].reason is not None and "boom on first" in files[0].reason
    assert replaced == ["ABC-123-CD2.srt"]


@pytest.mark.asyncio(loop_scope="function")
async def test_skipped_and_failed_files_returns_success(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """部分文件 skipped、其余候选下载全失败时仍按 §7 逐文件语义判成功."""
    _library, metadata, medias = await _scene(repo, tmp_path, filenames=("ABC-123-CD1.mp4", "ABC-123-CD2.mp4"))
    assert metadata.id is not None
    first, second = medias
    assert first.id is not None and second.id is not None
    video_dir = Path(first.path).parent
    (video_dir / "ABC-123-CD1.srt").write_text(_SRT_ZH_CN, encoding="utf-8")
    source = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.ZH_CN, title="zh_cn", raw="zh-cn")],
        downloads={"zh_cn": SubtitleValidationError("bad payload")},
    )
    _install_sources(monkeypatch, source)
    handler = _handler(repo, _hot(source.config))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    assert outcome.error is None
    fetched = _result(outcome.result)
    assert fetched.skipped is None
    assert fetched.source is None and fetched.language is None and fetched.origin is None
    assert fetched.files == [
        SubtitleFileOutcome(media_file_id=first.id, status="skipped", reason="existing"),
        SubtitleFileOutcome(media_file_id=second.id, status="failed", reason="bad payload"),
    ]


@pytest.mark.asyncio(loop_scope="function")
async def test_all_files_failed_sets_task_error(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """全部文件失败时任务 error 为首个失败原因, 而非 None (worker 会显示 Unknown error)."""
    lib_root = tmp_path / "lib"
    escape_root = tmp_path / "escape"
    lib_root.mkdir()
    escape_root.mkdir()
    lib1 = await repo.create_library(name="a", path=str(lib_root))
    lib2 = await repo.create_library(name="b", path=str(escape_root))
    assert lib1.id is not None and lib2.id is not None
    metadata = await repo.upsert_metadata(number="ABC-123")
    assert metadata.id is not None
    bad_video = escape_root / "ABC-123-b.mp4"
    bad_video.write_bytes(b"\x00" * 16)
    bad = await repo.create_media_file(
        lib2.id, path=str(bad_video), number="ABC-123", status=MediaFileStatus.SCRAPED, metadata_id=metadata.id
    )
    assert bad.id is not None
    await repo.upsert_config_override(lib2.id, "naming", {"subtitle_template": "../x.srt"})
    source = FakeSubtitleSource(_source("subtitlecat"), results=[])
    _install_sources(monkeypatch, source)
    handler = _handler(repo, _hot(source.config))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is False
    files = _files(outcome.result)
    assert len(files) == 1
    assert files[0].status == "failed"
    assert files[0].reason is not None and "路径越界" in files[0].reason
    assert outcome.error == files[0].reason


@pytest.mark.asyncio(loop_scope="function")
async def test_subtitle_file_permissions_new_and_overwrite(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """新建字幕权限 0644; overwrite 保留原目标权限, 不让 mkstemp 的 0600 泄漏到目标."""
    _library, metadata, medias = await _scene(repo, tmp_path)
    assert metadata.id is not None and medias[0].id is not None
    target = Path(medias[0].path).parent / "ABC-123.srt"
    source = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.ZH_CN, title="zh_cn", raw="zh-cn")],
        downloads={"zh_cn": SubtitleFile(name="zh_cn.srt", text=_SRT_ZH_CN)},
    )
    _install_sources(monkeypatch, source)
    handler = _handler(repo, _hot(source.config))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    assert stat.S_IMODE(target.stat().st_mode) == 0o644

    target.chmod(0o640)
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id, existing_policy="overwrite"))
    assert outcome.success is True
    assert stat.S_IMODE(target.stat().st_mode) == 0o640

    target.chmod(0o4755)
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id, existing_policy="overwrite"))
    assert outcome.success is True
    # 只沿用普通权限位, setuid/setgid/sticky 不复制到字幕文件
    assert stat.S_IMODE(target.stat().st_mode) == 0o755


# --- 结果字段与原文快照 ---


def _snapshot_task(task_id: int = 42) -> Task:
    return Task(id=task_id, type=TaskType.SUBTITLE_FETCH, payload={})


def _orig_snapshot(log_dir: Path, task_id: int = 42) -> Path:
    return task_dir_for(log_dir, task_id) / "subtitle" / "orig.srt"


@pytest.mark.asyncio(loop_scope="function")
async def test_result_records_candidate_ref_original_language_and_content_sha256(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _library, metadata, _medias = await _scene(repo, tmp_path)
    assert metadata.id is not None
    src = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.JA, title="ja", raw="ja")],
        downloads={"ja": SubtitleFile(name="ja.srt", text=_SRT_JA)},
    )
    _install_sources(monkeypatch, src)
    handler = _handler(repo, _hot(src.config, translate_foreign=True), translator=StubTranslator([_SRT_JA_TRANSLATED]))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    fetched = _result(outcome.result)
    assert fetched.candidate_ref == {"key": "ja"}
    assert fetched.original_language is SubtitleLanguage.JA
    assert fetched.content_sha256 == hashlib.sha256(_SRT_JA_TRANSLATED.encode("utf-8")).hexdigest()


@pytest.mark.asyncio(loop_scope="function")
async def test_native_result_has_ref_but_no_content_sha256(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _library, metadata, _medias = await _scene(repo, tmp_path)
    assert metadata.id is not None
    src = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.ZH_CN, title="zh_cn", raw="zh-cn")],
        downloads={"zh_cn": SubtitleFile(name="zh_cn.srt", text=_SRT_ZH_CN)},
    )
    _install_sources(monkeypatch, src)
    handler = _handler(repo, _hot(src.config))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    assert outcome.success is True
    fetched = _result(outcome.result)
    assert fetched.translated is False
    assert fetched.candidate_ref == {"key": "zh_cn"}
    assert fetched.original_language is SubtitleLanguage.ZH_CN
    assert fetched.content_sha256 is None


@pytest.mark.asyncio(loop_scope="function")
async def test_translated_run_writes_original_snapshot(
    tmp_path: Path, repo: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    _library, metadata, medias = await _scene(repo, tmp_path)
    assert metadata.id is not None and medias[0].id is not None
    src = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.JA, title="ja", raw="ja")],
        downloads={"ja": SubtitleFile(name="ja.srt", text=_SRT_JA)},
    )
    _install_sources(monkeypatch, src)
    handler = _handler(repo, _hot(src.config, translate_foreign=True), translator=StubTranslator([_SRT_JA_TRANSLATED]))
    log_dir = tmp_path / "logs"
    task = _snapshot_task()
    rec = Recorder.begin(log_dir, task, HotSettings())
    try:
        outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    finally:
        rec.close()
    assert outcome.success is True
    assert _result(outcome.result).translated is True
    target = Path(medias[0].path).parent / "ABC-123.srt"
    assert target.read_text("utf-8") == _SRT_JA_TRANSLATED
    snapshot = _orig_snapshot(log_dir)
    assert snapshot.read_text("utf-8") == _SRT_JA
    assert snapshot.read_text("utf-8") != _SRT_JA_TRANSLATED


@pytest.mark.asyncio(loop_scope="function")
async def test_snapshot_not_written_when_all_writes_fail(
    tmp_path: Path, repo: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    _library, metadata, _medias = await _scene(repo, tmp_path)
    assert metadata.id is not None

    async def fail_write(self: SubtitleFetchHandler, plan: Any, content: str) -> SubtitleFileOutcome:
        assert plan.media.id is not None
        return SubtitleFileOutcome(media_file_id=plan.media.id, status="failed", reason="disk full")

    monkeypatch.setattr(SubtitleFetchHandler, "_write_target", fail_write)
    src = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.JA, title="ja", raw="ja")],
        downloads={"ja": SubtitleFile(name="ja.srt", text=_SRT_JA)},
    )
    _install_sources(monkeypatch, src)
    handler = _handler(repo, _hot(src.config, translate_foreign=True), translator=StubTranslator([_SRT_JA_TRANSLATED]))
    log_dir = tmp_path / "logs"
    task = _snapshot_task()
    rec = Recorder.begin(log_dir, task, HotSettings())
    try:
        outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    finally:
        rec.close()
    assert outcome.success is False
    assert outcome.error == "disk full"
    fetched = _result(outcome.result)
    assert [row.status for row in fetched.files] == ["failed"]
    assert fetched.translated is True
    assert fetched.candidate_ref == {"key": "ja"}
    assert fetched.content_sha256 is None
    assert not _orig_snapshot(log_dir).exists()


@pytest.mark.asyncio(loop_scope="function")
async def test_snapshot_not_written_for_native_or_without_recorder(
    tmp_path: Path, repo: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 原生中文: translated=false, 有 Recorder 也不写
    _library, metadata, _medias = await _scene(repo, tmp_path / "native")
    assert metadata.id is not None
    native = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.ZH_CN, title="zh_cn", raw="zh-cn")],
        downloads={"zh_cn": SubtitleFile(name="zh_cn.srt", text=_SRT_ZH_CN)},
    )
    _install_sources(monkeypatch, native)
    handler = _handler(repo, _hot(native.config))
    native_logs = tmp_path / "native-logs"
    rec = Recorder.begin(native_logs, _snapshot_task(), HotSettings())
    try:
        outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    finally:
        rec.close()
    assert outcome.success is True
    fetched = _result(outcome.result)
    assert fetched.translated is False
    assert fetched.candidate_ref == {"key": "zh_cn"}
    assert fetched.original_language is SubtitleLanguage.ZH_CN
    assert fetched.content_sha256 is None
    assert not _orig_snapshot(native_logs).exists()

    # 无 recorder 上下文: 翻译成功仍不写快照, 结果照常填 content_sha256
    assert subtitle_fetch_module.get_recorder() is None
    _library2, metadata2, _medias2 = await _scene(repo, tmp_path / "norec")
    assert metadata2.id is not None
    ja = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.JA, title="ja", raw="ja")],
        downloads={"ja": SubtitleFile(name="ja.srt", text=_SRT_JA)},
    )
    _install_sources(monkeypatch, ja)
    handler2 = _handler(repo, _hot(ja.config, translate_foreign=True), translator=StubTranslator([_SRT_JA_TRANSLATED]))
    outcome2 = await handler2.handle(SubtitleFetchPayload(metadata_id=metadata2.id))
    assert outcome2.success is True
    fetched2 = _result(outcome2.result)
    assert fetched2.translated is True
    assert fetched2.candidate_ref == {"key": "ja"}
    assert fetched2.original_language is SubtitleLanguage.JA
    assert fetched2.content_sha256 == hashlib.sha256(_SRT_JA_TRANSLATED.encode("utf-8")).hexdigest()
    assert not (tmp_path / "logs").exists()


@pytest.mark.asyncio(loop_scope="function")
async def test_snapshot_write_failure_only_warns(
    tmp_path: Path, repo: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    _library, metadata, medias = await _scene(repo, tmp_path)
    assert metadata.id is not None and medias[0].id is not None
    src = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.JA, title="ja", raw="ja")],
        downloads={"ja": SubtitleFile(name="ja.srt", text=_SRT_JA)},
    )
    _install_sources(monkeypatch, src)
    handler = _handler(repo, _hot(src.config, translate_foreign=True), translator=StubTranslator([_SRT_JA_TRANSLATED]))
    real_replace = subtitle_fetch_module.os.replace

    def replace_failing_on_snapshot(src: Any, dst: Any) -> None:
        if Path(dst).name == "orig.srt":
            raise OSError("snapshot disk full")
        real_replace(src, dst)

    monkeypatch.setattr(subtitle_fetch_module.os, "replace", replace_failing_on_snapshot)
    log_dir = tmp_path / "logs"
    rec = Recorder.begin(log_dir, _snapshot_task(), HotSettings())
    try:
        with capture_logs() as logs:
            outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    finally:
        rec.close()
    assert outcome.success is True
    fetched = _result(outcome.result)
    assert fetched.translated is True
    assert fetched.content_sha256 == hashlib.sha256(_SRT_JA_TRANSLATED.encode("utf-8")).hexdigest()
    target = Path(medias[0].path).parent / "ABC-123.srt"
    assert target.read_text("utf-8") == _SRT_JA_TRANSLATED
    snapshot = _orig_snapshot(log_dir)
    assert not snapshot.exists()
    assert list(snapshot.parent.glob(".orig.*")) == []
    assert any(log["log_level"] == "warning" and log["event"] == "subtitle original snapshot failed" for log in logs)


# --- 共享件: retry_subtitle_transport / resolve_subtitle_target ---


def _request_error(index: int = 0) -> RequestError:
    return RequestError(f"https://www.subtitlecat.com/subs/a/{index}.srt")


@pytest.mark.parametrize(
    ("failures", "expected_delays", "exhausted"),
    [
        (0, [], False),
        (1, [1.0], False),
        (2, [1.0, 2.0], False),
        (3, [1.0, 2.0], True),
    ],
)
@pytest.mark.asyncio(loop_scope="function")
async def test_retry_subtitle_transport(
    monkeypatch: pytest.MonkeyPatch,
    failures: int,
    expected_delays: list[float],
    exhausted: bool,
) -> None:
    """仅 RequestError 按 1s/2s 重试, 3 次耗尽抛最后一次; 成功时返回操作结果."""
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    errors = [_request_error(index) for index in range(failures)]
    calls = 0

    async def operation() -> str:
        nonlocal calls
        current = calls
        calls += 1
        if current < failures:
            raise errors[current]
        return "ok"

    if exhausted:
        with pytest.raises(RequestError) as exc_info:
            await subtitle_fetch_module.retry_subtitle_transport(operation)
        assert exc_info.value is errors[-1]
        assert calls == 3
    else:
        assert await subtitle_fetch_module.retry_subtitle_transport(operation) == "ok"
        assert calls == failures + 1
    assert sleeps == expected_delays


@pytest.mark.parametrize(
    "error",
    [
        ValueError("bad payload"),
        SubtitleValidationError("字幕内容是 HTML 页面而非字幕"),
        SubtitleQuotaExceededError("配额用尽"),
    ],
)
@pytest.mark.asyncio(loop_scope="function")
async def test_retry_subtitle_transport_non_request_error_passthrough(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """非 RequestError (校验/配额/其它异常) 不重试、不等待, 立即穿透."""
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    calls = 0

    async def operation() -> str:
        nonlocal calls
        calls += 1
        raise error

    with pytest.raises(type(error)) as exc_info:
        await subtitle_fetch_module.retry_subtitle_transport(operation)
    assert exc_info.value is error
    assert calls == 1
    assert sleeps == []


@pytest.mark.asyncio(loop_scope="function")
async def test_resolve_subtitle_target_default_template(repo: Repository, tmp_path: Path) -> None:
    """默认模板下 subtitle_source 名沿用原文件名, 落在视频同目录; 返回库与文件相位."""
    library, metadata, medias = await _scene(repo, tmp_path)
    assert library.id is not None and metadata.id is not None and medias[0].id is not None
    video = Path(medias[0].path)
    resolved = await subtitle_fetch_module.resolve_subtitle_target(
        repo,
        _hot(),
        medias[0],
        metadata,
        subtitle_source=Path("ABC-123.srt"),
        safe_dirs=(),
        parse_rules=None,
        placeholders=None,
    )
    assert isinstance(resolved, subtitle_fetch_module._ResolvedTarget)
    assert resolved.target == video.parent / "ABC-123.srt"
    assert resolved.library.id == library.id
    assert resolved.file_info.number == "ABC-123"


@pytest.mark.asyncio(loop_scope="function")
async def test_resolve_subtitle_target_uses_given_source_name(repo: Repository, tmp_path: Path) -> None:
    """旧路径重算时 subtitle_source 名驱动 {raw_srt_name}, 不取当前视频 stem."""
    _library, metadata, medias = await _scene(repo, tmp_path, filenames=("ABC-123-C.mp4",))
    assert metadata.id is not None and medias[0].id is not None
    resolved = await subtitle_fetch_module.resolve_subtitle_target(
        repo,
        _hot(),
        medias[0],
        metadata,
        subtitle_source=Path("ABC-123.srt"),
    )
    assert resolved.target == Path(medias[0].path).parent / "ABC-123.srt"
    assert resolved.file_info.number == "ABC-123"


@pytest.mark.asyncio(loop_scope="function")
async def test_resolve_subtitle_target_library_missing_raises(repo: Repository, tmp_path: Path) -> None:
    """索引行指向不存在的库 → ValueError("媒体库不存在")."""
    lib_root = tmp_path / "lib"
    lib_root.mkdir()
    metadata = await repo.upsert_metadata(number="ABC-123")
    assert metadata.id is not None
    video = lib_root / "ABC-123.mp4"
    video.write_bytes(b"\x00" * 16)
    media = await repo.create_media_file(
        9999, path=str(video), number="ABC-123", status=MediaFileStatus.SCRAPED, metadata_id=metadata.id
    )
    with pytest.raises(ValueError, match=r"^媒体库不存在$"):
        await subtitle_fetch_module.resolve_subtitle_target(
            repo, _hot(), media, metadata, subtitle_source=Path("ABC-123.srt")
        )


@pytest.mark.asyncio(loop_scope="function")
async def test_resolve_subtitle_target_escape_raises(repo: Repository, tmp_path: Path) -> None:
    """模板越界抛 ValueError("路径越界..."), 由调用方决定转 failed outcome/404."""
    library, metadata, medias = await _scene(repo, tmp_path)
    assert library.id is not None and metadata.id is not None and medias[0].id is not None
    await repo.upsert_config_override(library.id, "naming", {"subtitle_template": "../x.srt"})
    with pytest.raises(ValueError, match="路径越界"):
        await subtitle_fetch_module.resolve_subtitle_target(
            repo, _hot(), medias[0], metadata, subtitle_source=Path("ABC-123.srt")
        )


@pytest.mark.asyncio(loop_scope="function")
async def test_resolve_subtitle_target_offloads_sync_work(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """parse_file_info 与 resolve_subtitle_path 均在工作线程执行, 不阻塞事件循环."""
    _library, metadata, medias = await _scene(repo, tmp_path)
    assert metadata.id is not None and medias[0].id is not None
    main = threading.main_thread()
    seen: list[tuple[str, bool]] = []
    real_parse = subtitle_fetch_module.parse_file_info
    real_resolve = subtitle_fetch_module.resolve_subtitle_path

    def parse_spy(*args: Any, **kwargs: Any) -> FileInfo:
        seen.append(("parse_file_info", threading.current_thread() is main))
        return real_parse(*args, **kwargs)

    def resolve_spy(*args: Any, **kwargs: Any) -> Path:
        seen.append(("resolve_subtitle_path", threading.current_thread() is main))
        return real_resolve(*args, **kwargs)

    monkeypatch.setattr(subtitle_fetch_module, "parse_file_info", parse_spy)
    monkeypatch.setattr(subtitle_fetch_module, "resolve_subtitle_path", resolve_spy)
    resolved = await subtitle_fetch_module.resolve_subtitle_target(
        repo, _hot(), medias[0], metadata, subtitle_source=Path("ABC-123.srt")
    )
    assert resolved.target == Path(medias[0].path).parent / "ABC-123.srt"
    assert seen == [("parse_file_info", False), ("resolve_subtitle_path", False)]
