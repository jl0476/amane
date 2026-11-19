# MDC P5 站点源插件化实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 subagent-driven-development（推荐）或 executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** MDC 未迁移 8 源中 **7 个**（Carib/Madou/Madouqu/Mmtv/miss_av/hbox_jp/**xiao_huang_shu**）以 `FilmSourcePlugin` 插件形态补齐；avmoo（javbus 同库镜像）默认放弃；插件源获得与内置站一致的 per-source 网络策略（proxy/cookie/browser）；缺省（未装插件）行为与基线一致。

**架构：** 先补前置接线（插件源 per-source 网络策略三腿：browser 腿 = `for_source` 派生视图、cookie 腿 = context.site_config 逐请求显式传参、proxy 腿 = host 键控；`site_config` 键域放宽），再按侦察分组逐站实现插件（源码入库 `plugins-dist/`，部署经既有安装 API）；解析用 fixture 回放测试（不依赖实连），实连验证归实机验收。站点识别/聚合/冷却/字段链等宿主机制对插件源透明（P4/P1 补遗已通）。

**技术栈：** Python 3.14 / parsel（宿主既有）/ pydantic / pytest。

**规格：** `docs/superpowers/specs/2026-11-19-mdc-p5-site-plugins-design.md`（第 2 版；计划的全部取值与协议来自它，执行者两份都读）

## 全局约束

- 缺省（未装插件）行为与 base_revision 一致；既有用例零断言改动。
- 站点插件**源码入库** `plugins-dist/<ns.local>/`（含 fixtures/），**不进** `src/amane/`；宿主 discover 只扫 data 目录。
- 每站实施期先侦察（域名/可达性/页面结构），不可行站显式放弃记录（设计 §0 决策 7）。
- uv 一律 `UV_DEFAULT_INDEX=https://pypi.org/simple`；uv.lock 镜像改写不得提交。
- 每任务收口: 新用例 RED → GREEN + 全仓回归 + ruff/pyright/ty 全绿；插件加载用既有测试夹具模式（`tests/plugins/test_plugin_system.py::write_plugin` 先例）。
- 提交 Conventional Commits + 中文。

## 审查重点（Review Focus）

1. **T1 的 per-source 语义（三腿）**: browser 腿 = for_source 派生视图（use_browser/browser_backend 生效）; cookie 腿 = context.site_config 逐请求显式传参; proxy 腿 = host 键控自动; 内置站 for_source 语义零改动; site_config 插件 id 键的 strict/生命周期分层（同构 face_detector/actor_sites 先例）。
2. **站点插件的解析质量**: fixture 必须来自真实页面录制（脱敏）；番号归一不能把无关页误判为命中；未命中 None / SourceError 分类符合 v1 纪律。
3. **分发边界**: `plugins-dist/` 不被宿主 discover 扫描；安装 API 装载后行为一致（install → discover → provider 构建全链）。
4. **放弃决策**: 域名不可考/不可达/反爬超能力的站显式放弃，不得硬凑（设计 §0 决策 7）。

## 文件结构

- `plugins-dist/acme.carib/plugin.py`、`plugins-dist/mdou.madou/…`、`mdou.madouqu/…`、`xhs.xiao_huang_shu/…`、`mmtv.mmtv/…`、`mav.miss_av/…`、`hbox.hbox_jp/…`（命名空间按实际域名/制作方裁量，过 `validate_external_source_id`）
- `src/amane/crawlers/factory.py`：插件源 per-source 派生（T1）
- `src/amane/config/manager.py`：site_config 键域校验放宽（T1）
- 测试：`tests/plugins/test_site_plugins.py`（站点插件族）、`tests/plugins/test_plugin_system.py`（T1 接线扩展）

---

### 任务 1：插件源 per-source 网络策略（前置接线）

**目标：** 插件源获得与内置站一致的 proxy/cookie/browser 覆盖。

**测试（断言口径）：**

