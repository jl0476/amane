# 字幕翻译结果页面比对（原文 vs 译文）设计

> 日期: 2026-12-24（rev6，依 review-R0005 修订） · 状态: 待审核
> 依 [字幕中心设计](2026-12-22-subtitle-center-design.md)（§5.2「不落盘原轴」、§7、§9）扩展。
> 用户定案：只针对 **LLM 翻译结果**（外语原轴 → 中文译文）做逐 cue 比对；入口 **任务详情 + 影片详情两处**；**不落盘原轴**，但**翻译成功时把原文存进任务记录目录**；任务结果存候选 `ref`；比对形态为**逐 cue 表**；任务记录删除后快照丢失，回退按 `ref` 重下。

## 0. 修订历史

- rev1（commit `11da681a`）：首版，brainstorming 用户定案（方案 A）。
- rev2（依 review-R0001：P1×1、P2×9、P3×7）：

| ID | 处理 |
|---|---|
| **DSN-001**（P1） | §4.2 反查改为 `payload.metadata_id` + `result.files[].media_file_id == MediaFileResponse.id`，不用字幕路径与视频路径比较；返回 `items: [{media_file_id, task_id}]`，前端按 `f.id` 查找 |
| DSN-002 | §3.2 `_Hit` 增加 `original: str` 保留原文（`content` 是译文）；快照在 `_write_plans` 之后确认存在 `written` 时才写，且仅 `translated=true`；用 `get_recorder()`（非 `current()`）；写入失败只记 warning、不改任务结果 |
| DSN-003 | §4.1 重下前调用源公开的 `validate_ref(ref)`（把两源现有 `_validated_ref` 公开或加包装）→ 失败 422 且无出站；进入下载后的 `SubtitleSourceError`/`RequestError`/`SubtitleValidationError` 统一 502 |
| DSN-004 | §4.1 重下前检查 `runtime.subtitle_source_state.is_cooling(source_id, cookie=config.cookie)`，冷却中视为不可重下（`orig_source="missing"`，无出站）；失败冷却写回 `runtime.subtitle_source_state`（配额用 `quota_cooldown_seconds`，传输用 `cooldown_seconds`）；源实例与限流器与 handler 同路径构造（每请求一套，与 handler 每任务一套一致） |
| DSN-005 | §7 定义解析失败：译文解析失败 422「译文字幕解析失败」；快照解析失败按快照不可用处理（尝试 ref 重下）；重下所得解析失败 502。不出现 500 |
| DSN-006 | §4.2 反查口径改为「同一 `media_file_id` 的最近一条有 `written` 的 DONE `SUBTITLE_FETCH` 任务（无论 translated）」，仅当它是 `translated=true` 才给入口；§3.1 结果新增 `content_sha256`（译文字节 sha256），§4.1 读盘后校验，不一致 409「译文字幕已被后续任务覆盖」 |
| DSN-007 | §4.2 改为 SQL 过滤（`type=SUBTITLE_FETCH`、`status=DONE`、`json_extract(payload,'$.metadata_id') == metadata_id`），去掉 200 条窗口；按 `finished_at` 倒序、并列 `id` 倒序 |
| DSN-008 | §6 入口 2 文案归 `metadata.json`（新增键，zh-CN/en 对称）；入口 1 归 `tasks.json` |
| DSN-009 | §6 `TaskResultPanel` 新增 `taskId` prop（由 `tasks.$taskId.tsx` 传入），`SubtitleFetchSummary` 接收 `taskId` 并构造类型化导航 |
| DSN-010 | §9 逐条列出被覆盖的旧设计条款（头部决策、§1 非目标、§3.3、§5.2、§6、§8、§9），并确定唯一处理方式：旧设计文件保持不变（其 PASS 依赖仍成立），本设计为增量覆盖 |
| DSN-011 | §4.2 metadata 不存在 → 404「影片不存在」；§8 响应口径统一为 `items: []` |
| DSN-012 | §2 纠正：`summary.json` 在 `Recorder.finalize` 写入；`to_media_file_response` 在 `api/models/media.py`；`Repository.list_tasks` 并列次序 `Task.id ASC` |
| DSN-013 | §6 明确 `Tabs.onChange` 归一逻辑同步扩为 `logs|compare|detail`，并新增 `compare` 页签 |
| DSN-014 | §4.1 译文取「首个磁盘上存在的 written 文件」（按 `files` 顺序遍历）；全不存在 → 404 |
| DSN-015 | §4.1 502 返回固定文案「原文字幕重新下载失败」（不带原始异常/URL）；详细原因写服务端日志 |
| DSN-016 | §3.2 快照写入走同目录临时文件 + `os.replace` 原子替换，异常只 warning |
| DSN-017 | §4.1 响应新增 `translated_language`（结果 `language`） |

- rev3（依 review-R0002：P1=0、P2×2、P3×9）：

