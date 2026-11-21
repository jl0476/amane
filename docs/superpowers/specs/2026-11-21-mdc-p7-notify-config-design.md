# P7 出站通知 (飞书) 与 MDC 配置搬迁 — 设计规格

## 1. 目标

1. Amane 增加**出站通知**能力: 刮削任务终态 (成功 / 失败) 可向配置的 HTTP 端点发送通知, 覆盖 MDC 的 Webhook 功能 —— 用户当前用它在刮削失败时发飞书群通知.
2. 把 MDC 的实际配置 (`/data/u01/docker_data/mdc/config/config.json`) 搬迁到 Amane 部署实例 (`/data/u01/apps/amane/data/config.toml` 与识别词表), **内容路由 (`scraping.content_routes`) 的站点顺序保持现状不动** (用户明确).

## 2. MDC Webhook 语义 (逆向)

来源: `.research/mdc/mdc_settings.json` 的 Webhook 页文案、实例配置 `webhook` 节、符号表 `api/config/webhook`.

- 全局开关 `enabled`; endpoint 列表, 每项: `name` / `method` (POST/GET/PUT/PATCH) / `url` / `on` (触发事件: `finished` 刮削成功 / `failed` 刮削失败) / `categories` (触发分类, 不勾选 = 全部; 值为分类显示名) / `headers` / `body_template` (Jinja2) / `timeout` (秒).
- Body 模板变量 (MDC 文档): `event` (finished/failed), `timestamp` (完成时间), `started_at` (开始时间), `task_id`, `duration` (耗时秒数), `source_path`, `target_path`, `error_message`; 刮削数据: `number`, `title`, `actor`, `first_actor`, `category`, `subtitle`, `mosaic`, `resolution`, `tags`, `outline`, `thumb`, `poster`.
- 变量不存在时渲染为空字符串 (Jinja2 Undefined); URL 同样支持模板变量.
- 实例配置: 1 个飞书 endpoint (`msg_type: text` 自定义机器人), `on: ["failed"]`, `categories: ["日本有码"]`, timeout 10, body 为既有的失败通知模板.

## 3. 设计

### 3.1 配置节 `notifications`

`HotSettings` 新增 `notifications` 节 (热配置, 与 MDC 的 webhook 同为运行时可改):

```python
class NotificationEndpoint(BaseModel):
    name: str = ""
    method: Literal["POST", "GET", "PUT", "PATCH"] = "POST"
    url: str
    """目标 URL; 支持 Jinja2 模板变量 (§3.3)."""
    events: set[Literal["finished", "failed"]] = {"finished", "failed"}
    """触发事件; SCRAPE 任务到达对应终态时发送."""
    categories: set[ContentType] = set()
    """触发的内容类型过滤; 空集 = 全部. MDC 的分类显示名经搬迁映射为 ContentType 枚举值."""
    headers: dict[str, str] = {}
    body_template: str | None = None
    """Jinja2 模板; None = 不带 body (GET). 变量集见 §3.3."""
    timeout: float = Field(default=10.0, ge=1.0, le=60.0)
    use_proxy: bool = False
    """出站是否走 network.proxy. 默认直连 —— 通知目标是公网 API (飞书), 刮削代理不适用."""

class NotificationsConfig(BaseModel):
    enabled: bool = False
    endpoints: list[NotificationEndpoint] = []
```

- `categories` 用 `ContentType` 枚举值 (与 Amane 的类型体系一致), 不引入 MDC 的分类显示名 —— 搬迁时 `日本有码 → censored`.
- 方法为 GET 时不发送 body (`body_template` 忽略).
- 校验: `body_template` 非空时必须可被 Jinja2 沙箱环境编译 (语法错误拒绝保存), 与 naming 模板的保存校验同策略.

### 3.2 发送器与挂钩点

新模块 `src/amane/notifications/notifier.py`:

