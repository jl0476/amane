# 字幕中心（在线字幕源 + AI 翻译原轴）设计

> 日期: 2026-12-22（rev2，依 review-R0001 修订） · 状态: 待审核
> 来源: MDC-NG v1.44.2 对照（`.research/mdc/v1433` 与 `.research/mdc/v1442/README.md`）；在线字幕源实测 `.research/mdc/v1442/subtitle-source-research.md`。
> 已定决策：两个在线源（AVSubtitles + SubtitleCat）+ AI 翻译外语原轴；不做视频内嵌字幕提取；zh 不区分简繁照原样；应用后只刷新标记不联动改名；入口=详情页单条 + 媒体表批量；AI 译文只落译文不落原轴；**AVSubtitles 保留但需显式确认（robots 禁止下载端点，见 §3.1/§4.1）**。

## 0. 修订历史

- rev1（commit 09b524c9）：首版，依用户决策落盘。
- **rev2（本次，依 review-R0001：P1×2、P2×10、P3×5）**：

| ID | 处理 |
|---|---|
| **P1-01** robots 合规 | AVSubtitles 新增显式 `allow_download` 开关（默认关）；`enabled` + `allow_download` 双真才参与；设置页文案/用户文档/decisions 明写 robots 限制（用户已裁定：保留 + 显式确认） |
| **P1-02** cookie 脱敏 | §3.1 给出三处落点：`observability/redact.py` 的 `redact_hot` + `needs_secrets_file`、`api/routes/config.py` GET/PATCH 响应的掩码与写回语义；并给出测试；不再类比 `api_key` 现状 |
| P2-01 任务接线 | §3.3/§6/§8：`build_handlers` 注册、`TaskResultPayload` 补 `SubtitleFetchResult` + `test_protocol`、明确 `SUBTITLE_FETCH` 为内部任务不进 `TaskSubmission`/`RoutineSubmission`（仅专用端点 + retry） |
| P2-02 前端 | §6/§8：`TASK_TYPES`/`TASK_ICONS`/任务结果面板分支/`tasks` i18n（en+zh）/`_task_titles` 取值规则 |
| P2-03 语言契约 | §3.4 新增 `SubtitleLanguage` 枚举（含 `zh` 未分简繁、`ja`）；`language_preference` 收窄为 `Literal[ZH_CN, ZH_TW]` 并定义它对中文候选的排序语义 |
| P2-04 配置/请求优先级 | §3.3/§6：payload 字段改可选 `None`=继承全局；批量端点接受同名字段；生效值规则唯一 |
| P2-05 existing_policy/多文件 | §5.3/§5.4：逐 `MediaFile` 解析目标路径再判 skip；overwrite=原子替换目标文件；无媒体/多集结果模型逐一列出 |
| P2-06 keep_all | **删除 `multi_match_policy` / `keep_all`**（单目标命名 + 单结果模型 + 跨源去重均冲突，且非用户需求）——一次只选 1 个候选 |
| P2-07 全局选择顺序 | §5.1 给出确定性全局排序与选档规则（全源收集后排序；原生中文 > 外语原轴 > 站点机翻；不再「逐源即停」） |
| P2-08 路径/模板上下文 | §5.3 给出 `resolve_subtitle_path` 各参数来源表（经 `ConfigResolver` 生效 naming、`media.link_path`、`parse_file_info`、`safe_dirs` 等） |
| P2-09 校验与上限 | §4.3：下载大小/zip 解压上限/成员名校验、编码探测、HTML 检测、SRT 时间码校验、番号精确匹配、仅 `.srt`；§5.2 翻译分块阈值与失败语义 |
| P2-10 限流/冷却 | §3.1/§4/§7：`rate_limit`/`cooldown_seconds` 配置、进程内源冷却状态（runtime 持有）、AVSubtitles 配额冷却文案不承诺精确时间 |
| P3-01..05 | §2 事实纠正（`_EXCLUSIVE_FIELDS` 只接受整数键且给路径；`translate` 的 `field` 用途；`default(...)` 改 `default_factory`；`SubtitleOrigin` 定义位置）；§7 跳过/成功语义表；§8 测试补全；§9 文档补 `llm.md`/`observability.md`/robots；§3.1/§4 配置校验与 `ref` 结构 |

## 1. 目标

1. 按影片番号从在线字幕源查找并下载字幕（AVSubtitles 首选、SubtitleCat 兜底）。
2. 无中文时，把日/英原轴字幕交给已配置的 OpenAI 兼容接口翻译成中文再落盘。
3. 支持详情页单条「补字幕」与媒体表勾选批量补字幕。
4. 落盘后刷新 `MediaFile.has_external_subtitle` 标记，后续 `{sub?}` 后缀 / NFO 标签 / 水印按库配置自然生效。

