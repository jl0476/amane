# MDC P4 插件 API v2 实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 subagent-driven-development（推荐）或 executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 把插件契约从「影片元数据源 + 播放源」扩展为六类扩展点 —— 演员来源、海报源、人脸检测后端、水印样式、命名模板占位符、整理策略 —— 含 API v2 版本策略、发现校验、配置校验与管理面；无插件时全部内置行为产物逐字节不变。

**架构：** 双家族契约。源家族沿用 `SourceDescriptor` + `SourceCapability`（新增 `POSTER_SOURCE`，接入既有 `ACTOR_PROFILE`/`ACTOR_IMAGE`）；扩展家族新增 `ExtensionDescriptor` + `ExtensionKind`（organize_strategy/template_placeholder/watermark_style/face_detector）。`PLUGIN_API_VERSION = "2"`，宿主双版本校验（`"1"` 仅 v1 契约）。全部新 ABC 集中在契约层（任务 1）一次定型，任务 2–7 只做各扩展点的接线；整理落位的安全原语（覆写协议 / journal / 占用判定 / 逃逸防护）宿主保留，插件仅覆盖视频落点与落位模式。

**技术栈：** Python 3.14 / pydantic（契约模型）/ pytest；前端 React + Mantine（能力徽章）；文档 `docs/dev/plugins.md`。

**规格：** `docs/superpowers/specs/2026-11-17-mdc-p4-plugin-api-v2-design.md`（第 3 版；计划的全部取值与协议来自它，执行者两份都读）

## 全局约束

- 无插件（或未启用/未命中）时内置行为产物逐字节不变：水印 golden 基准、模板默认、`right:*` 与 `face:yunet:*` 存量派生键语义、整理落位。
- 类型安全第一：全部新契约有完备类型标注，禁止 `getattr` 绕过；插件 SDK 面只经 `amane.plugin` 导入。
- 禁内部导入（`TYPE_CHECKING` 除外）；插件宿主侧只用 `amane.plugins.*`。
- uv 操作带 `UV_DEFAULT_INDEX=https://pypi.org/simple`；`uv.lock` 镜像改写不得提交。
- 每任务以「新用例 RED → GREEN + 全仓回归不破」为收口；触碰生成物的任务收口时 `just generate` 零漂移。
- 语言表达遵守 `docs/dev/writing.md` / `terms.md`；提交说明 Conventional Commits + 中文。

## 审查重点（Review Focus）

1. **任务 1 的版本策略**：`"1"` 插件在新宿主必须照常加载且只暴露 v1 契约；校验规则按声明版本分派不得漏（能力声明、类类型双向、扩展 kind 查重）。
2. **任务 2 的派生键演进**：检测器 id 进入 `face:*` 键后，`right:*` 键与 golden 产物不得变化；降级告警的每任务一次语义不被破坏。
3. **任务 6 的两套后端**：插件占位符在 native 与 jinja 渲染结果一致；Jinja 沙箱不因注入变量扩大可访问面；卸载后存量模板渲染保留字面量不中断整理。
4. **任务 7 的安全边界**：插件返回的 dest 仍过占用预检/覆写协议/逃逸防护；策略异常或越界不中断整理（warning 后交还默认）。
5. **任务 5 的聚合路由**：海报源只进 `poster_urls` 链不污染标量字段；与 FILM_METADATA 来源按 field_priority 交错顺序正确。

## 文件结构

契约层（任务 1 一次定型）：

- `src/amane/plugins/models.py`：`PLUGIN_API_VERSION="2"`、`ExtensionKind`、`ExtensionDescriptor`、`SourceCapability.POSTER_SOURCE`、`SourceDescriptor.genders`
- `src/amane/plugins/api.py`：六类新 Provider/Extension ABC + `OrganizeStrategyContext`/`OrganizePlacement`/`PlaceholderSpec`/`FaceDetection` 等契约模型
- `src/amane/plugins/packaging.py`：双版本校验 + 能力↔类双向校验扩展
- `src/amane/plugins/manager.py`：`extensions()` 发现与 `(id, kind)` 查重 + 注册表（样式/占位符/检测器）
- `src/amane/plugin/__init__.py`：SDK re-export 扩展

接线层（任务 2–7）：

