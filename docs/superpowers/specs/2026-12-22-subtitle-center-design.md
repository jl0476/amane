# 字幕中心（在线字幕源 + AI 翻译原轴）设计

> 日期: 2026-12-22 · 状态: 待审核
> 来源: MDC-NG v1.44.2 对照（`.research/mdc/v1433` 与 `.research/mdc/v1442/README.md`）；在线字幕源实测 `.research/mdc/v1442/subtitle-source-research.md`。
> 已定决策：两个在线源（AVSubtitles + SubtitleCat）+ AI 翻译外语原轴；不做视频内嵌字幕提取；zh 不区分简繁照原样；应用后只刷新标记不联动改名；入口=详情页单条 + 媒体表批量；AI 译文只落译文不落原轴。

## 1. 目标

1. 按影片番号从在线字幕源查找并下载字幕（AVSubtitles 首选、SubtitleCat 兜底）。
2. 无中文时，把日/英原轴字幕交给已配置的 OpenAI 兼容接口翻译成中文再落盘。
3. 支持详情页单条「补字幕」与媒体表勾选批量补字幕。
4. 落盘后刷新 `MediaFile.has_external_subtitle` 标记，后续 `{sub?}` 后缀 / NFO 标签 / 水印按库配置自然生效。

非目标：
- 视频内嵌字幕轨提取（不做）；
- 迅雷云字幕源（不接）；本地字幕库索引源与自建 GitHub 仓库（本次不做，后续可扩展）；
- 简繁检测与转换（AVSubtitles 的 `zh` 原样落盘，不检测不转换）；
- 自动改名 / 重写 NFO（只刷新标记）；
- 原轴文件落盘（AI 译文只落译文 `.srt`，原轴不落盘）。

## 2. 现状事实（设计依据）

- 字幕检测：`library/rules.py::DEFAULT_SUBTITLE_EXTENSIONS = (".srt",".ass",".ssa",".vtt",".sub")`；同目录探测 `has_companion_subtitle`；`handlers/_common.py::refresh_external_subtitle(repo, media, library)` 按当前目录重算 `MediaFile.has_external_subtitle` 并写回。
- 字幕整理落盘：`organize/subtitles.py::discover_subtitles` / `place_subtitles`（按番号 + CD 配对、按 MoveMode 落盘）；命名由 `organize/path_templates.py::resolve_subtitle_path` 渲染（`{ext}` / `{raw_srt_name}` 来自字幕源文件；默认模板为 `{link_dir}/{raw_srt_name}.{ext}`）。
- 库级配置：`Library.subtitle_extensions`（JSON，默认 `DEFAULT_SUBTITLE_EXTENSIONS`）；`NamingConfig.subtitle_template`（库级 `subtitle_template` 可覆盖）；`AdditionalTagsConfig.has_subtitle`（默认 false，文案「中文字幕」）→ NFO `<tag>`。
- LLM：`LLMConfig`（`enabled` / `translate_fields`（默认 `[TITLE, PLOT]`）/ `api_key` / `base_url` / `api_type` / `model` / `rate_limit` / `system_prompt` / `field_prompts`）；`llm/translator.py::LLMTranslator.translate(text, target, field, use_cache=True)`，其中 `field` 只用于选 `_FIELD_HINT[field]` 提示词；`MetadataField` 枚举无字幕字段；`build_translator(...)` 在未启用或无 key 时返回 `None`。
- `Language` 枚举：`ZH_CN` / `ZH_TW` / `JP` / `EN`。
- 批量提交模式：`api/models/tasks.py::TaskSubmission` 判别联合（按 `type` 区分）；`api/routes/metadata.py::batch_scrape_metadata` 模式（`unique_ids` → `get_metadata_by_ids` → `repo.create_tasks` → 返回 `submitted/missing/skipped/task_ids`；上限 1000）。
- 任务系统：`handlers/protocol.py::TaskHandler` / `TaskResult` / `FollowupTask`；`app/runtime.py::build_handlers` 注册；`TaskType` 枚举；`_EXCLUSIVE_FIELDS` 活跃去重（payload 整数/字符串键）。
- `plugins/models.py::SourceCapability`（FILM_METADATA/ACTOR_PROFILE/ACTOR_IMAGE/PLAYBACK/POSTER_SOURCE）与 `ExtensionKind` 无字幕源能力。
- 字幕源调研实测（`.research/mdc/v1442/subtitle-source-research.md`）：AVSubtitles（`/search_results.php?search=<番号>` → `/movie<id>/<slug>` → `/movie<id>/<slug>/subtitles/<lang>/<subid>` → 隐藏字段 `subid`+`revid` → `/download_page.php?subid=&revid=` → `/download_sub.php?subid=&revid=` 返回 zip 内含 `.srt`；匿名每日 5 次、带 `PHPSESSID` Cookie 实测 9 次连续下载全部成功解除限额；必须先详情页→下载页→下载文件同会话；偶发 TLS 断连需重试）；SubtitleCat（`/index.php?search=<番号>` → `/subs/<folder>/<file>.html` → `/subs/<folder>/<name>-<lang>.srt`；原轴 `-orig.srt`；匿名可用；突发限流断连需冷却；不区分机翻质量标识在搜索 `(translated from …)`）。