- `TaskNotifier`, 构造持有 `Repository` 引用与热配置读取回调 (与 worker 的 `_get_hot` 模式一致, 热重载即时生效).
- worker 在 SCRAPE 任务到达终态后调用 `notify_task_finished(task, *, success, error, started_at, duration)`: 成功 (`complete_task_with_followups` 落库后, 含其自身抛错转 `fail_task` 的分支) 与执行失败 (`fail_task`) 挂钩; 取消分支 (CancelledError → CANCEL_ERROR) 不挂钩.
  - 过滤: `notifications.enabled` 且 endpoint 的 `events` 含本次终态.
  - 变量构造: worker 已有 `task_id` / `started_at` / `duration` / `error`; `source_path` / `number` / `content_type` / `title` 经 repository 按 `media_file_id` / metadata 查询补齐 (查询失败按缺变量处理, 不阻断).
  - 渲染: URL 与 body 各自 Jinja2 渲染 (SandboxedEnvironment, 未定义变量输出空串 —— 与 MDC 语义一致); `timestamp` 为渲染时刻.
  - 发送: 复用 `WebClient.request` (出站栈自带日志与超时), `use_proxy` 按配置; `max_attempts=1` (通知不重试, 失败仅记 warning) —— 与 MDC 的通知语义一致, 失败不影响任务状态.
- **body 契约**: body 模板渲染后的文本经 `data=` 原文发送 (不经 `json=` 参数 —— 那会再把字符串 JSON 编码一次, 飞书收到的是字符串字面量), 并内置默认头 `Content-Type: application/json` (MDC 的实例 headers 为空仍可用, 说明 默认头由服务端内置); endpoint `headers` 可补充覆盖.
- **挂钩位置在 worker 终态分支** (成功落库之后 / 执行失败 `fail_task` 之后), 不侵入 handler —— SCRAPE 的失败有三种形态 (无来源 / 未找到元数据 / 崩溃), handler 内挂钩会漏掉崩溃形态. 取消分支与领取期前置失败不挂钩 (见通知语义边界).

**通知语义边界**: 仅 `finished` 与 `failed` 两种事件挂钩. 取消分支 (`CancelledError` → CANCEL_ERROR) 不发通知 (MDC 亦无取消通知; 取消是用户主动行为); worker 领取阶段的两种前置失败 (无处理器 / 参数无效) 不挂钩 —— 它们发生在 `start_time` 建立之前, 无 duration 语境, 且不是刮削本体的失败.
- worker 构造时注入 notifier (bootstrap 组装), notifier 自身无状态, 热配置每次读取.

### 3.3 模板变量集

与 MDC 文档对齐 (Amane 侧全部可构造):

| 变量 | 来源 |
|---|---|
| `event` | 终态: `finished` / `failed` |
| `timestamp` | 渲染时刻 (ISO 8601, 含时区) |
| `started_at` | worker 的任务开始时刻 |
| `task_id` / `duration` | worker 已有 |
| `source_path` | `media_file_id` → MediaFile.path (无关联文件为空) |
| `target_path` | 整理产物路径; SCRAPE 阶段无 (空) |
| `error_message` | 失败时的 error; 成功为空 |
| `number` / `content_type` | payload |
| `title` / `actor` / `first_actor` / `tags` / `outline` | metadata (查询失败按缺变量) |
| `category` / `subtitle` / `mosaic` / `resolution` | `media_file_id` → `parse_file_info` 相位解析 (`subtitle` / `mosaic` / `definition`), `category` 经 naming 映射; MDC 飞书模板未用到 |

未实现的 MDC 变量 (`thumb` / `poster` 资源 URL): SCRAPE 已把资源 URL 落库, 后续可补 —— 首版不实现 (MDC 的飞书模板未用到), 记录于非目标.

### 3.4 飞书语义

飞书自定义机器人要求 `msg_type: text` 与 `content` 字段, 由 body 模板表达 —— 通知端点**不内置飞书格式**, 与 MDC 一样由模板承载 (用户可改). 内容含中文, 发送时请求头内置 `Content-Type: application/json` (endpoint `headers` 可补充覆盖).

## 4. MDC 配置搬迁清单

执行方式: 迁移脚本读取 MDC 的 `config.json` (含凭据), 直接写部署实例的 `config.toml` 与识别词表 —— **凭据只在两台本机文件之间流转, 不进入仓库、不在对话回显**. 内容路由顺序保持现状 (用户明确).