| ID | 处理 |
|---|---|
| **DSN-018**（P2） | §6 明确 `taskDetailSearchSchema` 保留输入侧可选性：`z.enum(["detail","logs","compare"]).catch("detail").default("detail")`（不去掉 `.default`，现有无 `search` 的链接保持可编译）；§2 现状纠正为实际表达式 |
| **DSN-019**（P2） | §4.1 译文定位改为「记录路径 `f.path` 存在且可读优先；否则按 `media_file_id` 取当前 `MediaFile`/库/条目经与 handler 共享的 `resolve_subtitle_target` 重算当前目标（含 `link_path` 存在时的链接侧）；两者都不存在 404」；§8 新增「补字幕 → 整理移动 → 比对仍 200」用例（普通 + 链接目录）；§7 补该行 |
| DSN-020 | §2 纠正 `func.json_extract`/`func.json_type` 先例为 `_active_exclusive_ids`（`db/repos/tasks.py:63-75`） |
| DSN-021 | §3.1 `original_language` 说明的回退引用改为 §4.1 |
| DSN-022 | §4.1 明确基类 `SubtitleSource.validate_ref(ref) -> dict[str, str]` 提供**默认实现返回原 ref**（非抽象，测试假源不受影响），两源覆盖为校验并返回校验后的 ref；`download` 开头调用它 |
| DSN-023 | §4.2 SQL 过滤加 `func.json_type(Task.payload, '$.metadata_id') == "integer"`；§8 补布尔/实数/字符串 payload 不匹配用例 |
| DSN-024 | §5 明确重下每请求新建源实例/限流器与 handler 每任务一致，跨请求限速依赖 WebClient host 级漏桶（源级 `rate_limit` 仅单请求内生效） |
| DSN-025 | §7 边界注明：metadata 合并/重刮改挂 `MediaFile.metadata_id` 后，旧任务 payload 的 `metadata_id` 不匹配当前条目，影片详情入口不显示该任务（任务详情入口仍可用） |
| DSN-026 | §4.1/§5 明确 API 层磁盘存在检查、读字节、快照读取与目标重算经 `@in_thread`/`asyncio.to_thread` 卸载出事件循环 |
| DSN-027 | §6 入口 2 同样用类型化 `navigate({ to: "/tasks/$taskId", params: { taskId: String(task_id) }, search: { tab: "compare" } })` |
| DSN-028 | §8 文档清单明确改写 `docs/user/scraping.md` 的「原轴文件不保存」为「媒体目录不保存原轴；任务记录目录保留原文快照，可供比对或按候选重下」，并同步任务记录导出说明 |

- rev4（依 review-R0003：P1=0、P2×1、P3=0）：

| ID | 处理 |
|---|---|
| **DSN-019**（P2，仍 OPEN） | §4.1 译文定位根治：共享函数 `resolve_subtitle_target(..., subtitle_source: Path)` **显式接收字幕源路径**——handler `_plan_file` 传 `Path(f"{video.stem}.srt")`，API 传**记录的字幕源** `Path(files[].path)`（其文件名/stem/扩展名即整理阶段 `place_subtitles` 用的 `sub`，不再从当前视频 stem 派生 `{raw_srt_name}`）；整理移动后视频改名（默认模板 `{sub?}` → `ABC-123-C.mp4`）而字幕仍为 `ABC-123.srt` 时重算得到正确路径。新增兜底 (c)：对当前 `MediaFile` 的视频目录与链接目录（`link_path` 存在时）做 `discover_subtitles`，找归一文本 sha256 == `content_sha256` 的字幕（覆盖模板/文件名变化、`{raw_name}` 等整理前占位符不可复现的情形）；(a) 记录路径存在优先、(b) 重算目标存在、(c) 扫描匹配、(d) 都无 → 404。§4.1/§5/§7 同步；§8 用例覆盖默认模板（含 `{sub?}` 改名）、链接目录、自定义字幕模板。§7 注明 `{raw_name}`/`{raw_dir}`/`{raw_relpath}` 等整理前视频源占位符在整理后不可复现的边界。 |

- rev5（依 review-R0004：P1=0、P2×2、P3×1）：

| ID | 处理 |
|---|---|
| **DSN-029**（P2） | §4.1 (c) 明确：扫描扩展名取**生效配置** `NamingConfig.subtitle_extensions`（与整理期发现一致，经 `ConfigResolver`），而非库行 `library.subtitle_extensions`；**只对 `.srt` 候选**（`suffix.lower() == ".srt"`）做内容匹配，单个候选读盘/归一/解析失败（如非 SRT 的 `.ass`/`.sub` 抛 `SubtitleValidationError`）**只记 warning 跳过该候选继续扫描**，不产生 422；§8 加「同目录并存 `.ass`/`.sub` 仍命中 `.srt`」用例 |
| **DSN-030**（P2） | §4.1 (b) 重算 `resolve_subtitle_target` 的 `ValueError`（路径越界，如 `link_path` 在 `safe_dirs` 外）与 `OSError` 由 API 侧捕获、记 warning、继续 (c)/(d)，不冒泡 500；§7 加「重算抛错转 (c)/(d)」行；§8 补负例 |
| **DSN-031**（P3） | §5 表述统一为「匹配到的 written 条目 `f.path`」（非 `files[0]`）；传完整 `Path(f.path)`（`apply_subtitle` 只用 stem/suffix） |

- rev6（依 review-R0005：P1=0、P2×2、P3×1）：

| ID | 处理 |
|---|---|
| **DSN-031**（P3，仍 OPEN） | §5 删除「取 `Path(files[0].path)` 的原始文件名」旧句，只保留「匹配到的 written 条目 `f.path` 的完整 `Path`」 |
| **DSN-032**（P2） | §4.1 (b) 重算异常捕获扩为 `Exception`（含 `ValueError`、`OSError` 与 Jinja `SecurityError`/`TemplateError` 等模板渲染异常；不捕 `BaseException`/取消），记 warning 转 (c)/(d)，不 500；§7/§8 同步（Jinja 沙箱模板 `SecurityError` 负例：非 500，转 (c)/(d)） |
| **DSN-033**（P2） | §4.1 (b)/(c) 明确当前行缺失语义：`repo.get_media_file`/`get_library`/`get_metadata` 任一返回 `None` 时跳过依赖它的分支并记 warning——`media` 为 None（媒体索引已删/刷新失效/删库级联）→ (b)/(c) 不可用、直接 (d) 404；`media` 在而 `library` 或 `metadata` 为 None（删库/合并/删除条目后改挂）→ 跳过 (b)（无法重算），仍可走 (c) 按 `media.path` 扫描（`discover_subtitles` 只需 `media.path` 与生效扩展名；`get_library` 为 None 时扩展名取全局 `NamingConfig` 默认；`get_metadata` 为 None 不影响 (c)）；均不产生 500；§7 加边界行、§8 加用例 |

