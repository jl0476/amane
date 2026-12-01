# 评审: 水印样式目录与可选化 设计规格 (R1)

日期: 2026-12-01 · 评审对象: `docs/superpowers/specs/2026-12-01-watermark-style-catalog-design.md` · 结论: **FAIL**

评审者声明: 独立评审, 只读核实, 未修改任何源码. 全部证据均到源码逐项验证, 引用为仓库相对路径加行号.

## 1. 源码事实核查

| 规格断言 | 核查结果 | 证据 |
|---|---|---|
| `WatermarkConfig` 有 style / custom_folder / layout 等字段 | 属实. 字段: enabled / scale / kinds / corners / layout / offset_x / offset_y / gap / start / targets / style / custom_folder; 无 resolution_style (待新增) | `src/amane/config/manager.py:640-699`; `style` 带 pattern 校验 (685 行) |
| `load_stamp` 五级查找链 | 属实. custom_folder → 样式子目录 → 插件样式 → 旧位置 (仅 default) → 内置包 | `src/amane/media/watermarks/__init__.py:1-16` (链定义), 58-88 (实现) |
| `stamp_cover` 按 stem 查章 | 属实. `_stamp_stems` 产出相位 stem 至多 4 个 + 分辨率 stem 至多 1 个; 逐 stem 调 `load_stamp` | `src/amane/media/images.py:253-272` (stem 生成), 450, 465-472 (逐 stem 查章) |
| 预览端点已把 style 传给 stamp_cover | 属实 (端点侧) | `src/amane/api/routes/preview.py:67` (`style=watermark.style`), 76 (`style_builder`) |
| 整理落盘章图叠加同走 stamp_cover | 属实. `handlers/file.py::stamp` → `apply_cover_watermarks_from_info` → `apply_cover_watermarks` → `stamp_cover` | `src/amane/handlers/file.py:905-923` (913 行 `style=wm.style`); `src/amane/media/images.py:514, 394` |
| 章图叠加调用点无遗漏 | 属实. 生产代码仅两处: 预览端点与整理落盘; 刮削期只下载资源, 叠加发生在整理落盘, 无第三条路径 (图查询 `callers_of` 全量核对, 其余调用点均为测试) | 图查询结果; `src/amane/media/images.py:367-415, 494-533` |
| 部署环境无 `data/watermarks/` | 属实 | `ls /data/u01/apps/amane/data/` 无 watermarks 目录 |
| CJK 字体可用 (规格称系统已装 30 个) | 属实. CJK 字体 30 项; Noto Sans CJK Bold 存在 | `fc-list \| grep -ci cjk` = 30; `/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc` |
| §1 "水印页 (/watermark)" 存在 | **不属实**. web 路由无 `/watermark`, 前端无任何水印预览 UI | `web/src/routes/` 目录清单; `docs/dev/frontend.md` 路由索引; `previewWatermark` SDK 函数零调用 (`web/src/client/sdk.gen.ts:474-483`) |
| §1 "预览页随 style 切换" | 端点侧属实, 前端侧无 UI 可言 | `src/amane/api/routes/preview.py:67`; `web/src/client/sdk.gen.ts:474-483` |
| §2 MDC 实例 `style=OldRed, resolution_style=Default` | 属实 | `docs/superpowers/mdc-research/config_api.md:155, 158` |
| §3 内置规格 "10 张 = 相位 4 + 分辨率 6" | **不属实**. 内置为 12 张: 相位 4 + 分辨率 8 (DEFINITION_VALUES 含 HD/SD) | `ls src/amane/media/watermarks/` (含 hd.png / sd.png 共 12 张); `src/amane/parsing/file_info.py:240-251`; `src/amane/media/watermarks/__init__.py:3-4` (「内置覆盖 DEFINITION_VALUES 的每一档」) |
| §6 "设置页的 style TextInput" | 表述失准. 设置页与库级覆盖编辑器均为 SchemaForm 按 JSON schema 渲染, `style` 是 pattern 约束的 `str` 因而落为文本框; 无手写 TextInput 组件 | `web/src/routes/settings.tsx:16-17`; `web/src/components/library/overrides-editor.tsx:15-16, 237-238`; `web/src/lib/library/overrides.ts:18`; `src/amane/config/manager.py:685` |
| §6 "预览随两字段实时切换" | **不成立**. 预览请求体仅 `url + phase`, style 取自库级生效配置, 请求无法传入 style / resolution_style | `src/amane/api/models/preview.py:19-23`; `src/amane/api/routes/preview.py:43, 67` |

## 2. P1 (必须修复才能实施)

### P1-1 §3 内容清单缺 HD / SD 两档, 与「与内置同规格」自相矛盾

