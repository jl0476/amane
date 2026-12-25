# 字幕中心（在线字幕源 + AI 翻译原轴）设计

> 日期: 2026-12-22（rev4，依 review-R0003 修订） · 状态: 待审核
> 来源: MDC-NG v1.44.2 对照（`.research/mdc/v1433` 与 `.research/mdc/v1442/README.md`）；在线字幕源实测 `.research/mdc/v1442/subtitle-source-research.md`。
> 已定决策：两个在线源（AVSubtitles + SubtitleCat）+ AI 翻译外语原轴；不做视频内嵌字幕提取；zh 不区分简繁照原样；应用后只刷新标记不联动改名；入口=详情页单条 + 媒体表批量；AI 译文只落译文不落原轴；**AVSubtitles 保留但需显式确认（robots 禁止下载端点，见 §3.1/§4.1）**。

## 0. 修订历史

- rev1（commit 09b524c9）：首版，依用户决策落盘。
- **rev2（依 review-R0001：P1×2、P2×10、P3×5）**：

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

- **rev3（依 review-R0002：P1=0、P2×4、P3×5）**：

| ID | 处理 |
|---|---|
| P2-05 仍 OPEN | §5 第 4 步 skip 判据改为「目标文件已存在，或 `discover_subtitles(Path(media.path), library.subtitle_extensions, file_info)` 命中该视频自己的字幕（番号+CD 配对）」；**不再使用目录级 `media.has_external_subtitle`**（它只作为 UI 无字幕筛选标记与刷新写入）；§8 加「同目录 A 有字幕、B 无字幕 → B 不被 skip」用例 |
| P2-09 仍 OPEN | §2 纠正为 `WebClient.download`（非 `download_file`），并明确新增公开方法 `WebClient.download_bounded(url, dest, *, headers, cookies, use_proxy, egress, max_bytes)`（扩展现有 `_download_bounded`）；§4.3 规定字幕源用该有界流式下载（携带 Cookie/Referer、同会话、超限中止并清理临时文件）；§8 加「下载携带 Cookie/Referer 且超限中止并清理」用例 |
| P2-10 仍 OPEN | §3.1 `SubtitleSourceConfig` 增 `quota_cooldown_seconds: int = Field(3600, ge=0, le=86400)`；§4.4 明确 `AppRuntime.subtitle_source_state` 字段、bootstrap 创建、`build_handlers(..., subtitle_source_state=...)` 注入、`_rebuild` 复用同一实例；§8 加配置校验/冷却跳过/跨重建用例 |
| P2-11 新 | §5.3 `link_path` **仅当磁盘文件存在时采用**，否则回退视频侧（同 NFO 重写读取侧口径）；§5.4 `refresh_external_subtitle(..., consume_path=...)` 同时检测写入目录（链接侧）与视频目录；§8 加链接模式/陈旧 link_path 用例 |
| P3-06 | §3.3 增 `raw_language` 字段并给出「原生中文/翻译/机翻」三行结果字段赋值表（`language`/`origin`/`translated` 取值） |
| P3-07 | 明确质量过滤（Draft/Wrong/低可靠性、混语/乱码、Transub 机翻）为**非目标**；SubtitleCat `-orig.srt` 语言判定采用 `utils/language.py` 的 `has_kana`/`has_han` 最小启发式（采样前 2000 字：假名→JA、汉字无假名→ZH、纯拉丁→EN、否则 OTHER）并给测试样例 |
| P3-08 | §5.3 `parse_file_info(media.path, has_external_subtitle=media.has_external_subtitle, rules=parse_rules_for(library.id))`；`repo.get_library` 为 None → 该文件 `failed(reason="媒体库不存在")`；§3.3/§6 列出 handler 注入项（`repo`/`hot`/`web_client`/`safe_dirs`/`parse_rules`/`translator`/`subtitle_source_state`/`placeholder_specs`） |
| P3-09 | §8 增补各新路径断言；修正「仅搜索结果不参与」为「启用但未允许下载时不参与（不发请求）」；前端穷举补 `task-result-panel.tsx` 与 `tasks.json` 键 |
| P3-10 | §3.1 写清 PATCH 归一：按来源 `id` 匹配现有 cookie（非下标）、`_deep_merge` 为两级合并所以 `subtitle.sources` 列表须整体回传、对以 `"***"` 回传的条目回填已存 cookie、列表外删除即丢弃 cookie；cookie 仅 `kind=avsubtitles` 合法、`allow_machine_translated` 仅 `subtitlecat` 合法；补顺序变化/清空/重载测试 |