- `src/amane/media/crop.py`、`src/amane/config/manager.py`（任务 2）
- `src/amane/media/watermarks/__init__.py`（任务 3）
- `src/amane/crawlers/factory.py`、`src/amane/crawlers/site_roles.py`、`src/amane/crawlers/actor/`（任务 4）
- `src/amane/aggregate/engine.py`（任务 5）
- `src/amane/organize/template.py`、`template_jinja.py`、`backend.py`、`path_templates.py`（任务 6）
- `src/amane/handlers/file.py`、`src/amane/organize/file.py`、`src/amane/config/manager.py`（任务 7）

管理面（任务 8）：

- `src/amane/api/routes/plugins.py`、`src/amane/api/routes/config.py`、`src/amane/api/models/plugins.py`、`src/amane/plugins/manager.py::validate_hot_settings`、`web/src/components/plugins/`、`docs/dev/plugins.md`

---

### 任务 1：契约底座（双家族描述符 + v2 版本策略 + 发现校验 + SDK）

**目标：** 全部新契约一次定型并过发现期校验; `"1"` 插件零回归。

**文件：**
- 修改：`src/amane/plugins/models.py`、`src/amane/plugins/api.py`、`src/amane/plugins/packaging.py`、`src/amane/plugins/manager.py`、`src/amane/plugin/__init__.py`
- 测试：`tests/plugins/test_plugin_system.py`（扩展）、`tests/plugins/test_plugin_sdk.py`（扩展）

**测试（断言口径）：**

```python
def test_api_version_v1_plugin_still_loads(): ...      # v1 插件在新宿主加载, 仅 v1 契约可用
def test_api_version_v2_accepts_all_contracts(): ...   # "2" 插件可声明全部能力与扩展
def test_api_version_unknown_rejected(): ...           # "3"/非法值 → 发现失败
def test_extension_kind_duplicate_rejected(): ...      # extensions() kind 重复 → 失败
def test_extension_id_must_match_plugin_dir(): ...     # 扩展 id ≠ 目录名 → 失败
def test_plugin_must_contribute_something(): ...       # descriptor 与 extensions 皆缺 → 失败
def test_capability_class_bidirectional_all_kinds(): . # 6 类能力/种类 ↔ 类双向校验参数化
def test_unknown_extension_kind_ignored(): ...         # 未知 kind 值降级 warning 忽略
def test_poster_source_capability_member(): ...        # POSTER_SOURCE 枚举成员存在且可声明
def test_descriptor_genders_field(): ...               # genders 字段默认 None, 内置 to_descriptor 携带
def test_sdk_reexports_complete(): ...                 # amane.plugin.__all__ 与 re-export 表一致
```

**步骤：**

- [ ] **步骤 1：编写失败的测试**

按上表在 `tests/plugins/test_plugin_system.py` 与 `test_plugin_sdk.py` 增补; 夹具插件沿用 `write_plugin`/`plugin_source` 生成器模式, 新增扩展插件夹具生成器。

- [ ] **步骤 2：运行测试验证失败**

运行：`uv run pytest tests/plugins/ -x -q`
预期：FAIL

- [ ] **步骤 3：实现**

`models.py`: `PLUGIN_API_VERSION="2"`、`_SUPPORTED_API_VERSIONS = ("1", "2")`、`ExtensionKind`（4 成员 StrEnum）、`ExtensionDescriptor`（frozen, extra=forbid: id/version/api_version/kind/summary）、`SourceCapability.POSTER_SOURCE`、`SourceDescriptor.genders: frozenset[ActorGender] | None = None`（ActorGender 从 enums 导入）。
`api.py`: 六类 ABC（ActorSourcePlugin/ActorSourceProvider、PosterSourcePlugin/PosterSourceProvider、FaceDetectorExtension/FaceDetectorProvider、WatermarkStyleExtension/WatermarkStyleProvider、TemplatePlaceholderExtension/TemplatePlaceholderProvider、OrganizeStrategyExtension/OrganizeStrategyProvider）+ 契约模型（`FaceDetection`、`PlaceholderSpec`、`OrganizeStrategyContext`、`OrganizePlacement`）; `build_*` 方法名与 kind 的映射表供双向校验使用。
`packaging.py`: `load_plugin` 接受双版本并按版本选校验规则集; 能力↔类双向校验扩展到全部 provider 类型。
`manager.py`: `discover` 收集 `extensions()`、`(id, kind)` 查重、未知 kind 降级; `PluginManager` 新增扩展注册表读取口（样式名集合/占位符清单/检测器 id 集合/整理策略 id 集合, 供后续任务接线）。
`plugin/__init__.py`: re-export 全部新契约。

