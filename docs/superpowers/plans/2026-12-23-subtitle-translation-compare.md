# 字幕翻译结果页面比对（原文 vs 译文）实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 subagent-driven-development（推荐）或 executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 在任务详情与影片详情两处提供「查看比对」入口，逐 cue 展示 LLM 翻译的原文（外语原轴）与译文；原文优先读任务记录目录快照，缺失时按任务结果保存的候选 `ref` 重下。

**架构：** handler 侧扩展 `SubtitleFetchResult`（`candidate_ref`/`content_sha256`/`original_language`）、`_Hit.original`，翻译成功且有 written 时把原文写到任务目录 `subtitle/orig.srt`；API 侧新增 `GET /api/tasks/{id}/subtitle-compare`（译文定位 a/b/c/d 四步 + 原文快照/重下）与 `GET /api/metadata/{id}/subtitle-compare`（按 `media_file_id` 反查最近一次 written 字幕任务）；共享件 `validate_ref`/`retry_subtitle_transport`/`resolve_subtitle_target` 从 handler 抽出供 API 复用；前端任务详情新增 `compare` 页签与 `SubtitleComparePanel`，任务结果面板与影片详情关联文件行加入口。

**技术栈：** FastAPI + Pydantic v2 / SQLModel / React + Mantine + TanStack Query + TanStack Router / i18n。

**规格：** `docs/superpowers/specs/2026-12-23-subtitle-translation-compare-design.md`（rev6，设计 PASS 于 `review-R0006.md`；下述 § 均指该文件）。旧设计 `2026-12-22-subtitle-center-design.md` 保持不变，本计划按 §9 清单为增量覆盖。

**分支：** `feature/subtitle-center` 工作树 `/data/u01/workspace/amane-subtitle`（本功能继续在该分支上开发；计划提交后 HEAD 以实际为准）。

## 全局约束

- 遵循仓库 AGENTS.md：类型安全第一（Pydantic model 传数据）；导入全放顶部（`TYPE_CHECKING` 除外）；禁 `hasattr/getattr` 反射与全局变量；表测试优先、复用 fixture、必须含边界/非法用例。
- 不改旧设计文档（`2026-12-22-subtitle-center-design.md`）文本；以本设计为增量覆盖。
- 无数据库 schema 迁移（新字段全在 `tasks.result` JSON 内）；`just generate` 更新 OpenAPI/TS client。
- 前端绝对类型安全：禁 `as` / `any`；i18n zh-CN + en 对称；`taskDetailSearchSchema` 保留 `.default("detail")`；类型化导航用 `to/params/search`。
- API 层同步文件 I/O 经 `@in_thread` / `asyncio.to_thread` 卸载。
- 不 push；commit 细粒度（每任务至少一个）。
- 已知基线：全量 pytest 有既有环境失败（cv2/浏览器/插件等）与 `tests/net/test_http.py` 顺序污染；判断回归前先跑基线。本分支 `cd web && pnpm check` 应保持通过。

## 审查重点（Review Focus）

1. 任务结果与快照数据完整性：`_Hit.original` 必须保存**翻译前**原文（`content` 是译文）；快照仅在 `translated=true` 且 `has_written` 时写一次；无 recorder 不写且任务结果不变；写失败只 warning。测试见任务 1。
2. 译文定位的整理后漂移：`files[].path` 过期时按 `subtitle_source=Path(f.path)` 显式重算（不取当前视频 stem），默认模板 `{sub?}` 视频改名 `*-C.mp4`、链接目录模式、自定义 `subtitle_template` 兜底（只扫 `.srt`，非 SRT 候选跳过不 422）都要命中。测试见任务 3。
3. 原文重下的边界与错误分类：非法 ref 出站前 422 且无出站；冷却中 200 `missing` 无出站；`RequestError` 按 1s/2s 重试耗尽后冷却源；`SubtitleQuotaExceededError` 用 `quota_cooldown_seconds`；`SubtitleValidationError` 不冷却；502 固定文案不带原始异常。测试见任务 2/3。
4. 当前行缺失与模板异常不 500：`MediaFile` 行缺失 → 404；`Library`/`Metadata` 缺失跳过 (b) 仍可 (c)；重算抛 `ValueError`/`OSError`/Jinja `SecurityError` 捕获转 (c)/(d)。测试见任务 3。
5. 影片详情反查口径：按 `payload.metadata_id`（SQL `json_extract` + `json_type == 'integer'`）取全部 DONE 任务，每个 `media_file_id` 取最近一条 `written` 任务（无论 translated），仅 `translated=true` 才给入口；无 200 条窗口；metadata 不存在 404。测试见任务 4。

---

### 任务 1：结果字段扩展、原文保留与任务目录快照

**文件：**
- 修改：`src/amane/handlers/models.py`（`SubtitleFetchResult` 新增 `candidate_ref`/`content_sha256`/`original_language`）
- 修改：`src/amane/handlers/subtitle_fetch.py`（`_Hit.original`、`_try_candidate` 保存原文、`handle` 写 `content_sha256`/新字段与快照）
- 测试：`tests/handlers/test_subtitle_fetch.py`、`tests/handlers/test_protocol.py`（如需要）

- [ ] **步骤 1：编写失败的测试**

在 `tests/handlers/test_subtitle_fetch.py` 新增（复用既有 `_scene`/`_source`/`_candidate`/`_install_sources`/`_handler`/`StubTranslator`、`_SRT_JA`/`_SRT_JA_TRANSLATED`）：

```python
@pytest.mark.asyncio(loop_scope="function")
async def test_result_records_candidate_ref_original_language_and_content_sha256(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _library, metadata, medias = await _scene(repo, tmp_path)
    src = FakeSubtitleSource(
        _source("subtitlecat"),
        results=[_candidate(SubtitleLanguage.JA, title="ja", raw="ja")],
        downloads={"ja": SubtitleFile(name="ja.srt", text=_SRT_JA)},
    )
    _install_sources(monkeypatch, src)
    handler = _handler(repo, _hot(src.config, translate_foreign=True), translator=StubTranslator([_SRT_JA_TRANSLATED]))
    outcome = await handler.handle(SubtitleFetchPayload(metadata_id=metadata.id))
    fetched = _result(outcome.result)
    assert fetched.candidate_ref == {"key": "ja"}
    assert fetched.original_language is SubtitleLanguage.JA
    assert fetched.content_sha256 == hashlib.sha256(_SRT_JA_TRANSLATED.encode("utf-8")).hexdigest()

@pytest.mark.asyncio(loop_scope="function")
async def test_native_result_has_ref_but_no_content_sha256(...):
    # 原生中文档: translated is False, candidate_ref/original_language 有值, content_sha256 is None
```