## 1. 目标与非目标

目标：
1. 在任务详情（成功的、`translated=true` 的 `subtitle_fetch` 任务）与影片详情（已翻译落盘的字幕）上，提供「查看比对」入口。
2. 比对页逐 cue 展示：序号、时间码、原文（外语原轴）、译文（中文），用于判断翻译质量。
3. 原文优先取任务记录目录里的快照；快照不存在（或损坏）时按任务结果里保存的候选 `ref` 重新下载。

非目标：
- 原生中文 / 站点机翻结果的比对（用户只关心 LLM 翻译结果）；`translated=false` 的任务没有比对入口。
- 同目录原轴 sidecar 文件（旧设计「原轴不落盘」对媒体目录的约束保持不变：媒体目录不写任何额外文件）。
- 比对编辑、人工改译回写。
- 多份候选/多次翻译结果并排对比（每次任务各看各的）。

## 2. 现状事实（设计依据，已对照源码）

- 任务结果：`handlers/models.py::SubtitleFetchResult` 有 `metadata_id/source/language/origin/translated/raw_language/files/skipped`，**无候选 `ref`**；`files[]` 每项 `media_file_id/status/reason/path`（`path` 是**字幕目标路径**，由 `_write_target` 写入，来自 `resolve_subtitle_path`）。
- `SubtitleCandidate.ref` 是该源内部定位符（`crawlers/subtitle/models.py::SubtitleCandidate`；AVSubtitles `{movie, lang, subid}`、SubtitleCat `{folder, name, lang}`），`SubtitleSource.download(candidate)` 用同一 source 解释它。`build_subtitle_sources(web_client, configs)` 按 `enabled && allow_download` 构造内置源（`handlers/subtitle_fetch.py::_SOURCE_CLASSES`）。两源的 `_validated_ref` 目前是私有静态方法、在 `download` 开头调用，校验失败抛 `SubtitleSourceError`（与网络/结构失败同类型）。
- `_Hit`（`handlers/subtitle_fetch.py::_Hit`）字段为 `candidate/content/tier`；`_try_candidate` 在 `tier == "foreign"` 时把 `content` 换成译文，原文 `subtitle.text` 只留在局部变量。
- 任务结果持久化在 `Task.result` JSON 列（`db/models.py::Task`）；`TaskResponse.result` 由 `api/models/tasks.py::TaskResultPayload` 判别联合校验（含 `SubtitleFetchResult`）；列表项不带 result。`Task` 有 `created_at/finished_at`；`type/status/payload/result` 列。
- 任务记录目录：`observability/recorder.py::task_dir_for(log_dir, task_id)` = `log_dir/tasks/task-<id>/`，`Recorder.begin` 写 `task.log`、`task.json`、`config.hot.json`（脱敏，必要时 `.secrets.hot.json`）；`summary.json` 在 `Recorder.finalize` 按 summary 内容写入；`finalize` 写 `manifest.json` 与可选 `http/`；`build_record_zip(log_dir, task_id)` 打包整个目录；`api/support/task_batch.py::cleanup_task_artifacts` 删除任务时 `remove_task_dir` 整目录删除。
- 记录目录的读取方：`api/routes/tasks.py::{get_task_log, get_task_record, verify_task}`（`get_task_log` 用 `config.cold.log_dir` 与 `read_task_log`）；`observability/task_log.py::read_task_log` 是已有「读任务目录文件」的先例。`observability/recorder.py::get_recorder()` 返回 `Recorder | None`（无任务上下文 None），`current()` 在无任务上下文时返回没有 `root` 的 `_LogOnly`。
- 冷却状态：`AppRuntime.subtitle_source_state`（`app/runtime.py`）是会话级唯一实例，`_rebuild()` 对配置 `reconcile`；`SubtitleSourceState.is_cooling/cooldown` 按 `(source_id, cookie 指纹)`。handler 在选源前 `is_cooling` 排除冷却源；`SubtitleSource.__init__` 每实例建 `AsyncLimiter`（handler 每任务经 `build_subtitle_sources` 新建一套）。
- 前端：任务结果面板 `web/src/components/task/task-result-panel.tsx::resultBranch` 的 `case "subtitle_fetch"` → `SubtitleFetchSummary`；`TaskResultPanel` props 为 `result/headline/failed`；任务详情页 `web/src/routes/tasks.$taskId.tsx` 渲染 `<TaskResultPanel result={result} headline={detail?.error} failed={...} />`，`taskDetailSearchSchema` 的 `tab` 为 `z.enum(["detail","logs"]).catch("detail").default("detail")`，`Tabs.onChange` 把非 `logs` 值归一为 `detail`，`Tabs.List` 只有 detail/logs 两页签；影片详情页 `web/src/routes/meta.$metadataId.tsx` 的翻译命名空间为 `["metadata","library","common"]`（无 `tasks`），渲染「关联文件」卡片（`data.files.map`，`f.path` 是**视频路径**、`f.id` 是媒体文件 id），数据来自 `GET /api/metadata/{id}`（`MetadataDetailResponse.files: list[MediaFileResponse]`，`MediaFileResponse` 与 `to_media_file_response` 定义在 `api/models/media.py`，`id` 即媒体文件 id）。
- 任务查询：`db/repos/tasks.py::list_tasks(statuses, task_types, limit, offset, sort_by, order, roots_only)` 以指定列 + `Task.id ASC` 为并列次序；repo 已有 `func.json_extract(col(Task.payload), path)` 与 `func.json_type(...) == "integer"` 先例（`_active_exclusive_ids`，`db/repos/tasks.py:63-75`）。
- 前端路由/类型：TanStack Router 文件路由（`web/src/routes/*.tsx`）；生成 client 由 `just generate` 从 OpenAPI 生成（`web/src/client/*.gen.ts`）；i18n `web/src/i18n/locales/{zh-CN,en}/{tasks,metadata,common}.json`，`i18n:ci` 严格校验。
- 既有字幕中心设计（`2026-12-22-subtitle-center-design.md` rev4，已 PASS）：头部已定决策「AI 译文只落译文不落原轴」、§1 非目标「原轴文件落盘…原轴不落盘」、§5.2「不落盘原轴文件」、§3.3 结果字段赋值表、§6 入口、§8 测试/§9 文档。