非目标：
- 视频内嵌字幕轨提取（不做）；
- 迅雷云字幕源（不接）；本地字幕库索引源与自建 GitHub 仓库（本次不做）；
- 简繁检测与转换（AVSubtitles 的 `zh` 原样落盘，不检测不转换）；
- 自动改名 / 重写 NFO（只刷新标记）；
- 原轴文件落盘（AI 译文只落译文 `.srt`，原轴不落盘）；
- 多份字幕并存（`keep_all` 不做，一次只落 1 个候选）；
- `.ass`/`.ssa` 等非 SRT 字幕（本次只接受并处理 `.srt`）；
- 字幕时长校验（不做；仅番号 / 结构与编码校验）。

## 2. 现状事实（设计依据，已对照源码）

- 字幕检测：`library/rules.py::DEFAULT_SUBTITLE_EXTENSIONS = (".srt",".ass",".ssa",".vtt",".sub")`、`has_companion_subtitle`（同目录扩展名探测，目录级）；`handlers/_common.py::refresh_external_subtitle(repo, media, library)` 按当前目录重算并写回 `MediaFile.has_external_subtitle`。
- 字幕落盘/命名：`organize/subtitles.py::place_subtitles`（整理时调用，被占用走 `SubtitleConflict` 不覆盖）；`organize/path_templates.py::SUBTITLE_TEMPLATE_DEFAULT = "{link_dir}/{raw_srt_name}.{ext}"`、`resolve_subtitle_path(library, metadata, subtitle_source, *, video_dir, link_dir, video_name, video_dest, source_path, file_info, safe_dirs, actor_genders, naming, placeholders, category_mapping, category_rules)`（`naming` 非 None 时 `subtitle_template` 取自生效 `NamingConfig`）；`Library.subtitle_template` 列存在；生效配置由 `handlers/file.py::resolve_effective_config`（`ConfigResolver(config, repo).resolve(NamingConfig, scope=library, library=library, payload=...)`）合成。
- 配置：`Library.subtitle_extensions` 默认 `DEFAULT_SUBTITLE_EXTENSIONS`；`NamingConfig.subtitle_template`；`AdditionalTagsConfig.has_subtitle`（默认 false，文案「中文字幕」）。
- 语言：`enums.py::Language = {ZH_CN="zh_cn", ZH_TW="zh_tw", JP="jp", EN="en"}`——**没有 `ja`、没有未分简繁的 `zh`**。
- LLM：`LLMConfig` 字段 `enabled` / `translate_fields`（默认 `[TITLE, PLOT]`）/ `api_key` / `api_type` / `base_url` / `model` / `rate_limit` / `system_prompt` / `field_prompts`；`llm/translator.py::LLMTranslator.translate(text, target, field, use_cache=True)` 的 `field` 同时用于 `_FIELD_HINT`、`field_prompts` 与译文缓存/合并键（`llm/cache.py`、`llm/coalescer.py` 的键含 `MetadataField`）；`_FIELD_HINT` 只有 TITLE/PLOT；`build_translator` 未启用或无 key 返回 `None`。
- `MetadataField` 枚举被 150+ 处消费（`aggregate/engine.py::SCALAR_FIELDS`、`config/manager.py` 的 `field_priority` 校验、前端 `web/src/lib/exhaustive-maps.ts::METADATA_FIELDS` 的 `exhaustiveTuple` 等），新增枚举值会牵连多处——**不新增 `MetadataField` 成员**。
- 任务系统：`TaskType` 枚举；`handlers/protocol.py::TaskHandler/TaskResult/FollowupTask`；`app/runtime.py::build_handlers` 注册 handlers；`scheduler/worker.py` 对未注册类型直接失败；`db/repos/tasks.py::_EXCLUSIVE_FIELDS`（`src/amane/db/repos/tasks.py:21-23`）只接受 **JSON 整数** payload 值（`_exclusive_value` 非 int 返回 None，`_active_exclusive_ids` 只匹配 `json_type == "integer"`）；`api/models/tasks.py::TaskResultPayload` 判别联合（结果模型不加入则详情静默置 None）；`TaskSubmission` / `RoutineSubmission` 判别联合（`resolve_submission` 穷尽匹配，`assert_never` 收尾）；`retry_tasks` 克隆 `type/payload/priority`；`api/routes/tasks.py::_task_titles` 按类型给列表标题。
- 批量端点模式：`api/routes/metadata.py::batch_scrape_metadata`（`unique_ids` 去重 → `repo.get_metadata_by_ids` → `missing` 计数 → `repo.create_tasks` → 返回 `submitted/missing/skipped/task_ids`；ids 上限 1000）。
- 脱敏：`observability/redact.py::redact_hot` / `needs_secrets_file` 是按字段白名单（`scraping.site_config[*].cookie`、`llm.api_key`、`media_server.api_key`、`agent.api_key`、`network.proxy`、`r18.dsn`、`notifications`、`plugins.config`）；`hot_slice_for_task` 对非 scrape 任务保留除 `watcher/worker/logging` 外的全部 section；`recorder.py::Recorder.begin` 写 `config.hot.json` 用 `redact_hot`，`needs_secrets_file` 为真才写旁路密文；`export.py::build_record_zip` 默认直接打包 `config.hot.json`，`include_secrets=True` 依赖旁路密文文件。**`api/routes/config.py` 的 GET/PATCH `/config` 直接返回 `config.hot`，现有 `api_key` 等字段并无响应脱敏**（本次只做 subtitle cookie，不改既有字段）。
- 网络：`WebClient.request(..., use_proxy=..., egress=...)`；`WebClient.download_file(..., max_bytes=...)` 走有界流式下载；`net/http.py::RateLimiters/HostCooldowns` 的 host 集合来自 `scraping.site_config`（`subtitle` 节不在其中）；`plugins/packaging.py::MAX_ZIP_BYTES = 20 MiB`、`MAX_UNCOMPRESSED_BYTES = 50 MiB` 是有界解压先例。
- 字幕源调研实测（`.research/mdc/v1442/subtitle-source-research.md`）：AVSubtitles 搜索 `/search_results.php?search=<番号>`（**番号必须带连字符**，`FC2-<id>` 可查、`FC2-PPV-<id>` 不行）→ `/movie<id>/<slug>` → 字幕详情页 `/movie<id>/<slug>/subtitles/<lang>/<subid>`（页内隐藏字段 `subid`+`revid`）→ `/download_page.php?subid=&revid=` → `/download_sub.php?subid=&revid=` 返回 zip（内含 `.srt`，文件名带站内后缀）；**必须先详情页→下载页→下载文件同会话**；匿名每日 5 次限额页（HTML 200）；`PHPSESSID` Cookie 实测可解除（连续 9 次成功）；**robots.txt：`Disallow: /download_page.php`、`/download_sub.php`、`/bigbox_download.php`、`/subtitles_go_translate.php`**（搜索/详情页未禁）；偶发 TLS 断连需重试。SubtitleCat：`/index.php?search=<番号>` → `/subs/<folder>/<file>.html` → `/subs/<folder>/<name>-<lang>.srt`（原轴 `-orig.srt`）；匿名可用无每日限额文案；突发限流直接断 TLS；搜索结果有模糊噪声（`SSIS-123` 返回 12 条含 `SSIS-328-123`，精确匹配排末尾，**必须按番号精确过滤，不取首条**）；`robots.txt: Allow: /`。