快照测试（用 `Recorder.begin` 挂当前上下文，`task_dir_for(tmp_path / "logs", task.id)` 校验文件；`Recorder.begin` 需带 `id` 的 `Task`（`Task(id=42, type=TaskType.SUBTITLE_FETCH, ...)`，用 `repo` 不参与的占位 Task 即可，`finally: rec.close()`）；同协程内 `Recorder.begin` 之后直接 `await handler.handle(...)`，`get_recorder()` 读到同一 contextvar。**测试文件顶部补导入**：`import hashlib`、`from amane.db.models import Task`（现有 `from amane.db.models import MediaFileStatus, TaskType` 不含 `Task`）、`from amane.observability.recorder import Recorder, task_dir_for`、`from structlog.testing import capture_logs`）：

```python
@pytest.mark.asyncio(loop_scope="function")
async def test_translated_run_writes_original_snapshot(tmp_path, repo, monkeypatch):
    # 翻译成功且有 written → task_dir_for(tmp_path / "logs", task.id)/"subtitle"/"orig.srt" == _SRT_JA (≠ 译文)

@pytest.mark.asyncio(loop_scope="function")
async def test_snapshot_not_written_when_all_writes_fail(tmp_path, repo, monkeypatch):
    # 候选命中但全部文件写失败: monkeypatch SubtitleFetchHandler._write_target 为 async 返回
    # SubtitleFileOutcome(media_file_id=..., status="failed", reason="disk full") → outcomes 全 failed,
    # outcome.success is False, content_sha256 is None, 无 orig.srt 文件

@pytest.mark.asyncio(loop_scope="function")
async def test_snapshot_not_written_for_native_or_without_recorder(tmp_path, repo, monkeypatch):
    # 原生中文 (translated=false) 有 Recorder 也不写; 无 recorder 上下文 (不 begin) 翻译成功不写且结果不变

@pytest.mark.asyncio(loop_scope="function")
async def test_snapshot_write_failure_only_warns(tmp_path, repo, monkeypatch):
    # 仅让快照替换失败: monkeypatch.setattr(subtitle_fetch_module.os, "replace", wrapper)（测试已 `import amane.handlers.subtitle_fetch as subtitle_fetch_module`；不要用 pytest 字符串 "amane.handlers.subtitle_fetch_module.os.replace"，该模块名不存在）——
    # Path(dst).name == "orig.srt" 时抛 OSError, 否则委托真 os.replace (不打断目标字幕写入);
    # 任务仍成功、目标字幕已写入、无 orig.srt、capture_logs() (structlog.testing) 中有
    # event == "subtitle original snapshot failed" 的 warning 事件
```

`_scene` 返回的 `library` 用默认模板，视频 `ABC-123.mp4`，目标 `ABC-123.srt`。告警断言用 `structlog.testing.capture_logs()`（本模块用 `structlog.get_logger()`，默认不进 stdlib `caplog`）。

- [ ] **步骤 2：运行测试验证失败**

运行：`uv run pytest tests/handlers/test_subtitle_fetch.py -q -k "candidate_ref or content_sha256 or snapshot"`；预期 FAIL（属性/文件不存在）。

- [ ] **步骤 3：实现**

- `handlers/models.py::SubtitleFetchResult` 增字段（默认 None，紧跟 `raw_language` 后）：
  ```python
  candidate_ref: dict[str, str] | None = None
  content_sha256: str | None = None
  original_language: SubtitleLanguage | None = None
  ```
- `handlers/subtitle_fetch.py::_Hit` 增 `original: str`；`_try_candidate`：`original = subtitle.text`，翻译后 `content = translated`，返回 `_Hit(candidate=candidate, content=content, original=original, tier=tier)`。
- `handle`：组结果时 `candidate_ref=hit.candidate.ref if hit else None`、`original_language=hit.candidate.language if hit else None`；`content_sha256 = hashlib.sha256(hit.content.encode("utf-8")).hexdigest() if (hit is not None and hit.tier == "foreign" and has_written) else None`。
- 新增 `_write_original_snapshot(self, hit: _Hit) -> None`：`rec = get_recorder()`；`rec is None` → return；`dest = rec.root / "subtitle" / "orig.srt"`；`dest.parent.mkdir(parents=True, exist_ok=True)`；同目录 `tempfile.mkstemp(dir=dest.parent, prefix=".orig.", suffix=".tmp")` + 写 + `os.replace` + 失败清理 tmp；`except Exception` → `logger.warning("subtitle original snapshot failed", error=str(error))`。`handle` 在 `_write_plans` 之后、`has_written` 为真且 `hit.tier == "foreign"` 时调用一次。导入 `get_recorder`（`from ..observability.recorder import get_recorder`）与 `hashlib`。

- [ ] **步骤 4：运行测试验证通过**

运行：`uv run pytest tests/handlers/test_subtitle_fetch.py tests/handlers/test_protocol.py -q`；预期全 PASS。再跑 `uv run ruff check tests/handlers/test_subtitle_fetch.py src/amane/handlers/`（改动文件）。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/handlers/models.py src/amane/handlers/subtitle_fetch.py tests/handlers/test_subtitle_fetch.py
git commit -m "feat(subtitle): 结果记录候选 ref/content_sha256/原语言并存任务目录原文快照"
```

---

### 任务 2：共享件公开与提取（`validate_ref`、`retry_subtitle_transport`、`resolve_subtitle_target`）

**文件：**
- 修改：`src/amane/crawlers/subtitle/base.py`（基类默认 `validate_ref`）
- 修改：`src/amane/crawlers/subtitle/avsubtitles.py`、`subtitlecat.py`（`_validated_ref` → 公开 `validate_ref`，`download` 调用 `self.validate_ref`）
- 修改：`src/amane/handlers/subtitle_fetch.py`（模块级 `retry_subtitle_transport`、`resolve_subtitle_target`；`_retry`/`_plan_file` 改用）
- 测试：`tests/crawlers/subtitle/test_models.py`（或新 `test_base.py`）、`tests/handlers/test_subtitle_fetch.py`

- [ ] **步骤 1：编写失败的测试**

```python
def test_base_validate_ref_default_returns_ref():
    # 一个只实现 search/download 的小假源（沿用 tests/handlers 的 FakeSubtitleSource 风格）
    # src.validate_ref({"a": "b"}) == {"a": "b"}，不抛