- [ ] **步骤 4：运行测试验证通过 + 全仓回归**

运行：`uv run pytest tests/plugins/ tests/api/test_plugins.py -q` 预期全过; `uv run pytest tests/ -q -n logical --dist worksteal` 预期基线不回归。
收口：`uv run pyright`（0 errors）。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/plugins/ src/amane/plugin/ tests/plugins/
git commit -m "feat(plugins): 插件 API v2 契约底座 (双家族描述符与双版本校验)"
```

---

### 任务 2：人脸检测后端（扩展接线）

**目标：** `MetadataConfig.face_detector` 选择检测后端; 插件检测器可接入; 派生键含 detector id; 降级契约不变。

**文件：**
- 修改：`src/amane/media/crop.py`、`src/amane/config/manager.py`、`src/amane/crawlers/factory.py`（或宿主侧 detector 解析口）
- 测试：`tests/media/test_crop.py`（扩展）、`tests/config/test_config_manager.py`（扩展）

**测试（断言口径）：**

```python
def test_face_detector_default_yunet(): ...            # 默认 "yunet", 现有 face 用例全部不回归
def test_face_detector_unknown_rejected_on_write(): ... # 显式写入引用未注册 id → ValueError (422 口径, 非 ValidationError)
def test_face_detector_disabled_rejected_on_write(): ... # 显式写入引用已禁用插件 → ValueError (422 口径)
def test_face_detector_missing_tolerated_on_lifecycle(): ... # bootstrap/卸载路径引用失效 → warning 容忍
def test_face_detector_missing_degrades_right(): ...  # 运行期引用失效 → RIGHT + 单次告警
def test_face_args_encode_detector(): ...              # format_crop_args 产出 face:yunet:... 形态
def test_face_derived_key_changes_with_detector(): ... # 换 detector id → 派生键不同
def test_plugin_detector_used_when_selected(): ...     # 选择插件后端时检测走插件实例
def test_plugin_detector_failure_degrades_right(): ... # 构建失败/检测异常 → RIGHT + 单次告警
def test_right_keys_unchanged(): ...                   # right:* 键与产物不受影响
def test_face_detector_schema_enum_injected(): ...     # augment_config_schema 的 face_detector enum 含已启用插件 id
```

**步骤：**

- [ ] **步骤 1：编写失败的测试**（golden 基准用例先跑确认现状绿）
- [ ] **步骤 2：运行测试验证失败**（`uv run pytest tests/media/test_crop.py tests/config/test_config_manager.py -q`）
- [ ] **步骤 3：实现**

`config/manager.py`: `MetadataConfig.face_detector: str = "yunet"`（pattern 同 style 风格宽松, 合法性由 validate_hot_settings 按注册表校验——显式写入 422, 生命周期容忍, 见设计 §4.7 分层语义）。
`crop.py`: `_FaceDetector` Protocol 提升为公开类型（迁至 SDK 面, crop 内部引用它）; `_load_detector` 保持 `"yunet"` 专用; 新增 detector 解析口 —— id → 宿主内置或插件 provider 实例, **引用失效（不存在/已禁用）按降级契约回退 RIGHT**（warning 含 detector id, 不抛出）; 每detector id 一把锁（yunet 沿用 `_detector_lock`）; `format_crop_args` 加 detector 段; 降级路径 reason 含 detector id。
`factory.py`（或 crop 的解析口所在层）: 按 `MetadataConfig.face_detector` 从插件扩展构建实例, 实例缓存随 rebuild 重建。
`plugins/manager.py::augment_config_schema`: 注入 `face_detector` enum（内置 `"yunet"` + 已启用插件 id）。

- [ ] **步骤 4：运行测试验证通过 + 全仓回归 + golden**

运行：`uv run pytest tests/media/ tests/config/ tests/plugins/ -q` 全过; golden 逐字节不变; `uv run pytest tests/ -q -n logical --dist worksteal` 基线不回归。
收口：`uv run pyright` 0 errors。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/media/crop.py src/amane/config/manager.py src/amane/crawlers/ src/amane/plugins/manager.py tests/
git commit -m "feat(media): 人脸检测后端可插拔 (派生键含检测器 id)"
```

---

### 任务 3：水印样式（扩展接线）

