# 设计规格：插件 API v2（MDC 迁移 P4）

> 日期: 2026-11-17
> 状态: 待审阅（第 3 版，按 R0001/R0002 审核修订 2+1 项 P1、3 项 P2）
> 范围: MDC 能力迁移第四阶段 —— 插件契约从「影片元数据源 + 播放源」扩展为六类扩展点: 演员来源、海报源、人脸检测后端、水印样式、命名模板占位符、整理策略; 含版本策略、发现校验、配置校验与管理面
> 上游总纲: `docs/superpowers/mdc-roadmap.md`「P4 — 插件 API v2」
> 前置: P0–P3 已合入 main; 本文引用的插件 v1 事实以 `docs/dev/plugins.md` 与 base_revision 处源码为准

## 0. 已定决策

| # | 决策 | 结论 |
|---|---|---|
| 1 | API 版本 | `PLUGIN_API_VERSION = "2"`; 宿主接受声明 `"1"` 或 `"2"` 的插件, `"1"` 按 v1 契约校验（仅 film_metadata/playback 能力）, `"2"` 可声明全部新契约; 新契约对 `"1"` 插件不可见 |
| 2 | 贡献模型 | 双家族: **源家族**沿用 `SourceDescriptor` + `SourceCapability`（新增 `POSTER_SOURCE`）; **扩展家族**新增 `ExtensionDescriptor` + `ExtensionKind`（organize_strategy / template_placeholder / watermark_style / face_detector）。一个 `Plugin` 类可同时贡献两类, 至少贡献其一 |
| 3 | 扩展身份 | 扩展的身份 = `(插件 id, kind)`; 每插件每 kind 至多一个扩展描述符; 扩展不引入独立 id, 配置引用直接用插件 id |
| 4 | 演员来源 | `SourceCapability.ACTOR_PROFILE`/`ACTOR_IMAGE` 接入插件侧: 新 `ActorSourcePlugin`/`ActorSourceProvider`（`fetch(name) → ActorMetadata \| None`）; descriptor 新增 `genders` 字段; 分派并入 `CrawlerFactory.get_actor`/`get_actor_crawlers`; `profile_sites`/`image_sites` schema 注入插件 id |
| 5 | 海报源 | 新 `SourceCapability.POSTER_SOURCE` + `PosterSourcePlugin`/`PosterSourceProvider`（`fetch_poster(query) → tuple[str, ...]`）; 聚合期输出并入 `poster_urls` 字段链, 不参与标量字段; 下载仍走宿主 `ResourceStore` 统一通道 |
| 6 | 人脸检测 | `ExtensionKind.FACE_DETECTOR`: provider 提供满足现有 `_FaceDetector` Protocol 的实例; `MetadataConfig.face_detector: str = "yunet"` 选择; 检测器 id 进入裁剪派生键; 宿主按 id 提供互斥; 降级契约（RIGHT + 每任务一次告警）不变 |
| 7 | 水印样式 | `ExtensionKind.WATERMARK_STYLE`: provider 贡献样式名集合与按 stem 取图; `WatermarkConfig.style` 命中插件样式时由插件供图; 解析顺序 custom_folder → 用户样式目录 → 插件样式 → 旧位置/内置 |
| 8 | 命名模板占位符 | `ExtensionKind.TEMPLATE_PLACEHOLDER`: provider 贡献 `PlaceholderSpec`（名字 + 描述 + 取值函数 + 截断声明）; 名字须合法 Jinja 标识符且全局唯一; 两套后端都接入; 渲染期未知占位符保留字面量并告警 |
| 9 | 整理策略 | `ExtensionKind.ORGANIZE_STRATEGY`: provider 依据整理上下文返回 `OrganizePlacement`（覆盖视频落点 + 落位模式 + 可跳过）或 `None`（交还默认）; **仅覆盖视频主文件落点**, 附属产物路径仍按模板渲染; 覆写协议 / journal / 占用判定全部宿主保留 |
| 10 | 管理面 | 无新端点; 列表响应同时列出源与扩展描述符; 引用校验分层 —— `validate_hot_settings` 新增**专用参数** `strict_reference_checks`（缺省 False）: 仅用户显式写入路径（`PATCH /config`、`PATCH /plugins/{id}`）在保持 `require_available=False` 的同时追加传 `strict_reference_checks=True`, 对 `face_detector`/整理策略/演员站点引用强制存在且启用（违规 422）; 生命周期路径两参数均缺省（warning 容忍）; 运行期失效按各扩展点降级契约回退; 字段链能力门禁放宽为 `FILM_METADATA ∪ POSTER_SOURCE` |
| 11 | 不支持清单 | `docs/dev/plugins.md` 移除「演员来源」; 其余不支持项（自定义任务 / DB 迁移 / API 路由 / React 页面 / 进程隔离 / 第三方依赖）不变 |