## 3. 数据模型与配置

### 3.1 新配置节 `subtitle`（HotSettings 新增）

```python
class SubtitleSourceConfig(BaseModel):
    id: str                 # 稳定标识, 如 "avsubtitles" / "subtitlecat"
    kind: Literal["avsubtitles", "subtitlecat"]
    name: str               # 显示名
    enabled: bool = False   # 默认关
    use_proxy: bool = True
    cookie: str | None = None        # 仅 avsubtitles: 可选 PHPSESSID, 保存后不回显
    allow_machine_translated: bool = False  # 仅 subtitlecat

class SubtitleConfig(BaseModel):
    sources: list[SubtitleSourceConfig] = default([avsubtitles, subtitlecat])
    translate_foreign_subtitles: bool = False   # 开启后用 LLM 翻译日/英原轴
    language_preference: Language = Language.ZH_CN   # 目标语言 (ZH_CN/ZH_TW)
    multi_match_policy: Literal["best_only", "keep_all"] = "best_only"
    existing_policy: Literal["skip", "overwrite"] = "skip"
```

- `cookie` 与 `api_key` 同类：保存后接口不回显（响应脱敏为 `null` 或掩码），只在服务端使用；不写入日志与任务记录（redact）。
- `HotSettings` 新增 `subtitle: SubtitleConfig`（`extra=forbid` 需加字段）；`just generate` 重生成 TS client。

### 3.2 新能力枚举

- `plugins/models.py::SourceCapability` 新增 `SUBTITLE_SOURCE = "subtitle_source"`（字幕源是来源家族的新能力）。
- 本次只做**内置字幕源**（`crawlers/subtitle/`），插件来源声明能力留待后续里程碑（设计预留 `kind` 与 `enabled`）。

### 3.3 任务与结果模型（`handlers/models.py`）

```python
class SubtitleFetchPayload(BaseModel):
    metadata_id: int
    existing_policy: Literal["skip", "overwrite"] = "skip"
    translate_foreign: bool = False     # 是否允许对日/英原轴调用 LLM 翻译

class SubtitleFetchResult(BaseModel):
    type: Literal[TaskType.SUBTITLE_FETCH] = TaskType.SUBTITLE_FETCH
    metadata_id: int
    source: str | None = None           # 命中的来源 id
    language: Language | None = None     # 落盘字幕语言（zh_cn / zh_tw / ja / en）
    origin: Literal["native_chinese", "native_foreign", "translated", "machine"] | None = None
    written: bool = False                # 是否实际落盘
    skipped: Literal["existing", "not_found", "no_candidate", "disabled"] | None = None
    translated: bool = False             # 是否经 LLM 翻译
    errors: list[str] = []
```

- `TaskType` 新增 `SUBTITLE_FETCH = "subtitle_fetch"`；`_EXCLUSIVE_FIELDS[SUBTITLE_FETCH] = "metadata_id"`（int 键，同条目活跃期复用）。

## 4. 字幕源接口

```python
@dataclass(frozen=True)
class SubtitleCandidate:
    source_id: str
    language: str            # "zh" | "zh-cn" | "zh-tw" | "ja" | "en" | ...
    origin: SubtitleOrigin   # NATIVE_CHINESE | NATIVE_FOREIGN | MACHINE
    subid: str               # 来源内部标识 (下载所需)
    revid: str | None = None
    fmt: str = "srt"
    score: float | None = None
    title: str = ""

@dataclass(frozen=True)
class SubtitleFile:
    name: str                # 原始文件名 (zip 内名)
    data: bytes              # 原始字节 (srt/ass)
    encoding: str

class SubtitleSource(ABC):
    def __init__(self, config: SubtitleSourceConfig, client: WebClient): ...
    @abstractmethod
    async def search(self, number: str, content_type: ContentType) -> list[SubtitleCandidate]: ...
    @abstractmethod
    async def download(self, candidate: SubtitleCandidate) -> SubtitleFile: ...
```

### 4.1 AVSubtitles 源（`crawlers/subtitle/avsubtitles.py`）