**目标：** `WatermarkStyleExtension` 贡献样式; `load_stamp` 解析顺序扩展; 无插件时 golden 逐字节不变。

**文件：**
- 修改：`src/amane/media/watermarks/__init__.py`、`src/amane/media/images.py`（如 stamp 调用链需传 style 解析口）
- 测试：`tests/media/test_watermark_styles.py`（扩展）、`tests/plugins/test_plugin_system.py`（扩展）

**测试（断言口径）：**

```python
def test_style_name_conflict_rejected(): ...           # 与 default/其它插件重名 → 发现失败
def test_style_name_pattern_rejected(): ...            # 违反 ^[a-z0-9_-]+$ → 发现失败
def test_plugin_style_resolved_before_fallback(): ...  # style 命中插件 → 插件供图
def test_user_dir_still_precedes_plugin(): ...         # 用户样式目录优先于插件样式
def test_plugin_missing_stem_falls_back(): ...         # 插件缺 stem → 回退下一级
def test_unregistered_style_unchanged(): ...           # 未注册样式名走现状回退链
def test_golden_unchanged_without_plugins(): ...       # golden 逐字节
```

**步骤：**

- [ ] **步骤 1：编写失败的测试**
- [ ] **步骤 2：运行测试验证失败**
- [ ] **步骤 3：实现** —— `load_stamp` 插入插件样式级（style 命中已启用插件样式名时逐 stem 查询 provider）; 注册表随 rebuild 重建; 样式名冲突发现期拒绝。

- [ ] **步骤 4：运行测试验证通过 + golden**

运行：`uv run pytest tests/media/ tests/plugins/ -q` 全过; golden 逐字节。
收口：`uv run pyright` 0 errors。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/media/ tests/
git commit -m "feat(media): 水印样式可由插件贡献 (查找链扩展)"
```

---

### 任务 4：演员来源（源家族接线）

**目标：** `ACTOR_PROFILE`/`ACTOR_IMAGE` 插件可声明; 分派并入演员抓取链; 优先级与性别过滤生效。

**文件：**
- 修改：`src/amane/crawlers/factory.py`、`src/amane/crawlers/site_roles.py`、`src/amane/handlers/actor_scrape.py`、`src/amane/crawlers/actor/site_coverage.py`、`src/amane/config/manager.py`（ActorScrapingConfig）、`src/amane/plugins/manager.py`（schema 注入）、`src/amane/plugins/models.py`（如 genders 字段微调）
- 测试：`tests/plugins/test_plugin_system.py`（扩展）、`tests/handlers/test_actor_scrape.py`（扩展, **以真实 handler 入口断言**）、`tests/api/`（schema 注入）

**测试（断言口径）：**

```python
def test_actor_plugin_dispatched(): ...                # get_actor 命中插件 provider
def test_actor_plugin_dispatched_via_handler(): ...    # 真实 ActorScrapeHandler 入口: 插件站点被抓取而非落 ignored
def test_actor_plugin_priority_follows_config(): ...   # profile_sites 列表序决定聚合顺序
def test_gender_filter_applies_to_plugin(): ...        # genders=None 恒参与（含 UNKNOWN）; 声明后按内置 UNKNOWN 规则裁剪
def test_actor_image_only_plugin(): ...                # 纯 ACTOR_IMAGE 源仅 image_urls 有值
def test_disabled_actor_plugin_skipped(): ...          # 禁用跳过
def test_actor_sites_schema_includes_plugin(): ...     # profile_sites/image_sites schema 注入
def test_actor_sites_unknown_rejected_on_write(): ...  # 显式写入引用未注册插件 → ValueError (422 口径)
def test_actor_sites_disabled_rejected_on_write(): ... # 显式写入引用已禁用插件 → ValueError (422 口径)
def test_actor_sites_missing_tolerated_on_lifecycle(): ... # 生命周期路径引用失效 → warning 容忍
def test_actor_sites_parse_time_format_only(): ...     # 解析期仅格式校验: 合法 namespaced id 不被 pydantic 拒绝
def test_gfriends_classification_unregressed(): ...    # gfriends（仅演员内置站）在新分类路径下分类不变
```

**步骤：**

- [ ] **步骤 1：编写失败的测试**
- [ ] **步骤 2：运行测试验证失败**
- [ ] **步骤 3：实现** ——
  - `CrawlerFactory.get_actor`/`get_actor_crawlers` 并入插件 provider（适配 `ActorFetcher` Protocol; 实例缓存与禁用跳过同 film 源）。
  - `site_roles.py`: `is_actor_profile_site`/`is_actor_image_site`/`ACTOR_PROFILE_SITES`/`ACTOR_IMAGE_SITES` 等 **import 期冻结的静态集合**改为按当前来源目录计算的能力查询 —— **内置部分以既有静态常量/`actor_registry` 为准**（`builtin_descriptors()` 只覆盖影片站, gfriends 等仅演员内置站不在 descriptor 目录里, 按 descriptor 目录计算会丢失分类）, 插件部分按 descriptor 能力并入; `handlers/actor_scrape.py` 的站点分类改用后者 —— 否则插件 id 在 handler 入口落 `ignored` 被静默跳过。
  - `actor/site_coverage.py`: 性别过滤对插件源走 §4.1 的 descriptor 评估路径（None 恒参与; UNKNOWN 需双性别）, 不复用 `site_allows_actor_gender` 的 registry 查询; 内置源路径不动（gfriends 分类不回归, 以现有 gfriends 用例作回归钉）。
  - `config/manager.py`: `ActorScrapingConfig.profile_sites`/`image_sites` 从 `list[SiteName]` 放宽为 `list[str]`（内置 SiteName 或插件 id）; **pydantic 校验器在解析期只做格式校验**（内置名或合法 namespaced id —— 解析期插件目录尚不存在, 不得做存在性/启用性判断）; 存在性/启用性交 `validate_hot_settings`（分层互补, 见设计 §4.7）。
  - `plugins/manager.py::augment_config_schema`: 注入演员站点 enum; `validate_hot_settings` 新增演员站点引用校验（分层语义见设计 §4.7）。

- [ ] **步骤 4：运行测试验证通过 + 全仓回归**

运行：`uv run pytest tests/plugins/ tests/handlers/ tests/api/ -q` 全过; 全仓不回归。
收口：`uv run pyright` 0 errors。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/crawlers/ src/amane/handlers/actor_scrape.py src/amane/config/manager.py src/amane/plugins/ tests/
git commit -m "feat(crawlers): 演员来源接入插件契约 (ACTOR_PROFILE/ACTOR_IMAGE)"
```

