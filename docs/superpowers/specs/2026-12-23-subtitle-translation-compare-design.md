# 字幕翻译结果页面比对（原文 vs 译文）设计

> 日期: 2026-12-23（rev1， brainstorming 定案） · 状态: 待审核
> 依 [字幕中心设计](2026-12-22-subtitle-center-design.md)（§5.2「不落盘原轴」、§7、§9）扩展。
> 用户定案：只针对 **LLM 翻译结果**（外语原轴 → 中文译文）做逐 cue 比对；入口 **任务详情 + 影片详情两处**；**不落盘原轴**，但**翻译成功时把原文存进任务记录目录**；任务结果存候选 `ref`；比对形态为**逐 cue 表**；任务记录删除后快照丢失，回退按 `ref` 重下。

## 1. 目标与非目标

目标：
1. 在任务详情（成功的、`translated=true` 的 `subtitle_fetch` 任务）与影片详情（已翻译落盘的字幕）上，提供「查看比对」入口。
2. 比对页逐 cue 展示：序号、时间码、原文（外语原轴）、译文（中文），用于判断翻译质量。
3. 原文优先取任务记录目录里的快照；快照不存在时按任务结果里保存的候选 `ref` 重新下载。

非目标：
- 原生中文 / 站点机翻结果的比对（用户只关心 LLM 翻译结果）；`translated=false` 的任务没有比对入口。
- 同目录原轴 sidecar 文件（设计 §1 既有的「原轴不落盘」决定保持不变：媒体目录不写任何额外文件）。
- 比对编辑、人工改译回写。
- 多份候选/多次翻译结果并排对比（每次任务各看各的）。

## 2. 现状事实（设计依据，已对照源码）

- 任务结果：`handlers/models.py::SubtitleFetchResult` 有 `metadata_id/source/language/origin/translated/raw_language/files/skipped`，**无候选 `ref`**；`files[]` 每项 `media_file_id/status/reason/path`。
- `SubtitleCandidate.ref` 是该源内部定位符（`crawlers/subtitle/models.py::SubtitleCandidate`；AVSubtitles `{movie, lang, subid}`、SubtitleCat `{folder, name, lang}`），`SubtitleSource.download(candidate)` 用同一 source 解释它。`build_subtitle_sources(web_client, configs)` 可按 `source_id` 构造对应源实例（`handlers/subtitle_fetch.py::_SOURCE_CLASSES`）。
- 任务结果持久化在 `Task.result` JSON 列（`db/models.py::Task`）；`TaskResponse.result` 由 `api/models/tasks.py::TaskResultPayload` 判别联合校验（含 `SubtitleFetchResult`）；列表项不带 result。
- 任务记录目录：`observability/recorder.py::task_dir_for(log_dir, task_id)` = `log_dir/tasks/task-<id>/`，`Recorder.begin` 在此写 `task.log`、`task.json`、`config.hot.json`（脱敏，必要时 `.secrets.hot.json`）、启动期写 `summary.json`、结束时 `manifest.json` 与可选 `http/`；`build_record_zip(log_dir, task_id)` 把整个目录打包；`api/support/task_batch.py::cleanup_task_artifacts` 删除任务时 `remove_task_dir` 整目录删除。
- 记录目录的读取方：`api/routes/tasks.py::{get_task_log, get_task_record, verify_task}`（`get_task_log` 用 `config.cold.log_dir` 与 `read_task_log`）；`observability/task_log.py::read_task_log` 是已有「读任务目录文件」的先例。
- handler 运行上下文：`observability/recorder.py::current()/get_recorder()` 提供当前任务 Recorder（handler 里 `scrape.py`/`actor_scrape.py` 已用 `current()`）；`Recorder.root` 是当前任务目录。
- 前端：任务结果面板 `web/src/components/task/task-result-panel.tsx::resultBranch` 的 `case "subtitle_fetch"` → `SubtitleFetchSummary`；任务详情页 `web/src/routes/tasks.$taskId.tsx` 渲染 `<TaskResultPanel result={result} headline={detail?.error} failed={...} />`；影片详情页 `web/src/routes/meta.$metadataId.tsx` 渲染「关联文件」卡片（`data.files.map`，只显示 path/阶段徽章/状态/跳库按钮），数据来自 `GET /api/metadata/{id}`（`MetadataDetailResponse.files: list[MediaFileResponse]`，`api/models/metadata.py::to_media_file_response`）。
- 任务查询：`db/repos/tasks.py::list_tasks(statuses, task_types, limit, offset, sort_by, order, roots_only)`；结果 JSON 在全表的 JSON 列 `Task.result` 上；repo 已有 `func.json_extract(col(Task.payload), path)` 先例（`_exclusive_value`，`db/repos/tasks.py:70`）。
- 前端路由/类型：TanStack Router 文件路由（`web/src/routes/*.tsx`）；生成 client 由 `just generate` 从 OpenAPI 生成（`web/src/client/*.gen.ts`）；i18n `web/src/i18n/locales/{zh-CN,en}/{tasks,metadata,common}.json`，`i18n:ci` 严格校验。

