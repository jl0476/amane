# 水印样式目录与可选化 设计规格

日期: 2026-12-01 · 状态: R1 评审 FAIL 已修订 (R1 三项 P1 与五项 P2 全部吸收), 待 R2

## 1. 背景与目标

MDC-NG 的水印有 5 种可选样式（`Default` / `Clean1` 清新图标样式1 / `Clean2` 清新图标样式2 / `OldRed` 老版红字幕样式 / `OldGreen` 老版绿字幕样式），且基本水印与分辨率相关水印**两个独立样式位**。Amane 的样式机制已完整（`WatermarkConfig.style` + 五级章图查找链 + 插件样式扩展点 + 预览端点吃请求级配置 `api/models/preview.py:20-29`），但:

- 部署环境没有任何非 default 样式内容（`data/watermarks/` 不存在，无样式插件）;
- 水印页 (`web/src/routes/watermark.tsx`) 与设置页的样式是 TextInput 手输名字, 无下拉、无可选清单;
- 预览虽随表单 style 切换, 但切换后无章可取 (全部回退内置), 体感"不能选".

目标: **样式可选化** — 内容 (4 套新样式章图) + 选择 UI (下拉) + 分辨率独立样式位, 对齐 MDC-NG 能力。

## 2. MDC-NG 对照 (取证结论)

- 样式枚举 `Default/Clean1/Clean2/OldRed/OldGreen`, 两个样式位: `style` (基本) + `resolution_style` (分辨率相关 4K/8K);
- 样式在 MDC-NG 是后端二进制程序化合成, **无可复制资源**; 本地以 Amane 章图 PNG 体系自建同命名样式;
- 实例在用 `style=OldRed, resolution_style=Default`。

## 3. 章图内容 (自建 4 套)

每套样式 = **12 张** 1000×600 透明 PNG, 与内置章图实物清单逐一对齐 (以 `src/amane/media/watermarks/` 的 12 张 PNG 为准, 不按 `DEFINITION_VALUES` 符号推导——上游 0.30 档位合并后该符号为 6 档 + HD/SD 旧名别名): 相位 4 张 (subtitle/uncensored/cracked/leaked) + 分辨率 8 张 (480p/720p/1080p/1440p/4k/8k, hd/sd 为旧名别名各生成独立文件与内置清单对齐)。**缺档会混排**: HD/SD 视频查不到新样式章会回退内置 default, 与所选样式不一致 (查找链回退)。

`scripts/generate_watermark_styles.py` 用 Noto Sans CJK Bold 程序化生成 (系统已装 30 个 CJK 字体), 可重复可调参; 挂 just 入口 (`generate_icons.py` 先例)。

| 样式 | 目录名 | 视觉 |
|---|---|---|
| 默认 | (内置) | 现有内置章, 不动 |
| 清新图标样式1 | `clean1` | 白字 + 深色半透明圆角底条, 无衬线 |
| 清新图标样式2 | `clean2` | 白字 + 细描边胶囊框, 无底条 |
| 老版红字幕样式 | `oldred` | 黄字红底粗边 (老式字幕组风) |
| 老版绿字幕样式 | `oldgreen` | 白字绿底粗边 |

标签沿用 MDC-NG 中文名 (前端 i18n 映射)。

**交付路径**: 生成脚本默认产出到 `{data_dir}/watermarks/` (读 `AMANE_DATA_DIR`), 部署步骤 = 跑脚本 → 重启不必要 (章图按需读取); 开发验证可在副本 data_dir 生成后目检。

## 4. 行为变更: 分辨率独立样式位

`WatermarkConfig` 新增 `resolution_style: str = "default"` (同 pattern 校验): **分辨率相位** (definition 章) 的样式位, 其余相位用 `style`。

实现路径 (三层签名与两调用方, R1 P1-2):

- `media/images.py::stamp_cover` 增 `resolution_style: str = "default"` 参数; 分辨率 stem (经既有 `_stamp_kind` 判定, `images.py:275`) 以 `resolution_style` 查章, 其余相位用 `style`;
- `apply_cover_watermarks` / `apply_cover_watermarks_from_info` 透传该参数;
- 两个调用方: `api/routes/preview.py` (传 `req.config.resolution_style`) 与 `handlers/file.py::_place_library_images` (传生效配置的 resolution_style)。刮削无第三条叠加路径。

默认值下两字段同为 default, 现有行为不变。

**回滚兼容** (R1 P2-5): `WatermarkConfig` 为 `extra="forbid"` (`manager.py:641`) — 回滚到不含 `resolution_style` 的旧版程序时, 持久化了该键的 config.toml 会启动失败。处置: 发布说明写明「回滚需同步还原 config.toml 的 watermark 节」; 不为本仓库内部回滚牺牲严格性。

## 5. API

`GET /api/watermark/styles` → `{styles: [{name, builtin}]}` (label 由前端 i18n 映射, 后端不携带):

- `default` 恒在 (label 走 i18n);
- `{data_dir}/watermarks/` 下含 `subtitle.png` 的一级目录;
- **插件贡献的样式名** (R1 P2-1, `plugins/manager.py` 的 `style_names` / `watermark_style` 扩展) 一并列入, `builtin=false`;
- 运行期目录被删的已存值 (R1 P2-3): 端点不再列出的样式在下拉中置灰并标注「目录缺失」; 目录不完整 (缺部分 stem 的 PNG) 时置灰标注「目录不完整 (缺 N 张)」; 叠加时缺失章图回退内置 (既有查找链行为), 不报错。

无写接口 (样式内容是文件管理, 不做 CRUD)。响应落 `api/models` 模型 (仓库惯例)。

## 6. 前端 (按部署 worktree 实态, R1 P1-3 修订)

- **水印页** (`web/src/routes/watermark.tsx`, 存在且已接预览): style TextInput → Select (选项来自 §5 端点 + 中文 label); 新增 resolution_style 下拉; 预览**无需端点改动** — 页面已把整份表单 `config: form` 传给预览端点 (`watermark.tsx:139`), 端点 `req.config` 直接采用 (`preview.py:44`), 表单新增字段后预览自动跟随;
- **设置页** (`settings.tsx`) 与 **库级覆盖编辑器** (`overrides-editor.tsx`): 均为 SchemaForm 按 JSON schema 渲染 — style/resolution_style 需动态选项, 参照既有 `x-widget: "PathPicker"` 机制新增样式选择 widget (选项经端点注入);
- 手输名字的兜底删除: 选项外的值由 Select 不可表达, 已存非法值由既有 pattern 校验在保存期 422 (`manager.py` style pattern)。

## 7. 不做

- 章图 CRUD / 上传 UI (文件管理走用户自己的手段);
- 样式预览缩略图网格 (Select + 预览页实时叠加已足够);
- MDC-NG 样式的像素级复刻 (自建风格, 用户验收后再调);
- docs/dev 同步 (`config.md` 查找链契约、`api.md` 预览契约) 列入实施清单 (R1 P2-4), 不在本规格展开。

## 8. 验收

- 单元: 端点枚举 (空目录/多目录/插件样式)、`resolution_style` 相位分派 (分辨率章走 resolution_style、相位章走 style)、缺 stem 回退内置、HD/SD 档章存在、默认值不变行为;
- 实机: 预览页切 5 种样式出图各异 (含分辨率相位独立切换); 整理产物随所选样式落章; 设置页与库级覆盖持久化回读一致; 生成脚本重复执行幂等。