## 3. 数据契约

### 3.1 任务结果新增字段（`SubtitleFetchResult`）

新增三个可选字段（默认 None，旧任务行反序列化不受影响）：
- `candidate_ref: dict[str, str] | None = None`——命中候选的 `SubtitleCandidate.ref` 原样存下（只作不透明 dict 持久化，不对外解释；前端不展示、不使用它构造 URL）。其拥有者是现有 `source` 字段（不新增第二份来源字段）。
- `content_sha256: str | None = None`——写入的译文字符串的 SHA-256：`hit.content.encode("utf-8")` 的 hexdigest（`hit.content` 是 `validate_srt_text` 归一后的最终写盘文本），仅当 `translated=true` 且有 written 时设置；用于 §4.1 检测磁盘译文是否被后续任务覆盖。读回时按 `validate_subtitle_bytes(payload, is_zip=False).text.encode("utf-8")` 计算比较（同一归一）。
- `original_language: SubtitleLanguage | None = None`——候选的归一语言（`hit.candidate.language`，如 `ja`/`en`）；译后 `language` 是目标语言，比对页需要原文语言（`raw_language` 是来源声明的原始码，保留不变）。该字段同时供 §4.1 响应 `orig_language` 在没有它时使用 `raw_language` 兜底。

写入时机（`handle` 组结果时）：`hit = fetched.hit` 非 None 时写 `source`、`candidate_ref = hit.candidate.ref`、`original_language = hit.candidate.language`；`translated=true` 且 `has_written` 时写 `content_sha256`。未命中/跳过保持 None。多文件共用同一候选，结果只有一份。

`ref` 只含站内相对片段（如 `/movie4679/ssis-123--...`、`folder/name/lang`），不含凭据（cookie 不进 ref），不构成脱敏面变化；`get_task_record` 的导出 zip 会含 `task.json` 中的这些字段，可接受（无敏感值）。

### 3.2 原文快照文件

路径：`task_dir_for(log_dir, task_id) / "subtitle" / "orig.srt"`——`subtitle` 子目录，内容为原文正文（`validate_subtitle_bytes` 解码后的 UTF-8 文本）。
原文携带：`_Hit` 增加 `original: str` 字段——`_try_candidate` 在翻译前把 `subtitle.text` 存入，`_Hit(candidate=…, content=content, original=original, tier=tier)`（`content` 是最终写盘正文=译文；`original` 是原文）。
写入时机：`handle` 在 `_write_plans` 之后、确认 `has_written` 且 `hit.tier == "foreign"` 时写一次（候选级原文唯一，多文件共用一份）；`translated=false` 或全部文件写入失败时不写。写入方式：`rec = get_recorder()`（`None` 则跳过，不影响任务结果——不能用 `current()`，它在无任务上下文时返回无 `root` 的 `_LogOnly`）；目标目录内同目录临时文件 + `os.replace` 原子替换（与 `_write_target` 同模式）；任何写入异常只 `logger.warning("subtitle original snapshot failed", …)`，不改任务结果。

与既有清理/导出一致：`remove_task_dir` 删任务目录会一并删掉快照；`build_record_zip` 自动包含 `subtitle/orig.srt`；`manifest.json` 不改（快照不是 HTTP 捕获，不进 `http_captured`）。

## 4. 后端接口

### 4.1 读取/重建比对数据：`GET /api/tasks/{task_id}/subtitle-compare`