- **rev4（本次，依 review-R0003：P1=0、P2×1、P3×4）**：

| ID | 处理 |
|---|---|
| P2-12（新） | §4.4 冷却状态按 `(source_id, cookie 指纹)` 记录；`SubtitleSourceState` 增加 `reconcile(cookies)` / `clear(source_id)`，`_rebuild()` 对 cookie 发生变化（含匿名↔已配置）的源清除冷却，`is_cooling(source_id, cookie)` 对指纹不符也视为未冷却；§4.1 文案改为「填写并保存 Cookie 后立即生效」；§5 第 3 步与 §7 区分「未启用」与「全部冷却中」两种错误；§8 加「匿名限额→保存 Cookie→重建→下一任务可尝试」与错误区分用例 |
| P3-11 | §4.2 `-orig.srt` 语言判定改用新增 `utils/language.py::has_latin`（拉丁字母区间，非 `has_letter`）；韩文/西里尔文原轴 → OTHER 且不作为原生中文；§8 加对应表测试 |
| P3-12 | §5.1 明确候选级下载/校验/翻译失败只记 warning、不产生文件 outcome，全部候选/档失败才把该文件置 `failed`；§5.2 明确 200,000 字符是**单块**上限，单候选翻译失败按 §5.1 回退下一候选；§8 加「首候选翻译失败→下一候选成功→无 failed」用例 |
| P3-13 | §4 文件清单补 `state.py`（`SubtitleSourceState` 定义处）；§5.3 `rules` 改用 `await parse_rules.for_library(media.library_id)`（避开 `Library.id` 可选）；§6 设置页字段补 `quota_cooldown_seconds`；§5.4 `consume_path` 统一表述为实际落盘目标字幕文件路径（非 `link_path` 本身） |
| P3-14 | §5 第 4 步 skip 检测目录补目标目录：目标文件存在，或视频目录/目标目录（不同时）经 `discover_subtitles` 命中属于该视频的字幕；无番号多视频同目录的 `_belongs` 歧义沿用整理发现既有口径（列为非目标）；§8 加链接/自定义目录不同名字幕与无番号歧义用例 |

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
- 字幕时长校验（不做；仅番号 / 结构与编码校验）；
- 质量过滤（调研所列「过滤 Draft/Wrong/低可靠性、混语/乱码、Transub 机器生成」本次均不做；仅做番号/编码/SRT 结构校验与 `allow_machine_translated` 开关）。
- 不改进 `organize/subtitles.py::discover_subtitles` 对「视频与同目录字幕都无番号」时按 CD 归属的既有回退口径（整理发现与字幕跳过判定同源沿用）。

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
- 网络：`WebClient.request(method, url, *, headers=None, cookies=None, data=None, json=None, use_proxy=True, timeout=None, allow_redirects=True, ok_statuses=None, max_attempts=None, egress=None, stream=False)` 已支持 `headers`/`cookies`/`stream`（流式响应 `resp.aiter_content()`、收尾 `self._close(resp)`）；现有 `WebClient.download(url, dest, *, use_proxy=True, egress=None, max_bytes=None) -> bool`（经 `_download_bounded`）**不接受 `headers`/`cookies`**，也不存在 `download_file`；字幕源所需的带 Cookie/Referer 有界流式下载需新增公开 `WebClient.download_bounded(...)`（§4.3）；`net/http.py::RateLimiters/HostCooldowns` 的 host 集合来自 `scraping.site_config`（`subtitle` 节不在其中）；`plugins/packaging.py::MAX_ZIP_BYTES = 20 MiB`、`MAX_UNCOMPRESSED_BYTES = 50 MiB` 是有界解压先例。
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
    cooldown_seconds: int = Field(60, ge=0, le=3600)          # 突发断连/失败后的冷却时长
    quota_cooldown_seconds: int = Field(3600, ge=0, le=86400) # 配额限额页触发后的冷却时长 (仅 avsubtitles 用)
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

- 校验：`sources` 中 `id` 唯一、`kind` 与内置值一致（`id` 与 `kind` 一一对应，不允许同 kind 多实例）；`cookie` 归一（strip、空→None；单行 ASCII、≤8192 字符）；`cookie` 仅 `kind="avsubtitles"` 合法、`allow_machine_translated` 仅 `kind="subtitlecat"` 合法（模型校验拒绝其余组合）；`allow_download` 模型默认 False（内置默认里 subtitlecat 设 True）。
- **robots 合规（P1-01）**：AVSubtitles 的 robots.txt `Disallow` 下载端点（见 §2）。规则：
  - 一个源参与字幕任务的判据是 **`enabled` 且 `allow_download`**；两者都真才发请求（搜索与下载都不请求）。
  - 内置默认：`avsubtitles.enabled=False` 且 `allow_download=False`；`subtitlecat.allow_download=True`（robots 允许，用户只需开 `enabled`）。
  - 设置页 AVSubtitles 卡片在「允许下载」旁显示警示文案：「AVSubtitles 的 robots.txt 禁止其下载与翻译端点（/download_page.php、/download_sub.php）；勾选并启用即表示你已知悉并自行承担该限制」；用户文档与 `docs/dev/decisions.md` 明写该取舍（用户裁定：保留 + 显式确认）。