| MDC | Amane | 值的处理 |
|---|---|---|
| `proxy.proxy` / `timeout` | `network.proxy` / `network.timeout` | 直写 |
| `naming.folder` + `naming.file` | `naming.video_template` (syntax 保持 native) | **按 Amane 语义重写, 非原文拼接**: MDC 的 `mosaic` 是中文展示值而 Amane 是英文枚举值, `subtitle` / `resolution` 在 Amane 无同名变量 (对应 `sub?`="C" / `def?`). 重写为两段复现 MDC 布局 (目录段 = folder 模板的中文显示值, 文件段 = file + 视频命名后缀): `【{actor}】{number}[-{mosaic?|censored=,uncensored=无码,cracked=无码破解,leaked=无码流出}][-{sub?|C=中字}][-({def?|1080p=1080P,720p=720P})]/{number}{mosaic?|censored=,uncensored=,cracked=-U,leaked=-L}{sub?|C=-C}.{ext}` (native 值映射语法; 目录段映射取 `naming.prefixes` 显示值「无码/无码破解/无码流出」, 文件段映射取 `naming.suffixs` 的短标记「-U/-L/-C」与 `has_subtitle="-C"`; censored/普通无码条目文件名回退为纯番号, 与 MDC 一致)
| `naming.category_mapping` | `naming.category_mapping` | 8 键映射为 ContentType 7 键 (`unknown` 丢弃) |
| `nfo.*` | `nfo.*` | 逐字段映射 (enable_* 前缀去除); `add_part_to_title` / `add_translated_by` / `tagline_format` / `additional_tags` / `set_by_*` 无对应, 不搬 |
| `download` 资源开关 | `scraping.download_resources` | MDC: poster/thumb/fanart 开, extrafanart/trailer 关 → `["poster", "thumb"]`. MDC 的 fanart 开关在 Amane **无旋钮** (`DownloadableResource` 仅 thumb/poster/extrafanart/trailer; fanart.jpg 整理时由 thumb 推导) —— 较现状去掉 extrafanart |
| `download.crop_*` | `scraping.crop_poster` / 既有裁剪策略 | MDC 关闭独立海报裁剪 (`crop_poster: false`) → 对应开关关闭; 逐类型策略 (Right/None/Face) Amane 按 content_type 内建, 不逐项搬 |
| `provider.configs` 逐源 | `scraping.site_config.<id>` | 仅搬有值的三源: Javbus / Javdb / Javlibrary 的 `cookies` + `user_agent`; Javdb 的 `cooldown_seconds=10` |
| `parser.uncensored_prefixs` | 识别词表 (global scope) | 21 个前缀逐条写入 `NUMBER_KEYWORD` / `uncensored` 全局规则; Amane 的识别词 pattern 只有带 `r:` 前缀才按 RE2 正则编译, 无前缀按**字面子串**匹配 (`^` 会被当字面字符, 永不命中) —— pattern 写作 `r:^(?i)<前缀>` (`(?i)` 保持与字面匹配一致的大小写不敏感语义) |
| `common.file_size_filter` | 建库时的 `min_file_size` | 104857600 字节 (=100 MB); 当前无库, 记录为建库参考值 |
| `common.file_ext_filter` | `watcher.media_extensions` | 补齐 MDC 多出的 6 种: rmvb / webm / mpg / m4v / vob / m2ts |
| `system.openai_*` | `llm.api_key` / `base_url` / `model` + `enabled=true`; `agent.api_key` / `base_url` / `model` | 凭据直写部署 config |
| `system.scrape_thread_count` (=1) | `worker.concurrency` (=1) | 直写 (Amane 默认 10, 漏搬则并发行为显著变化) |
| `provider.default_retry_times` (=0) | `network.max_retries` (=0) | 直写 (MDC 不重试; Amane 默认 2 → 每请求最多 3 次, 不搬则重试行为静默变宽) |
| `system.scrape_timeout` (=600) | — | 不搬: 语义是整个刮削任务的时限, Amane 的 `network.timeout` 是单请求超时, 二者不同层; 刮削管线无任务级时限开关 |
| `metadata.auto_translate_*` | `llm.enabled=true`, `translate_fields=[title, plot]` | MDC 标题与简介都翻译 |
| `metadata.flaresolverr` | `network.browser.backend="solver"` + `network.browser.solver_url` | **Amane 已有 FlareSolverr 兼容集成** (`net/browser.py::SolverBackend`: request.get / 按来源会话复用与串行 / 会话丢失自动重建). MDC 地址含 `/v1` 后缀, Amane 自行拼接 `/v1` —— 搬迁时**去掉后缀**. 源站策略默认 `AUTO`: 直连遇 Cloudflare 挑战自动升级走 solver, 与 MDC 行为一致; 地址写部署 config, 不进仓库 |
| `watermark.*` | `watermark.*` | 见下方映射 |
| `webhook` | `notifications` | 飞书 endpoint 搬迁; `categories: ["日本有码"]` → `categories: ["censored"]` |