## 1. 目标与非目标

**目标**：插件作者可用同一套 drop-in 目录与安装/卸载/重载机制, 扩展上述六类行为; 内置行为在无插件时的产物与现状逐字节一致（含 golden 基准、模板默认、裁剪派生键语义）。

**非目标**：插件进程隔离、第三方 pip 依赖、自定义任务/API 路由/前端页面、数据库迁移、占位符 filter 注册、模板语法后端注册、覆写协议替换、下载通道替换（防盗链 Referer/UA 不在本期）。

## 2. 现状基线（引用 base_revision）

- v1 契约: `plugins/api.py` 的 `FilmSourcePlugin`/`PlaybackPlugin`/`FilmSourceProvider`/`PlaybackProvider`/`PluginContext`; 导出面 `plugin/__init__.py`。
- 发现/装载: `plugins/manager.py::PluginManager.discover` 扫 `{data_dir}/plugins/sources/<id>/plugin.py`（类名 `Plugin`）; `plugins/packaging.py::load_plugin` 校验 `api_version` 精确等于 `PLUGIN_API_VERSION`、能力声明与类类型双向一致。
- 分派: `crawlers/factory.py::CrawlerFactory.get`（内置 registry 未命中走插件）、`app/runtime.py` 的安装/卸载/重载（重建锁 + `_apply_rebuild_unlocked`）。
- 配置 schema 注入先例: `plugins/manager.py::PluginManager.augment_config_schema` 已把外部源 id 注入 `content_routes`/`field_priority`/`field_blacklist`。
- 六扩展点现状: 演员爬虫注册表 `crawlers/actor/registry.py`（import 顺序即优先级, 无插件通路）; 海报 URL 聚合 `aggregate/engine.py::_assemble_url_fields`（按字段链拼 URL, 来源须为 FILM_METADATA）; 人脸检测 `media/crop.py::_load_detector`（cv2/YuNet 硬编码, `_FaceDetector` Protocol 已存在, `_detector_lock` 线程隔离, 派生键 `format_crop_args`）; 水印 `media/watermarks/__init__.py::load_stamp` 四级查找链 + `media/images.py::stamp_cover` 叠印; 模板占位符 `organize/template.py::PLACEHOLDERS`/`_build_variables`/`validate_template`（白名单模块级常量, 两套后端 `organize/backend.py` 分派）; 落位 `organize/file.py::execute_organize`（`MoveMode` 五值）+ 覆写协议 `organize/overwrite.py`。

## 3. 契约模型

### 3.1 版本与兼容

- `PLUGIN_API_VERSION = "2"`（`plugins/models.py`）。
- `packaging.py::load_plugin` 校验改为: `api_version ∈ {"1", "2"}`, 否则拒绝; 按声明版本选择校验规则集 —— `"1"` 仅允许 `FILM_METADATA`/`PLAYBACK` 能力与 v1 provider 类型; `"2"` 允许全部能力与扩展种类。
- `SourceDescriptor.api_version` / `ExtensionDescriptor.api_version` 保留声明值, 宿主后续按版本分派行为（本期 `"1"`/`"2"` 的运行时行为差异仅为「可声明的契约面」）。
- `plugin/__init__.py` re-export v2 全部新契约; v1 插件不导入新符号不受影响。

### 3.2 双家族与插件入口