## 3. 数据模型与配置

### 3.1 新配置节 `subtitle`（`HotSettings` 新增，`extra=forbid`）

```python
class SubtitleSourceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str                 # 唯一; 形如 ^[a-z0-9_-]+$; 内置为 "avsubtitles" / "subtitlecat"
    kind: Literal["avsubtitles", "subtitlecat"]
    name: str
    enabled: bool = False
    allow_download: bool = False   # 显式允许请求该源的下载端点; 见下 robots 说明
    use_proxy: bool = True
    rate_limit: float = Field(1.0, ge=0.1, le=100)   # 该源请求速率 (req/s)
    cooldown_seconds: int = Field(60, ge=0, le=3600)  # 突发断连/失败后的冷却时长
    cookie: str | None = None               # 仅 avsubtitles: PHPSESSID 等单行 ASCII, ≤8192 字符; 空=匿名
    allow_machine_translated: bool = False  # 仅 subtitlecat: 是否允许站点机翻作为末档兜底

class SubtitleConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sources: list[SubtitleSourceConfig] = Field(default_factory=lambda: [
        SubtitleSourceConfig(id="avsubtitles", kind="avsubtitles", name="AVSubtitles", enabled=False, allow_download=False, use_proxy=True),
        SubtitleSourceConfig(id="subtitlecat", kind="subtitlecat", name="SubtitleCat", enabled=False, allow_download=True, use_proxy=True),
    ])
    translate_foreign_subtitles: bool = False
    language_preference: Literal[Language.ZH_CN, Language.ZH_TW] = Language.ZH_CN
    existing_policy: Literal["skip", "overwrite"] = "skip"
```

- 校验：`sources` 中 `id` 唯一、`kind` 与内置值一致（`id` 与 `kind` 一一对应，不允许同 kind 多实例）；`cookie` 归一（strip、空→None；单行 ASCII、≤8192 字符）。
- **robots 合规（P1-01）**：AVSubtitles 的 robots.txt `Disallow` 下载端点（见 §2）。规则：
  - 一个源参与字幕任务的判据是 **`enabled` 且 `allow_download`**；两者都真才发请求（搜索与下载都不请求）。
  - 内置默认：`avsubtitles.enabled=False` 且 `allow_download=False`；`subtitlecat.allow_download=True`（robots 允许，用户只需开 `enabled`）。
  - 设置页 AVSubtitles 卡片在「允许下载」旁显示警示文案：「AVSubtitles 的 robots.txt 禁止其下载与翻译端点（/download_page.php、/download_sub.php）；勾选并启用即表示你已知悉并自行承担该限制」；用户文档与 `docs/dev/decisions.md` 明写该取舍（用户裁定：保留 + 显式确认）。