---

### 任务 5：海报源（源家族接线）

**目标：** `POSTER_SOURCE` 能力接入聚合; 输出只进 `poster_urls` 链; 下载走统一通道。

**文件：**
- 修改：`src/amane/aggregate/engine.py`、`src/amane/plugins/manager.py`（schema 注入 + `validate_hot_settings` 能力门禁放宽）、`src/amane/handlers/scrape.py`（如来源装配需感知能力）
- 测试：`tests/aggregate/test_engine.py`（或现状引擎测试文件, 扩展）、`tests/plugins/test_plugin_system.py`（扩展）、`tests/api/`（配置保存路径）

**测试（断言口径）：**

```python
def test_poster_source_urls_enter_chain(): ...         # 输出按 field_priority 并入 poster_urls
def test_poster_source_skips_scalar_fields(): ...      # 标量字段链不含海报源节点
def test_poster_source_respects_blacklist(): ...       # field_blacklist 命中整源不跑
def test_poster_source_content_types_gate(): ...       # content_types 不匹配的番号不调度
def test_poster_source_empty_tuple_no_hit(): ...       # 空元组 = 未命中, 链继续
def test_poster_source_download_via_store(): ...       # 物化下载走 resource_store 统一通道
def test_needs_partial_trait_works_for_poster(): ...   # 声明 needs_partial 的海报源拿到 partial_result
def test_poster_id_accepted_in_field_chain(): ...      # 海报 id 写入 content_routes/field_priority → 校验通过
def test_poster_id_rejected_in_non_poster_field(): ... # 海报 id 出现在其它字段链 → ValueError
def test_poster_id_in_routes_end_to_end(): ...         # 启用海报插件 → 保存含海报 id 的 content_routes/field_priority → 200 且聚合链含该节点
```

**步骤：**