- 源家族: `SourceDescriptor` + `SourceCapability`。新增成员 `POSTER_SOURCE = "poster_source"`; 既有 `ACTOR_PROFILE`/`ACTOR_IMAGE` 从「仅内置」变为可由插件声明。
- 扩展家族: 新增 `ExtensionKind`（`plugins/models.py`）: `ORGANIZE_STRATEGY`/`TEMPLATE_PLACEHOLDER`/`WATERMARK_STYLE`/`FACE_DETECTOR`; 新增 `ExtensionDescriptor`（frozen, `extra="forbid"`）: `id`（= 所属插件 id）、`version`、`api_version`、`kind`、`summary: str`。
- 插件入口类 `Plugin` 可暴露: `descriptor()`（源, 可选）、`extensions() -> tuple[ExtensionDescriptor, ...]`（扩展, 可选）; 两者皆缺 → 发现期失败。`descriptor()` 与 `extensions()` 的 id 都必须等于插件目录名。
- 校验（`load_plugin` + `discover` 共享规则）:
  - 能力 ↔ 类双向一致沿用 v1 思路扩展到全部新 provider 类型（声明 `actor_profile` 必须提供 ActorSourceProvider 构建, 反之亦然; 扩展 kind ↔ build 方法同样双向）。
  - `extensions()` 返回的 `kind` 不得重复; `ExtensionDescriptor.id` 必须等于插件 id。
  - 源 descriptor 的 id 冲突检查沿用 v1（与内置/其它插件不重复）; 扩展按 `(id, kind)` 查重。
- 未知 trait 忽略的向前兼容语义沿用; 未知 `ExtensionKind` 值同样降级为 warning 忽略（老插件遇到新宿主不可能发生, 反向不可能 —— 本期宿主固定, 该规则仅约束未来）。

### 3.3 SDK 面（`plugin/__init__.py` re-export）

新增: `ExtensionDescriptor`/`ExtensionKind`、`ActorSourcePlugin`/`ActorSourceProvider`、`PosterSourcePlugin`/`PosterSourceProvider`、`FaceDetectorExtension`/`FaceDetectorProvider`、`WatermarkStyleExtension`/`WatermarkStyleProvider`、`TemplatePlaceholderExtension`/`TemplatePlaceholderProvider`、`OrganizeStrategyExtension`/`OrganizeStrategyProvider`、`OrganizeStrategyContext`/`OrganizePlacement`、`PlaceholderSpec`、`FaceDetector`（Protocol 提升公开）、`FaceDetection`（检测返回类型）、`ActorMetadata`、`ActorGender`、`FileInfo`、`Metadata`、`MoveMode`、`ContentType`（部分 v1 已有则以现状为准）。

## 4. 各扩展点契约

### 4.1 演员来源（源家族）

- `SourceDescriptor` 新增 `genders: frozenset[ActorGender] | None = None`; 内置 `CrawlerProfile.to_descriptor()` 填入既有 `profile().genders`。**`genders` 语义为新定义, 与 `actor/site_coverage.py::site_allows_actor_gender` 的现状不同**（现状: 未声明性别的站任何性别都不参与; 内置六源全部显式声明, 故现状语义对内置无影响）:
  - `genders` 为 `None` 或空 → 该源对任何性别请求都参与（含 UNKNOWN）;
  - 非 None → 请求性别 ∈ genders 时参与; 请求性别为 UNKNOWN 时仅当 genders 同时含 FEMALE 与 MALE 才参与（与内置 UNKNOWN 规则一致）。
  - 插件源的性别过滤走独立的 descriptor 评估路径, 不复用 `site_allows_actor_gender`（它按内置 `actor_registry` 查询）。
- `ActorSourcePlugin`（ABC）: `descriptor()` 声明 capabilities 含 `ACTOR_PROFILE` 或 `ACTOR_IMAGE`（或两者）; `build_actor(context, config) -> ActorSourceProvider`。
- `ActorSourceProvider`（ABC）: `fetch(name: str) -> ActorMetadata | None`; `check_connectivity()` 可选（同 v1 语义）。
- 分派: `CrawlerFactory.get_actor` / `get_actor_crawlers` 在内置 `actor_registry` 之外并入插件 provider（包装为满足 `ActorFetcher` Protocol 的适配器）; 实例缓存与禁用跳过语义同 v1 film 源。
- 优先级与资格: `ScrapingConfig.actor_profile_sites`/`actor_image_sites`（所在配置模型以现状为准）的 schema enum 注入已启用插件 id（`augment_config_schema` 扩展）; 性别过滤对插件源同样生效（按 descriptor.genders）。
- `ACTOR_IMAGE` 纯图源: 实现类只需 `fetch` 返回仅 `image_urls` 有值的 `ActorMetadata`（内置 gfriends 同款形态）。