- **cookie 脱敏（P1-02，三处落点）**：
  1. `observability/redact.py::redact_hot`：把 `subtitle.sources[*].cookie` 有值时替换为 `"***"`（复用 `scalar secret` 分支的键名判定）；`needs_secrets_file`：存在非空 `subtitle.sources[*].cookie` 时返回 `True`（使 `include_secrets` 旁路密文可用、`config.hot.json` 不含明文）。
  2. `api/routes/config.py`：GET `/config` 与 PATCH `/config` 的响应中 `subtitle.sources[*].cookie` **不回显原值**：已配置返回掩码 `"***"`，未配置返回 `null`。PATCH 写入语义：传入 `"***"` 或省略该字段 → 保留已存值；`""` 或 `null` → 清除；其它字符串 → 设为新值（由响应掩码到配置的归一 helper 完成，只在 `subtitle` 节生效；不改既有 `api_key` 行为）。
  3. 测试覆盖：`redact_hot` / `needs_secrets_file` 表测试；`build_record_zip` 默认导出不含明文 cookie；`include_secrets=True` 可用；GET/PATCH `/config` 不回显且能清除。

### 3.2 能力枚举

`plugins/models.py::SourceCapability` 新增 `SUBTITLE_SOURCE = "subtitle_source"`（本次仅内置两源；插件来源声明能力留待后续，`kind`/`enabled` 设计预留）。

### 3.3 任务与结果模型（`handlers/models.py`）

```python
class SubtitleFetchPayload(BaseModel):
    metadata_id: int
    existing_policy: Literal["skip", "overwrite"] | None = None  # None=继承 subtitle.existing_policy
    translate_foreign: bool | None = None                        # None=继承 subtitle.translate_foreign_subtitles

class SubtitleFileOutcome(BaseModel):
    media_file_id: int
    status: Literal["written", "skipped", "failed"]
    reason: str | None = None   # skipped: "existing"; failed: 原因
    path: str | None = None     # status=written 时的目标路径

class SubtitleFetchResult(BaseModel):
    type: Literal[TaskType.SUBTITLE_FETCH] = TaskType.SUBTITLE_FETCH
    metadata_id: int
    source: str | None = None                      # 命中的来源 id
    language: SubtitleLanguage | None = None       # 落盘字幕语言
    origin: SubtitleOrigin | None = None           # native_chinese | native_foreign | machine
    translated: bool = False                       # 是否经 LLM 翻译成中文后落盘
    files: list[SubtitleFileOutcome] = Field(default_factory=list)
    skipped: Literal["no_media", "no_candidate", "llm_unavailable"] | None = None
```

- `TaskType` 新增 `SUBTITLE_FETCH = "subtitle_fetch"`；`_EXCLUSIVE_FIELDS[TaskType.SUBTITLE_FETCH] = "metadata_id"`（int 键，符合只认 JSON 整数键的现状）。
- **内部任务（P2-01）**：`SUBTITLE_FETCH` **不加入** `TaskSubmission` / `RoutineSubmission`（不能经 `POST /tasks` 手动提交）；仅通过专用端点（§6）与 retry 入队。`build_handlers` 注册 handler；`TaskResultPayload` 加入 `SubtitleFetchResult` 并在 `tests/handlers/test_protocol.py` 补结果用例（否则详情静默为空）。
- 生效选项规则（P2-04）：`existing_policy = payload.existing_policy if not None else config.subtitle.existing_policy`；`translate_foreign = payload.translate_foreign if not None else config.subtitle.translate_foreign_subtitles`。批量端点接受同名可选字段，对整批生效。

### 3.4 字幕语言枚举（P2-03）

`crawlers/subtitle/models.py` 新增：

```python
class SubtitleLanguage(StrEnum):
    ZH = "zh"        # 未分简繁
    ZH_CN = "zh_cn"
    ZH_TW = "zh_tw"
    JA = "ja"
    EN = "en"
    OTHER = "other"
```

- 来源返回的语言码经各源归一（`zh`→ZH；`zh-cn`/`zh_cn`→ZH_CN；`zh-tw`/`zh_tw`→ZH_TW；`ja`/`jp`→JA；`en`→EN；其余→OTHER；`raw_language` 保留来源原始码供展示）。
- `language_preference` 收窄为 `Literal[Language.ZH_CN, Language.ZH_TW]`，语义：(a) 作为 AI 翻译的目标语言；(b) 原生中文候选的排序偏好：偏好 `ZH_CN` 时 `ZH_CN` > `ZH` > `ZH_TW`；偏好 `ZH_TW` 时 `ZH_TW` > `ZH` > `ZH_CN`。`ZH`（未分简繁）在任一偏好下都按原生中文接受、原样落盘、不转换。
- 结果 `language` 用 `SubtitleLanguage`（`Language` 不能表达 `zh`/`ja`）。

## 4. 字幕源接口

`crawlers/subtitle/`：`models.py`（`SubtitleCandidate`/`SubtitleLanguage`/`SubtitleOrigin`/`SubtitleFile`）、`base.py`（`SubtitleSource` ABC）、`avsubtitles.py`、`subtitlecat.py`、`validator.py`。

