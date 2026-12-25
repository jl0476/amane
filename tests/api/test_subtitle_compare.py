"""GET /api/tasks/{id}/subtitle-compare 端点测试.

覆盖译文定位四步 (记录路径 / 重算 / 内容哈希扫描 / 404)、原文三步 (快照 / ref 重下 / missing)、
覆盖校验与 cue 对齐, 以及整理器真实移动后的重算命中.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

import pytest
from fastapi import FastAPI
from structlog.testing import capture_logs

import amane.api.routes.tasks as tasks_module
from amane.config import HotSettings, SubtitleSourceConfig
from amane.crawlers.subtitle import (
    SubtitleCandidate,
    SubtitleFile,
    SubtitleLanguage,
    SubtitleOrigin,
    SubtitleQuotaExceededError,
    SubtitleSource,
    SubtitleSourceError,
)
from amane.crawlers.subtitle.validator import SubtitleValidationError
from amane.db.models import MediaFileStatus, Task, TaskType
from amane.handlers import OrganizeHandler, OrganizePayload
from amane.handlers.models import SubtitleFetchResult, SubtitleFileOutcome
from amane.net import RequestError
from amane.net.http import WebClient
from amane.observability.recorder import remove_task_dir, task_dir_for
from amane.organize.template_jinja import JINJA_TEMPLATE_DEFAULTS, JINJA_VIDEO_TEMPLATE_DEFAULT
from tests.helpers import finish_task

if TYPE_CHECKING:
    from pathlib import Path

    from httpx2 import AsyncClient

    from amane.db.models import Library, MediaFile, Metadata
    from amane.db.repository import Repository

_SRT_JA = "1\n00:00:01,000 --> 00:00:02,000\nこんにちは\n"
_SRT_ZH = "1\n00:00:01,000 --> 00:00:02,000\n你好\n"

_CUE = {"index": "1", "timecode": "00:00:01,000 --> 00:00:02,000", "orig": "こんにちは", "translated": "你好"}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _id(obj: Library | Metadata | MediaFile | Task) -> int:
    """取已落库对象的非空 id (测试 setup 后必有值)."""
    assert obj.id is not None
    return obj.id


def _enable_subtitlecat(app: FastAPI) -> None:
    """在内存里启用 subtitlecat 源 (不写盘、不触发 runtime rebuild)。

    用 PATCH /api/config 会经 apply_rebuild() 重启 worker：stop_worker 已把 _stopped 置 True、再次 stop 无效，
    worker 会复活并认领测试造的任务 (PLN-006)，因此直接改运行中配置对象。"""
    runtime = app.state.runtime
    sources = HotSettings().subtitle.model_dump(mode="json")["sources"]
    for src in sources:
        if src["id"] == "subtitlecat":
            src["enabled"] = True
            src["allow_download"] = True
    runtime.config.update({"subtitle": {"sources": sources}}, persist=False)


async def _create_lib(repo: Repository, safe_path: Path, **library_kwargs: Any) -> Library:
    # 显式建库, 根为 safe_path (不要用 seed_library: 它的 path="/" 会让 resolve_rendered 的允许根覆盖 safe_dirs 外路径, 见 PLN-008)
    return await repo.create_library(name="t", path=str(safe_path), **library_kwargs)


class FakeSource(SubtitleSource):
    """记录 validate_ref/download 调用的假源; 不出站."""

    def __init__(
        self,
        app: FastAPI,
        config: SubtitleSourceConfig,
        *,
        download: SubtitleFile | Exception | None = None,
        validate_error: SubtitleSourceError | None = None,
    ) -> None:
        super().__init__(app.state.runtime.web_client, config)
        self.downloads: list[SubtitleCandidate] = []
        self.validate_calls: list[dict[str, str]] = []
        self._download_result = download
        self._validate_error = validate_error

    async def search(self, number: str) -> list[SubtitleCandidate]:
        return []

    def validate_ref(self, ref: dict[str, str]) -> dict[str, str]:
        self.validate_calls.append(ref)
        if self._validate_error is not None:
            raise self._validate_error
        return ref

    async def download(self, candidate: SubtitleCandidate) -> SubtitleFile:
        self.downloads.append(candidate)
        if isinstance(self._download_result, Exception):
            raise self._download_result
        if self._download_result is None:
            raise SubtitleValidationError("假源未预设下载结果")
        return self._download_result


def _fake_source(
    app: FastAPI,
    *,
    download: SubtitleFile | Exception | None = None,
    validate_error: SubtitleSourceError | None = None,
) -> FakeSource:
    config = next(c for c in app.state.runtime.config.hot.subtitle.sources if c.id == "subtitlecat")
    return FakeSource(app, config, download=download, validate_error=validate_error)


def _install_fake(monkeypatch: pytest.MonkeyPatch, source: FakeSource) -> list[list[SubtitleSourceConfig]]:
    received: list[list[SubtitleSourceConfig]] = []

    def fake_build(web_client: WebClient, configs: Sequence[SubtitleSourceConfig]) -> list[SubtitleSource]:
        received.append(list(configs))
        return [source]

    monkeypatch.setattr(tasks_module, "build_subtitle_sources", fake_build)
    return received


def _log_dir(app: FastAPI) -> Path:
    return app.state.runtime.config.cold.log_dir


def _write_snapshot(log_dir: Path, task_id: int, text: str = _SRT_JA) -> Path:
    snapshot = task_dir_for(log_dir, task_id) / "subtitle" / "orig.srt"
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    snapshot.write_text(text, encoding="utf-8")
    return snapshot


def _written(media_file_id: int, path: Path | str) -> SubtitleFileOutcome:
    return SubtitleFileOutcome(media_file_id=media_file_id, status="written", path=str(path))


async def _scene(
    repo: Repository,
    safe_path: Path,
    *,
    video_rel: str = "Studio/ABC-123/ABC-123.mp4",
    subtitle_rel: str | None = "Studio/ABC-123/ABC-123.srt",
    subtitle_text: str | None = _SRT_ZH,
    studio: str = "Studio",
    link_path: str | None = None,
    **library_kwargs: Any,
) -> tuple[Library, Metadata, MediaFile]:
    library = await _create_lib(repo, safe_path, **library_kwargs)
    metadata = await repo.upsert_metadata(number="ABC-123", studio=studio)
    video = safe_path / video_rel
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(b"video")
    if subtitle_rel is not None and subtitle_text is not None:
        subtitle = safe_path / subtitle_rel
        subtitle.parent.mkdir(parents=True, exist_ok=True)
        subtitle.write_text(subtitle_text, encoding="utf-8")
    media = await repo.create_media_file(
        _id(library),
        path=str(video),
        number="ABC-123",
        status=MediaFileStatus.SCRAPED,
        metadata_id=_id(metadata),
        has_external_subtitle=subtitle_text is not None,
        link_path=link_path,
    )
    return library, metadata, media


async def _finish_subtitle_task(
    repo: Repository,
    *,
    metadata_id: int,
    files: list[SubtitleFileOutcome],
    translated: bool = True,
    source: str | None = "subtitlecat",
    candidate_ref: dict[str, str] | None = None,
    content_sha256: str | None = None,
) -> Task:
    task = await repo.create_task(task_type=TaskType.SUBTITLE_FETCH, payload={"metadata_id": metadata_id})
    result = SubtitleFetchResult(
        metadata_id=metadata_id,
        source=source,
        language=SubtitleLanguage.ZH_CN if translated else None,
        origin=SubtitleOrigin.NATIVE_FOREIGN if translated else None,
        translated=translated,
        raw_language="ja" if translated else None,
        candidate_ref=candidate_ref,
        content_sha256=content_sha256 if content_sha256 is not None else (_sha(_SRT_ZH) if translated else None),
        original_language=SubtitleLanguage.JA if translated else None,
        files=files,
    )
    await finish_task(repo, _id(task), result.model_dump(mode="json"))
    return task


# --- 原文快照 / ref 重下 / missing ---


@pytest.mark.asyncio(loop_scope="function")
async def test_snapshot_compare_200(
    client: AsyncClient, repo: Repository, app: FastAPI, stop_worker: None, tmp_path: Path, safe_path: Path
):
    _library, metadata, media = await _scene(repo, safe_path)
    subtitle = safe_path / "Studio" / "ABC-123" / "ABC-123.srt"
    task = await _finish_subtitle_task(
        repo, metadata_id=_id(metadata), files=[_written(_id(media), subtitle)], candidate_ref={"key": "ja"}
    )
    _write_snapshot(_log_dir(app), _id(task))

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 200
    assert resp.json() == {
        "task_id": _id(task),
        "metadata_id": _id(metadata),
        "source": "subtitlecat",
        "orig_language": "ja",
        "translated_language": "zh_cn",
        "translated": True,
        "translated_path": str(subtitle),
        "orig_source": "snapshot",
        "cues": [_CUE],
    }


@pytest.mark.asyncio(loop_scope="function")
async def test_snapshot_missing_ref_download_200(
    client: AsyncClient,
    repo: Repository,
    app: FastAPI,
    stop_worker: None,
    monkeypatch: pytest.MonkeyPatch,
    safe_path: Path,
):
    _enable_subtitlecat(app)
    _library, metadata, media = await _scene(repo, safe_path)
    subtitle = safe_path / "Studio" / "ABC-123" / "ABC-123.srt"
    ref = {"folder": "f", "name": "n", "lang": "ja"}
    task = await _finish_subtitle_task(
        repo, metadata_id=_id(metadata), files=[_written(_id(media), subtitle)], candidate_ref=ref
    )
    source = _fake_source(app, download=SubtitleFile(name="orig.srt", text=_SRT_JA))
    received = _install_fake(monkeypatch, source)

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 200
    body = resp.json()
    assert body["orig_source"] == "ref_download"
    assert body["cues"] == [_CUE]
    assert len(source.downloads) == 1
    assert source.downloads[0].ref == ref
    assert source.downloads[0].source_id == "subtitlecat"
    assert [c.id for c in received[0]] == ["subtitlecat"]
    assert not (task_dir_for(_log_dir(app), _id(task)) / "subtitle" / "orig.srt").exists()


@pytest.mark.asyncio(loop_scope="function")
async def test_snapshot_missing_no_ref_200_missing(
    client: AsyncClient, repo: Repository, app: FastAPI, stop_worker: None, tmp_path: Path, safe_path: Path
):
    _library, metadata, media = await _scene(repo, safe_path)
    subtitle = safe_path / "Studio" / "ABC-123" / "ABC-123.srt"
    task = await _finish_subtitle_task(
        repo, metadata_id=_id(metadata), files=[_written(_id(media), subtitle)], candidate_ref=None, source=None
    )

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 200
    body = resp.json()
    assert body["orig_source"] == "missing"
    assert body["cues"] == []
    assert body["translated_path"] == str(subtitle)


# --- 任务前置校验 ---


@pytest.mark.asyncio(loop_scope="function")
async def test_task_404(client: AsyncClient, stop_worker: None):
    resp = await client.get("tasks/9999/subtitle-compare")

    assert resp.status_code == 404
    assert resp.json()["detail"] == "任务不存在"


@pytest.mark.asyncio(loop_scope="function")
async def test_not_translated_422(
    client: AsyncClient, repo: Repository, app: FastAPI, stop_worker: None, tmp_path: Path, safe_path: Path
):
    _library, metadata, media = await _scene(repo, safe_path)
    subtitle = safe_path / "Studio" / "ABC-123" / "ABC-123.srt"
    task = await _finish_subtitle_task(
        repo, metadata_id=_id(metadata), files=[_written(_id(media), subtitle)], translated=False
    )

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 422
    assert resp.json()["detail"] == "该任务没有可比的翻译结果"


@pytest.mark.asyncio(loop_scope="function")
async def test_not_subtitle_task_422(client: AsyncClient, repo: Repository, stop_worker: None):
    task = await repo.create_task(task_type=TaskType.SCRAPE, payload={"number": "ABC-123"})
    await finish_task(repo, _id(task))

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 422
    assert resp.json()["detail"] == "该任务没有可比的翻译结果"


@pytest.mark.asyncio(loop_scope="function")
async def test_no_written_422(
    client: AsyncClient, repo: Repository, app: FastAPI, stop_worker: None, tmp_path: Path, safe_path: Path
):
    _library, metadata, media = await _scene(repo, safe_path)
    task = await _finish_subtitle_task(
        repo,
        metadata_id=_id(metadata),
        files=[SubtitleFileOutcome(media_file_id=_id(media), status="skipped", reason="existing")],
    )

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 422
    assert resp.json()["detail"] == "该任务没有可比的翻译结果"


# --- 译文定位与校验 ---


@pytest.mark.asyncio(loop_scope="function")
async def test_translated_file_missing_404(
    client: AsyncClient, repo: Repository, app: FastAPI, stop_worker: None, tmp_path: Path, safe_path: Path
):
    _scene_lib, metadata, media = await _scene(repo, safe_path, subtitle_rel=None, subtitle_text=None)
    stale = safe_path / "incoming" / "ABC-123.srt"
    task = await _finish_subtitle_task(repo, metadata_id=_id(metadata), files=[_written(_id(media), stale)])

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 404
    assert resp.json()["detail"] == "译文字幕文件不存在"


@pytest.mark.asyncio(loop_scope="function")
async def test_content_sha256_mismatch_409(
    client: AsyncClient, repo: Repository, app: FastAPI, stop_worker: None, tmp_path: Path, safe_path: Path
):
    _library, metadata, media = await _scene(repo, safe_path)
    subtitle = safe_path / "Studio" / "ABC-123" / "ABC-123.srt"
    task = await _finish_subtitle_task(
        repo, metadata_id=_id(metadata), files=[_written(_id(media), subtitle)], content_sha256=_sha(_SRT_ZH)
    )
    subtitle.write_text(_SRT_JA, encoding="utf-8")

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 409
    assert resp.json()["detail"] == "译文字幕已被后续任务覆盖"


@pytest.mark.asyncio(loop_scope="function")
async def test_translated_invalid_srt_422(
    client: AsyncClient, repo: Repository, app: FastAPI, stop_worker: None, tmp_path: Path, safe_path: Path
):
    _library, metadata, media = await _scene(repo, safe_path, subtitle_text="这不是 SRT\n")
    subtitle = safe_path / "Studio" / "ABC-123" / "ABC-123.srt"
    task = await _finish_subtitle_task(repo, metadata_id=_id(metadata), files=[_written(_id(media), subtitle)])

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 422
    assert resp.json()["detail"] == "译文字幕解析失败"


@pytest.mark.asyncio(loop_scope="function")
async def test_cue_index_mismatch_422(
    client: AsyncClient, repo: Repository, app: FastAPI, stop_worker: None, tmp_path: Path, safe_path: Path
):
    _library, metadata, media = await _scene(repo, safe_path)
    subtitle = safe_path / "Studio" / "ABC-123" / "ABC-123.srt"
    task = await _finish_subtitle_task(repo, metadata_id=_id(metadata), files=[_written(_id(media), subtitle)])
    _write_snapshot(_log_dir(app), _id(task), "2\n00:00:01,000 --> 00:00:02,000\nこんにちは\n")

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 422
    assert resp.json()["detail"] == "原文字幕与译文字幕 cue 序号不一致"


# --- 原文回退重下 ---


@pytest.mark.asyncio(loop_scope="function")
async def test_snapshot_corrupt_falls_back_to_ref_download(
    client: AsyncClient,
    repo: Repository,
    app: FastAPI,
    stop_worker: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    safe_path: Path,
):
    _enable_subtitlecat(app)
    _library, metadata, media = await _scene(repo, safe_path)
    subtitle = safe_path / "Studio" / "ABC-123" / "ABC-123.srt"
    ref = {"folder": "f", "name": "n", "lang": "ja"}
    task = await _finish_subtitle_task(
        repo, metadata_id=_id(metadata), files=[_written(_id(media), subtitle)], candidate_ref=ref
    )
    _write_snapshot(_log_dir(app), _id(task), "not a srt snapshot\n")
    source = _fake_source(app, download=SubtitleFile(name="orig.srt", text=_SRT_JA))
    _install_fake(monkeypatch, source)

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 200
    assert resp.json()["orig_source"] == "ref_download"
    assert len(source.downloads) == 1


@pytest.mark.asyncio(loop_scope="function")
async def test_invalid_ref_422_without_outbound(
    client: AsyncClient,
    repo: Repository,
    app: FastAPI,
    stop_worker: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    safe_path: Path,
):
    _enable_subtitlecat(app)
    _library, metadata, media = await _scene(repo, safe_path)
    subtitle = safe_path / "Studio" / "ABC-123" / "ABC-123.srt"
    ref = {"movie": "https://x", "lang": "zh", "subid": "1"}
    task = await _finish_subtitle_task(
        repo, metadata_id=_id(metadata), files=[_written(_id(media), subtitle)], candidate_ref=ref
    )
    source = _fake_source(app, validate_error=SubtitleSourceError("bad ref"))
    _install_fake(monkeypatch, source)

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 422
    assert resp.json()["detail"] == "候选定位无效"
    assert source.validate_calls == [ref]
    assert source.downloads == []


@pytest.mark.asyncio(loop_scope="function")
async def test_cooling_source_200_missing_no_outbound(
    client: AsyncClient,
    repo: Repository,
    app: FastAPI,
    stop_worker: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    safe_path: Path,
):
    _enable_subtitlecat(app)
    _library, metadata, media = await _scene(repo, safe_path)
    subtitle = safe_path / "Studio" / "ABC-123" / "ABC-123.srt"
    task = await _finish_subtitle_task(
        repo,
        metadata_id=_id(metadata),
        files=[_written(_id(media), subtitle)],
        candidate_ref={"folder": "f", "name": "n", "lang": "ja"},
    )
    app.state.runtime.subtitle_source_state.cooldown("subtitlecat", 60, cookie=None)
    source = _fake_source(app, download=SubtitleFile(name="orig.srt", text=_SRT_JA))
    _install_fake(monkeypatch, source)

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 200
    body = resp.json()
    assert body["orig_source"] == "missing"
    assert body["cues"] == []
    assert source.downloads == []


@pytest.mark.asyncio(loop_scope="function")
async def test_redownload_failure_502_fixed_message(
    client: AsyncClient,
    repo: Repository,
    app: FastAPI,
    stop_worker: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    safe_path: Path,
):
    _enable_subtitlecat(app)
    _library, metadata, media = await _scene(repo, safe_path)
    subtitle = safe_path / "Studio" / "ABC-123" / "ABC-123.srt"
    task = await _finish_subtitle_task(
        repo,
        metadata_id=_id(metadata),
        files=[_written(_id(media), subtitle)],
        candidate_ref={"folder": "f", "name": "n", "lang": "ja"},
    )
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        if delay in (1.0, 2.0):
            delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    source = _fake_source(app, download=RequestError("https://www.subtitlecat.com/subs/a/b.srt", "curl error"))
    _install_fake(monkeypatch, source)

    with capture_logs() as logs:
        resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 502
    assert resp.json()["detail"] == "原文字幕重新下载失败"
    assert "http" not in resp.json()["detail"]
    assert len(source.downloads) == 3
    assert delays == [1.0, 2.0]
    assert any(log["log_level"] == "warning" for log in logs)


@pytest.mark.asyncio(loop_scope="function")
async def test_redownload_quota_sets_quota_cooldown(
    client: AsyncClient,
    repo: Repository,
    app: FastAPI,
    stop_worker: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    safe_path: Path,
):
    _enable_subtitlecat(app)
    _library, metadata, media = await _scene(repo, safe_path)
    subtitle = safe_path / "Studio" / "ABC-123" / "ABC-123.srt"
    task = await _finish_subtitle_task(
        repo,
        metadata_id=_id(metadata),
        files=[_written(_id(media), subtitle)],
        candidate_ref={"folder": "f", "name": "n", "lang": "ja"},
    )
    source = _fake_source(app, download=SubtitleQuotaExceededError("quota exhausted"))
    _install_fake(monkeypatch, source)

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 502
    assert resp.json()["detail"] == "原文字幕重新下载失败"
    assert len(source.downloads) == 1
    assert app.state.runtime.subtitle_source_state.is_cooling("subtitlecat", cookie=None) is True


@pytest.mark.asyncio(loop_scope="function")
async def test_redownload_validation_error_502_without_cooldown(
    client: AsyncClient,
    repo: Repository,
    app: FastAPI,
    stop_worker: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    safe_path: Path,
):
    _enable_subtitlecat(app)
    _library, metadata, media = await _scene(repo, safe_path)
    subtitle = safe_path / "Studio" / "ABC-123" / "ABC-123.srt"
    task = await _finish_subtitle_task(
        repo,
        metadata_id=_id(metadata),
        files=[_written(_id(media), subtitle)],
        candidate_ref={"folder": "f", "name": "n", "lang": "ja"},
    )
    source = _fake_source(app, download=SubtitleValidationError("bad subtitle"))
    _install_fake(monkeypatch, source)

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 502
    assert resp.json()["detail"] == "原文字幕重新下载失败"
    assert len(source.downloads) == 1
    assert app.state.runtime.subtitle_source_state.is_cooling("subtitlecat", cookie=None) is False


@pytest.mark.asyncio(loop_scope="function")
async def test_record_dir_deleted_falls_back_to_ref_download(
    client: AsyncClient,
    repo: Repository,
    app: FastAPI,
    stop_worker: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    safe_path: Path,
):
    _enable_subtitlecat(app)
    _library, metadata, media = await _scene(repo, safe_path)
    subtitle = safe_path / "Studio" / "ABC-123" / "ABC-123.srt"
    task = await _finish_subtitle_task(
        repo,
        metadata_id=_id(metadata),
        files=[_written(_id(media), subtitle)],
        candidate_ref={"folder": "f", "name": "n", "lang": "ja"},
    )
    _write_snapshot(_log_dir(app), _id(task))
    remove_task_dir(_log_dir(app), _id(task))
    source = _fake_source(app, download=SubtitleFile(name="orig.srt", text=_SRT_JA))
    _install_fake(monkeypatch, source)

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 200
    assert resp.json()["orig_source"] == "ref_download"
    assert len(source.downloads) == 1


# --- 过期路径重算与扫描兜底 ---


@pytest.mark.asyncio(loop_scope="function")
async def test_stale_path_recomputed_via_default_template_sub_rename(
    client: AsyncClient, repo: Repository, app: FastAPI, stop_worker: None, tmp_path: Path, safe_path: Path
):
    _library, metadata, media = await _scene(
        repo, safe_path, video_rel="Studio/ABC-123/ABC-123-C.mp4", subtitle_rel="Studio/ABC-123/ABC-123.srt"
    )
    old = safe_path / "incoming" / "ABC-123.srt"
    task = await _finish_subtitle_task(repo, metadata_id=_id(metadata), files=[_written(_id(media), old)])
    _write_snapshot(_log_dir(app), _id(task))
    actual = safe_path / "Studio" / "ABC-123" / "ABC-123.srt"

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 200
    body = resp.json()
    assert body["translated_path"] == str(actual)
    assert body["cues"] == [_CUE]
    stored = await repo.get_task(_id(task))
    assert stored is not None and stored.result is not None
    assert stored.result["files"][0]["path"] == str(old)


@pytest.mark.asyncio(loop_scope="function")
async def test_stale_path_link_dir_mode(
    client: AsyncClient, repo: Repository, app: FastAPI, stop_worker: None, tmp_path: Path, safe_path: Path
):
    library = await _create_lib(repo, safe_path)
    metadata = await repo.upsert_metadata(number="ABC-123", studio="Studio")
    video = safe_path / "Studio" / "ABC-123" / "ABC-123.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"video")
    link_file = safe_path / "links" / "ABC-123.mp4"
    link_file.parent.mkdir(parents=True)
    link_file.write_bytes(b"link")
    link_sub = safe_path / "links" / "ABC-123.srt"
    link_sub.write_text(_SRT_ZH, encoding="utf-8")
    media = await repo.create_media_file(
        _id(library),
        path=str(video),
        number="ABC-123",
        status=MediaFileStatus.SCRAPED,
        metadata_id=_id(metadata),
        has_external_subtitle=True,
        link_path=str(link_file),
    )
    old = safe_path / "incoming" / "ABC-123.srt"
    task = await _finish_subtitle_task(repo, metadata_id=_id(metadata), files=[_written(_id(media), old)])
    _write_snapshot(_log_dir(app), _id(task))

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 200
    body = resp.json()
    assert body["translated_path"] == str(link_sub)
    assert body["cues"] == [_CUE]


@pytest.mark.asyncio(loop_scope="function")
async def test_stale_path_custom_template_falls_back_to_hash_scan_with_ass_sibling(
    client: AsyncClient, repo: Repository, app: FastAPI, stop_worker: None, tmp_path: Path, safe_path: Path
):
    library = await _create_lib(repo, safe_path)
    await repo.update_library(
        _id(library),
        subtitle_template="{video_dir}/{raw_dir}-{raw_srt_name}.{ext}",
        template_overrides=["subtitle_template"],
    )
    metadata = await repo.upsert_metadata(number="ABC-123", studio="Studio")
    video = safe_path / "Studio" / "ABC-123" / "ABC-123.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"video")
    (video.parent / "ABC-123.ass").write_text("[Script Info]\n", encoding="utf-8")
    actual = video.parent / "incoming-ABC-123.srt"
    actual.write_text(_SRT_ZH, encoding="utf-8")
    media = await repo.create_media_file(
        _id(library),
        path=str(video),
        number="ABC-123",
        status=MediaFileStatus.SCRAPED,
        metadata_id=_id(metadata),
        has_external_subtitle=True,
    )
    old = safe_path / "incoming" / "ABC-123.srt"
    task = await _finish_subtitle_task(repo, metadata_id=_id(metadata), files=[_written(_id(media), old)])

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 200
    assert resp.json()["translated_path"] == str(actual)


@pytest.mark.asyncio(loop_scope="function")
@pytest.mark.parametrize(("has_srt", "expected"), [(True, 200), (False, 404)])
async def test_recompute_value_error_falls_back_not_500(
    client: AsyncClient,
    repo: Repository,
    app: FastAPI,
    stop_worker: None,
    tmp_path: Path,
    safe_path: Path,
    has_srt: bool,
    expected: int,
):
    outside = tmp_path / "outside"
    outside.mkdir()
    link_file = outside / "ABC-123.mp4"
    link_file.write_bytes(b"link")
    library = await _create_lib(repo, safe_path)
    metadata = await repo.upsert_metadata(number="ABC-123", studio="Studio")
    video = safe_path / "Studio" / "ABC-123" / "ABC-123.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"video")
    actual = video.parent / "ABC-123.srt"
    if has_srt:
        actual.write_text(_SRT_ZH, encoding="utf-8")
    media = await repo.create_media_file(
        _id(library),
        path=str(video),
        number="ABC-123",
        status=MediaFileStatus.SCRAPED,
        metadata_id=_id(metadata),
        has_external_subtitle=has_srt,
        link_path=str(link_file),
    )
    old = safe_path / "incoming" / "ABC-123.srt"
    task = await _finish_subtitle_task(repo, metadata_id=_id(metadata), files=[_written(_id(media), old)])

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == expected
    if expected == 200:
        assert resp.json()["translated_path"] == str(actual)


@pytest.mark.asyncio(loop_scope="function")
async def test_recompute_jinja_security_error_falls_back_not_500(
    client: AsyncClient, repo: Repository, app: FastAPI, stop_worker: None, tmp_path: Path, safe_path: Path
):
    library, metadata, media = await _scene(repo, safe_path)
    await repo.upsert_config_override(
        _id(library),
        "naming",
        {
            "syntax": "jinja",
            "video_template": JINJA_VIDEO_TEMPLATE_DEFAULT,
            **JINJA_TEMPLATE_DEFAULTS,
            "subtitle_template": '{% if cd %}{{ raw_srt_name }}{% else %}{{ "".__class__ }}{% endif %}.srt',
        },
    )
    old = safe_path / "incoming" / "ABC-123.srt"
    task = await _finish_subtitle_task(repo, metadata_id=_id(metadata), files=[_written(_id(media), old)])
    actual = safe_path / "Studio" / "ABC-123" / "ABC-123.srt"

    with capture_logs() as logs:
        resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 200
    assert resp.json()["translated_path"] == str(actual)
    assert any(log["log_level"] == "warning" for log in logs)


@pytest.mark.asyncio(loop_scope="function")
async def test_recompute_oserror_falls_back_not_500(
    client: AsyncClient,
    repo: Repository,
    app: FastAPI,
    stop_worker: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    safe_path: Path,
):
    _library, metadata, media = await _scene(repo, safe_path)
    old = safe_path / "incoming" / "ABC-123.srt"
    task = await _finish_subtitle_task(repo, metadata_id=_id(metadata), files=[_written(_id(media), old)])
    actual = safe_path / "Studio" / "ABC-123" / "ABC-123.srt"

    async def boom(*args: object, **kwargs: object) -> None:
        raise OSError("disk error")

    monkeypatch.setattr(tasks_module, "resolve_subtitle_target", boom)

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 200
    assert resp.json()["translated_path"] == str(actual)


# --- 当前行缺失 ---


@pytest.mark.asyncio(loop_scope="function")
async def test_missing_media_row_404(
    client: AsyncClient, repo: Repository, app: FastAPI, stop_worker: None, tmp_path: Path, safe_path: Path
):
    _library, metadata, media = await _scene(repo, safe_path, subtitle_rel=None, subtitle_text=None)
    old = safe_path / "incoming" / "ABC-123.srt"
    task = await _finish_subtitle_task(repo, metadata_id=_id(metadata), files=[_written(_id(media), old)])
    assert await repo.delete_media_file(_id(media)) is True

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 404
    assert resp.json()["detail"] == "译文字幕文件不存在"


@pytest.mark.asyncio(loop_scope="function")
async def test_missing_media_row_404_even_with_second_written_entry(
    client: AsyncClient, repo: Repository, app: FastAPI, stop_worker: None, tmp_path: Path, safe_path: Path
):
    library = await _create_lib(repo, safe_path)
    metadata = await repo.upsert_metadata(number="ABC-123", studio="Studio")
    video1 = safe_path / "Studio" / "ABC-123" / "ABC-123.mp4"
    video2 = safe_path / "Studio" / "ABC-123" / "ABC-123-CD2.mp4"
    video1.parent.mkdir(parents=True)
    video1.write_bytes(b"video1")
    video2.write_bytes(b"video2")
    sub2 = video1.parent / "ABC-123-2.srt"
    sub2.write_text(_SRT_ZH, encoding="utf-8")
    media1 = await repo.create_media_file(
        _id(library), path=str(video1), number="ABC-123", metadata_id=_id(metadata), has_external_subtitle=False
    )
    media2 = await repo.create_media_file(
        _id(library), path=str(video2), number="ABC-123", metadata_id=_id(metadata), has_external_subtitle=True
    )
    assert _id(media1) is not None and _id(media2) is not None
    old = safe_path / "incoming" / "ABC-123.srt"
    task = await _finish_subtitle_task(
        repo, metadata_id=_id(metadata), files=[_written(_id(media1), old), _written(_id(media2), sub2)]
    )
    assert await repo.delete_media_file(_id(media1)) is True

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 404
    assert resp.json()["detail"] == "译文字幕文件不存在"


@pytest.mark.asyncio(loop_scope="function")
async def test_missing_metadata_row_skips_recompute(
    client: AsyncClient,
    repo: Repository,
    app: FastAPI,
    stop_worker: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    safe_path: Path,
):
    _library, metadata, media = await _scene(repo, safe_path)
    old = safe_path / "incoming" / "ABC-123.srt"
    task = await _finish_subtitle_task(repo, metadata_id=_id(metadata), files=[_written(_id(media), old)])
    actual = safe_path / "Studio" / "ABC-123" / "ABC-123.srt"
    assert await repo.delete_metadata(_id(metadata)) is True
    refreshed = await repo.get_media_file(_id(media))
    assert refreshed is not None and refreshed.metadata_id is None
    calls: list[object] = []

    async def spy(*args: object, **kwargs: object) -> None:
        calls.append((args, kwargs))
        raise AssertionError("metadata 缺失时不应重算目标")

    monkeypatch.setattr(tasks_module, "resolve_subtitle_target", spy)

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 200
    assert resp.json()["translated_path"] == str(actual)
    assert calls == []


@pytest.mark.asyncio(loop_scope="function")
async def test_missing_library_row_skips_recompute(
    client: AsyncClient,
    repo: Repository,
    app: FastAPI,
    stop_worker: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    safe_path: Path,
):
    _library, metadata, media = await _scene(repo, safe_path)
    old = safe_path / "incoming" / "ABC-123.srt"
    task = await _finish_subtitle_task(repo, metadata_id=_id(metadata), files=[_written(_id(media), old)])
    actual = safe_path / "Studio" / "ABC-123" / "ABC-123.srt"

    async def missing_library(library_id: int) -> None:
        return None

    monkeypatch.setattr(repo, "get_library", missing_library)
    calls: list[object] = []

    async def spy(*args: object, **kwargs: object) -> None:
        calls.append((args, kwargs))
        raise AssertionError("library 缺失时不应重算目标")

    monkeypatch.setattr(tasks_module, "resolve_subtitle_target", spy)

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 200
    assert resp.json()["translated_path"] == str(actual)
    assert calls == []


# --- 端到端: 补字幕 → 整理移动 → 比对 ---


@pytest.mark.asyncio(loop_scope="function")
async def test_real_organize_move_then_compare_still_200(
    client: AsyncClient, repo: Repository, app: FastAPI, stop_worker: None, tmp_path: Path, safe_path: Path
):
    library = await _create_lib(repo, safe_path, write_nfo=False, template_overrides=["write_nfo"])
    metadata = await repo.upsert_metadata(number="ABC-123", studio="Studio")
    incoming = safe_path / "incoming"
    incoming.mkdir(parents=True)
    old_video = incoming / "ABC-123.mp4"
    old_video.write_bytes(b"video")
    old_sub = incoming / "ABC-123.srt"
    old_sub.write_text(_SRT_ZH, encoding="utf-8")
    media = await repo.create_media_file(
        _id(library),
        path=str(old_video),
        number="ABC-123",
        status=MediaFileStatus.SCRAPED,
        metadata_id=_id(metadata),
        has_external_subtitle=True,
    )
    task = await _finish_subtitle_task(repo, metadata_id=_id(metadata), files=[_written(_id(media), old_sub)])
    _write_snapshot(_log_dir(app), _id(task))
    runtime = app.state.runtime
    result = await OrganizeHandler(
        repo,
        runtime.config.hot,
        runtime.resource_store,
        safe_dirs=runtime.safe_dirs,
        parse_rules=runtime.parse_rules,
        placeholder_specs=runtime.factory.placeholder_specs,
    ).handle(OrganizePayload(library_id=_id(library), path=str(safe_path)))
    assert result.success is True
    assert result.result is not None and result.result.failed == 0
    moved_video = safe_path / "Studio" / "ABC-123" / "ABC-123-C.mp4"
    moved_sub = safe_path / "Studio" / "ABC-123" / "ABC-123.srt"
    assert moved_video.exists()
    assert moved_sub.exists()
    assert not old_video.exists()
    assert not old_sub.exists()
    refreshed = await repo.get_media_file(_id(media))
    assert refreshed is not None and refreshed.path == str(moved_video)

    resp = await client.get(f"tasks/{_id(task)}/subtitle-compare")

    assert resp.status_code == 200
    body = resp.json()
    assert body["translated_path"] == str(moved_sub)
    assert body["cues"] == [_CUE]
    stored = await repo.get_task(_id(task))
    assert stored is not None and stored.result is not None
    assert stored.result["files"][0]["path"] == str(old_sub)


# --- 影片详情反查 ---


async def _two_media(repo: Repository, safe_path: Path) -> tuple[Metadata, MediaFile, MediaFile]:
    library = await _create_lib(repo, safe_path)
    metadata = await repo.upsert_metadata(number="ABC-123", studio="Studio")
    media1 = await repo.create_media_file(
        _id(library), path=str(safe_path / "a.mp4"), number="ABC-123", metadata_id=_id(metadata)
    )
    media2 = await repo.create_media_file(
        _id(library), path=str(safe_path / "b.mp4"), number="ABC-123", metadata_id=_id(metadata)
    )
    return metadata, media1, media2


@pytest.mark.asyncio(loop_scope="function")
async def test_metadata_compare_returns_latest_written_translated_task(
    client: AsyncClient, repo: Repository, stop_worker: None, safe_path: Path
):
    metadata, media1, media2 = await _two_media(repo, safe_path)
    task = await _finish_subtitle_task(
        repo,
        metadata_id=_id(metadata),
        files=[_written(_id(media2), safe_path / "b.srt"), _written(_id(media1), safe_path / "a.srt")],
    )

    resp = await client.get(f"metadata/{_id(metadata)}/subtitle-compare")

    assert resp.status_code == 200
    assert resp.json() == {
        "items": [
            {"media_file_id": _id(media1), "task_id": _id(task)},
            {"media_file_id": _id(media2), "task_id": _id(task)},
        ]
    }


@pytest.mark.asyncio(loop_scope="function")
async def test_metadata_compare_skips_when_latest_written_is_not_translated(
    client: AsyncClient, repo: Repository, stop_worker: None, safe_path: Path
):
    metadata, media1, media2 = await _two_media(repo, safe_path)
    older = await _finish_subtitle_task(
        repo,
        metadata_id=_id(metadata),
        files=[_written(_id(media1), safe_path / "a.srt"), _written(_id(media2), safe_path / "b.srt")],
    )
    await _finish_subtitle_task(
        repo, metadata_id=_id(metadata), files=[_written(_id(media1), safe_path / "a.srt")], translated=False
    )

    resp = await client.get(f"metadata/{_id(metadata)}/subtitle-compare")

    assert resp.status_code == 200
    assert resp.json() == {"items": [{"media_file_id": _id(media2), "task_id": _id(older)}]}


@pytest.mark.asyncio(loop_scope="function")
async def test_metadata_compare_empty_and_404(
    client: AsyncClient, repo: Repository, stop_worker: None, safe_path: Path
):
    metadata = await repo.upsert_metadata(number="ABC-123", studio="Studio")

    empty = await client.get(f"metadata/{_id(metadata)}/subtitle-compare")
    missing = await client.get("metadata/9999/subtitle-compare")

    assert empty.status_code == 200
    assert empty.json() == {"items": []}
    assert missing.status_code == 404
    assert missing.json()["detail"] == "影片不存在"


@pytest.mark.asyncio(loop_scope="function")
async def test_metadata_compare_ignores_non_integer_payload_metadata_id(
    client: AsyncClient, repo: Repository, stop_worker: None, safe_path: Path
):
    metadata, media1, _media2 = await _two_media(repo, safe_path)
    metadata_id = _id(metadata)
    payloads: list[dict[str, object]] = [
        {"metadata_id": True},
        {"metadata_id": str(metadata_id)},
        {"metadata_id": float(metadata_id)},
    ]
    for payload in payloads:
        task = await repo.create_task(TaskType.SUBTITLE_FETCH, payload)
        await finish_task(
            repo,
            _id(task),
            {"translated": True, "files": [{"status": "written", "media_file_id": _id(media1)}]},
        )

    resp = await client.get(f"metadata/{metadata_id}/subtitle-compare")

    assert resp.status_code == 200
    assert resp.json() == {"items": []}


@pytest.mark.asyncio(loop_scope="function")
async def test_metadata_compare_no_200_window(
    client: AsyncClient, repo: Repository, stop_worker: None, safe_path: Path
):
    library = await _create_lib(repo, safe_path)
    metadata = await repo.upsert_metadata(number="ABC-123", studio="Studio")
    media = await repo.create_media_file(
        _id(library), path=str(safe_path / "a.mp4"), number="ABC-123", metadata_id=_id(metadata)
    )
    earliest = await _finish_subtitle_task(
        repo, metadata_id=_id(metadata), files=[_written(_id(media), safe_path / "a.srt")]
    )
    for _ in range(204):
        task = await repo.create_task(TaskType.SUBTITLE_FETCH, {"metadata_id": _id(metadata)})
        await finish_task(repo, _id(task))

    resp = await client.get(f"metadata/{_id(metadata)}/subtitle-compare")

    assert resp.status_code == 200
    assert resp.json() == {"items": [{"media_file_id": _id(media), "task_id": _id(earliest)}]}


@pytest.mark.asyncio(loop_scope="function")
async def test_metadata_compare_skips_malformed_result_items(
    client: AsyncClient, repo: Repository, stop_worker: None, safe_path: Path
):
    metadata, media, _media2 = await _two_media(repo, safe_path)
    media_file_id = _id(media)
    results: list[dict[str, object] | None] = [
        None,
        {"translated": True},
        {"translated": True, "files": "bad"},
        {"translated": True, "files": [None, "bad", 1, {"status": "written"}]},
        {"translated": True, "files": [{"status": "written", "media_file_id": str(media_file_id)}]},
        {"translated": True, "files": [{"status": "written", "media_file_id": True}]},
        {"translated": True, "files": [{"status": "written", "media_file_id": float(media_file_id)}]},
        {"translated": 1, "files": [{"status": "written", "media_file_id": media_file_id}]},
    ]
    for result in results:
        task = await repo.create_task(TaskType.SUBTITLE_FETCH, {"metadata_id": _id(metadata)})
        await finish_task(repo, _id(task), result)

    resp = await client.get(f"metadata/{_id(metadata)}/subtitle-compare")

    assert resp.status_code == 200
    assert resp.json() == {"items": []}


@pytest.mark.asyncio(loop_scope="function")
async def test_metadata_compare_skips_written_file_of_other_metadata(
    client: AsyncClient, repo: Repository, stop_worker: None, safe_path: Path
):
    metadata, _media1, _media2 = await _two_media(repo, safe_path)
    other_library = await _create_lib(repo, safe_path)
    other_metadata = await repo.upsert_metadata(number="XYZ-999", studio="Other")
    other_media = await repo.create_media_file(
        _id(other_library), path=str(safe_path / "other.mp4"), number="XYZ-999", metadata_id=_id(other_metadata)
    )
    await _finish_subtitle_task(
        repo, metadata_id=_id(metadata), files=[_written(_id(other_media), safe_path / "other.srt")]
    )

    resp = await client.get(f"metadata/{_id(metadata)}/subtitle-compare")

    assert resp.status_code == 200
    assert resp.json() == {"items": []}