规格 §3 写「每套样式 = 10 张……分辨率 6 张 (480p/720p/1080p/1440p/4k/8k)」并称「与内置同规格」. 实际 `DEFINITION_VALUES` 共 8 档 (8K / 4K / 1440p / 1080p / 720p / 480p / HD / SD, `src/amane/parsing/file_info.py:240-251`), 内置包按每一档提供章图共 12 张 (`src/amane/media/watermarks/` 含 hd.png / sd.png; 模块 docstring 明示「内置覆盖 DEFINITION_VALUES 的每一档」, `src/amane/media/watermarks/__init__.py:3-4`).

后果: 被识别为 HD / SD 的视频在选中任一新样式时, hd / sd stem 在查找链第 2 级缺文件, 回退第 5 级内置 (`src/amane/media/watermarks/__init__.py:74-88`), 同一张封面出现新样式与内置 default 两种视觉混排. §4 将 resolution_style 定义为「definition 章的样式位」, 而 definition 章在 Amane 含 HD / SD, 规格必须二选一并自洽: 每套 12 张 (4 相位 + 8 分辨率), 或明确 HD / SD 不参与样式位并给出依据. §8 验收用例须覆盖 HD / SD 相位.

### P1-2 §4 的 resolution_style 分派在现有实现上无落点, §6 预览实时切换缺 API 入参

`stamp_cover` 签名只有一个 `style` 参数 (`src/amane/media/images.py:428`), 且对所有 stem (含分辨率 stem) 经同一参数查章 (466 行); 每张图至多产出一个分辨率 stem (`images.py:269-271`), 8 档分辨率候选全部经由该单参数. 规格 §4 只写「stamp_cover 查分辨率章时以 resolution_style 进查找链」, 未描述实现机制: 该变更实际触及三层签名 (`stamp_cover` 418 行 / `apply_cover_watermarks` 367 行 / `apply_cover_watermarks_from_info` 494 行) 与两个生产调用方 (`src/amane/api/routes/preview.py:58`, `src/amane/handlers/file.py:906`). 分派判据已存在 (`_stamp_kind` 可识别 DEFINITION stem, `src/amane/media/images.py:275-278`), 规格应写明按 stem 分派而非笼统表述.

预览侧问题独立存在: `WatermarkPreviewRequest` 仅含 `url` 与 `phase` (`src/amane/api/models/preview.py:19-23`), 预览端点的 style 来自库级生效配置 (`src/amane/api/routes/preview.py:43, 67`). §6「resolution_style 传入后分辨率相位自动切」中的「传入」没有路径: 前端在未保存配置前无法让预览反映未持久化的选择. 需要扩展预览请求模型 (该 API 变更未列入 §5), 或把 §6 改为「保存后预览」. 另外 §1「预览页虽随 style 切换」前提不成立: 前端不存在任何预览 UI, SDK 函数 `previewWatermark` 零调用 (`web/src/client/sdk.gen.ts:474-483`). 规格基于一个不存在的页面推导「体感不能选」的动因, §6 的对应改动随之失准.

### P1-3 §6 前端改动面指向不存在的文件, 遗漏 schema-form 机制与库级覆盖编辑器

`/watermark` 路由不存在 (`web/src/routes/` 目录清单无 watermark 文件; `docs/dev/frontend.md` 路由索引无该路由); 前端 watermark 相关引用只有库级覆盖 section 白名单 (`web/src/lib/library/overrides.ts:18`) 与列表相位 CSS overlay (`docs/dev/frontend.md:109`, 与叠印无关). 设置页由 SchemaForm 按配置 schema 渲染 (`web/src/routes/settings.tsx:16-17`), 库级覆盖编辑器同一机制 (`web/src/components/library/overrides-editor.tsx:15-16, 237-238`); `style` 渲染为文本框的原因是它是 pattern 约束的 `str` 而非枚举 (`src/amane/config/manager.py:685`).

因此改动应定位在 schema-form 字段层: 下拉选项来自运行期文件系统枚举, 不是静态 enum, 现有 `enum-field` (`web/src/components/schema-form/fields/enum-field.tsx`) 不适用; 需参照 `x-widget: "PathPicker"` / `"LibraryPicker"` 的机制 (`web/src/components/schema-form/schema/types.ts:38-40, 163-172`) 新增动态选项 widget 类型, 并在 `WatermarkConfig.style` 与新增字段上声明该元数据. 该做法可同时覆盖设置页与库级覆盖两处 UI. 规格 §6 现文让实施者修改不存在的 `watermark.tsx`, 且未列库级覆盖编辑器, 前端改动面必须重写.

## 3. P2 (建议)

### P2-1 §5 枚举遗漏插件贡献的样式名