@pytest.mark.parametrize(("source_cls", "bad_ref"), [
    (AVSubtitlesSource, {"movie": "https://evil.example/a", "lang": "zh", "subid": "1"}),
    (AVSubtitlesSource, {"movie": "/movie1/../x", "lang": "zh", "subid": "1"}),
    (SubtitleCatSource, {"folder": "..", "name": "a", "lang": "orig"}),
    (SubtitleCatSource, {"folder": "f1", "name": "a", "lang": "zh_CN"}),
])
def test_validate_ref_rejects_invalid(source_cls, bad_ref):
    # source.validate_ref(bad_ref) 抛 SubtitleSourceError
```

`retry_subtitle_transport`：表测试 0/1/2 个 `RequestError` 后成功、3 次耗尽抛最后一次（monkeypatch `asyncio.sleep` 记录 `[1.0, 2.0]`）；非 `RequestError` 立即穿透。

`resolve_subtitle_target`：调用签名 `await resolve_subtitle_target(repo, hot, media, metadata, subtitle_source=Path("ABC-123.srt"), safe_dirs=(), parse_rules=None, placeholders=None)` 返回 `_ResolvedTarget`（`@dataclass`: `target: Path`、`library: Library`、`file_info: FileInfo`；默认模板下 `target == video.parent / "ABC-123.srt"`）；`media.library_id` 指向不存在库时抛 `ValueError("媒体库不存在")`，`_plan_file` 的 `except Exception` 仍产出同一 failed outcome，保持既有 `test_library_missing_fails_file` 断言不变。

- [ ] **步骤 2：运行测试验证失败**

运行：`uv run pytest tests/crawlers/subtitle tests/handlers/test_subtitle_fetch.py -q`；预期 FAIL（`validate_ref` 不存在、`retry_subtitle_transport`/`resolve_subtitle_target` 导入失败）。

- [ ] **步骤 3：实现**

- `SubtitleSource.validate_ref(self, ref: dict[str, str]) -> dict[str, str]: return ref`（非抽象）。
- 两源：把 `@staticmethod _validated_ref` 改为实例方法 `validate_ref`（逻辑原样、返回 ref），`download` 开头 `ref = self.validate_ref(candidate.ref)`。
- `handlers/subtitle_fetch.py`：模块级
  ```python
  _TRANSPORT_RETRY_DELAYS: tuple[float, ...] = (1.0, 2.0)
  async def retry_subtitle_transport[T](operation: Callable[[], Awaitable[T]]) -> T: ...
  ```
  （循环 `len(_TRANSPORT_RETRY_DELAYS)+1` 次、只捕 `RequestError`、`asyncio.sleep` 退避、耗尽重抛；`_retry` 委托或直接替换调用点为 `retry_subtitle_transport(...)`，保留 `_retry` 兼容现有测试也不影响）。
  ```python
  @dataclass(frozen=True, slots=True)
  class _ResolvedTarget:
      target: Path
      library: Library
      file_info: FileInfo

  async def resolve_subtitle_target(
      repo: Repository, hot: HotSettings, media: MediaFile, metadata: Metadata, *,
      subtitle_source: Path, safe_dirs: Sequence[Path] | None = (),
      parse_rules: ParseRuleProvider | None = None,
      placeholders: Mapping[str, PluginPlaceholder] | None = None,
  ) -> _ResolvedTarget: ...
  ```
  （实现从 `_plan_file` 原样搬出：library 查询与 None → `raise ValueError("媒体库不存在")`；`rules = await parse_rules.for_library(...) if parse_rules is not None else None`；`existing_disk_path(Path(media.link_path))`（已是 `@in_thread` 异步）；`actor_genders`；`ConfigResolver(hot, repo).resolve(NamingConfig, scope=library, library=library)`；**同步段 `parse_file_info` + `resolve_subtitle_path` 经 `await asyncio.to_thread(...)` 卸载出事件循环**（`resolve_subtitle_path` 渲染内 `os.path.realpath` 等为文件系统调用；API 直接 `await resolve_subtitle_target` 即满足 DSN-026，不再另包 lambda）。`resolve_subtitle_target` 内 `video_name=video.stem`（`video_dest=video` 存在时 `video_name` 被忽略，与 `_plan_file` 现行为一致）。
  `_plan_file` 改为调用 `resolve_subtitle_target(..., subtitle_source=Path(f"{video.stem}.srt"))` 得 `_ResolvedTarget` 后构造 `_FilePlan(media=media, library=resolved.library, target=resolved.target, file_info=resolved.file_info)`；`except Exception` 保原 warning + failed outcome 行为。

- [ ] **步骤 4：运行测试验证通过**

运行：`uv run pytest tests/crawlers/subtitle tests/handlers/test_subtitle_fetch.py -q` 全 PASS；`uv run pytest tests/handlers/test_protocol.py tests/api/test_metadata.py -q` 不回归；改动文件 `uv run ruff check` / `ruff format --check` / `pyright`。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/crawlers/subtitle/ src/amane/handlers/subtitle_fetch.py tests/crawlers/subtitle tests/handlers/test_subtitle_fetch.py
git commit -m "refactor(subtitle): 公开 validate_ref 并提取重试/目标解析共享件"
```

---

### 任务 3：任务比对端点 `GET /api/tasks/{id}/subtitle-compare`

**文件：**
- 修改：`src/amane/api/models/tasks.py`（`SubtitleCompareCue`、`SubtitleCompareResponse`）
- 修改：`src/amane/api/models/__init__.py`（导出）
- 修改：`src/amane/api/routes/tasks.py`（`get_task_subtitle_compare`）
- 生成：`just generate`（`web/openapi.json`、`web/src/client/`）
- 测试：`tests/api/test_tasks.py`（或新 `tests/api/test_subtitle_compare.py`）

- [ ] **步骤 1：编写失败的测试**

新文件 `tests/api/test_subtitle_compare.py`（用 `client`/`repo`/`stop_worker`/`app`/`safe_path` 夹具；任务用 `repo.create_task(TaskType.SUBTITLE_FETCH, ...)` + `tests.helpers.finish_task(repo, task.id, result)`；`app.state.runtime.config.cold.log_dir` 为 `task_dir_for` 根；字幕文件写在 `tmp_path`（`safe_path` 内））：

模块级常量与 helper（本地定义，勿依赖 handler 测试里的同名常量）：

```python
_SRT_JA = "1\n00:00:01,000 --> 00:00:02,000\nこんにちは\n"
_SRT_ZH = "1\n00:00:01,000 --> 00:00:02,000\n你好\n"

from fastapi import FastAPI
from amane.config import HotSettings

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

async def _create_lib(repo, safe_path, **library_kwargs):
    # 显式建库, 根为 safe_path (不要用 seed_library: 它的 path="/" 会让 resolve_rendered 的允许根覆盖 safe_dirs 外路径, 见 PLN-008)
    return await repo.create_library(name="t", path=str(safe_path), **library_kwargs)
```