```python
def test_site_config_accepts_plugin_id(): ...        # 合法 namespaced 插件 id 键 → 校验通过（格式校验口径）
def test_site_config_unknown_id_strict_422(): ...    # strict 下未注册/已禁用插件 id 键 → ValueError
def test_site_config_missing_tolerated(): ...        # 生命周期路径 warning 容忍
def test_plugin_client_derived_for_source(): ...     # 插件 context.http_client 为 for_source 派生视图（browser 腿: use_browser/browser_backend 覆盖生效）
def test_plugin_context_exposes_site_config(): ...  # PluginContext.site_config 送达（cookie 腿: 逐请求显式传参; browser/proxy 由派生视图与 host 键控承载）
def test_site_config_plugin_id_survives_completer(): ...  # 合法插件 id 键不被补全校验器丢弃
def test_plugin_without_site_config_baseline(): ...  # 无站点配置 → 行为与基线一致
def test_builtin_for_source_unchanged(): ...         # 内置站 for_source 语义零改动
def test_site_config_model_boundaries(): ...        # SiteConfig 参数边界（沿用既有校验; 插件 id 键格式合法）
def test_poster_route_with_plugin_id_e2e(): ...     # content_routes 引用插件 id → 聚合端到端（P4 先例延续）
def test_multiple_site_plugins_coexist(): ...       # 多站点插件同时装载互不干扰
```

**步骤：**

- [ ] **步骤 1：编写失败的测试**
- [ ] **步骤 2：运行测试验证失败**
- [ ] **步骤 3：实现** —— `config/manager.py`: `site_config` 校验放宽——**`_complete_site_config` 补全校验器**（内置 SiteName 键维持补全, 合法 namespaced 插件 id 键保留直通, 其余未知键丢弃）+ 存在性/启用性挂 `validate_hot_settings`（strict_reference_checks 同构先例）；`plugins/api.py`: `PluginContext` 增 `site_config: SiteConfig | None`；`crawlers/factory.py`: 插件 context 构建注入 `http_client=self._http.for_source(plugin_id, site_config.get(plugin_id))`（browser 腿）+ `site_config=site_config.get(plugin_id)`（cookie 腿, 逐请求显式传参）。


- [ ] **步骤 4：运行测试验证通过 + 全仓回归**