## 3. 数值与数据契约

### 3.1 任务结果新增候选定位（`SubtitleFetchResult`）

新增一个可选字段（默认 None，旧任务行反序列化不受影响）：
- `candidate_ref: dict[str, str] | None = None`——命中候选的 `SubtitleCandidate.ref` 原样存下（只作不透明 dict 持久化，不对外解释；前端不展示、不使用它构造 URL）。

该 `ref` 的拥有者就是现有的 `SubtitleFetchResult.source`（已表示「命中的来源 id」），不新增第二份来源字段。

写入时机：`SubtitleFetchHandler.handle` 在选定命中 `_Hit`（`fetched.hit` 非 None）时把 `hit.candidate.ref` 写进结果；未命中/跳过时保持 None。多文件共用同一候选，结果只有一份 `candidate_ref`。

注意：`ref` 已在 `SubtitleFetchResult` 的 JSON 中会进入 `tasks.result` 与任务记录 `task.json`（后续 `get_task_record` 的导出 zip 也会含它）。ref 只含站内相对片段（如 `/movie4679/ssis-123--...`、`folder/name/lang`），不含凭据（cookie 不进 ref），不构成脱敏面变化。

### 3.2 原文快照文件

路径：`task_dir_for(log_dir, task_id) / "subtitle" / "orig.srt"`——`subtitle` 子目录，文件 UTF-8 原文正文（`validate_subtitle_bytes` 解码后的文本）。
写入时机：仅当本次任务走了 **LLM 翻译**（`hit.tier == "foreign"`，即 `translated=true`）且至少一个文件 `written` 时写一次（候选级原文内容唯一，多文件共用一份）；`translated=false` 的任务不写该文件。由 handler 经 `current()`/`get_recorder()` 拿到当前任务目录写入；无 recorder（精简构造/测试）时不写（不影响任务结果）。

与既有清理/导出一致：`remove_task_dir` 删任务目录会一并删掉快照；`build_record_zip` 自动包含 `subtitle/orig.srt`；`manifest.json` 不改（快照不是 HTTP 捕获，不进 `http_captured`）。

## 4. 后端接口

### 4.1 读取/重建比对数据：`GET /api/tasks/{task_id}/subtitle-compare`