所有需要 ref 重下的用例都先 `_enable_subtitlecat(app)`（默认 `HotSettings()` 两源 `enabled=False`；`app` 夹具 `safe_dirs` 为 `tmp_path/files`，字幕/视频放 `safe_path` 内，库显式建为 `path=str(safe_path)`）。**测试文件顶部导入**（新文件本地写全）：`from fastapi import FastAPI`、`from pydantic import ValidationError`、`from amane.config import HotSettings, NamingConfig`、`from amane.crawlers.subtitle import SubtitleCandidate, SubtitleFile, SubtitleLanguage, SubtitleOrigin, SubtitleQuotaExceededError, SubtitleSource, SubtitleSourceError`、`from amane.handlers.models import SubtitleFileOutcome`、`from amane.handlers.subtitle_fetch import build_subtitle_sources, resolve_subtitle_target`、`from amane.net import RequestError`、`import amane.api.routes.tasks as tasks_module`、`from amane.observability.recorder import remove_task_dir, task_dir_for`、`from amane.organize.template_jinja import JINJA_TEMPLATE_DEFAULTS, JINJA_VIDEO_TEMPLATE_DEFAULT`、`from tests.helpers import finish_task`；并 `@pytest.mark.asyncio(loop_scope="function")` 标在所有 async 测试上（`asyncio_mode = "strict"`）。**下面每个 `(...)` 占位签名都表示标准夹具元组** `(client, repo, app, stop_worker, tmp_path, safe_path)`；用到 fake 源或 `asyncio.sleep` 补丁的用例再加 `monkeypatch`；实现时按此签名逐个写全。假源：`class FakeSource(SubtitleSource)` 覆写 `search`（不用）、`download`（按预设返回 `SubtitleFile` 或抛异常）、**`validate_ref`**（默认通过、可配置抛 `SubtitleSourceError`）；通过 `monkeypatch.setattr(tasks_module, "build_subtitle_sources", lambda web, configs: [fake_src for c in configs])` 注入，并记录调用。

```python
async def test_snapshot_compare_200(client, repo, app, stop_worker, tmp_path, safe_path): ...
    # 建 metadata + media(video in safe_path) + 译文文件 = _SRT_ZH + 快照 task_dir_for(log_dir, tid)/subtitle/orig.srt = _SRT_JA
    # 结果: translated=True, source="subtitlecat", language="zh_cn", raw_language="ja", original_language="ja",
    #       candidate_ref={"key":"ja"}, content_sha256=sha256(_SRT_ZH), files=[{media_file_id, status:"written", path:...}]
    # GET tasks/{tid}/subtitle-compare → 200, orig_source=="snapshot",
    # cues[0]=={"index":"1","timecode":"00:00:01,000 --> 00:00:02,000","orig":"こんにちは","translated":"你好"}

async def test_snapshot_missing_ref_download_200(client, repo, app, stop_worker, monkeypatch, safe_path): ...
    # _enable_subtitlecat + fake 源 download 返回 SubtitleFile(text=_SRT_JA), validate_ref 通过
    # GET → 200, orig_source=="ref_download", fake.download 被调 1 次且收到 ref==candidate_ref/source_id；快照未写盘

async def test_snapshot_missing_no_ref_200_missing(client, repo, app, stop_worker, tmp_path, safe_path): ...  # 结果 candidate_ref=None → orig_source=="missing", cues==[]
async def test_task_404(...): ...
async def test_not_translated_422 / test_not_subtitle_task_422 / test_no_written_422(...): ...
async def test_translated_file_missing_404(...): ...  # 记录路径不存在，且 media 行也不存在/重算不中 → 404
async def test_content_sha256_mismatch_409(...): ...  # 改写磁盘译文内容 → 409
async def test_translated_invalid_srt_422(...): ...   # 译文文件写非 SRT → 422 "译文字幕解析失败"
async def test_snapshot_corrupt_falls_back_to_ref_download(client, repo, app, stop_worker, monkeypatch, tmp_path, safe_path): ...  # 快照写垃圾 + _enable_subtitlecat(app) + fake 源 → 200 ref_download
async def test_invalid_ref_422_without_outbound(client, repo, app, stop_worker, monkeypatch, tmp_path, safe_path): ...
    # _enable_subtitlecat(app) + fake source.validate_ref 抛 SubtitleSourceError; candidate_ref={"movie":"https://x","lang":"zh","subid":"1"}
    # → 422 "候选定位无效", fake.download 未被调用
async def test_cooling_source_200_missing_no_outbound(client, repo, app, stop_worker, monkeypatch, tmp_path, safe_path): ...
    # _enable_subtitlecat(app); app.state.runtime.subtitle_source_state.cooldown("subtitlecat", 60, cookie=None) → 200 missing, fake.download 未调用
async def test_redownload_failure_502_fixed_message(client, repo, app, stop_worker, monkeypatch, tmp_path, safe_path): ...
    # _enable_subtitlecat(app); monkeypatch asyncio.sleep 免等待; fake.download 抛 RequestError → 502 detail=="原文字幕重新下载失败" (不含 "http"), capture_logs 有 warning
async def test_redownload_quota_sets_quota_cooldown(client, repo, app, stop_worker, monkeypatch, tmp_path, safe_path): ...
    # _enable_subtitlecat(app); fake.download 抛 SubtitleQuotaExceededError → 502; runtime.subtitle_source_state.is_cooling("subtitlecat", cookie=...) 为 True
async def test_cue_index_mismatch_422(...): ...  # 快照 cue index 2 vs 译文 1 → 422
async def test_stale_path_recomputed_via_default_template_sub_rename(...): ...
    # media.path = safe_path/Studio/ABC-123/ABC-123-C.mp4; 字幕实际在 safe_path/Studio/ABC-123/ABC-123.srt;
    # 记录 files[0].path 旧 (safe_path/incoming/ABC-123.srt, 不存在); metadata.studio="Studio"; library 默认模板 → (b) 重算命中 200
async def test_stale_path_link_dir_mode(...): ...
    # 用 allow_all_app/allow_all_client 或链接文件放 safe_path 内; media.link_path=links/ABC-123.mp4 存在; 字幕在 links/ABC-123.srt → (b) 命中
async def test_stale_path_custom_template_falls_back_to_hash_scan_with_ass_sibling(...): ...
    # update_library(subtitle_template="{video_dir}/{raw_dir}-{raw_srt_name}.{ext}", template_overrides=["subtitle_template"]);
    # 视频目录放 ABC-123.ass 与内容为 _SRT_ZH 的 {raw_dir}-... .srt → (b) 不中, (c) 跳过 .ass 命中 .srt → 200
async def test_recompute_value_error_falls_back_not_500(client, repo, app, stop_worker, tmp_path, safe_path): ...
    # 库根显式 = str(safe_path) (不要 seed_library 的 "/"); media.link_path 指向 tmp_path/"outside"/ABC-123.mp4 (真实存在且不在库根/safe_dirs 内)
    # → resolve_subtitle_target 抛 ValueError → 端点非 500 (转 c/d; 视频目录放匹配 content_sha256 的 .srt 则命中 200, 否则 404)
async def test_recompute_jinja_security_error_falls_back_not_500(client, repo, app, stop_worker, tmp_path, safe_path): ...
    # 显式 lib = _create_lib(repo, safe_path); repo.upsert_config_override(lib.id, "naming", {"syntax":"jinja", "video_template": JINJA_VIDEO_TEMPLATE_DEFAULT,
    #   **JINJA_TEMPLATE_DEFAULTS, "subtitle_template": "{% if cd %}{{ raw_srt_name }}{% else %}{{ \"\".__class__ }}{% endif %}.srt"})
    #   → 重算抛 SecurityError → 非 500
async def test_missing_media_row_404(client, repo, app, stop_worker, tmp_path, safe_path): ...  # repo.delete_media_file 删行 + 记录路径不存在 → 404
async def test_missing_media_row_404_even_with_second_written_entry(...): ...
    # 多 written 条目: 首条 media 行缺失, 次条 media 存在且可定位 → 按设计 §4.1/§7 仍 404 (不继续扫描下一条)
async def test_missing_metadata_row_skips_recompute(...): ...
    # repo.delete_metadata(metadata_id) (media 行保留, metadata_id 置空) → (b) 跳过, (c) 仍按 media.path 命中 200
async def test_missing_library_row_skips_recompute(...): ...
    # monkeypatch repo.get_library 返回 None → (b) 跳过, (c) 仍命中 200 (不 500)
async def test_real_organize_move_then_compare_still_200(client, repo, app, stop_worker, tmp_path, safe_path): ...
    # 端到端: 显式 lib = await _create_lib(repo, safe_path, write_nfo=False, template_overrides=["write_nfo"])（write_nfo 须 pin 进 template_overrides 才被 ConfigResolver 采用，PLN-113）；metadata = upsert_metadata(number="ABC-123", studio="Studio");
    # safe_path/"incoming"/ABC-123.mp4 存在 + safe_path/"incoming"/ABC-123.srt (译文) + MediaFile(has_external_subtitle=True, metadata_id, library_id=lib.id)
    # + 翻译结果任务 (files[0].path=旧路径) → OrganizeHandler(repo, app.state.runtime.config.hot, app.state.runtime.resource_store,
    #   safe_dirs=app.state.runtime.safe_dirs, parse_rules=app.state.runtime.parse_rules,
    #   placeholder_specs=app.state.runtime.factory.placeholder_specs).handle(OrganizePayload(library_id=lib.id, path=str(safe_path)))
    # 断言视频移动到 safe_path/Studio/ABC-123/ABC-123-C.mp4、字幕到 safe_path/Studio/ABC-123/ABC-123.srt (均存在) →
    # 比对仍 200 (b 重算命中) 且 cues 正确; files[].path 仍为旧路径
async def test_record_dir_deleted_falls_back_to_ref_download(client, repo, app, stop_worker, monkeypatch, tmp_path, safe_path): ...
    # _enable_subtitlecat(app) + fake 源; 删除 task_dir (remove_task_dir) 后快照消失 → 按 candidate_ref 重下 → 200 ref_download
async def test_recompute_oserror_falls_back_not_500(...): ...
    # monkeypatch resolve_subtitle_target 抛 OSError → 转 (c)/(d), 不 500
```