响应（新模型 `api/models/tasks.py::SubtitleCompareResponse`）：
```
{
  "task_id": int,
  "metadata_id": int,
  "source": str | None,
  "orig_language": str | None,        # 结果里的 original_language（无则 raw_language）
  "translated_language": str | None,  # 结果里的 language（目标语言 zh_cn/zh_tw）
  "translated": bool,
  "translated_path": str | None,      # 实际读取的 written 文件 path（译文字幕）
  "orig_source": "snapshot" | "ref_download" | "missing",
  "cues": [ {"index": str, "timecode": str, "orig": str, "translated": str} ]
}
```
行为：
- `task_id` 不存在 → 404「任务不存在」。
- 任务不是 `SUBTITLE_FETCH`、或 `result.translated` 不为 true、或无 `files[].status=="written"` → 422「该任务没有可比的翻译结果」。
- 读译文：按 `files` 顺序找 `status=="written"` 的条目，取**第一份能定位到现存文件**的译文文件。定位顺序（按序尝试，命中即止）：
  - (a) 记录的 `f.path` 存在 → 用它；
  - (b) 重算目标：按 `f.media_file_id` 取当前 `MediaFile`（`repo.get_media_file`）、`repo.get_library(media.library_id)`、`repo.get_metadata(payload.metadata_id)`，经**与 handler `_plan_file` 共享的 `resolve_subtitle_target(repo, hot, media, metadata, subtitle_source=Path(f.path), safe_dirs=…, parse_rules=…, placeholders=…)`** 重算当前目标——**`subtitle_source` 显式传 `Path(f.path)`**（其文件名/stem/扩展名就是本任务写入时的字幕源名，与整理阶段 `place_subtitles` 用的 `sub` 同源），不要用当前视频 stem 派生 `{raw_srt_name}`（整理移动后视频可能因 `{sub?}` 改名成 `ABC-123-C.mp4`，而字幕仍是 `ABC-123.srt`）；函数内部与 handler 同路径用 `resolve_subtitle_path`，`video_dest`/`video_dir`/`video_name` 取当前 `MediaFile.path`、`link_dir`/`link_name` 取 `media.link_path`（存在且磁盘文件存在时）——与整理后的现况一致；目标存在 → 用它。**重算抛 `Exception`（含 `ValueError` 模板越界、`OSError`、Jinja 沙箱 `SecurityError`/`TemplateError` 等模板渲染异常；不捕 `BaseException`/取消）时捕获、记 warning，转 (c)/(d)，不冒泡 500。** 当前行缺失处理：`repo.get_media_file(f.media_file_id)` 返回 `None`（媒体索引已删/刷新失效/删库级联）→ (b)/(c) 均不可用，直接转 (d) 404；`media` 在而 `repo.get_library(media.library_id)` 或 `repo.get_metadata(payload.metadata_id)` 为 `None`（删库/合并/删除条目后改挂）→ 跳过 (b)，仍走 (c) 按 `media.path` 扫描（`discover_subtitles` 只依赖 `media.path` 与扩展名；`library` 为 None 时扩展名取全局 `NamingConfig` 默认，`metadata` 为 None 不影响 (c)）；均记 warning、不 500。
  - (c) 内容匹配扫描：扩展名取**生效配置** `NamingConfig.subtitle_extensions`（`ConfigResolver` 解析，与整理期发现 `naming.subtitle_extensions` 同源；不是库行 `library.subtitle_extensions`；`Library` 行为 `None` 时取全局 `NamingConfig` 默认），用 `discover_subtitles(Path(media.path), extensions, file_info)` 扫当前视频目录（`link_path` 存在时其目录也扫），**只对 `.srt` 候选**（`suffix.lower() == ".srt"`）读盘归一（`validate_subtitle_bytes(..., is_zip=False).text`）算 sha256；单个候选读取/归一/解析失败（如非 SRT 的 `.ass`/`.sub` 会抛 `SubtitleValidationError`）**只记 warning 跳过该候选继续扫描**，不产生 422；命中 `content_sha256` 的即用（覆盖自定义模板改字幕名、视频改名/换目录、`{raw_name}` 等整理前占位符在整理后不可复现的情形）；结果无 `content_sha256` 时跳过本步。
  - (d) 都不命中 → 404「译文字幕文件不存在」。
  命中 (b)/(c) 时 `translated_path` 返回实际命中的路径。**对最终命中的译文文件**读盘字节经 `validate_subtitle_bytes(payload, is_zip=False).text` 解码（其 `SubtitleValidationError` 与 `parse_srt` 的 `SubtitleValidationError` 统一 → 422「译文字幕解析失败」；注意 (c) 扫描阶段的候选失败是跳过而非 422）；结果带 `content_sha256` 时比较 `text.encode("utf-8")` 的 sha256，不一致 → 409「译文字幕已被后续任务覆盖」。译文解析用 `parse_srt`（失败同上 422）。
- 得原文：
  1. 任务目录快照 `task_dir_for(log_dir, task_id)/subtitle/orig.srt` 存在且可解析（`parse_srt`）→ 读它，`orig_source="snapshot"`。快照存在但解析失败 → 视为快照不可用，继续第 2 步。
  2. 否则若 `candidate_ref` 与 `source` 存在且 `hot.subtitle.sources` 中 `id==source` 的配置 `enabled && allow_download`：
     - 先调用 `source.validate_ref(candidate_ref)`：基类 `SubtitleSource` 提供**默认实现** `validate_ref(self, ref: dict[str, str]) -> dict[str, str]`（返回原 ref，非抽象方法，测试假源无需改动）；两源覆盖为校验逻辑并返回校验后的 ref（现有 `_validated_ref` 的内容公开为 `validate_ref`），`download` 开头调用 `self.validate_ref(candidate.ref)`。校验失败抛 `SubtitleSourceError` → 422「候选定位无效」，**无任何出站请求**。
     - 检查冷却：`runtime.subtitle_source_state.is_cooling(source, cookie=config.cookie)` 为真 → 不可重下，按第 3 步 missing（无出站）。
     - 用 `build_subtitle_sources(runtime.web_client, [config])` 同路径构造源（与 handler 每任务一套源实例/限流器一致），构造 `SubtitleCandidate(source_id=source, language=SubtitleLanguage.OTHER, origin=SubtitleOrigin.NATIVE_FOREIGN, fmt="srt", ref=candidate_ref)` 调 `source.download(...)`；按 handler 相同规则重试 `RequestError`（1s/2s 两次），耗尽后 `runtime.subtitle_source_state.cooldown(source, config.cooldown_seconds, cookie=config.cookie)`；`SubtitleQuotaExceededError` → `cooldown(..., config.quota_cooldown_seconds, ...)`；`SubtitleValidationError` 不冷却。重下成功 → 解析（`parse_srt`，失败视为重下失败）→ `orig_source="ref_download"`（不写盘快照）。
     - 源不存在/未启用/冷却中 → 第 3 步。重下失败（上述异常）→ 502「原文字幕重新下载失败」（固定文案，不带原始异常或 URL；详细原因写服务端日志 `logger.warning`）。
  3. 都不可得 → `orig_source="missing"`，`cues=[]`、HTTP 200，前端显示「原文字幕已不可用（任务记录已清理且无法按 ref 重下）」。