```python
class SubtitleOrigin(StrEnum):
    NATIVE_CHINESE = "native_chinese"
    NATIVE_FOREIGN = "native_foreign"
    MACHINE = "machine"

class SubtitleCandidate(BaseModel):
    source_id: str
    language: SubtitleLanguage
    raw_language: str = ""
    origin: SubtitleOrigin
    fmt: Literal["srt"] = "srt"
    title: str = ""
    score: float | None = None
    ref: dict[str, str]   # 该源内部定位符（下载时由同一 source 解释; 不接受候选自带 URL）

class SubtitleFile(BaseModel):
    name: str     # 原始文件名（如 SRT 成员名）
    text: str     # 已解码并转 UTF-8 的字幕正文
```

`SubtitleSource(ABC)`：`search(number: str) -> list[SubtitleCandidate]`；`download(candidate: SubtitleCandidate) -> SubtitleFile`。
- 下载 URL 必须由该源配置（`base_url` 常量 / ref 中经校验的相对路径段）构造，**不使用候选提供的任意 URL**（防任意 URL 注入）；`use_proxy` 透传 `WebClient` 请求。
- 每源实例持有本源的 `AsyncLimiter(1, 1/rate_limit)`（按 §3.1 配置）与对 `Runtime` 的冷却状态查询（§4.4）。

### 4.1 AVSubtitles 源（`avsubtitles.py`）

- `search(number)`：`GET /search_results.php?search=<number>`（查询番号形态：保留连字符；FC2 用 `FC2-<id>` 形）→ 仅取番号精确匹配的 movie 条目（按 slug/标题中提取的番号归一化相等）→ `GET /movie<id>/<slug>` → 解析 `/subtitles/<lang>/<subid>` 列表 → 返回候选（`language` 映射：`zh`→ZH、`ja`→JA、`en`→EN…；`origin`：中文→NATIVE_CHINESE，`ja`/`en`→NATIVE_FOREIGN；`ref={"movie": "/movie<id>/<slug>", "lang": "<lang>", "subid": "<subid>"}`；`title` 取条目名；`fmt` 非 `srt` 的候选过滤掉）。
- `download(candidate)`：按 `ref.movie` 取字幕详情页（同会话）→ 取隐藏字段 `subid` + `revid` → `GET /download_page.php?subid=&revid=` → `GET /download_sub.php?subid=&revid=`（带 Referer、同 cookie/会话）→ zip 解压（§4.3）→ 取内部 `.srt`。
- 限流/冷却：匿名每日 5 次；识别限额页（HTML 含 `Due to abuse, a download limit`）→ 设置本源配额冷却（§4.4），抛明确错误：「今日匿名下载额度已用完/受限；可在设置填写 AVSubtitles Cookie 解除限制，或稍后再试」（不承诺具体剩余次数/重置时刻）。
- 传输：TLS 断连/超时 → 退避重试 2 次（如 1s/2s）→ 仍失败 → 设本源短冷却并向上报错。
- 未勾 `allow_download` 时该源不参与（不构造请求）。
- **robots 记录**：下载端点被 Disallow——见 §3.1 的显式确认开关与文案。

### 4.2 SubtitleCat 源（`subtitlecat.py`）

- `search(number)`：`GET /index.php?search=<number>` → 解析 `/subs/<folder>/<file>.html` 条目 → **按番号精确匹配过滤**（剔除 `SSIS-328-123` 类噪声）→ 解析该条目页语言文件链接（`<name>-<lang>.srt` 与原轴 `-orig.srt`）→ 返回候选（`language` 由文件名 lang 归一，`orig` 视为原轴：按正文语言归为 JA/EN/ZH…；`-orig.srt` 中文按 ZH 处理；`machine` 候选仅当 `allow_machine_translated` 为真时返回，`origin=MACHINE`；`ref={"folder","name","lang"}`）。
- `download(candidate)`：`GET /subs/<folder>/<name>-<lang>.srt`（或 orig）。
- 限流：突发请求断 TLS → 退避重试 2 次；仍失败 → 本源冷却 `cooldown_seconds` 并记警告。

### 4.3 校验与上限（`validator.py`，P2-09）

- **下载上限**：用 `WebClient.download_file(..., max_bytes=MAX_SUBTITLE_DOWNLOAD_BYTES)`（10 MiB）或等价的流式有界读取；超限中止并报错。
- **zip 上限**：仅 `.srt` 成员被接受；zip 内条目数 ≤ 16、总解压字节 ≤ 10 MiB、成员名不得含 `..`/绝对路径；必须恰有 1 个 `.srt` 成员（没有或 >1 拒绝）。SubtitleCat 直接下载的文本走同一内容校验（无 zip）。
- **编码**：依次尝试 UTF-8(with BOM)/UTF-8/GB18030/Big5/Shift_JIS/EUC-JP，首个可无错解码的采用并转成 UTF-8 字符串；全部失败拒绝。
- **内容**：非空；去 BOM/前导空白后不得以 `<html`/`<!doctype` 开头；必须含至少一条 SRT 时间码（`\d{2}:\d{2}:\d{2}[,.]\d{3} --> `）行；否则拒绝。
- **番号精确**：候选在 `search` 阶段已按番号归一（去分隔/大小写）精确比对目标番号；不匹配的丢弃。
- **格式**：仅 `srt`；候选 `fmt` 或实际成员非 `.srt` 拒绝。