### 4.2 海报源（源家族）

- `PosterSourcePlugin`（ABC）: `descriptor()` 声明 capabilities 含 `POSTER_SOURCE` 与 `content_types`; `build_poster(context, config) -> PosterSourceProvider`。
- `PosterSourceProvider`（ABC）: `fetch_poster(query: SearchQuery, options: FetchOptions | None) -> tuple[str, ...]`; 返回空元组 = 未命中。`SearchQuery.partial_result` 契约与 v1 相同（声明 `needs_partial` trait 时可用）。
- 聚合路由: `content_routes`/`field_priority`/`field_blacklist` 的 schema 注入插件 id（沿用 augment 机制）; 执行期 poster 字段链上的 `POSTER_SOURCE` 节点输出直接并入 `poster_urls` 候选序列, 不参与任何标量字段（引擎按能力裁剪该节点可贡献的字段集）。`field_blacklist` 命中则整源不跑。
- 校验面: `validate_hot_settings` 的字段链能力门禁放宽为「capability ∈ {`FILM_METADATA`, `POSTER_SOURCE`}」; `POSTER_SOURCE` 描述符仅可出现在 `content_routes` 与 `field_priority`/`field_blacklist` 的 `poster_urls` 字段链（出现在其它字段链 → `ValueError`——该源提供不了该字段）。
- 下载: URL 进入 `poster_urls` 后由既有物化/整理链路消费（`resource_store.acquire`/`acquire_best` 质量择优自动受益）; 插件不接触下载通道。

### 4.3 人脸检测后端（扩展家族）

- `FaceDetectorExtension`（ABC）: `extensions()` 声明 kind `FACE_DETECTOR`; `build_detector(context, config) -> FaceDetectorProvider`。
- `FaceDetectorProvider`（ABC）: `create() -> FaceDetector`; `FaceDetector` 即现 `_FaceDetector` Protocol（`setInputSize`/`detect`, 以 base_revision 处实际签名为准）提升为 SDK 公开类型（更名去下划线）。检测返回类型序列化为 SDK 公开类型（框 + 置信度）。
- 选择: `MetadataConfig` 新增 `face_detector: str = "yunet"`; `"yunet"` = 内置 cv2/YuNet。合法值 = `"yunet"` ∪ 已启用 `FACE_DETECTOR` 扩展的插件 id; `validate_hot_settings` 校验（含 require_available 语义）。四层覆盖合成沿用（可按库/条目覆盖）。
- 生命周期: provider 与实例缓存跟随 `CrawlerFactory` 实例缓存策略（rebuild 重建）; 宿主为每个 detector id 维护一把互斥锁（内置 `"yunet"` 沿用现 `_detector_lock`）, 「取实例 + 设定输入尺寸 + 检测」整体在互斥区内, 图像解码在锁外（现状纪律）。
- 派生键: `format_crop_args` 编码检测器 id —— `face:<detector>:<aspect>:<ratio>`（内置为 `face:yunet:<aspect>:<ratio>`）。检测器变更即派生键变更: 旧键产物不再命中（成孤儿, 由既有 CLEANUP 回收）; `right:*` 键不受影响。
- 降级契约不变: 检测器构建失败 / 检测异常 / **配置引用的插件失效（不存在或已禁用）** → `executed=RIGHT` + 每任务一次 warning（理由含 detector id）; 无人脸 → RIGHT 无告警。
- 模型资产: 随插件包分发, 从插件包内读取; 插件不得写宿主数据目录（运行数据目录 `context.data_dir` 可用于缓存, 卸载保留语义与 v1 一致）。

### 4.4 水印样式（扩展家族）