- [ ] **步骤 2：运行测试验证失败**

运行：`uv run pytest tests/api/test_subtitle_compare.py -q`；预期 FAIL（404 端点不存在）。

- [ ] **步骤 3：实现**

- `api/models/tasks.py`：
  ```python
  class SubtitleCompareCue(BaseModel):
      index: str
      timecode: str
      orig: str
      translated: str

  class SubtitleCompareResponse(BaseModel):
      task_id: int
      metadata_id: int
      source: str | None = None
      orig_language: str | None = None
      translated_language: str | None = None
      translated: bool = False
      translated_path: str | None = None
      orig_source: Literal["snapshot", "ref_download", "missing"]
      cues: list[SubtitleCompareCue] = Field(default_factory=list)
  ```
- `api/routes/tasks.py` 新增：
  ```python
  @router.get("/{task_id}/subtitle-compare")
  async def get_task_subtitle_compare(
      task_id: int, repo: RepoDep, config: ConfigDep, runtime: RuntimeDep
  ) -> SubtitleCompareResponse: ...
  ```
  实现要点（按设计 §4.1 逐条）：
  1. `task = await repo.get_task(task_id)`；None → 404「任务不存在」；`task.type != SUBTITLE_FETCH` → 422「该任务没有可比的翻译结果」；`try: result = SubtitleFetchResult.model_validate(task.result) except ValidationError: raise HTTPException(422, ...)`（`task.result` 为 None/非 dict/坏数据都走 422，不 500）；`result.translated is not True` 或无 `status=="written"` → 422；`try: payload = SubtitleFetchPayload.model_validate(task.payload) except ValidationError: raise HTTPException(422, ...)`。**后续步骤 2-6 与响应赋值全部用 `result.*`（已校验的 `SubtitleFetchResult` 对象），不再出现 `parsed` 或对原始 dict 的属性访问。**
  2. 译文定位（遍历 `status=="written"` 且 `f.path is not None` 的条目，命中即止；`f.path` 为 None 的条目跳过）：(a) `await asyncio.to_thread(Path(f.path).is_file)` → 用它；(b) `media = await repo.get_media_file(f.media_file_id)`；None → 记 warning 并**直接转 (d) 404**（设计 §4.1/§7：媒体索引已删/刷新失效/删库级联 → (b)/(c) 均不可用，不继续扫描下一条 written 条目）; `library = await repo.get_library(media.library_id)`、`metadata = await repo.get_metadata(payload.metadata_id)`（`payload = SubtitleFetchPayload.model_validate(task.payload)`）；`library is None or metadata is None` → 跳过 (b) 转 (c)；否则 `await resolve_subtitle_target(repo, config.hot, media, metadata, subtitle_source=Path(f.path), safe_dirs=runtime.safe_dirs, parse_rules=runtime.parse_rules, placeholders=runtime.factory.placeholder_specs())`（该函数内部已把同步渲染经 `asyncio.to_thread` 卸载，见任务 2），外层 `try/except Exception` 记 warning 转 (c)；`Path(resolved.target).is_file()` 命中则用；(c) 扩展名取生效 `NamingConfig`：`naming = await ConfigResolver(config.hot, repo).resolve(NamingConfig, scope=library, library=library)`（`library is None` 时 `await ConfigResolver(config.hot, repo).resolve(NamingConfig)` 取全局层，不是裸 `NamingConfig()`）；`rules = await runtime.parse_rules.for_library(media.library_id) if runtime.parse_rules is not None else None`；`file_info = await asyncio.to_thread(parse_file_info, media.path, has_external_subtitle=media.has_external_subtitle, rules=rules)`；`discover_subtitles`（已是 `@in_thread` 异步）扫 `Path(media.path)` 的目录（及 `media.link_path` 存在且 `Path(link).is_file()` 为其目录），只取 `suffix.lower()==".srt"`；逐个 `await asyncio.to_thread` 读盘 `validate_subtitle_bytes(payload, is_zip=False).text` 算 sha256 == `content_sha256`，候选读取/解析失败 `except Exception` 记 warning 继续；命中即用。(d) 都不中 → 404「译文字幕文件不存在」。
  3. 最终命中译文：`raw = await asyncio.to_thread(Path(hit_path).read_bytes)` → `validate_subtitle_bytes(raw, is_zip=False).text`（可与 `parse_srt` 一起在 `asyncio.to_thread` 里做；`SubtitleValidationError` → 422「译文字幕解析失败」）；若 `content_sha256` 非空且 `sha256(text.encode("utf-8")).hexdigest() != content_sha256` → 409「译文字幕已被后续任务覆盖」；`translated_cues = parse_srt(text)`（失败 422「译文字幕解析失败」）。
  4. 原文（按 §4.1 三步）：快照 `snap = task_dir_for(config.cold.log_dir, task_id)/"subtitle"/"orig.srt"`；`await asyncio.to_thread(snap.is_file)` 存在 → `await asyncio.to_thread` 读、`parse_srt`（失败则视为不可用继续）；否则 `candidate_ref` 与 `source` 非空且 `config.hot.subtitle.sources` 有 `id==source` 且 `enabled and allow_download`：取 `config_obj`；`src = build_subtitle_sources(runtime.web_client, [config_obj])[0]`（或 `next(...)`；导入自 `amane.handlers.subtitle_fetch`）；`try: src.validate_ref(candidate_ref) except SubtitleSourceError: raise HTTPException(422, detail="候选定位无效")`（**校验失败即 422 且无任何出站**）；`if runtime.subtitle_source_state.is_cooling(src.source_id, cookie=config_obj.cookie): missing`；构造 `SubtitleCandidate(source_id=source, language=SubtitleLanguage.OTHER, origin=SubtitleOrigin.NATIVE_FOREIGN, fmt="srt", ref=candidate_ref)`；`try: file = await retry_subtitle_transport(lambda: src.download(cand))`；`except SubtitleQuotaExceededError` → `runtime.subtitle_source_state.cooldown(src.source_id, config_obj.quota_cooldown_seconds, cookie=config_obj.cookie)` + 502；`except RequestError` → `runtime.subtitle_source_state.cooldown(src.source_id, config_obj.cooldown_seconds, cookie=config_obj.cookie)` + 502；`except (SubtitleValidationError, SubtitleSourceError)` → 记 warning + 502（**不冷却**）；`except Exception` → 记 warning + 502；成功后 `parse_srt(file.text)`（失败 502）→ `orig_source="ref_download"`；502 文案固定「原文字幕重新下载失败」（不带原始异常/URL）。
  5. 对齐：`len(orig) != len(translated)` 或逐项 `index` 不等 → 422「原文字幕与译文字幕 cue 序号不一致」；`cues` 逐项 `{index: tc.index, timecode: tc.timecode, orig: oc.text, translated: tc.text}`；`orig_language = str(result.original_language) if result.original_language else result.raw_language`；`translated_language = str(result.language) if result.language else None`；`translated_path = str(hit_path)`。
  6. `missing`：`orig_source="missing"`, `cues=[]`, `translated_path` 仍填译文实际路径，200。