运行：`uv run pytest tests/plugins/ tests/config/ tests/api/ tests/crawlers/ -q` 全过; 全仓不回归。
收口：`uv run pyright` 0 errors。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/ tests/
git commit -m "feat(plugins): 插件源接入 per-source 网络策略 (SiteConfig 送达通道)"
```

---

### 任务 2：中文系站点插件（Madou/Madouqu/xiao_huang_shu）

**目标：** MDC `cn` 链 4 源中 3 个（Madou/Madouqu/xiao_huang_shu）以插件补齐（Mmtv 归任务 4）; content_types={chinese}。

**前置侦察（步骤 0）:** 域名确认（madou.club/madouqu.com/多变体——u01 直连不可达, 用部署侧代理或公开镜像档案确认页面结构）；侦察失败 → 显式放弃记录。

**测试（断言口径）：**

```python
def test_madou_config_model_boundaries(): ...        # config_model 参数边界（空值/非法值/多余键拒绝）
def test_madou_search_and_detail_parsed(): ...       # fixture 回放: search → detail → 字段完整
def test_madouqu_family_code_shared(): ...           # 麻豆族共享骨架, 每站差异配置
def test_xhs_parsed_independently(): ...             # xhs 独立解析
def test_chinese_content_type_declared(): ...        # descriptor content_types={chinese}
def test_number_normalization_site_prefix(): ...     # 站点前缀剥离/番号归一
def test_miss_returns_none(): ...                    # 未命中 None
def test_source_error_classification(): ...          # 分类失败 SourceError
def test_plugins_install_via_api(): ...              # install → discover → provider 构建全链
```

**步骤：**

- [ ] **步骤 0：侦察**（域名/结构/fixture 录制脱敏; 不可行 → 放弃记录, 任务改为已完成-部分并说明）
- [ ] **步骤 1：编写失败的测试**（fixture 回放）
- [ ] **步骤 2：运行测试验证失败**
- [ ] **步骤 3：实现** —— 三站插件（麻豆系共享骨架 + xhs 独立）, `plugins-dist/` 源码入库, fixtures 脱敏。
- [ ] **步骤 4：运行测试验证通过 + 全仓回归**
- [ ] **步骤 5：Commit**

```bash
git add plugins-dist/ tests/
git commit -m "feat(plugins): 中文系站点插件 (Madou/Madouqu/xiao_huang_shu)"
```

---

### 任务 3：Carib 插件

**目标：** 无码链头部源补齐（content_types={uncensored, amateur}）。

**测试（断言口径）：**

```python
def test_carib_config_model_boundaries(): ...        # config_model 参数边界
def test_carib_search_and_detail_parsed(): ...       # fixture 回放解析
def test_carib_prefix_stripped(): ...                # caribbeancom 前缀剥离（airav/iqqtv 先例）
def test_carib_content_types_declared(): ...         # {uncensored, amateur}
def test_carib_cf_rendered_fixture(): ...            # fixture 为渲染后 HTML
def test_carib_install_chain(): ...                  # install → provider 全链
```

**步骤：**

- [ ] **步骤 0：侦察**（页面结构 + CF 渲染后 HTML 录制）
- [ ] **步骤 1–4：TDD 同任务 1 模式**
- [ ] **步骤 5：Commit**

```bash
git add plugins-dist/ tests/
git commit -m "feat(plugins): Carib 站点插件 (无码链头部)"
```

---

### 任务 4：聚合站插件（Mmtv/miss_av）

**目标：** 两聚合源补齐（MDC 路由横跨 censored/uncensored/amateur/fc2/cn 五链; content_types 按实测）。

**测试（断言口径）：** 同任务 2 模式（两站共享骨架 + 每站差异；分页边界；多语言 trait 按实测）+ 每站 config_model 参数边界用例（设计 §7 每站行）。

**步骤：**

- [ ] **步骤 0：侦察**（7mmtv 域名变体/missav 变体 + 结构录制；不可行 → 放弃记录）
- [ ] **步骤 1–4：TDD 同任务 2 模式**（两站共享骨架）
- [ ] **步骤 5：Commit**

```bash
git add plugins-dist/ tests/
git commit -m "feat(plugins): 聚合站插件 (Mmtv/miss_av)"
```

---

### 任务 5：hbox_jp 插件

**目标：** 厂商站模式补齐（MDC 在 `jav_censored` 链第 5 位; content_types 实测定）。

**测试（断言口径）：** 同任务 3 模式（厂商站形态、302 跳转目标解析）+ config_model 参数边界用例（设计 §7 每站行）。

**步骤：**

- [ ] **步骤 0：侦察**（302 跳转目标 + 结构录制）
- [ ] **步骤 1–4：TDD 同任务 3 模式**
- [ ] **步骤 5：Commit**

```bash
git add plugins-dist/ tests/
git commit -m "feat(plugins): hbox_jp 站点插件"
```

---

### 任务 6：收口（文档同步 + 全量验证）

**目标：** 文档同步; 全量门禁; 实连验证清单移交。

**步骤：**

- [ ] **步骤 1：文档同步** —— `docs/dev/plugins.md` 补站点插件清单与 `plugins-dist/` 分发约定; `docs/user/plugins.md` 补安装说明（社区文档 v2 化不在本任务, 记收尾清单）。
- [ ] **步骤 2：全量门禁** —— pytest 全仓 / ruff / pyright 0 errors / ty / pnpm check / generate 零漂移 / alembic 单头。
- [ ] **步骤 3：实连验证清单** —— 各已实现站 + 部署侧代理配置的实连抽验步骤写入交付报告（实机验收清单项）。
- [ ] **步骤 4：Commit**

```bash
git add docs/ plugins-dist/ tests/
git commit -m "docs(plugins): 站点插件清单与分发约定 (P5 收口)"
```

---

## 自检记录

- **规格覆盖度**：§0 决策 1（T2–T5 站点插件 + avmoo 放弃）、决策 2（T1）、决策 3（cookies 走 SiteConfig + PluginContext.site_config 送达 —— T1 两腿）、决策 4（get_html AUTO —— 站点实现约定）、决策 5（plugins-dist 入库 —— 各任务文件）、决策 6（T2–T5 分组）、决策 7（各任务步骤 0 侦察与放弃规则）、决策 8（fixture 回放 —— 各任务测试）、决策 9（v1 失败语义 —— 各任务测试行）、决策 10（avmoo —— 设计 §8/计划明确放弃）。
- **类型一致性**：T1 接线先行（T2–T5 依赖 per-source 客户端）；无跨任务新契约。
- **审查重点**：四条分别钉在 T1（per-source 语义）、T2–T5（解析质量 + fixture 真实性）、放弃决策（侦察不硬凑）。
- **并行分组**：T1 串行先行（T2–T5 依赖派生客户端）；T2–T5 串行（每任务含侦察，侦察结果影响后续站可行性；且站点插件互不依赖可并行但侦察耦合小——按 SDD 串行惯例执行）；T6 收口。
- **R0001 修订记录（R0002 复审指出后按实际改写; 每处断言执行 + 全文检索验证）**：P1-01 送达通道改为 `PluginContext.site_config`（for_source 保持 browser 视图职责不变 —— cookie 无 for_source 通道, 审核正确）; P2-01 前置/base 统一 30b0e4b（fix-R0000 误写 fb9268b —— 冷却等依赖面只在 30b0e4b）; P2-02 放宽点改在 `_complete_site_config` 补全校验器（未知内置名丢弃语义, 合法插件 id 保留）; P2-03 域名多变体走 SiteConfig.base_url（host 键控通道）; P2-04 hbox_jp 修正为 censored 链第 5 位; P2-05 目标行七站修正（xhs 补入、avmoo 移出计数）; P2-06 T1 测试补五条（「穿线接线」为 P1 补遗周期内容误植, R0003 已勘误并从本计划删除）; P3-1 run.json 落盘; P3-2 cn 链措辞; P3-3 聚合站五链面; P3-4 冷却缩写歧义。
- **放弃预案**：任一站点侦察失败（域名不可考/不可达无代理/反爬超能力）→ 该站显式放弃记录，任务改为「已完成-部分」；全部失败则实现阶段仅余 T1+T6，交付报告如实陈述。
- **快照口径声明**：阶段快照仅绑定设计与计划两份产物（run.json 的 reference_files 不参与绑定——工作树在 main checkout, 与 30b0e4b 基线的部分文件不同, 绑定反而错锚基线）; 代码事实核查以 base_revision `30b0e4b` 实码为准（git show）。
- **R0002 修订记录（R0003 复审前自查完整落盘, 每处断言执行）**：P1-01 browser 腿机制统一为 for_source 派生视图（决策 2/§3.1 现状句/§3.2.2/决策 4/§3.3 五处同步; get_html 无逐请求 browser 参数, 根客户端路线下 per-site use_browser/browser_backend 对插件 id 失效 —— 审核正确）; P1-02 删除误植的 P1 补遗穿线段（跨迭代复制粘贴错误, 该段在 p1-followup 已实现）+ 自检记录同步; P2-02(残留) §3.1 键校验旧句修正; P2-04(残留) T5 目标行 censored 链修正; P2-06(残留) T2–T5 每站 config_model 参数边界用例补入; P3-01 头部版本标记第 2 版; 流程项 run.json 声明快照口径（声明段实为 R0003 轮落盘, 原记录轮次归属勘误）; 