- [ ] **步骤 1：编写失败的测试**
- [ ] **步骤 2：运行测试验证失败**
- [ ] **步骤 3：实现** —— 引擎按 descriptor 能力构建节点: `POSTER_SOURCE` 节点输出仅注入 poster_urls 字段链（与 FILM_METADATA 来源同链交错, 顺序按 field_priority）; blacklist/资格判定沿用; `augment_config_schema` 注入海报源 id。
`plugins/manager.py::validate_hot_settings`: 字段链能力门禁放宽为 `FILM_METADATA ∪ POSTER_SOURCE`; `POSTER_SOURCE` 描述符仅可出现在 `content_routes` 与 `poster_urls` 字段链, 其它字段链 → `ValueError`（设计 §4.2 校验面）。

- [ ] **步骤 4：运行测试验证通过 + 全仓回归**

运行：`uv run pytest tests/aggregate/ tests/plugins/ -q` 全过; 全仓不回归。
收口：`uv run pyright` 0 errors。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/aggregate/ src/amane/plugins/ src/amane/handlers/ tests/
git commit -m "feat(aggregate): 海报源插件接入字段链 (POSTER_SOURCE)"
```

---

### 任务 6：命名模板占位符（扩展接线）

**目标：** 插件贡献占位符; 两套后端渲染一致; 白名单/探针/schema 派生包含插件占位符; 卸载后存量模板不中断整理。

**文件：**
- 修改：`src/amane/organize/template.py`、`src/amane/organize/template_jinja.py`、`src/amane/organize/backend.py`、`src/amane/organize/path_templates.py`
- 测试：`tests/organize/test_template.py`（或现状对应文件, 扩展）、`tests/plugins/test_plugin_system.py`（扩展）

**测试（断言口径）：**

```python
def test_placeholder_name_conflict_rejected(): ...     # 与内置/其它插件重名 → 发现失败
def test_placeholder_name_pattern_rejected(): ...      # 非法名（含 ? 结尾/大写/数字开头）→ 发现失败
def test_native_and_jinja_render_identical(): ...      # 两后端对同一模板+数据渲染一致
def test_clip_truncation_applies(): ...                # clip=True 纳入 200 字节截断
def test_clip_false_keeps_full_value(): ...            # clip=False 不截断
def test_none_value_triggers_optional_group(): ...     # None 值触发可选组/条件块判定
def test_unloaded_plugin_placeholder_keeps_literal(): . # 卸载后渲染保留字面量 + warning, 整理不中断
def test_validate_rejects_unknown_after_unload(): ...  # 卸载后保存校验拒绝未知名
def test_path_template_schema_includes_plugin(): ...   # schema 端点派生包含插件占位符
def test_syntax_probe_covers_plugin_placeholders(): ...# 语法切换探针覆盖插件占位符
def test_metadata_row_is_readonly_input(): ...         # 取值函数收 Metadata 行 + FileInfo
```

**步骤：**

- [ ] **步骤 1：编写失败的测试**
- [ ] **步骤 2：运行测试验证失败**
- [ ] **步骤 3：实现** —— 占位符注册表（内置 `PLACEHOLDERS` ∪ 插件贡献, 随 rebuild 重建）; `_build_variables` 并入插件取值; `_VALID_NAMES`/探针变量/schema 派生改注册表驱动; Jinja 沙箱变量注入; 渲染期未知名保留字面量 + warning。

- [ ] **步骤 4：运行测试验证通过 + 全仓回归**

运行：`uv run pytest tests/organize/ tests/plugins/ -q` 全过; 全仓不回归。
收口：`uv run pyright` 0 errors。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/organize/ tests/
git commit -m "feat(organize): 命名模板占位符可由插件贡献 (双后端接入)"
```

---

### 任务 7：整理策略（扩展接线）

**目标：** 插件覆盖视频落点与落位模式; 安全原语宿主保留; 策略失效不中断整理。

**文件：**
- 修改：`src/amane/handlers/file.py`、`src/amane/organize/file.py`、`src/amane/config/manager.py`、`src/amane/plugins/manager.py`（augment 注入 strategy enum）
- 测试：`tests/handlers/test_file_ops.py`（扩展）、`tests/plugins/test_plugin_system.py`（扩展）

**测试（断言口径）：**