- 同步 I/O 统一用 `asyncio.to_thread`（`from amane.utils.threads import in_thread` 亦可；**不存在 `..support.threads`**）。响应字段赋值：`metadata_id=result.metadata_id`、`source=result.source`、`translated=result.translated`。
- `just generate`（在 `web` 下生成，确认 `web/openapi.json` 含 `/api/tasks/{task_id}/subtitle-compare`、`SubtitleCompareResponse`，`@tanstack/react-query.gen.ts` 生成 `getTaskSubtitleCompareOptions`）。

- [ ] **步骤 4：运行测试验证通过**

运行：`uv run pytest tests/api/test_subtitle_compare.py tests/api/test_tasks.py -q` 全 PASS；`uv run python scripts/export_openapi.py && git diff --exit-code -- web/openapi.json web/src/client`；改动文件 ruff/format/pyright/ty。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/api/models/tasks.py src/amane/api/models/__init__.py src/amane/api/routes/tasks.py web/openapi.json web/src/client tests/api/test_subtitle_compare.py
git commit -m "feat(api): 任务字幕比对端点 (译文定位四步, 原文快照/重下)"
```

---

### 任务 4：影片详情反查端点与 repo 查询

**文件：**
- 修改：`src/amane/db/repos/tasks.py`（`list_subtitle_tasks_for_metadata`）
- 修改：`src/amane/api/models/metadata.py`（`MetadataSubtitleCompareItem`、`MetadataSubtitleCompareResponse`）
- 修改：`src/amane/api/models/__init__.py`（导出）
- 修改：`src/amane/api/routes/metadata.py`（`get_metadata_subtitle_compare`）
- 生成：`just generate`
- 测试：`tests/api/test_subtitle_compare.py`（或 `tests/db/test_tasks_repo.py`）、`tests/api/test_tasks.py`

- [ ] **步骤 1：编写失败的测试**

```python
async def test_metadata_compare_returns_latest_written_translated_task(...):
    # 两个 media (id 升序稳定); 任务 T1 translated=True written 两个文件 → items 按 media_file_id 升序各一条 {media_file_id, task_id:T1}