### 4.4 限流与冷却状态（P2-10）

- 每源 `AsyncLimiter(1, 1/rate_limit)`（配置在 §3.1）。
- `Runtime` 持有 `subtitle_source_state: dict[str, SourceState]`（进程内，重启清空）：`cooldown_until: float | None`。任务取源前查冷却，冷却中跳过该源（不发起请求）；冷却到点后自动可用。
- AVSubtitles 配额冷却：触发限额页 → 设 `cooldown_until = now + quota_cooldown_seconds`（配置，默认 3600s；保守，不依赖站点未验证的重置时区）；UI 文案不显示倒计时/剩余次数，仅提示可填 Cookie 解除。
- 突发断连：重试 2 次仍失败 → 冷却 `cooldown_seconds`（默认 60s）。
- 冷却/限流与现有 `net/http.py` 的 `RateLimiters/HostCooldowns` 独立（后者 host 来自 `scraping.site_config`，`subtitle` 不在其中）。

## 5. 处理流程

`SUBTITLE_FETCH` handler（`handlers/subtitle_fetch.py`）：

1. `metadata = repo.get_metadata(metadata_id)`；无 → `TaskResult(success=False, error="元数据 X 不存在")`。
2. `media_files = repo.get_media_by_metadata_id(metadata_id)`（按 `metadata_id` 取全部）；为空 → 成功 + `skipped="no_media"`。
3. 生效选项：`existing_policy` / `translate_foreign` 按 §3.3 规则；可用源 = `sources` 中 `enabled && allow_download` 且未冷却者；无可用源 → `TaskResult(success=False, error="未启用可用字幕源")`。
4. 逐 `MediaFile` 解析目标路径（§5.3）并判定 skip：`existing_policy=skip` 时，若 `media.has_external_subtitle` 为真或目标文件已存在 → 该文件 outcome = skipped("existing")。记录需要写入的文件集合；全部 skipped → 成功 + `files=[...skipped]`。
5. 对需要写入的文件，按 §5.1 全局选择 1 个候选（同一番号，多集共用同一候选）；下载 → 校验 → 翻译（若需要）→ 写目标文件（§5.3）→ 对每个 written 文件 `refresh_external_subtitle`（§5.4）。
6. 组装 `SubtitleFetchResult`。

### 5.1 全局选择顺序（P2-07）

先收集，后选择（不逐源即停）：

1. 对每个可用源按配置顺序 `search(number)`（源出错记 warning 继续）。汇总所有候选。
2. 按类别优先级选：
   - **档 1 原生中文**（`origin=NATIVE_CHINESE`，`language` ∈ {ZH, ZH_CN, ZH_TW}）：排序键 `(language_rank, source_index, score 降序(缺省视为末位), 候选原序)`；`language_rank` 依 `language_preference`（如 ZH_CN：ZH_CN=0, ZH=1, ZH_TW=2）。取第 1 个，下载+校验；失败则同档下一个。
   - **档 2 外语原轴**（仅当档 1 无可用候选且 `translate_foreign` 生效）：`NATIVE_FOREIGN` 按 `(language_rank: ja=0, en=1, source_index, score, 原序)` 取第 1 个；需 LLM（`LLMTranslator` 已启用且配置了 key），下载→翻译→校验译文；失败取下一个。若 LLM 未配置/未启用 → 不进此档（记 warning，若也无档 3 则 `skipped="llm_unavailable"`）。
   - **档 3 站点机翻**（仅当档 1、2 均无可用且源 `allow_machine_translated` 为真）：`MACHINE` 按 `(source_index, 原序)` 取第 1 个，下载→校验→直接落盘（`origin=MACHINE`）。
   - 都无 → `skipped="no_candidate"`（成功）。
3. 同一候选下载/校验失败：记 warning，继续该档下一个候选；某档全部失败则进入下一档。
4. 多集共用同一候选（同一番号）；目标路径逐文件各自解析。

### 5.2 AI 翻译细节