```python
def test_strategy_overrides_dest(): ...                # 插件 dest 生效
def test_strategy_overrides_mode(): ...                # mode 生效 (参数化 4 模式)
def test_strategy_none_uses_default(): ...             # None → 默认流程
def test_strategy_skip_counts_skipped(): ...           # skip=True 计入 skipped
def test_strategy_dest_occupancy_triggers_overwrite(): . # dest 占用 → 覆写协议照常
def test_strategy_dest_escape_reverts_to_default(): ... # 越界 dest → warning + 默认流程
def test_strategy_exception_reverts_to_default(): ...  # 策略抛异常 → warning + 默认流程, 整理不中断
def test_strategy_missing_plugin_reverts_to_default(): ... # 运行期引用失效（不存在/已禁用）→ warning + 默认流程
def test_sidecar_paths_unaffected(): ...               # 附属产物路径仍按模板渲染
def test_strategy_unknown_rejected_on_write(): ...     # 显式写入引用未注册/已禁用插件 → ValueError (422 口径)
def test_strategy_per_library_override(): ...          # organize 覆盖节可按库选择策略; 覆盖值引用失效 → 运行期降级
def test_strategy_schema_enum_injected(): ...          # augment_config_schema 的 strategy enum 含已启用插件 id
```

**步骤：**

- [ ] **步骤 1：编写失败的测试**
- [ ] **步骤 2：运行测试验证失败**
- [ ] **步骤 3：实现** —— `OrganizeCommonConfig.strategy: str = ""`; 落位前解析策略（启用命中 → 构建 ctx → apply → 校验 dest 逃逸防护与 mode 合法性; **引用失效（不存在/已禁用）与失效/异常同路径** → warning 交还默认）; `execute_organize` 接收策略产物（dest/mode）, 占用判定/覆写协议/journal 不动。
`plugins/manager.py::augment_config_schema`: 注入整理 `strategy` enum（内置空串 + 已启用插件 id）。

- [ ] **步骤 4：运行测试验证通过 + 全仓回归**