async def test_metadata_compare_skips_when_latest_written_is_not_translated(...):
    # T1 (finished_at 较早) translated=True written; T2 (finished_at 较新, finish_task 顺序后建) translated=False written 同文件
    # → 该文件无入口 (items 不含); 另一文件若 T2 未写则仍指向 T1
async def test_metadata_compare_empty_and_404(...):  # 无任务 items==[]; metadata 不存在 404 "影片不存在"
async def test_metadata_compare_ignores_non_integer_payload_metadata_id(...):
    # 直接写 tasks 行 payload {"metadata_id": True} / "1" / 1.0 → 不匹配 metadata_id=1（items 不含该任务）
async def test_metadata_compare_no_200_window(...):
    # 同 metadata 造 205 条 DONE SUBTITLE_FETCH: 205 条均以同 media 为目标（或 204 条带不同 media_file_id），
    # 最早一条（最早 finished_at, 最小 id）仍返回；断言 items 中该 media_file_id 的 task_id == 最早那条
```

- [ ] **步骤 2：运行测试验证失败**

运行：`uv run pytest tests/api/test_subtitle_compare.py -q -k metadata_compare`；预期 FAIL（404）。

- [ ] **步骤 3：实现**

- `db/repos/tasks.py`:
  ```python
  async def list_subtitle_tasks_for_metadata(self, metadata_id: int) -> list[Task]:
      path = "$.metadata_id"
      extracted = func.json_extract(col(Task.payload), path)
      async with self._session() as session:
          stmt = (
              select(Task)
              .where(
                  col(Task.type) == TaskType.SUBTITLE_FETCH,
                  col(Task.status) == TaskStatus.DONE,
                  extracted == metadata_id,
                  func.json_type(col(Task.payload), path) == "integer",
              )
              .order_by(col(Task.finished_at).desc(), col(Task.id).desc())
          )
          result = await session.exec(stmt)
          return list(result.all())
  ```
- `api/models/metadata.py`：
  ```python
  class MetadataSubtitleCompareItem(BaseModel):
      media_file_id: int
      task_id: int
  class MetadataSubtitleCompareResponse(BaseModel):
      items: list[MetadataSubtitleCompareItem] = Field(default_factory=list)
  ```
- `api/routes/metadata.py`：
  ```python
  @router.get("/{metadata_id}/subtitle-compare")
  async def get_metadata_subtitle_compare(metadata_id: int, repo: RepoDep) -> MetadataSubtitleCompareResponse: ...
  ```
  metadata None → 404「影片不存在」；`media_list = await repo.get_media_by_metadata_id(metadata_id)`；`media_ids = {m.id for m in media_list if m.id is not None}`；`tasks = await repo.list_subtitle_tasks_for_metadata(metadata_id)`（SQL 已按 `finished_at DESC, id DESC` 排序：新→旧，保持该顺序遍历，不反转）；`first_written: dict[int, Task] = {}`；对每个 `task`：`res = task.result`，若是 dict 且 `isinstance(res.get("files"), list)`：对 `files` 每项 `dict` 且 `item.get("status") == "written"` 且 `isinstance(item.get("media_file_id"), int)` 且 `item["media_file_id"] in media_ids` 且不在 `first_written` → `first_written[media_file_id] = task`（`result` 非 dict/坏项安全跳过）；`items = [MetadataSubtitleCompareItem(media_file_id=mid, task_id=first_written[mid].id) for mid in sorted(first_written) if isinstance(first_written[mid].result, dict) and first_written[mid].result.get("translated") is True]`（`task_id` 非 None 断言）；返回 `items`（按 `media_file_id` 升序稳定）。
- `just generate` 更新生成 client（`getMetadataSubtitleCompareOptions`）。

- [ ] **步骤 4：运行测试验证通过**

运行：`uv run pytest tests/api/test_subtitle_compare.py -q` 全 PASS；`tests/api/test_metadata.py tests/db -q` 不回归；`git diff --exit-code -- web/openapi.json web/src/client`；改动文件 ruff/format/pyright/ty。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/db/repos/tasks.py src/amane/api/models/metadata.py src/amane/api/models/__init__.py src/amane/api/routes/metadata.py web/openapi.json web/src/client tests/api/test_subtitle_compare.py
git commit -m "feat(api): 影片详情字幕比对反查端点"
```

---

### 任务 5：前端入口、比对面板与 i18n

**文件：**
- 创建：`web/src/components/task/subtitle-compare-panel.tsx`
- 修改：`web/src/components/task/task-result-panel.tsx`（`TaskResultPanel` 加 `taskId` prop；`SubtitleFetchSummary` 加「查看比对」）
- 修改：`web/src/routes/tasks.$taskId.tsx`（schema 三值、Tabs 三页签、`onChange` 归一、传 `taskId`、渲染面板）
- 修改：`web/src/routes/meta.$metadataId.tsx`（`getMetadataSubtitleCompareOptions` + 关联文件行「比对」按钮）
- 修改：`web/src/i18n/locales/{zh-CN,en}/{tasks,metadata}.json`
- 测试：`cd web && pnpm check`（tsc + oxlint + oxfmt + i18n:ci）

- [ ] **步骤 1：先写失效检查**

`tasks.$taskId.tsx` 先加 `compare` 页签与 schema 三值但暂不补 i18n 键，跑 `cd web && pnpm check` 预期 FAIL（i18n 缺键）；再补全。

- [ ] **步骤 2：实现**