- `WatermarkStyleExtension`（ABC）: `build_styles(context, config) -> WatermarkStyleProvider`。
- `WatermarkStyleProvider`（ABC）: `styles() -> tuple[str, ...]`; `stamp(style: str, stem: str) -> bytes | None`（PNG 字节; None = 该 stem 本样式不提供）。
- 样式名: 匹配 `^[a-z0-9_-]+$`（与 `WatermarkConfig.style` 现有 pattern 一致）; 不得为 `"default"`; 不得与其它已启用插件样式重名（发现期拒绝）。一个扩展可贡献多个样式名。
- 解析顺序（`load_stamp` 演进）: `custom_folder`（完全替代, 现状语义）→ 用户样式目录 `{data_dir}/watermarks/{style}/`（仅 style 非 default, 现状第 2 级）→ **插件样式**（style 命中某已启用插件贡献的样式名时, 逐 stem 查询）→ 旧位置（仅 default）→ 内置包。用户显式目录优先于插件样式。
- 未命中语义与现状一致: 某级缺 stem → 回退下一级; 全部缺失 → 该相位跳过; 用户文件损坏记 warning 回退。
- `WatermarkConfig.style` 保持自由字符串（pattern 校验不变）, 不做 schema enum 注入（用户目录是运行时文件系统, 加载期不可知）; 未注册的样式名走现状回退链。

### 4.5 命名模板占位符（扩展家族）

- `TemplatePlaceholderExtension`（ABC）: `build_placeholders(context, config) -> TemplatePlaceholderProvider`。
- `TemplatePlaceholderProvider`（ABC）: `placeholders() -> tuple[PlaceholderSpec, ...]`。
- `PlaceholderSpec`（SDK frozen 模型）: `name`、`description`、`value: Callable[[Metadata, FileInfo], str | None]`、`clip: bool = True`。
  - `name`: `^[a-z][a-z0-9_]*$`（合法 Jinja 标识符, 禁 `?` 结尾形态）; 不得与内置占位符或其它已启用插件占位符重名（发现期拒绝）。
  - `value` 收整理期渲染可用的 `Metadata`（SQLModel 行, 只读约定）与 `FileInfo`; 返回 `None` = 该条目无值（与内置可选占位符同语义: 触发可选组/条件块判定）。取值函数不得有 IO/网络副作用（文档约束, 宿主不强制）。
  - `clip=True` 时纳入 200 字节截断白名单（与内置 `_CLIP_KEYS` 同管道）。
- 两套后端接入: native 渲染把占位符值并入变量构造; Jinja 后端把名字/值注入沙箱渲染变量（值为字符串数据, 无注入面）。`validate_template` 白名单、语法切换探针变量集、`/path-template-schema` 的 placeholders 输出全部改为「内置 ∪ 已启用插件贡献」派生, 不另维护名单。
- 插件禁用/卸载后的存量模板: 保存校验按「当前可用集合」拒绝未知名; 已存量模板渲染时未知占位符保留字面量并记 warning（与禁用插件路由残留的宽松语义对齐, 不阻断整理）。
- filter 表、`PLACEHOLDER_MAP_KEYS`（闭合取值映射）、模板语法后端不开放注册。

### 4.6 整理策略（扩展家族）

- `OrganizeStrategyExtension`（ABC）: `build_strategy(context, config) -> OrganizeStrategyProvider`。
- `OrganizeStrategyProvider`（ABC）: `apply(ctx: OrganizeStrategyContext) -> OrganizePlacement | None`; `None` = 交还宿主默认流程。
- `OrganizeStrategyContext`（SDK frozen 模型）: `metadata`（DB 行）、`file_info`、`video_dest`（宿主已渲染的目标路径）、`source_path`、`config`（生效整理配置摘要: 常规节 + 链接模式 + 覆写开关）。
- `OrganizePlacement`（SDK frozen 模型）: `dest: Path`（覆盖视频落点）、`mode: MoveMode`（仅 `MOVE`/`COPY`/`HARDLINK`/`SYMLINK`）、`skip: bool = False`（True = 本条目不落盘, 视为完成并计入 skipped）。
- 选择: `OrganizeCommonConfig` 新增 `strategy: str = ""`; 空 = 内置默认。合法值 = 空 ∪ 已启用 `ORGANIZE_STRATEGY` 扩展插件 id; 按库覆盖走既有 organize 覆盖节。**按库覆盖存 DB（`LibraryOverrides`），不经 `validate_hot_settings`** —— 覆盖值引用未启用或不存在的插件属运行期失效, 按下述失效语义处理（warning + 交还默认）, 不阻断整理。
- **宿主保留（不变量, 见 §5）**: 占用判定与 CONFLICT 语义、覆写三阶段协议与 journal 恢复、`video_dest` 唯一性预检算法（对插件返回的 dest 同样执行预检: 占用 → 走覆写协议或 CONFLICT, 与默认路径一致）、逃逸防护（dest 仍须落在库根/safe_dirs 内, 越界返回视为策略失效, 记 warning 后交还默认流程）。附属产物（NFO/图片/字幕/预告/link）路径仍按配置模板渲染, 不随插件 dest 派生。