- **cookie 脱敏（P1-02，三处落点）**：
  1. `observability/redact.py::redact_hot`：把 `subtitle.sources[*].cookie` 有值时替换为 `"***"`（复用 `scalar secret` 分支的键名判定）；`needs_secrets_file`：存在非空 `subtitle.sources[*].cookie` 时返回 `True`（使 `include_secrets` 旁路密文可用、`config.hot.json` 不含明文）。
  2. `api/routes/config.py`：GET `/config` 与 PATCH `/config` 的响应中 `subtitle.sources[*].cookie` **不回显原值**：已配置返回掩码 `"***"`，未配置返回 `null`。写入归一（PATCH 前预处理，只作用于 `subtitle` 节）：
     - `config.preview` 的 `_deep_merge` 只做两级合并，`subtitle.sources` 是列表 → patch 里的列表**整体替换**已存列表；前端按整段回传 `subtitle.sources`。
     - 归一 helper 按 **来源 `id`**（不是数组下标）匹配当前已存配置：条目 `cookie == "***"` 且 id 存在 → 回填已存 cookie；`cookie` 缺失/null/`""` → 清除；其它字符串 → 设为新值；id 不在 patch 列表里的来源即被删除（其 cookie 随之丢弃）；patch 里出现未知 id + `"***"` → 422 校验错误。
     - 同样按 id 匹配使「来源顺序变化」不影响 cookie 回填；来源可增删；`subtitle` 节不在 patch 中则不变。
     - 不改既有 `api_key` 等字段行为。
  3. 测试覆盖：`redact_hot` / `needs_secrets_file` 表测试；`build_record_zip` 默认导出不含明文 cookie；`include_secrets=True` 可用；GET/PATCH `/config` 不回显且能清除；来源顺序变化/删源/清空/配置重载后的回填与清除。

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
    raw_language: str | None = None                # 来源声明的原始语言码 (UI 展示)
    files: list[SubtitleFileOutcome] = Field(default_factory=list)
    skipped: Literal["no_media", "no_candidate", "llm_unavailable"] | None = None