响应（新模型 `api/models/tasks.py::SubtitleCompareResponse`）：
```
{
  "task_id": int,
  "metadata_id": int,
  "source": str | None,
  "orig_language": str | None,      # 结果里的 raw_language
  "translated": bool,
  "translated_path": str | None,     # 首个 written 文件的 path（译文字幕）
  "orig_source": "snapshot" | "ref_download" | "missing",
  "cues": [ {"index": str, "timecode": str, "orig": str, "translated": str} ]
}
```
行为：
- `task_id` 不存在 → 404「任务不存在」。
- 任务不是 `SUBTITLE_FETCH`、或 `result.translated` 不为 true → 422「该任务没有可比的翻译结果」（也覆盖 `translated=true` 但无 `files[].status=="written"`）。
- 读译文：取首个 `status=="written"` 的 `files[].path`；该文件不存在 → 404「译文字幕文件不存在」。
- 得原文：
  1. 任务目录快照 `task_dir_for(log_dir, task_id)/subtitle/orig.srt` 存在 → 读它，`orig_source="snapshot"`。
  2. 否则若 `candidate_ref` 与 `source` 存在：按 `hot.subtitle.sources` 里 `id==source`（且 `enabled && allow_download`）的配置构造该源（与 `build_subtitle_sources` 同一路径），构造 `SubtitleCandidate(source_id=source, language=SubtitleLanguage.OTHER, origin=SubtitleOrigin.NATIVE_FOREIGN, fmt="srt", ref=candidate_ref)` 后调 `source.download(...)`（`language`/`origin` 仅模型必填占位，不参与下载 URL 构造）；成功则 `orig_source="ref_download"`（不写盘快照）。源不存在/未启用 → 无法重下，按 missing 处理（见下）。重下失败（`SubtitleSourceError`/`RequestError`/`SubtitleValidationError`）→ 502「原文字幕重新下载失败: <原因>」；`RequestError` 走与 handler 相同的退避重试（1s/2s）并在耗尽后冷却源，配额错误也冷却源；校验错误不冷却。
  3. 两者都不可得 → `orig_source="missing"`，`cues=[]`、HTTP 200，前端显示「原文字幕已不可用（任务记录已清理且无法按 ref 重下）」。
- 解析：译文与原文都用 `crawlers/subtitle/srt.py::parse_srt`；按 cue 序号对齐（`index` 序列必须一致，否则 422「原文字幕与译文字幕 cue 序号不一致」）；逐 cue `{index, timecode, orig: 原文 cue.text, translated: 译文 cue.text}`；时间码取译文的（`apply_translated_chunk` 保证一致）。
- 守卫：`candidate_ref` 是自由 dict，重下前用目标源构造候选并走 `source.download` 的 `_validated_ref` 校验（SubtitleCat/AVSubtitles 各自拒绝非法 ref）；不合法 → 422「候选定位无效」。

### 4.2 影片详情入口的数据：按路径反查最近成功翻译任务

新增独立路由 `GET /api/metadata/{metadata_id}/subtitle-compare`（不耦合 detail 响应）：
- 取该 metadata 的全部 `media_files[].path`；在 `tasks` 表 `type=SUBTITLE_FETCH`、`status=DONE` 的任务中（按 `finished_at`/`id` 倒序，取最近 N=200 条为界），用 Python 过滤 `result.translated == true` 且 `result.files[].status == "written"` 且 `files[].path` 命中这些路径之一的任务；每个命中路径取最近一条任务。
- 返回 `{ "items": [{ "path": str, "task_id": int }] }`（没有可比对路径时 `items: []`）；同一任务覆盖多个文件路径时每个路径各出一条。
- 影片详情页的入口按钮：关联文件卡片中每个文件行，若 `path` 在该 map 内，显示「比对」小按钮，点击导航到 `/tasks/{task_id}?tab=compare`。

## 5. 实现取舍

- **按路径反查任务**：不在 SQL 里做 JSON 数组查询，取最近 200 条 `status=DONE` 的 `SUBTITLE_FETCH` 任务（`finished_at` 倒序）在 Python 过滤（`result.translated`、`files[].status=="written"`、`files[].path` 命中）；任务量小，代价可接受。
- **比对数据在 API 层组装**：读盘（快照/译文字幕）与调用源重下都在 API 层；handler 只负责写入 `candidate_ref` 与快照，不新增读取逻辑。
- **重下用的候选构造**：用 `SubtitleLanguage.OTHER` / `SubtitleOrigin.NATIVE_FOREIGN` 占位（仅模型必填，不参与下载 URL 构造），`ref` 与 `source` 原样取结果字段。
- **缓存**：不做（实时读；快照读盘快，重下罕见）。
- **错误码**：`missing` 200 空；重下失败 502；校验不一致 422；非法 ref 422。

## 6. 前端