### 4.7 发现、校验与配置

- 发现: 目录扫描与 drop-in 布局不变（`plugins/sources/<id>/plugin.py`, 类名 `Plugin`）; `load_plugin` 校验链按 §3.2 扩展; 单插件失败不阻断其它来源（`PluginLoadFailure` 沿用）。
- 配置校验: 引用校验**按调用路径分层**（`validate_hot_settings` 位于 `plugins/manager.py`）:
  - **机制**: 新增专用参数 `strict_reference_checks: bool = False`，只控制新增三类引用（`face_detector`、整理 `strategy`、演员 `profile_sites`/`image_sites`）的存在性与启用性校验; 既有检查（字段链存在性/能力门禁、`hot.plugins` 条目）不受该参数影响, 全部调用点的 `require_available` 保持 `False`（v1 语义零扰动 —— 卸载后 `hot.plugins` 的残留条目是有意行为, 不得因参数收紧而 422 化）。
  - **用户显式写入路径**（`PATCH /config`、`PATCH /plugins/{id}` 的预览校验）: 追加传 `strict_reference_checks=True` —— 三类新增引用**不存在**的插件 → `ValueError` → 422; 引用**已禁用**但在场的插件同样 422（显式选择须先启用; 字段链映射不受此参数约束, 沿用 v1「禁用插件可留在路由」语义, 存在性容忍语义也不变）。既有能力门禁放宽见 §4.2。
  - **生命周期路径**（bootstrap 启动、install/uninstall/reload 重建）: 两参数均缺省 —— 引用不存在只记 warning 容忍（卸载必须容忍被自己移除的插件与其配置残留; 停机期间目录被移除不阻断启动）。
  - **运行期引用失效**: 按各扩展点降级契约回退 —— 人脸检测 → RIGHT 契约（§4.3）; 整理策略 → 默认流程（§4.6）; 演员源/海报源从目录消失即不调度。
  - **演员站点配置的解析期拆分**: `ActorScrapingConfig.profile_sites`/`image_sites` 的 pydantic 校验器在解析期运行（先于插件 discover）, 只做**格式校验**（内置名或合法 namespaced id）; 存在性/启用性交 `validate_hot_settings`（分层互补, 见上）。
- schema 注入: `augment_config_schema` 扩展四类目标 —— `face_detector` enum、整理 `strategy` enum、演员 `profile_sites`/`image_sites` enum、`content_routes`/`field_priority`/`field_blacklist` 注入 `POSTER_SOURCE` id; enum 只含内置缺省值与**已启用**插件的贡献。
- 热重建: 六类扩展全部纳入现有 rebuild 范围（实例缓存清空、互斥锁表重建、样式注册表重建、占位符注册表重建）; 安装/卸载/重载端点不变。

### 4.8 管理面

- `GET /plugins` 响应扩展: 每项同时给出 `descriptor`（源, 可空）与 `extensions`（扩展描述符列表, 可空）; 失败清单口径不变。
- 前端插件卡片: 能力徽章显示新能力/种类; 其余交互（安装/卸载/重载/配置 SchemaForm）复用。
- `docs/dev/plugins.md`: 更新契约清单与「不支持」清单（移除演员来源; 保留自定义任务/DB 迁移/API 路由/React 页面/进程隔离/第三方依赖）。

## 5. 不变量与安全边界

1. 落位安全原语宿主保留: 覆写协议、journal、占用判定、目标唯一性预检、逃逸防护对插件返回的 dest 同样生效; 插件策略失效（异常/越界/非法 mode）不中断整理 —— 记 warning 后交还默认流程。
2. 渲染逃逸防护不因插件占位符扩大: 占位符值是普通字符串, 经与内置值相同的段归一/截断管道。
3. 下载与网络面不开放: 六类扩展中仅源家族可发起网络请求, 且必须使用宿主共享 `HttpClient`/`WebClient`（v1 纪律沿用）。
4. 默认产物不变: 无插件（或插件未启用/未命中）时, 水印产物与 golden 逐字节一致, 模板默认、裁剪派生键（`right:*` 与 `face:yunet:*` 的存量语义）、整理落位与现状一致。
5. 旧派生键兼容: `face:yunet:*` 与历史 `face:*`（无 detector 段）不互通 —— 检测器 id 引入使旧 face 键失效属预期, 由 CLEANUP 回收; `right:*` 键不变。

