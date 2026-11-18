# MDC P1 补遗（命名分类映射与源级冷却）实现计划

> **面向 AI 代理的工作者：** 必需子技能：使用 subagent-driven-development（推荐）或 executing-plans 逐任务实现此计划。步骤使用复选框（`- [ ]`）语法来跟踪进度。

**目标：** 命名模板新增 `{category}` 占位符（规则 → 映射 → 枚举回退三级解析, 配置随 NamingConfig 逐库覆盖）；站点级显式冷却秒数（同 host 串行且间隔 ≥ cooldown, 与漏桶叠加）；缺省配置下全部行为与 base_revision 一致。

**架构：** 分类在配置模型（NamingConfig 两字段）+ 解析函数（`resolve_category`）+ 占位符登记（穷尽清单四点: TemplateVariables/_CLIP_KEYS/_PATH_VALUED_PLACEHOLDERS/schema 基座描述）三点落地；冷却在配置模型（SiteConfig 字段）+ WebClient per-host 冷却通道（锁 + monotonic 时间戳）两点落地。无插件契约改动、无迁移、无新依赖。

**技术栈：** Python 3.14 / pydantic / aiolimiter（既有）/ pytest。

**规格：** `docs/superpowers/specs/2026-11-18-mdc-p1-followup-category-cooldown-design.md`（第 2 版；计划的全部取值与协议来自它，执行者两份都读）

## 全局约束

- 缺省配置（cooldown=0、mapping={}、rules=[]）下行为与 base_revision 逐行为一致；既有用例零断言改动（新增用例除外）。
- `{content_type}` 行为不变；`{category}` 为纯新增占位符。
- 类型安全第一；禁内部导入；uv 一律 `UV_DEFAULT_INDEX=https://pypi.org/simple`；uv.lock 镜像改写不得提交。
- 每任务收口: 新用例 RED → GREEN + 全仓回归 + ruff/pyright/ty 全绿。
- 提交 Conventional Commits + 中文。

## 审查重点（Review Focus）

1. **T1 的解析顺序**：规则列表序首条命中即停；number 与 file_path 双匹配面；映射缺键回退枚举值（不是空串）。
2. **T1 的占位符穷尽**：TemplateVariables/_CLIP_KEYS/_PATH_VALUED_PLACEHOLDERS/schema 描述四点齐全；`PLACEHOLDER_MAP_KEYS`/filter 表/VARIABLE_MAP 确认未动。
3. **T2 的冷却语义**：同 host 串行（锁覆盖「等待+时间戳更新+发出」整体）；间隔 ≥ cooldown 的 monotonic 断言方式；`cooldown=0` 零开销直通；漏桶不受扰动。
4. **T2 的超时边界**：冷却等待发生在请求发出之前, 不计入请求 timeout。
5. **回归面**：无配置时既有用例零断言改动；golden 逐字节不变。

## 文件结构

- `src/amane/config/manager.py`：NamingConfig 两字段 + `CategoryRule`（T1）；SiteConfig `cooldown_seconds`（T2）
- `src/amane/organize/template.py`：`resolve_category` + `category` 变量 + `_CLIP_KEYS` + 基座描述（T1）
- `src/amane/organize/path_templates.py`：`_PATH_VALUED_PLACEHOLDERS` 增 category；`resolve_paths`/`resolve_sidecar_paths` 增 category 解析参数（T1）
- `src/amane/handlers/file.py`、`src/amane/api/routes/libraries.py`、`src/amane/api/routes/metadata.py`、`src/amane/library/cleanup/footprint.py`：四个生产调用点注入生效 NamingConfig 的映射/规则（T1, 与 P4 任务 6 占位符注册表透传同点位）
- `src/amane/net/http.py`：WebClient 冷却通道（cooldowns 表 + per-host 锁 + 时间戳）（T2）
- 测试：`tests/config/test_config_manager.py`、`tests/organize/test_template_*.py`、`tests/handlers/test_organize.py`、`tests/api/test_naming_preview.py`、`tests/library/test_footprint.py`、`tests/net/test_http*.py`（按现状文件名对齐）

---

### 任务 1：命名分类映射与规则

**目标：** `{category}` 三级解析（规则 → 映射 → 枚举回退）+ 配置校验 + 占位符登记四点 + 逐库覆盖。

**测试（断言口径）：**