运行：`uv run pytest tests/handlers/ tests/organize/ tests/plugins/ -q` 全过; 全仓不回归（含覆写既有用例）。
收口：`uv run pyright` 0 errors。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/handlers/ src/amane/organize/ src/amane/config/ tests/
git commit -m "feat(organize): 整理落位策略可由插件覆盖 (安全原语宿主保留)"
```

---

### 任务 8：管理面、文档同步与全量验证

**目标：** 列表响应含扩展描述符; 引用校验按调用路径分层收口; 前端徽章; 文档同步; 全量验证。

**文件：**
- 修改：`src/amane/api/routes/plugins.py`、`src/amane/api/routes/config.py`、`src/amane/api/models/plugins.py`、`src/amane/plugins/manager.py`（`validate_hot_settings` 增 `strict_reference_checks` 专用参数）、`web/src/components/plugins/plugin-card.tsx`（及 i18n）、`docs/dev/plugins.md`
- 测试：`tests/api/test_plugins.py`（扩展）、`tests/plugins/test_plugin_system.py`（扩展）

**测试（断言口径）：**

```python
def test_list_response_includes_extensions(): ...      # items 同时给出源与扩展描述符
def test_validate_hot_settings_three_refs(): ...       # face_detector/strategy/actor_sites 引用校验参数化（strict_reference_checks=True: 未知/已禁用 → ValueError; 缺省 False: warning 容忍）
def test_explicit_write_strict(): ...                  # PATCH /config 与 PATCH /plugins/{id} 预览校验传 strict_reference_checks=True（require_available 保持 False）
def test_uninstall_configured_plugin_patch_still_ok(): ...  # 安装→配置→卸载→PATCH /config（无关节）→ 200（hot.plugins 残留条目不锁死写入）
def test_uninstall_referenced_plugin_succeeds(): ...   # 卸载被 face_detector/strategy 引用的插件 → 成功, 配置残留 + 运行期降级
def test_boot_with_removed_plugin_dir(): ...           # 停机移除插件目录后启动 → warning 容忍, 不阻断
def test_field_chain_existence_semantics_unchanged(): ... # 字段链存在性在显式写入路径仍为 v1 容忍语义
def test_plugin_card_shows_new_kinds(): ...            # 前端徽章（如有组件测试则断言; 无则以 type-check 为准）
```

**步骤：**

- [ ] **步骤 1：编写失败的测试**
- [ ] **步骤 2：运行测试验证失败**
- [ ] **步骤 3：实现** —— 响应模型扩展 + 前端徽章与 i18n; `docs/dev/plugins.md` 更新契约清单与「不支持」清单（移除演员来源）。
引用校验分层落地（设计 §4.7, **专用参数机制**）: `plugins/manager.py::validate_hot_settings` 增 `strict_reference_checks: bool = False` 参数, 只约束三类新增引用（存在且启用 → 否则 `ValueError`）; 既有检查（字段链存在性/能力门禁、`hot.plugins` 条目）不受该参数影响; `api/routes/config.py` 与 `api/routes/plugins.py` 的预览校验在保持 `require_available=False` 的同时追加传 `strict_reference_checks=True`。卸载与启动回归用例钉住「配置残留不阻断生命周期、不锁死显式写入」。

- [ ] **步骤 4：运行测试验证通过 + 全量门禁**

运行：`uv run pytest tests/ -q -n logical --dist worksteal` 全过; `uv run ruff check src/amane tests scripts` + `ruff format --check`; `uv run pyright` 0 errors; `uv run ty check`; `pnpm check`; `just generate` 后 openapi/client 零漂移; `uv run alembic heads` 单头（本期应无新迁移）。

- [ ] **步骤 5：Commit**

```bash
git add -A
git commit -m "feat(plugins): 插件管理面扩展与文档同步 (API v2 收口)"
```

---

## 自检记录

- **规格覆盖度**：§3.1（任务 1）、§3.2（任务 1）、§3.3（任务 1）、§4.1（任务 4）、§4.2（任务 5, 含校验面）、§4.3（任务 2）、§4.4（任务 3）、§4.5（任务 6）、§4.6（任务 7）、§4.7（任务 1/2/4/5/7/8 —— schema 注入按扩展点分摊到各接线任务, 引用校验分层落在任务 2/4/7 的降级路径与任务 8 的调用点分层）、§4.8（任务 8）、§5 不变量（任务 2/3/6/7 各自断言 + 任务 8 收口）、§6 测试策略（各任务测试行）。
- **类型一致性**：`ExtensionKind`/`ExtensionDescriptor`/全部 Provider ABC 任务 1 定义、任务 2–7 引用（定义先于引用）; `face_detector` 字段任务 2 定义、任务 8 校验引用; `strategy` 字段任务 7 定义、任务 8 校验引用; 引用校验分层语义（显式写入 422 / 生命周期容忍 / 运行期降级）在设计 §4.7 定死, 计划任务 2/4/7/8 分别承接。
- **审查重点**：五条分别钉在任务 1（版本策略）、任务 2（派生键演进）、任务 6（两套后端）、任务 7（安全边界）、任务 5（聚合路由）。
- **并行分组**（按修订后文件清单重算）：任务 1 串行先行（契约层独占 plugins/*）; **任务 2–7 串行执行**（各任务均需触碰 `plugins/manager.py` 的注册/augment/校验面 —— augment_config_schema 是单一函数, 任务 2/4/5/7 的注入都在同一函数体内, 并行必然冲突; `tests/plugins/test_plugin_system.py` 为多任务追加目标）, 每任务独立提交; 任务 8 收口。串行避免合并冲突, 代价是总时长变长 —— 可接受（正确性优先）。
- **R0001 修订记录**：9 项发现全部采纳（2 P1 + 3 P2 + 4 P3, 零 DISPUTED）—— 设计: 决策 10 与 §4.7 重写为分层引用校验、§4.2 增校验面（能力门禁放宽 + 字段链限制）、§4.1 genders 语义改新定义并写明 UNKNOWN 规则、§4.3/§4.6 补运行期失效语义、§3.3 补 `FaceDetector`/`ActorGender`; 计划: 任务 4 补三文件与静态集合处理、任务 2/7 补 schema 注入步骤、任务 5 补 validate_hot_settings 修改与端到端用例、任务 8 修正符号位置并承接调用点分层与两条生命周期回归、任务 2 测试口径统一为 ValueError/422。
- **R0002 修订记录**：1 项 P1 + 6 项 P3 全部采纳（零 DISPUTED）—— 设计: §4.7/决策 10 的显式写入机制从「切 `require_available=True`」改为**专用参数 `strict_reference_checks`**（卸载残留的 `hot.plugins` 条目不得 422 化, 既有检查零扰动, `require_available` 全调用点保持 False）; §4.7 补演员站点配置解析期格式校验拆分; 计划: 任务 8 机制同步 + 补「卸载已配置插件后 PATCH 仍 200」与「字段链存在性语义不变」回归、任务 7 文件清单补 `plugins/manager.py`、任务 4 补 gfriends 分类回归与解析期格式校验拆分、文件结构总览修正符号位置、并行分组按修订后清单重算为串行。