- `subtitle-compare-panel.tsx`：`export function SubtitleComparePanel({ taskId }: { taskId: number })`；`const { data, isLoading, isError, error } = useQuery(getTaskSubtitleCompareOptions({ path: { task_id: taskId } }))`；加载中 `Loader`；错误 `Alert` + `extractErrorMessage(error, t("compare.loadFailed"))`；`const cues = data?.cues ?? []`（**`cues` 生成类型为可选数组 `cues?:`，必须 `?? []`，禁直接 `.map`**）；顶部 `Group` Badges：`source`（`compare.source`）、`orig_language`（`compare.origLanguage`）、`translated_language`（`compare.translatedLanguage`）、`translated_path`（monospace）、`orig_source`（`snapshot` → `compare.origSourceSnapshot`；`ref_download` → `compare.origSourceRefDownload`；`missing` → `compare.origSourceMissing`，条件渲染）；`orig_source==="missing"` 时 `Alert` `compare.missingOrig`；否则 `Table` 四列：序号/时间码/原文/译文（`<Table.ScrollContainer minWidth={640}>`，**`minWidth` 必填**；原文/译文列 `style={{ whiteSpace: "pre-wrap", wordBreak: "break-word", maxWidth: 480 }}`）。
- `task-result-panel.tsx`：`TaskResultPanelProps` 加 `taskId: number`；`resultBranch(result, failed, taskId)` 传给 `SubtitleFetchSummary`；`SubtitleFetchSummary` 在 `result.translated && written.length > 0` 时渲染 `<Button size="xs" variant="light" leftSection={<IconFileText size={14} />} onClick={() => void navigate({ to: "/tasks/$taskId", params: { taskId: String(taskId) }, search: { tab: "compare" } })}>{t("result.subtitle.viewCompare")}</Button>`（`useNavigate` from `@tanstack/react-router`，`useTranslation("tasks")`）；`IconFileText` 从 `@tabler/icons-react` 导入。
- `tasks.$taskId.tsx`：schema `z.enum(["detail","logs","compare"]).catch("detail").default("detail")`；`onChange` `value === "logs" || value === "compare" ? value : "detail"`；`Tabs.List` 增 `<Tabs.Tab value="compare">{t("detailPage.tabCompare")}</Tabs.Tab>`；`<Tabs.Panel value="compare"><SubtitleComparePanel taskId={id} /></Tabs.Panel>`；`<TaskResultPanel taskId={id} ... />`。
- `meta.$metadataId.tsx`：**`compareQuery` 必须放在现有 early return（`!validId`/`isLoading`/`isError`，约 `:403-421`）之前**（hook 不得条件调用），并用 `enabled: Number.isFinite(id)`；`const compareItems = compareQuery.data?.items ?? []`（**`items` 生成类型为可选数组 `items?:`，不得直接 `.map`**）；`const compareMap = new Map(compareItems.map((i) => [i.media_file_id, i.task_id] as const))`（或 `new Map<number, number>(compareItems.map((i) => [i.media_file_id, i.task_id]))`，避免 `as` 断言时用后者显式类型参数）；关联文件行内先 `const compareTaskId = compareMap.get(f.id)`，若 `compareTaskId != null` → `<Button size="compact-xs" variant="light" onClick={() => void navigate({ to: "/tasks/$taskId", params: { taskId: String(compareTaskId) }, search: { tab: "compare" } })}>{t("detail.compareSubtitle")}</Button>`（不重复调 `compareMap.get`）。
- i18n（zh-CN + en 对称）：`tasks.json` 增 `result.subtitle.viewCompare`（「查看比对」/「View compare」）、`detailPage.tabCompare`（「比对」/「Compare」）、`compare.{title,index,timecode,orig,translated,source,origLanguage,translatedLanguage,origSourceSnapshot,origSourceRefDownload,origSourceMissing,missingOrig,downloadFailed,loadFailed}`；`metadata.json` 增 `detail.compareSubtitle`（「比对」/「Compare」）。
- `cd web && pnpm fix` 后 `cd web && pnpm check`。

- [ ] **步骤 3：运行检查验证通过**

运行：`cd web && pnpm check`；预期 PASS（tsc 0 错、oxlint 0 errors、oxfmt 通过、i18n:ci 无更新）。

- [ ] **步骤 4：Commit**

```bash
git add web/src/components/task/subtitle-compare-panel.tsx web/src/components/task/task-result-panel.tsx web/src/routes/tasks.\$taskId.tsx web/src/routes/meta.\$metadataId.tsx web/src/i18n/locales
git commit -m "feat(web): 字幕翻译结果比对入口与逐 cue 比对面板"
```

---

### 任务 6：开发文档与用户文档

**文件：**
- 修改：`docs/dev/task-system.md`（`SubtitleFetchResult` 新字段、任务目录 `subtitle/orig.srt` 快照）
- 修改：`docs/dev/api.md`（两新端点）
- 修改：`docs/dev/observability.md`（任务目录新增 `subtitle/orig.srt`，随记录导出/删除）
- 修改：`docs/dev/crawlers.md`（`SubtitleSource.validate_ref` 公开；`SubtitleFetchHandler._retry` → 共享 `retry_subtitle_transport` 的措辞同步）
- 修改：`docs/user/scraping.md`（比对入口说明；改写「原轴文件不保存」为「媒体目录不保存原轴；任务记录目录保留原文快照，可供比对或按候选重下」）
- 修改：`docs/user/tasks.md`（任务记录导出说明同步原文快照）

- [ ] **步骤 1：更新文档并自检**

遵循 AGENTS「内容归属」与「先精简再加」：只写跨模块边界/契约/取舍，不抄字段/签名；只写当前状态；指向源码用相对路径+符号名不含行号。`docs/user/scraping.md` 的比对入口说明写清：任务结果面板「查看比对」与影片详情「比对」→ 任务详情「比对」页签；只在 LLM 翻译结果可用；原文快照随任务记录删除，缺失时按候选重下。

- [ ] **步骤 2：验证全套**

运行：`uv run pytest tests/handlers/test_subtitle_fetch.py tests/api/test_subtitle_compare.py tests/api/test_tasks.py tests/api/test_metadata.py -q`；`cd web && pnpm check`；`uv run ruff check` 对改动文件。文档不影响测试，保证仍全 PASS。

- [ ] **步骤 3：Commit**

```bash
git add docs/dev docs/user
git commit -m "docs(subtitle): 字幕翻译结果比对开发文档与用户说明"
```

---

## 自检记录（编写计划时执行）

- **规格覆盖**：§3.1/§3.2 → 任务 1；§4.1（含共享件与重下）→ 任务 2/3；§4.2 → 任务 4；§6 → 任务 5；§7 错误表 → 任务 3/4 测试；§8 文档 → 任务 6。§9 覆盖旧设计不改旧文件 → 全局约束。§10 无迁移 → 计划不建迁移。
- **步骤扫描**：各任务测试名与断言钉死行为；实现步骤只给签名/取值/算法要点，不照抄函数体。
- **类型一致性**：`SubtitleCompareResponse`/`SubtitleCompareCue`（任务 3）→ 任务 5 前端 `getTaskSubtitleCompareOptions`；`MetadataSubtitleCompareResponse.items`（任务 4）→ 任务 5 `compareMap`；`SubtitleFetchResult` 新字段（任务 1）→ 任务 3 读取；`validate_ref`/`retry_subtitle_transport`/`resolve_subtitle_target`（任务 2）→ 任务 3 调用。
- **审查重点**：5 条均在任务 1/2/3/4 有对应测试。
- **比例**：计划正文以测试名、签名与取值要点为主，未照抄函数体；6 个任务、测试集中在任务 1/3，实现细节由规格与源码决定。