- 同步 I/O：磁盘存在检查、读文件字节、读快照、`resolve_subtitle_target` 等同步 I/O 经 `@in_thread` / `asyncio.to_thread` 卸载出事件循环（与 `api/routes/files.py` 同约定）。
- 对齐：原文与译文 cue 序号序列必须一致（`index` 逐项相等），否则 422「原文字幕与译文字幕 cue 序号不一致」；逐 cue `{index, timecode, orig: 原文 cue.text, translated: 译文 cue.text}`；时间码取译文的（`apply_translated_chunk` 保证一致）。

### 4.2 影片详情入口的数据：按媒体文件反查最近成功翻译任务

新增独立路由 `GET /api/metadata/{metadata_id}/subtitle-compare`（不耦合 detail 响应）：
- metadata 不存在 → 404「影片不存在」。
- 取该 metadata 的全部 `MediaFile.id` 集合 `media_ids`。
- 新增 repo 方法（如 `list_subtitle_tasks_for_metadata(metadata_id)`）在 SQL 层过滤 `Task.type == SUBTITLE_FETCH`、`Task.status == DONE`、`json_extract(Task.payload, '$.metadata_id') == metadata_id` 且 `json_type(Task.payload, '$.metadata_id') == 'integer'`（同 `_active_exclusive_ids` 先例；不设 200 条窗口），按 `finished_at DESC, id DESC` 取全部；返回任务列表后在 Python 里按任务 `result.files[]` 处理。
- 每个 `media_file_id ∈ media_ids`：从倒序任务里找**第一条**其 `result.files[]` 含 `media_file_id` 且 `status == "written"` 的 DONE `SUBTITLE_FETCH` 任务（**无论 translated**，这是「最近一次写这个文件的字幕任务」）；若该任务 `result.translated == true`，则 `items` 加 `{ "media_file_id": int, "task_id": int }`；否则该文件无入口（被后续非翻译任务覆盖）。
- 返回 `{ "items": [{ "media_file_id": int, "task_id": int }] }`（无命中 `items: []`）。
- 前端：影片详情页「关联文件」卡片每行用 `f.id`（`MediaFileResponse.id`）在 `items` 里查找 `task_id`，命中显示「比对」按钮 → 类型化导航 `navigate({ to: "/tasks/$taskId", params: { taskId: String(task_id) }, search: { tab: "compare" } })`。

## 5. 实现取舍

- **反查过滤位置**：metadata 级用 SQL（`json_extract(payload,'$.metadata_id')`）收窄，files 级在 Python 过滤（结构简单、无需 JSON 数组 SQL）；按 `finished_at DESC, id DESC` 排序，NULL `finished_at`（终态任务必有，DONE 有值）排后按 `id DESC`。
- **比对数据在 API 层组装**：读盘（快照/译文字幕）、校验 `content_sha256`、调用源重下都在 API 层；handler 只负责写入 `candidate_ref`/`content_sha256`/`original_language` 与快照，不新增读取逻辑。
- **译文定位的语义**：整理阶段 `place_subtitles` 用整理前发现到的字幕源 `sub`（即写入时的 `<video_stem>.srt` 名称）渲染目标；API 重算必须传同一个 `subtitle_source`——取**匹配到的 written 条目 `f.path`** 的完整 `Path`（`apply_subtitle` 只用其 stem/suffix；不是 `files[0]`，它可能是 skipped/failed 且 `path` 为 None）；`{video_dir}`/`{video_name}`/`{link_dir}`/`{link_name}` 取整理后的当前值。`{raw_name}`/`{raw_dir}`/`{raw_relpath}`（视频源占位符）在整理后无法复现，由 (c) 内容匹配扫描兜底。
- **重下用的候选构造**：用 `SubtitleLanguage.OTHER` / `SubtitleOrigin.NATIVE_FOREIGN` 占位（仅模型必填，不参与下载 URL 构造），`ref` 与 `source` 原样取结果字段。
- **限流跨请求**：源实例与 `AsyncLimiter` 每请求新建（与 handler 每任务一套一致），因此源级 `rate_limit` 只在单请求内生效，跨请求限速依赖 `WebClient` 的 host 级漏桶（`docs/dev/crawlers.md`「限速与冷却」口径）。
- **重试/冷却共享**：把 handler 的 `_retry`（`_TRANSPORT_RETRY_DELAYS` + 仅兜 `RequestError`）提为 `handlers/subtitle_fetch.py` 模块级可复用函数（如 `retry_subtitle_transport(operation)`），handler 与 API 重下共用；失败冷却写回 `runtime.subtitle_source_state`（唯一会话实例，跨重建）。源实例/限流器每请求新造，与 handler 每任务新造一致。
- **缓存**：不做（实时读；快照读盘快，重下罕见）。
- **错误码**：`missing` 200 空；非法 ref 422；译文字幕解析失败 422；快照不可用 200 missing；重下失败 502（固定文案）；译文被覆盖 409；cue 不一致 422。