插件样式是查找链第 3 级 (`src/amane/media/watermarks/__init__.py:10-11, 81-87`), 样式名由插件在发现期声明 (`src/amane/plugins/models.py:157`; `src/amane/plugins/manager.py:151-175`). §1 自述「插件样式扩展点」属于「已完整」机制, 但 §5 的下拉清单只枚举 `{data_dir}/watermarks/` 目录, 插件样式将不可选. 规格应并入枚举 (响应可加 `plugin` 归属标记) 或显式声明排除及理由.

### P2-2 生成内容的交付路径未定义

§3 生成 4 套内容, §7 不做上传 UI, §8 实机验收要求「切 5 种样式出图各异」. 但脚本产物如何到达部署环境的 `{data_dir}/watermarks/{style}/` (人工复制或随发布物分发) 未写; data_dir 按部署而异 (实例为 `/data/u01/apps/amane/data/`, 当前无 watermarks 目录). 不明确交付方式, §8 的实机验收不可执行.

### P2-3 样式目录运行期失效行为未写

已持久化的合法 style 值在其目录被删除后: 查找链静默回退内置 (`src/amane/media/watermarks/__init__.py:74-88`), 前端 Select 面对无匹配项的已存值如何显示未定. 另外 §5 以 `subtitle.png` 存在为枚举标记, 缺其余 stem 的目录照常列出, 部分相位回退内置产生混排 (与 P1-1 同类后果). 规格应写明前端对失效值的展示策略, 以及是否在端点响应中提示目录不完整.

### P2-4 docs/dev 同步未列入实施内容

`docs/dev/config.md:161-163` 记录 watermark 查找链契约, 新增 resolution_style 后必须同步; 若按 P1-2 扩展预览请求模型, `docs/dev/api.md:59` 的预览契约同步更新. AGENTS.md 要求修改架构与 API 时同步知识库, 实施计划应显式包含.

### P2-5 降级兼容未评估

`WatermarkConfig` 为 `extra="forbid"` (`src/amane/config/manager.py:641`), 落盘时 `exclude_defaults=True` (1467 行) 意味着非默认 resolution_style 一经保存即写入 config.toml; 回滚到不含该字段的旧版本程序时 HotSettings 校验失败, 服务无法启动. 这是 extra=forbid 配置模型的共性约束, 规格应显式接受该取舍并留档, 而非留白.

## 4. P3 (参考)

### P3-1 label 来源自相矛盾

§3 写「标签沿用 MDC-NG 中文名 (前端 i18n 映射)」, §5 响应又含 `label` 字段. 后端下发 label 则前端 i18n 映射冗余; 前端 i18n 映射则响应 label 字段冗余. 二选一.

### P3-2 非法 style 值的兼容性已有既有保障

`style` 的 pattern 校验 (`src/amane/config/manager.py:685`) 在保存期拒绝非法值 (设置写入 422), 经 API 不可能持久化非法值; 手改 config.toml 写入非法值在启动期失败属既有行为. 「用户已手输过非法 style 值」在 API 路径上不构成迁移负担, 规格可补一句说明, 避免实施者额外设计兼容逻辑.

### P3-3 端点实现风格

新增 router 采用 `prefix="/watermark", tags=["watermark"]` 与既有只读端点惯例一致 (`src/amane/api/routes/system.py:14`, `src/amane/api/routes/facets.py:28`); 响应形状应按仓库惯例落为注册在 `src/amane/api/models/` 的 Response 模型 (参照 `FacetListResponse`), 规格中 `{styles: [...]}` 为内联示意. data_dir 取法参照 `preview.py:65` (`runtime.config.cold.data_dir`).

### P3-4 生成脚本的仓库入口

`scripts/` 已有 `generate_icons.py` 及 `just icons` 入口先例. `scripts/generate_watermark_styles.py` 目录归属合适; 建议同样提供 just 入口并固定字体与尺寸参数, 保证可重复生成. 生成产物不得进入内置包 (`src/amane/media/watermarks/` 仅容纳 default 一套, 查找链第 5 级语义如此).

### P3-5 测试计划补充

§8 单测清单可补两类用例: 样式目录缺某一 stem 时该相位回退内置 (与 P1-1 / P2-3 呼应); HD / SD 相位的样式分派. 另按仓库测试规范补充非法输入用例 (如目录名含非法字符、subtitle.png 不可解码).

## 5. 结论

**FAIL.** 规格对 Amane 后端水印机制 (配置字段 / 查找链 / 两处叠加调用点) 的事实描述准确, MDC-NG 对照有据; 但存在三项必须修复的设计缺陷: (1) 内容清单缺 HD / SD 档位导致混排 (P1-1); (2) resolution_style 的实现路径与预览入参缺失, 预览实时切换不可达 (P1-2); (3) 前端改动面指向不存在的文件并遗漏 schema-form 机制与库级覆盖编辑器 (P1-3). 修复三项 P1 并吸收 P2 后可提交下一轮评审.