- 复用 `LLMConfig` 的模型/限速设施；在 `llm/translator.py` 新增 `LLMTranslator.translate_subtitle(text: str, target: Language) -> str | None`：固定内置 system prompt（「把字幕翻译为{target_lang}，保留 SRT 序号与时间轴结构，只输出译文」），**不使用** `MetadataField` / `field_prompts` / `translate_fields` / `field_language`；**不使用**译文缓存与合并器（避免改 `MetadataField` 类型与缓存表）。
- 翻译目标 = `subtitle.language_preference`（`Language.ZH_CN` / `ZH_TW`）
- 分块：按 SRT cue 边界（空行）分组，每块 ≤ 200 cue（`SUBTITLE_TRANSLATE_CHUNK_CUES=200`）且总字符 ≤ 200,000（超限 → 翻译失败报错，不落盘）；逐块翻译后按 cue 重拼；任一块返回空/异常 → 整体失败，**不落盘**并存 `failed` outcome。
- 保留原 SRT 的序号/时间码，只替换正文文本（按 cue 序号匹配）；若解析/重拼校验失败 → 失败。
- **不落盘原轴文件**；译文直接作为落盘 `.srt`。

### 5.3 写入与命名（P2-05 / P2-08）

- 目标路径：对每个 `MediaFile` 调用 `resolve_subtitle_path(...)`；参数来源：

| 参数 | 取值 |
|---|---|
| `library` | `repo.get_library(media.library_id)` |
| `metadata` | 当前 `Metadata` |
| `subtitle_source` | `Path(f"{Path(media.path).stem}.srt")`（清洗后的视频名 + `.srt`） |
| `video_dir` / `video_name` | `Path(media.path).parent` / `Path(media.path).stem` |
| `video_dest` | `Path(media.path)`（当前视频实际路径；`{video_relpath}` 相对库根计算） |
| `link_dir` / `link_name` | `media.link_path` 存在时取该路径 parent / stem；否则 None（回退视频侧） |
| `source_path` | `Path(media.path)` |
| `file_info` | `parse_file_info(media.path)`（与整理同源，按库识别词） |
| `safe_dirs` | 与整理入口相同的 `safe_dirs` |
| `actor_genders` | 与整理入口同源（`repo.get_actors_by_names(metadata.actors)` 的 gender 字典） |
| `naming` | `ConfigResolver(config, repo).resolve(NamingConfig, scope=library, library=library)`（与 `resolve_effective_config` 的 naming 层同一调用） |
| `placeholders` | 与整理入口同源（插件占位符规格） |
| `category_mapping` / `category_rules` | 取自上面的生效 `naming` |

- 落盘：`skip` 时目标已存在或被占用 → 记 skipped；`overwrite` 时直接写目标（同目录临时文件 + `os.replace` 原子替换目标文件），**不走 `place_subtitles` 的冲突判定**；仅替换目标 `.srt` 本身，不动其它文件。
- 清洗来源文件名：统一用 `<video_stem>.srt` 作为 `subtitle_source`（去掉 `www-avsubtitles-com++BOT++` 等站内后缀/编号）。
- 安全：`resolve_subtitle_path` 自身对路径的 `safe_dirs` 校验沿用（越界拒绝 → outcome failed）。

### 5.4 落盘后刷新标记

对每个 written 文件调用 `refresh_external_subtitle(repo, media, library)`（需要该媒体的 `Library`）；异常记 warning 不使任务失败。

## 6. 入口与 API

- 单条：`POST /metadata/{metadata_id}/subtitle`（body 可选 `existing_policy` / `translate_foreign`）→ 提交 `SUBTITLE_FETCH` 任务 202（返回任务）。
- 批量：`POST /metadata/batch/subtitle`：body `{ids: list[int]（1..1000）, existing_policy?: …, translate_foreign?: …}`；`unique_ids` 去重 → `get_metadata_by_ids` → `missing` 计数 → `repo.create_tasks(TaskType.SUBTITLE_FETCH, payloads)` → 返回 `submitted/missing/skipped/task_ids`（仿 `batch_scrape_metadata`）。
- 前端（P2-02）：
  - 元数据详情页：加「补字幕」按钮（提交单条任务）。
  - 元数据列表（媒体表）：加「补字幕」批量操作（`useIdSelection` 同 `batch/scrape` 模式）。
  - 设置页新增「字幕」区：sources（启用/允许下载/cookie/allow_machine_translated/use_proxy/rate_limit/cooldown_seconds）、`translate_foreign_subtitles`、`language_preference`、`existing_policy`；AVSubtitles 允许下载旁的 robots 警示文案；cookie 输入保存后不回显。
  - 任务类型穷举：`web/src/lib/exhaustive-maps.ts::TASK_TYPES`、`web/src/lib/task/display.ts::TASK_ICONS`；`web/src/components/task/task-result-panel.tsx` 的 `switch (result.type)` 新增 `subtitle_fetch` 分支（展示 source/language/origin/translated/files/skipped）；i18n `tasks.json`（zh-CN + en）补 `filters.subtitle_fetch` 与结果/跳过文案。
  - `api/routes/tasks.py::_task_titles` 对 `SUBTITLE_FETCH` 返回对应元数据的番号（批量取 `metadata.number`，仿现有批量查库）。
- 生成物：`just generate` 重生成 OpenAPI/TS client。

## 7. 错误处理与成功语义