```python
def test_category_rule_hits_by_number(): ...        # 规则命中 number → rule.category
def test_category_rule_hits_by_file_path(): ...     # 规则命中 file_path → rule.category
def test_category_rule_first_match_wins(): ...      # 列表序首条命中即停
def test_category_mapping_applies_on_no_rule(): ... # 无规则命中 + 映射有键 → 映射值
def test_category_falls_back_to_enum_value(): ...   # 无规则命中 + 映射缺键 → content_type 枚举值
def test_category_mapping_key_validation(): ...     # 键非 ContentType 值 → 422; 值空串 → 422
def test_category_rule_pattern_validation(): ...    # pattern 不可编译 → 422; category 空串 → 422
def test_category_in_clip_keys(): ...               # 超长截断 200 字节
def test_category_is_path_valued(): ...             # 含分隔符的映射值产生多级目录; 剧照名模板禁用清单含 category
def test_schema_includes_category(): ...            # path-template-schema placeholders 含 category 与描述
def test_backend_render_identical(): ...            # native/jinja 对同一模板+数据渲染一致
def test_category_per_library_override(): ...       # 库行覆盖 category_mapping 生效
def test_category_threaded_through_entries(): ...   # 四个生产调用点（naming preview / NFO 重写 / 整理 / 清理反解）经真实入口渲染 {category}
def test_plugin_placeholder_and_category_coexist(): ...  # 插件占位符与内置 {category} 同模板共存渲染
```

**步骤：**

- [ ] **步骤 1：编写失败的测试**（config 校验 + 模板渲染 + schema 派生 + 覆盖层）
- [ ] **步骤 2：运行测试验证失败**
- [ ] **步骤 3：实现** —— `CategoryRule` 模型（pattern 编译校验/category 非空）；NamingConfig 两字段（mapping 键校验器）；`resolve_category`（规格 §3.1 算法, 纯函数）+ `category` 进 `_build_variables`（收解析结果 str）；登记 `_CLIP_KEYS`（template.py）与 `_PATH_VALUED_PLACEHOLDERS`（path_templates.py）；基座描述补 category。**注意**：`PLACEHOLDER_MAP_KEYS`/filter 表/`VARIABLE_MAP` 不动；插件占位符名空间校验已覆盖内置重名（发现期拒 category 无需额外处理）。
**穿线接线（设计 §3.3）**: `organize/path_templates.py::resolve_paths`/`resolve_sidecar_paths` 增可选 `category_mapping`/`category_rules` 参数（`_build_variables` 收解析结果 `category: str`）; 四个生产调用点注入生效值 —— `api/routes/libraries.py`（naming preview）、`api/routes/metadata.py`（NFO 重写）、`handlers/file.py`（整理, 经 EffectiveOrganizeConfig.naming）、`library/cleanup/footprint.py`（清理反解）—— 与 P4 任务 6 的占位符注册表透传同点位同模式; 中间跳（`resolve_paths` 内部对 sidecar/剧照名的再调用）同参透传。

- [ ] **步骤 4：运行测试验证通过 + 全仓回归**