## 6. 测试策略

遵循 `docs/dev/testing.md`: 表测试优先、必须含边界与非法用例。

| 测试对象 | 要点 |
|---|---|
| 版本策略 | `"1"` 插件在新宿主照常加载且仅 v1 契约; 声明 `"3"`/非法值拒绝; `"2"` 插件可声明全部契约 |
| 发现校验 | 能力↔类双向（全 6 类参数化）; `extensions()` kind 重复 / id 与目录名不符 / 两者皆缺 / 未知 kind 降级; 样式名与占位符名冲突（内置冲突、插件间冲突）; 样式名 pattern 违例 |
| 演员来源 | 分派并入（插件命中/内置优先顺序按配置列表, 以真实 handler 入口断言）; 性别过滤（genders=None 恒参与含 UNKNOWN / 声明后按内置 UNKNOWN 规则裁剪）; 禁用跳过; 引用校验分层（显式写入: 未知/已禁用 422; 生命周期: warning 容忍） |
| 海报源 | 聚合并入 poster_urls 链（与 FILM_METADATA 来源按 field_priority 交错）; 不贡献标量字段; blacklist 命中整源不跑; 空 URL 元组 = 未命中; 物化下载走统一通道 |
| 人脸检测 | 引用校验（显式写入: 未知/已禁用 detector 422; 运行期失效 → RIGHT 降级 + 告警）; 互斥（并发检测串行化）; 降级契约（构建失败/检测异常 → RIGHT + 单次告警, args=right 键）; 派生键含 detector id（换检测器不命中旧缓存）; yunet 默认路径产物不变 |
| 水印样式 | 解析顺序（custom_folder > 用户目录 > 插件 > 内置）; 插件缺 stem 回退; 未注册样式名回退现状; golden 逐字节（无插件时） |
| 模板占位符 | 注册后两后端渲染一致; 名字冲突发现期拒绝; `clip` 截断; `None` 值触发可选组/条件; 卸载后存量模板渲染保留字面量 + 告警; `/path-template-schema` 派生包含插件占位符; 非法名拒绝 |
| 整理策略 | placement 生效（dest 覆盖 + mode 生效）; skip 计入 skipped; 返回 None 走默认; 越界 dest 记 warning 交还默认; 占用 → 覆写协议照常; 策略抛异常/引用失效不中断整理（warning + 默认流程）; 按库覆盖引用失效同降级; 附属产物路径不受影响 |
| 管理面 | 列表响应含扩展描述符; 引用校验分层回归（显式写入 422 / **卸载已配置插件后 PATCH /config 仍 200** / 卸载被引用插件成功 / 停机移除插件后可启动 / 运行期失效降级）; reload 后注册表重建 |

## 7. 实施顺序（供实现计划参考）

1. 契约底座: `ExtensionKind`/`ExtensionDescriptor` + 版本策略（`"1"`/`"2"` 双版本校验）+ 发现校验扩展 + SDK re-export。
2. 人脸检测后端（最小独立面; 含派生键演进与降级契约）。
3. 水印样式（查找链扩展）。
4. 演员来源（工厂接线 + genders descriptor 字段 + schema 注入）。
5. 海报源（能力 + 聚合路由 + 下载衔接）。
6. 命名模板占位符（两后端 + 白名单/探针/schema 派生）。
7. 整理策略（上下文与 placement + 安全边界）。
8. 管理面（列表响应/配置校验/前端徽章）+ 文档同步 + 全量验证。

## 8. 已知限制

- 整理策略不改变附属产物路径与覆写协议; 需要完全自定义落盘行为的场景不在本期。
- 海报源的防盗链下载头（Referer/UA 覆盖）不在本期; 防盗链源在宿主统一下载通道下可能拿不到图。
- 占位符 filter、模板语法后端、闭合取值映射键不开放注册。
- 人脸检测接口为同步检测（与现状一致）; 异步/流式检测后端不在本期。
- 插件仍无进程隔离、不可自带第三方依赖（v1 边界沿用）。