- **入口 1（任务详情）**：`SubtitleFetchSummary` 在 `translated===true` 且存在 `written` 文件时显示「查看比对」按钮（`Button variant="light" size="xs"`），点击导航到 `/tasks/$taskId?tab=compare`；`tasks.$taskId.tsx` 的 `taskDetailSearchSchema` 的 `tab` 枚举由 `detail|logs` 扩为 `detail|logs|compare`，`compare` tab 渲染 `SubtitleComparePanel`。
- **入口 2（影片详情）**：按 §4.2 的 `items` 路径 map，关联文件卡片每个命中文件行显示「比对」小按钮 → 导航 `/tasks/{task_id}?tab=compare`。
- **比对面板 `SubtitleComparePanel`**（新组件，props `taskId`）：`useQuery` → `GET /api/tasks/{id}/subtitle-compare`；渲染逐 cue 表格：序号、时间码、原文、译文（各列可滚动/长文本换行）；顶部徽章显示来源/语言/译文路径；`orig_source="missing"` 显示提示；错误显示 `extractErrorMessage`。
- **i18n**：`tasks.json` 增 `result.subtitle.viewCompare`（查看比对）、`compare.*`（标题、列名 序号/时间码/原文/译文、`missingOrig`、`downloadFailed` 等）zh-CN + en 对称；`i18n:ci` 通过。
- 类型安全：禁 `as`/`any`；生成 client 由 `just generate` 更新（新端点 + `SubtitleCompareResponse`）。

## 7. 错误与边界

| 场景 | 行为 |
|---|---|
| task 不存在 | 404 |
| 非 SUBTITLE_FETCH / translated=false / 无 written 文件 | 422「该任务没有可比的翻译结果」 |
| 译文字幕文件不在盘上 | 404「译文字幕文件不存在」 |
| 快照存在 | 200，`orig_source=snapshot` |
| 快照缺失，ref+source 可用，重下成功 | 200，`orig_source=ref_download`，不写盘 |
| 快照缺失，ref 不可用/源未启用 | 200，`orig_source=missing`，`cues=[]` |
| 快照缺失，重下失败 | 502 明确原因（含 `RequestError`/`SubtitleValidationError`/`SubtitleSourceError` 文案）；配额/传输失败按既有 handler 语义冷却源 |
| ref 非法 | 422「候选定位无效」 |
| 原文与译文 cue 序号不一致 | 422 |
| 任务记录删除（remove_task_dir） | 快照随之删除，之后按 ref 重下（用户接受） |

## 8. 测试

- 后端单测：`SubtitleFetchResult.candidate_ref` 写入（命中时写、跳过/未命中不写）；快照文件写出（翻译成功且有 written 时、非翻译任务不写、无 recorder 不写）；`GET /api/tasks/{id}/subtitle-compare` 表测试（快照 200、ref_download 200、missing 200、404/422/502、cue 不一致 422、非法 ref 422）；`GET /api/metadata/{id}/subtitle-compare`（命中最近一条、无命中 None）；`just generate` 漂移。
- 前端：`pnpm check`（tsc/oxlint/oxfmt/i18n:ci）；`SubtitleComparePanel` 无单测体系则以 `pnpm check` 为门。
- 文档：`docs/dev/task-system.md`（结果字段/任务目录快照）、`docs/dev/api.md`（两新端点）、`docs/dev/observability.md`（任务目录新增 `subtitle/orig.srt`）、`docs/user/scraping.md`（比对入口说明）、`docs/dev/decisions.md` 若需（设计 §1 的「原轴不落盘」在此处为任务记录目录快照，需在该设计修订说明而非用户决策）。

## 9. 修订设计衔接

- 本设计是对 `2026-12-22-subtitle-center-design.md` §5.2「不落盘原轴文件」的**限定扩展**：媒体目录仍不落盘原轴；任务记录目录存一份原文快照（随任务记录删除，可回退重下）。需在实现时同步修订该设计 §5.2 的一句话 + §3.3/§6 结果/入口说明（或在新设计里明确引用覆盖）。
- 实现计划由 writing-plans 另起。

## 10. 迁移

无数据库 schema 迁移（`candidate_ref` 是 `tasks.result` JSON 内新字段；旧任务无它时重下不可用 → `orig_source="missing"` 已覆盖；任务记录目录文件是运行时产物）。`just generate` 更新 OpenAPI/TS。