**水印映射** (MDC → Amane 语义换算): `enabled=true`; `style=OldRed` → `style="default"` (Amane 内置红字样式, 查找链见 `media/watermarks/__init__.py`); `mode=Clockwise` → `layout="clockwise"`; `scale=9.0` (图高 ÷ 水印高) → `scale=1/9≈0.111` (Amane: 水印高 = 图高 × scale); `start=0` / `offset=0` / `gap=0` 直写 (Amane 允许 gap=0, 直写忠实于 MDC 的「间距 0」); **corners 全相位 `"auto"`** (MDC `watermark_*_fixed=5` 为「自动」—— 直写 Amane 默认 TOP_LEFT 会让 clockwise 退化成全部叠左上); targets: poster/thumb 开、fanart 关 → `{thumb, poster}`; kinds: subtitle/cracked/leaked/uncensored/definition 全开 → 全 true (MDC 的 `watermark_censored=false` 无对应相位 —— Amane 内置无有码角标).

**不搬** (列出有 Amane 对应或有行为影响的键; MDC 的 `naming.prefixes` / `suffixs` 显示值已并入重写模板, 整理输出域属库模型 (P6), 其余为 MDC 内部机制或空值项): `metadata` 节的 `strict_mode` / `image_strict_mode` / `use_title_from_sehuatang` / `use_actor_mapping` / `use_tag_mapping` / `static_data_lang` / `outline_trim_multiple_br` (Amane 全库检索无对应能力; actor/tag 规范化与 outline 清洗为内建行为), `download.hd_poster_amazon` / `hd_poster_tenhow` (MDC 独有高清海报源), `subtitles_folder` (无字幕库检索), `actress` 节 (当前全关), `common.file_sanitize_list` (Amane 的 `parse_file_info` 支持 `escape_strings` 但管线未配置化 —— 记录为后续项), `common.delete_by_*` 源目录自动清理 (P6 设计已裁定不搬), `naming.suffix` / `image_with_prefix` / `category_rules` / `max_folder_length` / `max_actor_count` (Amane 内建或无对应), `proxy.timeout_trailer` (Amane 无独立预告片超时), `naming.title` (MDC 的媒体服务器标题格式, Amane 无对应旋钮), `watermark.resolution_style="Default"` (Amane definition 单 kind 不分档, 行为等价), `watermark.custom_folder=null` (无自定义目录, 等价), `download.thumb_download_strategy` / `common.uncensored_hack_keywords` (Amane 内部机制, 无旋钮), `provider.priorities` (内容路由顺序**不动** —— 用户明确), `provider.series_type_keywords` / `series_type_keywords_in_path` (Amane 无系列识别关键词), `watcher_enabled` / `watch_dirs` (Amane 库模型已覆盖). `nfo` 的 `add_part_to_title` / `add_translated_by` / `tagline_format` / `set_by_*`: Amane `NfoConfig` **同名存在但未接线** (`media/nfo.py` 注明不影响输出; 集合回退链默认等价于 MDC `set_by_series=true` 的行为), 不写值; `additional_tags` 已接线但形状不同 (MDC 逐条目动态开关 vs Amane 静态字面列表), 按现状不动.

## 5. 非目标

- 不做通知的设置界面 (配置文件驱动; UI 后续按需).
- 不做 finished 之外的成功通知模板定制 —— 模板自由, 首版只保证变量集.
- 不做通知发送重试 (MDC 同语义: 失败记日志).
- 不搬高清海报源 / 演员刮削 (MDC 已关).
- 不做 `file_sanitize_list` 的配置化接线 (记录为后续项).

## 6. 验证口径

- 单元测试: notifications 配置节校验 (模板语法错误拒绝 / categories 枚举 / method 白名单); 渲染 (变量齐全 / 缺变量空串 / URL 模板); worker 挂钩 (失败 SCRAPE 触发 failed endpoint, 成功触发 finished, 分类过滤, 禁用不发送, 发送失败不影响任务终态).
- 迁移脚本: dry-run 模式输出将写入的键值 (凭据打码); 应用后 config 校验通过.
- 实机: 触发一次失败刮削 (构造不存在的番号), 飞书群收到通知; 内容路由顺序与迁移前一致.
- 回归: 全量 pytest / pyright / ruff / pnpm check / just generate 零漂移.

## 7. 文档

- `docs/dev/config.md`: notifications 节登记.
- `docs/dev/task-system.md`: worker 的通知挂钩点.
- `docs/user/notifications.md` (新): 出站通知的用户说明 (含飞书配置示例与变量表). 新文档登记进 `docs/user/index.md` —— 既有文档无出站通知主题, 不适合并入.
- `docs/user/scraping.md`: 指向通知说明.