## 6. 前端

- **入口 1（任务详情）**：`TaskResultPanel` 新增 `taskId: number` prop（由 `tasks.$taskId.tsx` 传入 `id`），`SubtitleFetchSummary` 接收 `taskId`；在 `translated===true` 且存在 `written` 文件时显示「查看比对」按钮（`Button variant="light" size="xs"`），点击用类型化导航（`navigate({ to: "/tasks/$taskId", params: { taskId: String(id) }, search: { tab: "compare" } })`）到 `/tasks/{id}?tab=compare`。
- **任务详情页页签**：`taskDetailSearchSchema` 的 `tab` 扩为 `z.enum(["detail","logs","compare"]).catch("detail").default("detail")`（保留 `.default`，现有不带 `search` 的 `/tasks/$taskId` 链接保持可编译）；`Tabs.onChange` 归一改为 `value === "logs" || value === "compare" ? value : "detail"`；`Tabs.List` 增加 `compare` 页签（文案 `tasks:detailPage.tabCompare`）；`Tabs.Panel value="compare"` 渲染 `SubtitleComparePanel taskId={id}`。
- **入口 2（影片详情）**：`meta.$metadataId.tsx` 在需要时调用 `GET /api/metadata/{id}/subtitle-compare`（`useQuery`），用 `items` 建 `media_file_id -> task_id` map；关联文件卡片每个命中文件行显示「比对」小按钮（文案 `metadata:detail.compareSubtitle`）→ 类型化导航 `navigate({ to: "/tasks/$taskId", params: { taskId: String(task_id) }, search: { tab: "compare" } })`。
- **比对面板 `SubtitleComparePanel`**（新组件，props `taskId`）：`useQuery` → `GET /api/tasks/{id}/subtitle-compare`；渲染逐 cue 表格：序号、时间码、原文、译文（长文本换行/列内滚动）；顶部徽章显示 来源 / 原文语言（`orig_language`）/ 译文语言（`translated_language`）/ 译文路径 / `orig_source`（snapshot 或重下）；`orig_source="missing"` 显示提示；错误显示 `extractErrorMessage`。
- **i18n**：`tasks.json` 增 `result.subtitle.viewCompare`、`detailPage.tabCompare`、`compare.*`（标题、列名 序号/时间码/原文/译文、`missingOrig`、`downloadFailed`、`origSourceSnapshot`/`origSourceRefDownload` 等）；`metadata.json` 增 `detail.compareSubtitle`；zh-CN + en 对称；`i18n:ci` 通过。
- 类型安全：禁 `as`/`any`；生成 client 由 `just generate` 更新（新端点 + `SubtitleCompareResponse` / 元数据端点响应模型）。

## 7. 错误与边界

| 场景 | 行为 |
|---|---|
| task 不存在 | 404「任务不存在」 |
| metadata 不存在（元数据端点） | 404「影片不存在」 |
| 非 SUBTITLE_FETCH / translated=false / 无 written 文件 | 422「该任务没有可比的翻译结果」 |
| 记录的 `files[].path` 不存在但按当前 `MediaFile` 与记录字幕源名重算出的目标存在（整理移动后，含默认模板 `{sub?}` 视频改名） | 200，按重算路径读译文并校验 sha256 |
| 重算目标也不存在但当前视频/链接目录有内容 sha256 匹配 `content_sha256` 的字幕（只扫 `.srt`） | 200，按扫描命中路径读译文；同目录 `.ass`/`.sub` 等非 SRT 或解析失败候选只跳过不报 422 |
| 重算抛 `Exception`（路径越界 `ValueError`/`OSError`/Jinja `SecurityError` 等模板异常） | 记 warning 转 (c)/(d)，不 500 |
| `MediaFile` 行缺失（删索引/刷新失效/删库级联） | (b)/(c) 不可用，转 (d) 404，不 500 |
| `MediaFile` 在而 `Library` 或 `Metadata` 行缺失（删库/合并/删除条目） | 跳过 (b)，仍走 (c) 按 `media.path` 扫描（扩展名回退全局默认），不 500 |
| 整理前视频源占位符（`{raw_name}`/`{raw_dir}`/`{raw_relpath}`）在整理后不可复现 | 边界：由 (c) 内容匹配兜底；仍无匹配则 404 |
| 所有 written 文件都定位不到（记录路径与重算目标都不存在） | 404「译文字幕文件不存在」 |
| metadata 合并/重刮改挂 `MediaFile.metadata_id` 后找旧任务 | 边界：影片详情入口按 payload `metadata_id` 过滤，不显示旧 metadata 的任务；任务详情入口仍可用（见 §4.2） |
| 译文字幕磁盘内容 sha256 与 `content_sha256` 不一致 | 409「译文字幕已被后续任务覆盖」 |
| 译文字幕 SRT 解析失败 | 422「译文字幕解析失败」 |
| 快照存在且可解析 | 200，`orig_source=snapshot` |
| 快照缺失或解析失败，ref+source 可用且源未冷却，重下成功 | 200，`orig_source=ref_download`，不写盘 |
| 快照缺失或解析失败，ref 非法 | 422「候选定位无效」（无出站请求） |
| 快照缺失或解析失败，ref 不可用 / 源未启用 / 源冷却中 | 200，`orig_source=missing`，`cues=[]` |
| 重下失败（`RequestError` 重试耗尽 / `SubtitleQuotaExceededError` / `SubtitleValidationError` / 下载后解析失败） | 502「原文字幕重新下载失败」；配额/传输失败写回 `runtime.subtitle_source_state` 冷却；详细原因写服务端日志 |
| 原文与译文 cue 序号不一致 | 422「原文字幕与译文字幕 cue 序号不一致」 |
| 任务记录删除（remove_task_dir） | 快照随之删除，之后按 ref 重下（用户接受） |