| 场景 | TaskResult.success | error | result.skipped | files |
|---|---|---|---|---|
| metadata 不存在 | False | "元数据 X 不存在" | — | [] |
| 无 `enabled && allow_download` 且未冷却的源 | False | "未启用可用字幕源" | — | [] |
| 无 `MediaFile` | True | — | "no_media" | [] |
| 全部媒体已有字幕（skip） | True | — | — | 各 `skipped(reason="existing")` |
| 全部候选档均无可用 | True | — | "no_candidate" | [] |
| 有外语原轴但需要翻译且 LLM 不可用、无机器翻 | True | — | "llm_unavailable" | [] |
| 全部下载/校验/翻译失败 | False | "字幕下载或校验全部失败" | — | 各 `failed(reason=…)` |
| 部分文件 written / skipped / failed | True | — | — | 逐文件 outcome |
| 目标路径越界/写盘失败 | 该文件 failed | — | — | `failed(reason=…)` |
| 刷新 `has_external_subtitle` 失败 | 不影响 | — | — | 记 warning（在 `result.files` 不变；warning 进日志） |

- 源下载失败退避：TLS 断连/超时重试 2 次（1s/2s）；仍失败 → 记 warning 并冷却（§4.4）。
- 配额限额页 → 冷却 + 明确错误文案（§4.1）。

## 8. 测试

- 源单测（fixture HTML）：AVSubtitles search 解析与精确番号过滤、download 流程（详情页→download_page→download_sub，zip 解压、`subid`/`revid`、同会话）；SubtitleCat search 解析与精确过滤、download。限额页识别；TLS 断连重试。
- 校验：编码探测、HTML 拒绝（BOM/空白前缀）、SRT 时间码校验、空内容、zip 上限/条目数/成员名/多 `.srt` 拒绝、超大下载（max_bytes）拒绝、非 `.srt` 拒绝。
- 选择与回退链：跨源（AVSubtitles 只有外语、SubtitleCat 有中文 → 选中文）；原生中文偏好排序（`ZH_CN` 偏好下 `ZH_CN` > `ZH` > `ZH_TW`）；`translate_foreign` 开/关、LLM 不可用 → `llm_unavailable`；站点机翻档；候选下载失败落到下一个。
- 生效选项：配置 true/请求省略 → 生效；配置 false/请求显式 true → 生效；批量带覆盖字段。
- 逐文件：共享目录 `has_external_subtitle` 语义、目标已存在 skip、overwrite 原子替换、多集多文件独立 outcome、无媒体文件 `no_media`。
- 路径/命名：全局模板、库级 `subtitle_template` 覆盖、`ConfigResolver` 生效配置、链接模式 `link_dir/link_name`、自定义占位符。
- 任务接线：`TaskResultPayload` 校验（`tests/handlers/test_protocol.py`）、`build_handlers` 注册、`SUBTITLE_FETCH` 不可经 `POST /tasks` 提交、retry 克隆、`_EXCLUSIVE_FIELDS` 去重、`_task_titles`。
- 脱敏：`redact_hot`/`needs_secrets_file` 表测试、`build_record_zip` 默认导出不含明文 cookie、`include_secrets=True` 可用、GET/PATCH `/config` 不回显且可清除。
- 限流/冷却：per-source rate limit、冷却跳过、AVSubtitles 限额冷却、SubtitleCat 断连冷却。
- robots：默认配置（avsubtitles enabled=false + allow_download=false）不发起下载端点请求；仅 searched/不参与；文案存在。
- 前端：`pnpm check`（tsc + i18n:ci）；结果面板新分支渲染。
- 协议：`TaskType`/`TaskResultPayload` 新增对前端 exhaustiveness 的影响测试（编译期由 `TASK_TYPES`/`TASK_ICONS` 保证）。

## 9. 文档

- `docs/dev/crawlers.md`：字幕源能力（`SubtitleSource` 接口、内置两源、校验、番号形态/过滤、robots 限制与 `allow_download`）。
- `docs/dev/config.md`：`subtitle` 配置节与 cookie 脱敏（响应掩码 + 记录脱敏）。
- `docs/dev/api.md`：`POST /metadata/{id}/subtitle`、`POST /metadata/batch/subtitle`。
- `docs/dev/task-system.md`：`SUBTITLE_FETCH` 内部任务、注册、结果联合与互斥。
- `docs/dev/llm.md`：`translate_subtitle` 入口、固定字幕提示词与元数据提示词隔离、分块与失败语义。
- `docs/dev/observability.md`：字幕 cookie 在任务记录/导出中的脱敏。
- `docs/user/`（字幕说明页或 `scraping.md`）：如何配置字幕源与 Cookie、AVSubtitles robots 限制与显式确认、AI 翻译、入口。
- `docs/dev/decisions.md`：更新「字幕刮削：优先级低，近期不实现（#73）」为已纳入；记录「AVSubtitles robots 下载端点限制 → 保留但显式确认」决策。

## 10. 迁移

无 schema 变更（新增配置节、枚举值、任务类型、结果模型均为代码常量；`HotSettings` 新增 `subtitle` 节需 `just generate` 重生成 TS client）。