- `search(number)`：`GET /search_results.php?search=<番号>` → 解析 movie 链接 → `GET /movie<id>/<slug>` → 解析 `/subtitles/<lang>/<subid>` 列表 → 返回候选（`language`：`zh`/`ja`/`en`/…，`origin`：`zh`→NATIVE_CHINESE、`ja`/`en`→NATIVE_FOREIGN；`subid` 从链接取）。
- `download(candidate)`：先取字幕详情页 `/movie<id>/<slug>/subtitles/<lang>/<subid>` 拿隐藏字段 `subid` + `revid` → `GET /download_page.php?subid=&revid=` → `GET /download_sub.php?subid=&revid=`（带 Referer，同会话）→ zip 解压取 `.srt`。
- 查询形态：番号必须带连字符（`SSIS-123`）；`FC2-PPV-<id>` 不识别（需 `FC2-<id>`/裸 id）——按其规则处理。
- 限流：匿名每日 5 次；`cookie` 存在时带 `Cookie: PHPSESSID=...`（实测可解除）；收到限额页（含 `Due to abuse, a download limit`）→ 返回明确错误并冷却到次日/提示。
- 传输：偶发 TLS `unexpected eof` → 重试（退避 2 次）。

### 4.2 SubtitleCat 源（`crawlers/subtitle/subtitlecat.py`）

- `search(number)`：`GET /index.php?search=<番号>` → 解析 `/subs/<folder>/<file>.html` 条目 → 解析语言文件链接（`<name>-<lang>.srt`、原轴 `-orig.srt`）→ 返回候选（按 `allow_machine_translated` 过滤机翻）。
- `download`：直接 `GET /subs/<folder>/<name>-<lang>.srt`。
- 限流：突发 TLS 断连 → 冷却重试（退避）；不做每请求并发。

### 4.3 校验（下载后）

`crawlers/subtitle/validator.py`：
- 内容非空、能解码（encoding 探测：utf-8 / utf-8-sig / gb18030 / shift_jis 等）→ 统一转 UTF-8；
- 非 HTML 错误页（`<html` 开头即拒）；
- 可选时长/番号校验（本次只做「非空 + 可解码 + 非 HTML」）。

## 5. 选择与回退链

`SUBTITLE_FETCH` handler 流程：

1. 取 `metadata`（按 `metadata_id`）与关联 `MediaFile` 列表（至少一个本地文件路径用于取同目录）。
2. 检查 `existing_policy`：若目标目录已有字幕且 `skip` → `skipped="existing"` 结束；`overwrite` 则继续。
3. 按 `subtitle.sources` 顺序遍历已启用源：
   - `search(number)` 得候选 → 分类：`NATIVE_CHINESE`（`zh`/`zh-cn`/`zh-tw`）、`NATIVE_FOREIGN`（`ja`/`en`）、`MACHINE`。
   - `multi_match_policy=best_only`：任一源命中并通过校验即停；`keep_all`：同源保留多份有效匹配。
   - 先找 `NATIVE_CHINESE`；命中即下载并落盘（不翻译）。
   - 若未命中中文：
     - `translate_foreign_subtitles && translate_foreign && LLM 可用` → 取 `NATIVE_FOREIGN`（按 `ja` 优先、`en` 次之）→ 下载 → `LLMTranslator` 翻译 → 落盘译文（`origin="translated"`）。
     - 否则若 `subtitlecat.allow_machine_translated` → 取 `MACHINE` → 落盘（`origin="machine"`）。
4. 落盘：写到视频同目录（与现有字幕落盘同位置），文件名规则按库的 `subtitle_template`（经 `resolve_subtitle_path` 渲染；默认是从字幕源文件名派生）。源文件取自在线源时，先用「视频名 + `.srt`」覆盖源文件名再渲染（清洗掉 `www-avsubtitles-com++BOT++`、`.1.` 等站内后缀），保证落盘名与视频同名。多文件（多集）时各自落到对应视频同目录。
5. 刷新 `has_external_subtitle`：对每个关联 `MediaFile` 调 `refresh_external_subtitle(repo, media, library)`（需要该 `MediaFile` 所属的 `Library`——按 `media.library_id` 取）。落盘文件扩展名必须在库的 `subtitle_extensions` 内（默认含 `.srt`）。
6. 结果写 `SubtitleFetchResult`，失败/跳过明细进 `errors`/`skipped`。

### 5.1 AI 翻译细节

- 目标语言取 `subtitle.language_preference`（`ZH_CN`/`ZH_TW`），不用 `field_language`（那是元数据字段的语言映射）。
- 字幕翻译提示词内置一个固定 system prompt（「把字幕翻译为{target_lang}，保留 SRT 时间轴与序号，只输出译文」），不接入 `LLMConfig.system_prompt`/`field_prompts`（那两个面向元数据字段）。