运行：`uv run pytest tests/organize/ tests/config/ tests/api/ tests/handlers/ tests/library/ -q` 全过; 全仓不回归; golden 不涉及（模板渲染不触水印）。
收口：`uv run pyright` 0 errors。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/config/manager.py src/amane/organize/ tests/
git commit -m "feat(organize): 命名分类映射与正则规则 ({category} 三级解析)"
```

---

### 任务 2：源级冷却秒数

**目标：** SiteConfig 显式冷却; 同 host 串行且间隔 ≥ cooldown; 与漏桶叠加; cooldown=0 直通。

**测试（断言口径）：**

```python
def test_cooldown_default_zero(): ...               # 默认 0; 字段校验 (负数/超 3600 → 422)
def test_cooldown_table_built_per_host(): ...       # WebClient 构建 cooldowns 表 (站点配置 → host)
def test_cooldown_enforces_min_interval(): ...      # 同 host 两请求间隔 ≥ cooldown (monotonic 断言)
def test_cooldown_serializes_same_host(): ...       # 并发同 host 请求串行 (锁语义)
def test_cooldown_per_host_isolation(): ...         # 不同 host 互不影响
def test_zero_cooldown_passes_through(): ...        # cooldown=0 无额外等待
def test_rate_limit_still_enforced(): ...           # 漏桶与冷却叠加 (rate_limit 仍生效)
def test_cooldown_timeout_not_consumed(): ...       # 冷却等待不计入请求 timeout (请求 timeout 从发出起算)
```

**步骤：**

- [ ] **步骤 1：编写失败的测试**（net 层: 用短 cooldown (如 0.2s) + monotonic 断言; 无需真实网络 —— WebClient 的请求路径按现状测试模式替身）
- [ ] **步骤 2：运行测试验证失败**
- [ ] **步骤 3：实现** —— SiteConfig.cooldown_seconds; WebClient 构建 cooldowns 表（与 `_limiters` 同构建模式, 优先级: 仅 SiteConfig）+ per-host `asyncio.Lock` + `last: dict[host, monotonic]`; 请求路径: cooldown>0 的 host 走「锁内等待 → 时间戳更新 → 发出」; cooldown=0 直通。

- [ ] **步骤 4：运行测试验证通过 + 全仓回归**

运行：`uv run pytest tests/net/ tests/crawlers/ tests/config/ -q` 全过; 全仓不回归。
收口：`uv run pyright` 0 errors。

- [ ] **步骤 5：Commit**

```bash
git add src/amane/config/manager.py src/amane/net/http.py tests/
git commit -m "feat(net): 站点级冷却秒数 (同 host 串行且间隔不低于冷却)"
```

---

### 任务 3：文档同步与全量验证

**目标：** 用户/开发文档同步; 全量门禁收口。

**文件：**
- 修改：`docs/user/organize.md`（命名分类: `{category}` 与映射/规则配置）、`docs/dev/` 涉及冷却与分类的跨模块契约核对（`docs/dev/naming.md` 或对应文件按现状; `docs/dev/api.md` 如 schema 变化）。

**步骤：**

- [ ] **步骤 1：文档同步**（只写当前状态; 精简纪律）
- [ ] **步骤 2：全量门禁**

运行：`uv run pytest tests/ -q -n logical --dist worksteal` 全过; ruff check + format; pyright 0 errors; ty 全绿; `pnpm check`; `just generate` 零漂移; `uv run alembic heads` 单头（本期零迁移）。

- [ ] **步骤 3：Commit**

```bash
git add docs/
git commit -m "docs(user): 命名分类映射与站点冷却配置说明"
```

---

## 自检记录

- **规格覆盖度**：§3 分类（T1 全部）、§4 冷却（T2 全部）、§5 不变量（T1/T2 各自回归 + 缺省行为一致）、§6 测试策略（各任务测试行）、§7 顺序（T1→T2→T3）。
- **类型一致性**：`CategoryRule` T1 定义即消费; `cooldown_seconds` T2 定义即消费; 无跨任务引用。
- **审查重点**：三条分别钉在 T1（解析顺序 + 占位符穷尽）、T2（冷却语义 + 超时边界）、回归面（全局约束）。
- **R0001 修订记录（R0002 复审后按实际改写）**：1 P1 + 3 P2 中, P1 基线重钉 fb9268b（已落地: run.json + 前置声明）; P2-1 ContentType 七成员（已落地: §3.1/§3.2/§6; R0002 指出 §2/§8 两处残留, 本轮清除）; P2-2 文件归属与穿线（R0001 轮仅部分落盘, R0002 复审指出后本轮补齐: 文件结构段重写 / path_templates.py 归属 / resolve_paths+resolve_sidecar_paths 增参 / 四调用点注入 / 真实入口与 footprint 回归测试 / 步骤 3 穿线接线）; P2-3 穿线路径设计段已落地（§3.3）。4 条 P3: P3-1 冷却通道覆盖范围与重入（R0002 复审指出上轮声称未应用, 本轮已真正写入 §4.2; 解释对象已对准原问题: 冷却锁重入粒度 + 浏览器/solver 通道不受冷却 + 与 acquire `_serialized` 分属两层）; P3-2 多站同 host 取值（已落地 §4.1）; P3-3 timeout 归因措辞（本轮已真正移除「与 MDC 一致」归因）; P3-4 架构行计数（已随文件结构段重写消除）。
- **并行分组**：T1 与 T2 都改 `config/manager.py`（不同类）—— 串行 T1→T2→T3, 每任务独立提交; 规模小, 不做并行裁决。