```

结果字段赋值表（P3-06）：

| 档 | source | language | origin | translated | raw_language |
|---|---|---|---|---|---|
| 原生中文 | 候选 `source_id` | 候选 `language`（`ZH`/`ZH_CN`/`ZH_TW`） | `NATIVE_CHINESE` | false | 候选 `raw_language` |
| 外语原轴翻译 | 候选 `source_id` | 目标语言（`language_preference` 的 `ZH_CN`/`ZH_TW`） | `NATIVE_FOREIGN`（候选的类别，不新增 `TRANSLATED` 值） | true | 候选 `raw_language` |
| 站点机翻 | 候选 `source_id` | 候选 `language` | `MACHINE` | false | 候选 `raw_language` |

- `origin` 描述**候选**来自哪一档；`translated` 单独记录是否经过 LLM。前端按 `origin`+`translated` 区分「原生中文 / 外语原轴·应用时翻译 / 站点机翻」。

- `TaskType` 新增 `SUBTITLE_FETCH = "subtitle_fetch"`；`_EXCLUSIVE_FIELDS[TaskType.SUBTITLE_FETCH] = "metadata_id"`（int 键，符合只认 JSON 整数键的现状）。
- **内部任务（P2-01）**：`SUBTITLE_FETCH` **不加入** `TaskSubmission` / `RoutineSubmission`（不能经 `POST /tasks` 手动提交）；仅通过专用端点（§6）与 retry 入队。`build_handlers` 注册 handler；`TaskResultPayload` 加入 `SubtitleFetchResult` 并在 `tests/handlers/test_protocol.py` 补结果用例（否则详情静默为空）。
- **handler 注入（P3-08）**：`SubtitleFetchHandler` 构造参数 = `repo`、`hot`（当前 `HotSettings`，`build_handlers` 已有）、`web_client`、`safe_dirs`、`parse_rules`（`ParseRuleProvider`，调 `await parse_rules.for_library(library_id)`）、`translator`（`LLMTranslator | None`，复用 `build_handlers` 里现有 `build_translator(...)` 产出）、`subtitle_source_state`（§4.4）、`placeholder_specs`（`factory.placeholder_specs`，调用取当前映射，同 `OrganizeHandler` 的注入方式）。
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

`crawlers/subtitle/`：`models.py`（`SubtitleCandidate`/`SubtitleLanguage`/`SubtitleOrigin`/`SubtitleFile`）、`base.py`（`SubtitleSource` ABC）、`avsubtitles.py`、`subtitlecat.py`、`validator.py`、`state.py`（`SubtitleSourceState`）。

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
- 每源实例持有本源的 `AsyncLimiter(1, 1/rate_limit)`（按 §3.1 配置）；冷却状态由 handler 侧查 `SubtitleSourceState`（§4.4），源本身不持有全局状态。

### 4.1 AVSubtitles 源（`avsubtitles.py`）

- `search(number)`：`GET /search_results.php?search=<number>`（查询番号形态：保留连字符；FC2 用 `FC2-<id>` 形）→ 仅取番号精确匹配的 movie 条目（按 slug/标题中提取的番号归一化相等）→ `GET /movie<id>/<slug>` → 解析 `/subtitles/<lang>/<subid>` 列表 → 返回候选（`language` 映射：`zh`→ZH、`ja`→JA、`en`→EN…；`origin`：中文→NATIVE_CHINESE，`ja`/`en`→NATIVE_FOREIGN；`ref={"movie": "/movie<id>/<slug>", "lang": "<lang>", "subid": "<subid>"}`；`title` 取条目名；`fmt` 非 `srt` 的候选过滤掉）。
- `download(candidate)`：按 `ref.movie` 取字幕详情页（同会话）→ 取隐藏字段 `subid` + `revid` → `GET /download_page.php?subid=&revid=` → `GET /download_sub.php?subid=&revid=`（带 Referer、同 cookie/会话）→ zip 解压（§4.3）→ 取内部 `.srt`。
- 限流/冷却：匿名每日 5 次；识别限额页（HTML 含 `Due to abuse, a download limit`）→ 设置本源配额冷却（§4.4），抛明确错误：「今日匿名下载额度已用完/受限；在设置填写并保存 AVSubtitles Cookie 后立即生效，或稍后再试」（不承诺具体剩余次数/重置时刻）。
- 传输：TLS 断连/超时 → 退避重试 2 次（如 1s/2s）→ 仍失败 → 设本源短冷却并向上报错。
- 未勾 `allow_download` 时该源不参与（不构造请求）。
- **robots 记录**：下载端点被 Disallow——见 §3.1 的显式确认开关与文案。

### 4.2 SubtitleCat 源（`subtitlecat.py`）

- `search(number)`：`GET /index.php?search=<number>` → 解析 `/subs/<folder>/<file>.html` 条目 → **按番号精确匹配过滤**（剔除 `SSIS-328-123` 类噪声）→ 解析该条目页语言文件链接（`<name>-<lang>.srt` 与原轴 `-orig.srt`）→ 返回候选（`language` 由文件名 lang 归一；**`-orig.srt` 文件名无语言码**，用 `utils/language.py` 的最小启发式采样正文前 2000 字判定：含假名→JA、含汉字且无假名→ZH、含拉丁字母→EN、其它→OTHER（`raw_language="orig"`）；拉丁字母判定用新增 `has_latin`（拉丁字母区间 `[A-Za-z\u00c0-\u024f\u1e00-\u1eff]`，不用任意文字的 `has_letter`，因此韩文/西里尔文原轴落 OTHER）；判不准时按 OTHER 且不作为原生中文候选；`machine` 候选仅当 `allow_machine_translated` 为真时返回，`origin=MACHINE`；`ref={"folder","name","lang"}`）。
- `download(candidate)`：`GET /subs/<folder>/<name>-<lang>.srt`（或 orig）。
- 限流：突发请求断 TLS → 退避重试 2 次；仍失败 → 本源冷却 `cooldown_seconds` 并记警告。

### 4.3 校验与上限（`validator.py`，P2-09）

- **下载上限**：新增公开方法 `WebClient.download_bounded(url, dest, *, headers=None, cookies=None, use_proxy=True, egress=None, max_bytes) -> bool`（扩展现有 `_download_bounded`：用 `request(..., stream=True, headers=, cookies=)` + `resp.aiter_content()` 边收边写，超限中止，收尾 `_close`）；字幕源用它做有界流式下载（`MAX_SUBTITLE_DOWNLOAD_BYTES = 10 MiB`）；下载先写临时文件，失败/超限时删除临时文件，成功后读取并校验再落目标。现有 `WebClient.download(url, dest, *, use_proxy, egress, max_bytes) -> bool` 无 headers/cookies 形参（§2），字幕源不使用它。
- **zip 上限**：仅 `.srt` 成员被接受；zip 内条目数 ≤ 16、总解压字节 ≤ 10 MiB、成员名不得含 `..`/绝对路径；必须恰有 1 个 `.srt` 成员（没有或 >1 拒绝）。SubtitleCat 直接下载的文本走同一内容校验（无 zip）。
- **编码**：依次尝试 UTF-8(with BOM)/UTF-8/GB18030/Big5/Shift_JIS/EUC-JP，首个可无错解码的采用并转成 UTF-8 字符串；全部失败拒绝。
- **内容**：非空；去 BOM/前导空白后不得以 `<html`/`<!doctype` 开头；必须含至少一条 SRT 时间码（`\d{2}:\d{2}:\d{2}[,.]\d{3} --> `）行；否则拒绝。
- **番号精确**：候选在 `search` 阶段已按番号归一（去分隔/大小写）精确比对目标番号；不匹配的丢弃。
- **格式**：仅 `srt`；候选 `fmt` 或实际成员非 `.srt` 拒绝。

### 4.4 限流与冷却状态（P2-10）

- 每源 `AsyncLimiter(1, 1/rate_limit)`（配置在 §3.1）。
- **状态归属（P2-10）**：`SubtitleSourceState` 定义在 `crawlers/subtitle/state.py`；`AppRuntime` 新增会话级字段 `subtitle_source_state: SubtitleSourceState`（`app/runtime.py`；与 `translation_cache`/`translation_coalescer` 同层），bootstrap 创建一次；`build_handlers(...)` 新增参数 `subtitle_source_state` 并传给 `SubtitleFetchHandler`；`_rebuild()` 每次重建把**同一实例**传入（热重载保留冷却状态），进程重启清空。
- **冷却按 Cookie 指纹区分（P2-12）**：状态按 `source_id` 存 `(cooldown_until: float, cookie_fp: str)`，`cookie_fp = sha256(cookie.encode()).hexdigest()`，匿名用 `cookie_fp="anon"`（不存明文）。接口：`is_cooling(source_id, *, cookie: str | None) -> bool`（指纹不符即视为未冷却）、`cooldown(source_id, seconds, *, cookie: str | None) -> None`、`clear(source_id) -> None`、`reconcile(cookies: Mapping[str, str | None]) -> None`（清除指纹与当前配置不符的源冷却）。`_rebuild()` 用新 `hot.subtitle.sources` 调 `reconcile`：保存/更换/清除该源 Cookie 后冷却即失效，下一任务可用新 Cookie 立即重试；`is_cooling` 的指纹校验再兜一层。
- AVSubtitles 配额冷却：触发限额页 → `cooldown(source.id, quota_cooldown_seconds, cookie=source.cookie)`（§3.1 配置字段，默认 3600s，`ge=0 le=86400`；保守，不依赖站点未验证的重置时区）；UI 文案不显示倒计时/剩余次数，仅提示可填 Cookie 解除（保存后按上条指纹口径立即生效）。
- 突发断连：重试 2 次仍失败 → `cooldown(source.id, cooldown_seconds, cookie=source.cookie)`（§3.1 默认 60s）。
- 冷却/限流与现有 `net/http.py` 的 `RateLimiters/HostCooldowns` 独立（后者 host 来自 `scraping.site_config`，`subtitle` 不在其中）。

## 5. 处理流程

`SUBTITLE_FETCH` handler（`handlers/subtitle_fetch.py`）：

1. `metadata = repo.get_metadata(metadata_id)`；无 → `TaskResult(success=False, error="元数据 X 不存在")`。
2. `media_files = repo.get_media_by_metadata_id(metadata_id)`（按 `metadata_id` 取全部）；为空 → 成功 + `skipped="no_media"`。
3. 生效选项：`existing_policy` / `translate_foreign` 按 §3.3 规则；配置可参与源 = `sources` 中 `enabled && allow_download` 者；可用源 = 其中 `not subtitle_source_state.is_cooling(source.id, cookie=source.cookie)` 者。无可用源时区分原因：配置可参与源为空 → `TaskResult(success=False, error="未启用可用字幕源")`；存在配置可参与源但全部冷却中 → `TaskResult(success=False, error="字幕源冷却中，请稍后再试或更换/填写 Cookie")`。
4. 逐 `MediaFile` 解析目标路径（§5.3）并判定 skip：`existing_policy=skip` 时，仅在**目标文件已存在**，或 `await discover_subtitles(Path(media.path), library.subtitle_extensions, file_info)` 返回非空（扫描视频目录），或目标目录 ≠ 视频目录时 `await discover_subtitles(target_path, library.subtitle_extensions, file_info)` 返回非空（扫描链接/自定义目标目录；以目标路径为锚，`discover_subtitles` 只取 `parent` 且排除锚自身）→ 该文件 outcome = skipped("existing")。命中判据为属于该视频自己的字幕（`organize/subtitles.py::discover_subtitles` 的番号+CD 配对；无番号多视频同目录的 `_belongs` 歧义沿用该函数既有口径，见 §1 非目标）。**不使用目录级 `media.has_external_subtitle`**（同目录其它影片的字幕会造成误判；该列只作为 UI 无字幕筛选标记与刷新写入）。记录需要写入的文件集合；全部 skipped → 成功 + `files=[...skipped]`。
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
3. 同一候选下载/校验/**翻译**失败：记 warning，继续该档下一个候选；某档全部失败则进入下一档。候选级失败只记日志（warning），**不产生**文件 outcome；仅当所有候选/档均失败时，该文件最终 outcome = `failed(reason=…)`；若后续候选成功则该文件 outcome = `written`，`files` 只有该最终状态（不出现中间 failed）。
4. 多集共用同一候选（同一番号）；目标路径逐文件各自解析。

### 5.2 AI 翻译细节

- 复用 `LLMConfig` 的模型/限速设施；在 `llm/translator.py` 新增 `LLMTranslator.translate_subtitle(text: str, target: Language) -> str | None`：固定内置 system prompt（「把字幕翻译为{target_lang}，保留 SRT 序号与时间轴结构，只输出译文」），**不使用** `MetadataField` / `field_prompts` / `translate_fields` / `field_language`；**不使用**译文缓存与合并器（避免改 `MetadataField` 类型与缓存表）。
- 翻译目标 = `subtitle.language_preference`（`Language.ZH_CN` / `ZH_TW`）
- 分块：按 SRT cue 边界（空行）分组，每块 ≤ 200 cue（`SUBTITLE_TRANSLATE_CHUNK_CUES=200`）且**单块**字符 ≤ 200,000（`SUBTITLE_TRANSLATE_CHUNK_CHARS=200000`；是单 chunk 上限而非整份字幕上限，整份按 cue 分块后逐块检查，单块超限即该候选翻译失败）；逐块翻译后按 cue 重拼；任一块返回空/异常 → 该候选翻译失败、**不落盘**，按 §5.1 回退下一候选；全部候选失败时该文件最终 outcome = `failed`。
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
| `link_dir` / `link_name` | `media.link_path` 非空**且其磁盘文件存在**时取该路径 parent / stem；否则 None（回退视频侧，同 NFO 重写读取侧口径 `api/routes/metadata.py::_rewrite_media_nfo`） |
| `source_path` | `Path(media.path)` |
| `file_info` | `parse_file_info(media.path, has_external_subtitle=media.has_external_subtitle, rules=await parse_rules.for_library(media.library_id))`（与整理/附件写入同源，按库识别词；用 `media.library_id` 避开 `Library.id` 可选类型） |
| `safe_dirs` | 与整理入口相同的 `safe_dirs` |
| `actor_genders` | 与整理入口同源（`repo.get_actors_by_names(metadata.actors)` 的 gender 字典） |
| `naming` | `ConfigResolver(config, repo).resolve(NamingConfig, scope=library, library=library)`（与 `resolve_effective_config` 的 naming 层同一调用） |
| `placeholders` | 与整理入口同源（插件占位符规格） |
| `category_mapping` / `category_rules` | 取自上面的生效 `naming` |

- `repo.get_library(media.library_id)` 返回 None → 该文件 outcome = `failed(reason="媒体库不存在")`。
- 落盘：`skip` 时目标已存在或被占用 → 记 skipped；`overwrite` 时直接写目标（同目录临时文件 + `os.replace` 原子替换目标文件），**不走 `place_subtitles` 的冲突判定**；仅替换目标 `.srt` 本身，不动其它文件。
- 清洗来源文件名：统一用 `<video_stem>.srt` 作为 `subtitle_source`（去掉 `www-avsubtitles-com++BOT++` 等站内后缀/编号）。
- 安全：`resolve_subtitle_path` 自身对路径的 `safe_dirs` 校验沿用（越界拒绝 → outcome failed）。

### 5.4 落盘后刷新标记

- `handlers/_common.py::refresh_external_subtitle(repo, media, library, *, consume_path: Path | None = None)` 扩展：默认 `None` 只查 `Path(media.path)` 目录（既有行为不变）；传入 `consume_path`（**实际落盘的目标字幕文件路径**，链接模式下位于 `media.link_path` 所在链接目录，不是 `media.link_path` 本身）时同时检测写入侧目录与视频目录，任一命中即写回 `True`（P2-11：原实现只扫 `media.path`，链接模式写到链接目录会漏）。
- 任务对每个 written 文件调用 `refresh_external_subtitle(repo, media, library, consume_path=written_path)`（`written_path` 为该文件实际落盘的目标字幕文件路径）；异常记 warning 不使任务失败。
- 链接模式写链接目录后须点亮标记；`link_path` 陈旧/不存在时按 §5.3 回退视频侧写入，`consume_path` 即该回退路径。

## 6. 入口与 API

- 单条：`POST /metadata/{metadata_id}/subtitle`（body 可选 `existing_policy` / `translate_foreign`）→ 提交 `SUBTITLE_FETCH` 任务 202（返回任务）。
- 批量：`POST /metadata/batch/subtitle`：body `{ids: list[int]（1..1000）, existing_policy?: …, translate_foreign?: …}`；`unique_ids` 去重 → `get_metadata_by_ids` → `missing` 计数 → `repo.create_tasks(TaskType.SUBTITLE_FETCH, payloads)` → 返回 `submitted/missing/skipped/task_ids`（仿 `batch_scrape_metadata`）。
- 前端（P2-02）：
  - 元数据详情页：加「补字幕」按钮（提交单条任务）。
  - 元数据列表（媒体表）：加「补字幕」批量操作（`useIdSelection` 同 `batch/scrape` 模式）。
  - 设置页新增「字幕」区：sources（启用/允许下载/cookie/allow_machine_translated/use_proxy/rate_limit/cooldown_seconds/quota_cooldown_seconds）、`translate_foreign_subtitles`、`language_preference`、`existing_policy`；AVSubtitles 允许下载旁的 robots 警示文案；cookie 输入保存后不回显。
  - 任务类型穷举：`web/src/lib/exhaustive-maps.ts::TASK_TYPES`、`web/src/lib/task/display.ts::TASK_ICONS`；`web/src/components/task/task-result-panel.tsx` 的 `switch (result.type)` 新增 `subtitle_fetch` 分支（展示 source/language/origin/translated/files/skipped）；i18n `tasks.json`（zh-CN + en）补 `filters.subtitle_fetch` 与结果/跳过文案。
  - `api/routes/tasks.py::_task_titles` 对 `SUBTITLE_FETCH` 返回对应元数据的番号（批量取 `metadata.number`，仿现有批量查库）。
- 生成物：`just generate` 重生成 OpenAPI/TS client。

## 7. 错误处理与成功语义

| 场景 | TaskResult.success | error | result.skipped | files |
|---|---|---|---|---|
| metadata 不存在 | False | "元数据 X 不存在" | — | [] |
| 无 `enabled && allow_download` 的源 | False | "未启用可用字幕源" | — | [] |
| 有配置可参与源但全部冷却中 | False | "字幕源冷却中，请稍后再试或更换/填写 Cookie" | — | [] |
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

- 源单测（fixture HTML）：AVSubtitles search 解析与精确番号过滤、download 流程（详情页→download_page→download_sub，zip 解压、`subid`/`revid`、同会话）；下载请求携带 Cookie/Referer；超限中止并清理临时文件；SubtitleCat search 解析与精确过滤、download；`-orig.srt` 语言判定表（假名→JA、汉字无假名→ZH、拉丁→EN、韩文→OTHER、西里尔文→OTHER）；限额页识别；TLS 断连重试。
- 校验：编码探测、HTML 拒绝（BOM/空白前缀）、SRT 时间码校验、空内容、zip 上限/条目数/成员名/多 `.srt` 拒绝、超大下载（`download_bounded` 的 `max_bytes`）拒绝并删除临时文件、非 `.srt` 拒绝。
- 选择与回退链：跨源（AVSubtitles 只有外语、SubtitleCat 有中文 → 选中文）；原生中文偏好排序（`ZH_CN` 偏好下 `ZH_CN` > `ZH` > `ZH_TW`）；`translate_foreign` 开/关、LLM 不可用 → `llm_unavailable`；站点机翻档；候选下载失败落到下一个；首个翻译候选分块失败 → 下一候选成功 → 文件 `written` 且无 `failed` outcome；全部候选失败 → 该文件 `failed`。
- 生效选项：配置 true/请求省略 → 生效；配置 false/请求显式 true → 生效；批量带覆盖字段。
- 逐文件：同目录 A 有字幕、B 无字幕 → B 不被 skip（A 使 `has_external_subtitle` 为真也不影响 B）；目标已存在 skip；`discover_subtitles` 命中自身字幕（番号+CD）skip；链接/自定义目标目录已有不同名但属于该视频的字幕 → skip；无番号多视频同目录歧义沿用既有 `_belongs` 口径（用例记录行为）；overwrite 原子替换；多集多文件独立 outcome；无媒体文件 `no_media`。
- 结果字段：三档 `source`/`language`/`origin`/`translated`/`raw_language` 按 §3.3 赋值表逐一断言。
- 路径/命名：全局模板、库级 `subtitle_template` 覆盖、`ConfigResolver` 生效配置、链接模式 `link_dir/link_name`、自定义占位符；`link_path` 非空但磁盘文件不存在 → 回退视频侧；`repo.get_library` 返回 None → 文件 failed。
- 刷新标记：视频侧字幕命中写回 True；链接模式写链接目录后点亮；`link_path` 陈旧回退视频侧；`refresh_external_subtitle` 的 `consume_path` 同时检查两目录且默认行为不变。
- 任务接线：`TaskResultPayload` 校验（`tests/handlers/test_protocol.py`）、`build_handlers` 注册、`SUBTITLE_FETCH` 不可经 `POST /tasks` 提交、retry 克隆、`_EXCLUSIVE_FIELDS` 去重、`_task_titles`。
- 脱敏：`redact_hot`/`needs_secrets_file` 表测试、`build_record_zip` 默认导出不含明文 cookie、`include_secrets=True` 可用、GET/PATCH `/config` 不回显且可清除。
- 限流/冷却：`SubtitleSourceConfig` 校验（`quota_cooldown_seconds` `ge=0 le=86400`、`extra=forbid`）；per-source rate limit；冷却跳过（不发请求）；AVSubtitles 限额冷却用 `quota_cooldown_seconds`；SubtitleCat 断连冷却用 `cooldown_seconds`；`AppRuntime` 同一 `SubtitleSourceState` 跨 `_rebuild()` 保留，重建 handler 后冷却仍生效；匿名限额冷却 → 保存 Cookie 触发 `apply_rebuild`（`reconcile`）→ `is_cooling` 为 false 且下一任务调用该源；换回匿名不复活旧冷却；`未启用` 与 `全部冷却中` 两种 error 区分。
- robots：默认配置（avsubtitles enabled=false + allow_download=false）不发起下载端点请求；源启用但未允许下载时**不参与（不发请求）**；设置页与文档文案存在。
- 前端：`pnpm check`（tsc + i18n:ci）；`task-result-panel.tsx` 新分支渲染；`tasks.json`（zh-CN + en）键齐全。
- 协议：`TaskType`/`TaskResultPayload` 新增对前端 exhaustiveness 的影响测试（编译期由 `TASK_TYPES`/`TASK_ICONS` 保证）。

## 9. 文档

- `docs/dev/crawlers.md`：字幕源能力（`SubtitleSource` 接口、内置两源、校验、番号形态/过滤、robots 限制与 `allow_download`），以及 `WebClient.download_bounded` 有界流式下载入口。
- `docs/dev/config.md`：`subtitle` 配置节与 cookie 脱敏（响应掩码 + 记录脱敏）。
- `docs/dev/api.md`：`POST /metadata/{id}/subtitle`、`POST /metadata/batch/subtitle`。
- `docs/dev/task-system.md`：`SUBTITLE_FETCH` 内部任务、注册、结果联合与互斥。
- `docs/dev/llm.md`：`translate_subtitle` 入口、固定字幕提示词与元数据提示词隔离、分块与失败语义。
- `docs/dev/observability.md`：字幕 cookie 在任务记录/导出中的脱敏。
- `docs/user/`（字幕说明页或 `scraping.md`）：如何配置字幕源与 Cookie、AVSubtitles robots 限制与显式确认、AI 翻译、入口。
- `docs/dev/decisions.md`：更新「字幕刮削：优先级低，近期不实现（#73）」为已纳入；记录「AVSubtitles robots 下载端点限制 → 保留但显式确认」决策。

## 10. 迁移

无 schema 变更（新增配置节、枚举值、任务类型、结果模型均为代码常量；`HotSettings` 新增 `subtitle` 节需 `just generate` 重生成 TS client）。