- 复用 `LLMTranslator` 的模型/限速/缓存设施，但**不新增 `MetadataField.SUBTITLE`**：`MetadataField` 被 `SCALAR_FIELDS`、`field_priority`、前端 `METADATA_FIELDS` exhaustive 清单等 150+ 处消费，加枚举值会污染聚合与前端穷举。改为在 `llm/translator.py` 增加独立的字幕翻译入口 `LLMTranslator.translate_subtitle(text: str, target: Language) -> str | None`，使用独立的字幕 system prompt（可经 `field_prompts` 之外的专用配置覆盖，本次固定内置提示词）；不复用 `translate_fields`/`field_language`。
- 翻译单位：整份字幕正文（SRT 文本）。超长时按段分块（实现时按行数阈值切块并重拼），保留时间轴格式；解析失败/LLM 返回空 → 该字幕翻译失败，不落盘并报错。
- 预览不调 LLM：本次设计**不做预览**（无「预览前 6 条对白」功能），应用即翻译（若失败不落盘）。—— 这一点与 MDC 的「预览不消耗」不同，是简化。

## 6. 入口与 API

- 单条：`POST /metadata/{metadata_id}/subtitle`（body：`existing_policy?` / `translate_foreign?`）→ 提交 `SUBTITLE_FETCH` 任务 202。
- 批量：`POST /metadata/batch/subtitle`（`ids: list[int]` 上限 1000、去重、`missing`/`skipped` 同 `batch/scrape` 模式）→ `repo.create_tasks(TaskType.SUBTITLE_FETCH, payloads)`。
- 前端：
  - 元数据详情页：加「补字幕」按钮（提交单条任务，结果在任务详情/通知里看）。
  - 媒体表（元数据列表）批量：加「补字幕」批量操作（复用 `useIdSelection` 与 `batch/scrape` 同模式）。
  - 设置页：新增「字幕」设置区（sources 开关、cookie、translate_foreign_subtitles、language_preference、multi_match_policy、existing_policy）。

## 7. 错误处理

| 场景 | 行为 |
|---|---|
| 无已启用字幕源 | 任务失败「未启用字幕源」 |
| 字幕源返回限额页（AVSubtitles 匿名 5 次） | 该源记错误并冷却；任务失败/跳过并提示「今日额度已用完，可在设置填 Cookie」 |
| 下载 TLS 断连 | 重试退避 2 次后失败 |
| 下载内容非字幕/乱码/HTML | 校验失败，继续下一个候选/源 |
| 目标已有字幕且 skip | `skipped="existing"` |
| LLM 未配置但开 translate_foreign | 跳过翻译，回退到下一档（`MACHINE` 若允许）或 `skipped` |
| LLM 翻译失败/超长 | 不落盘，任务失败带原因 |
| 反写 `has_external_subtitle` 失败 | 记 warning，不失败 |
| 同 metadata 重复提交 | `_EXCLUSIVE_FIELDS` 活跃去重 |

## 8. 测试

- `crawlers/subtitle/` 单测：AVSubtitles search 解析（爬取 fixture HTML）、download 流程（详情页→download_page→download_sub，zip 解压）、限额页识别；SubtitleCat search/download；validator（编码探测/HTML 拒绝/空内容）。
- 选择与回退链表测试：`NATIVE_CHINESE` 命中即停；无中文 + `translate_foreign` → 外语原轴翻译落盘；无中文 + 无 LLM + 允许机翻 → MACHINE；`skip/overwrite`；`best_only/keep_all`。
- Handler：`SUBTITLE_FETCH` 落盘路径与 `refresh_external_subtitle` 调用；`_EXCLUSIVE_FIELDS` 去重；错误分支。
- API：`POST /metadata/{id}/subtitle` 202；`batch/subtitle` 提交/去重/上限 422/missing；config 新字段归一与脱敏（cookie 不回显）。
- 前端：tsc + i18n 严格键；设置页渲染新字段。

## 9. 文档

- `docs/dev/crawlers.md`：字幕源能力（`SubtitleSource` 接口、内置两源、契约、校验）。
- `docs/dev/config.md`：`subtitle` 配置节与 `cookie` 脱敏。
- `docs/dev/api.md`：单条/批量字幕端点。
- `docs/dev/task-system.md`：`SUBTITLE_FETCH` 与互斥。
- `docs/user/scraping.md` 或新增字幕说明：如何配置字幕源、Cookie 限额、AI 翻译、入口。
- `docs/dev/decisions.md`：撤下/更新「字幕刮削：优先级低，近期不实现」（#73）为「已纳入」。

## 10. 迁移

无 schema 变更（新增配置节、枚举值、任务类型均为代码常量）。