## 8. 测试

- 后端单测：
  - `SubtitleFetchResult` 新字段：命中时写 `candidate_ref`/`original_language`；`translated=true` 且有 written 时写 `content_sha256`（= 写入内容镜像的 sha256）；未命中/跳过不写。
  - 快照：翻译成功且有 written 时写出 `subtitle/orig.srt` 且内容 == 原文（≠ 译文）；全部文件写入失败不写；`translated=false` 不写；无 recorder 不写且任务结果不变；写盘失败只 warning。
  - `GET /api/tasks/{id}/subtitle-compare`：快照 200 / 无快照 ref_download 200 / 无快照且无 ref → 200 missing / task 404 / 非翻译 422 / 译文不存在 404 / 译文被覆盖 409 / 译文解析失败 422 / 快照损坏回退重下 / 非法 ref 422 且无出站 / 源冷却 200 missing 无出站 / 重下失败 502 且日志有原因 / cue 不一致 422 / 502 文案不含原始异常。
  - `GET /api/metadata/{id}/subtitle-compare`：按 `media_file_id` 命中最近一条 written 任务（translated）、最近一条 written 为 translated=false 时不给入口、无命中 `items: []`、metadata 不存在 404、>200 条其它任务仍能查到早期任务。
  - 「补字幕 → 整理移动（MOVE）视频与字幕 → 比对端点仍 200 且 cue 正确」：覆盖默认模板（含 `{sub?}` 视频改名为 `*-C.mp4`、字幕仍 `*.srt` 的重算命中）、链接目录模式（link_template）、自定义 `subtitle_template`（走 (c) 内容匹配兜底，同目录并存 `.ass`/`.sub` 仍命中 `.srt`）各一；`files[].path` 过期、重算或扫描命中。
  - 重算抛 `ValueError`（`link_path` 在 `safe_dirs` 外）时不是 500，转 (c)/(d)。
  - Jinja 沙箱模板抛 `SecurityError` 时不是 500，转 (c)/(d)。
  - `MediaFile` 行缺失 → 404；`Library`/`Metadata` 行缺失（合并/删除后改挂）时跳过 (b)、仍按 (c) 命中或 404，不 500。
  - `json_extract` 过滤对布尔/实数/字符串 `metadata_id` 不匹配。
  - `just generate` 漂移（`_check-openapi`）。
- 前端：`pnpm check`（tsc/oxlint/oxfmt/i18n:ci）。
- 文档：`docs/dev/task-system.md`（结果字段/任务目录快照）、`docs/dev/api.md`（两新端点）、`docs/dev/observability.md`（任务目录新增 `subtitle/orig.srt`）、`docs/user/scraping.md`（比对入口说明，并把「原轴文件不保存」改写为「媒体目录不保存原轴；任务记录目录保留原文快照，可供比对或按候选重下」，同步任务记录导出说明）。

## 9. 修订设计衔接（覆盖旧设计条款）

本设计是对 `2026-12-22-subtitle-center-design.md`（rev4，已 PASS）的**增量覆盖**：**旧设计文件保持不变**（其 PASS 依赖哈希不失效），以本设计为限定扩展；实施时按此列表对照，不改旧设计文本、不重跑旧设计审核。

| 旧设计位置 | 旧表述 | 本设计覆盖 |
|---|---|---|
| 头部已定决策（第 5 行） | 「AI 译文只落译文不落原轴」 | 媒体目录仍不落原轴；任务记录目录存原文快照（§3.2） |
| §1 非目标（第 65 行） | 「原轴文件落盘（AI 译文只落译文 `.srt`，原轴不落盘）」 | 同上的限定扩展 |
| §3.3 结果字段表 | 结果字段与赋值表 | 新增 `candidate_ref`/`content_sha256`/`original_language`（§3.1） |
| §5.2（第 285 行） | 「不落盘原轴文件」 | 媒体目录不落盘；任务记录目录快照（§3.2） |
| §6 入口与 API | 入口只有详情页「补字幕」+ 批量 | 新增任务详情比对入口与影片详情「比对」入口、两新端点（§4、§6） |
| §8 测试 | 既有测试矩阵 | 新增 §8 的比对测试 |
| §9 文档 | 既有文档清单 | 新增 `api.md`/`observability.md`/`task-system.md`/`scraping.md` 条目 |

## 10. 迁移

无数据库 schema 迁移（`candidate_ref`/`content_sha256`/`original_language` 是 `tasks.result` JSON 内新字段；旧任务无 `candidate_ref` 时重下不可用 → `orig_source="missing"`，无 `content_sha256` 时跳过覆盖校验；任务记录目录文件是运行时产物）。`just generate` 更新 OpenAPI/TS。
