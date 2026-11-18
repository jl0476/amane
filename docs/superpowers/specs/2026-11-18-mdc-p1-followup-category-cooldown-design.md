# 设计规格：P1 补遗 —— 命名分类映射与源级冷却（MDC 迁移收尾）

> 日期: 2026-11-18
> 状态: 待审阅（第 2 版，按 R0001 审核修订 1 项 P1 / 3 项 P2；基线重钉 633bb6c → fb9268b）
> 范围: MDC 迁移差距清单中的两项遗留 —— ① 命名分类映射与正则规则（MDC naming 段 `category_mapping`/`category_rules`）；② 源级冷却秒数（MDC 源级 `cooldown_seconds`）。播放插件与 AI 命名模板经用户决策不做
> 上游总纲: `docs/superpowers/mdc-roadmap.md`「P1 — 命名与整理」（分类映射行）、「P0 — 配置基础层」（冷却行）
> 前置: 本迭代实现于 P4 分支之上 —— base_revision 为 `feat/mdc-p4-plugin-api-v2` @ `fb9268b`（P4 任务 6 的占位符注册表化/schema 基座描述/插件发现期校验是本设计的依赖面）; MDC 语义以逆向材料 `docs/superpowers/mdc-research/config_api.md`/`scraping_orchestration.md`/`provider_config.md` 为准

## 0. 已定决策

| # | 决策 | 结论 |
|---|---|---|
| 1 | 分类映射存放 | `NamingConfig` 新增 `category_mapping: dict[str, str] = {}` 与 `category_rules: list[CategoryRule] = []` —— 随既有覆盖层可逐库覆盖（MDC 同放 naming 段）；不建 DB 表（规则条数少, 且 parse_rules 的 DB 范式用于「解析期参数化」, 分类规则只在命名期消费） |
| 2 | 分类占位符 | 新增 `{category}` 占位符：解析顺序 = `category_rules` 按序首条命中（正则匹配 number 与 file_path, `re.search`）→ 命中输出规则的 `category`；未命中 → `category_mapping` 含该 ContentType 键则输出映射值；映射缺键 → 回退 `content_type` 枚举值（现状行为, 向后兼容） |
| 3 | `{content_type}` 不变 | 既有占位符保持输出 ContentType 枚举值; `{category}` 为新增, 二者并存 |
| 4 | 占位符登记 | 按插件化后穷尽清单落地: `TemplateVariables` 增 `category`（自动进 `PLACEHOLDERS`）、纳入 `_CLIP_KEYS`（200 字节截断）、纳入 `_PATH_VALUED_PLACEHOLDERS`（映射值可能含路径分隔符）; `PLACEHOLDER_MAP_KEYS`/filter 表/`VARIABLE_MAP` 不动（category 非闭合取值、无 `?`） |
| 5 | 规则模型 | `CategoryRule`: `pattern: str`（可编译正则, pydantic 校验器即时验证）、`category: str`（非空）; 规则按列表序生效, 首条命中即停 |
| 6 | 冷却配置 | `SiteConfig` 新增 `cooldown_seconds: float = Field(default=0, ge=0, le=3600)`（每站显式冷却秒数）; `0` = 不冷却（现状行为不变） |
| 7 | 冷却语义 | 同 host 的请求**串行且间隔 ≥ cooldown_seconds**（MDC 冷却锁语义）; 与既有 per-host 漏桶（`rate_limit` req/s）叠加生效 —— 两者都满足（取更慢者）; **按 host 维度而非源 id 维度**（真实风控在 host, 且与现有 per-host limiter 同维度; 同 host 的插件请求同样受约束） |
| 8 | 冷却实现层 | `net/http.py::WebClient` 的 per-host 通道（与 `_limiters` 同构建模式）: 每 host 一把 `asyncio.Lock` + 最近请求时间戳 —— 进入临界区后等待「距上次请求 ≥ cooldown」再发出; `aiolimiter` 漏桶保持不动 |
| 9 | 403 触发的动态冷却 | **本期不做**: 403/blocked 的应对已有浏览器切换路径（`use_browser=auto` + solver）, MDC 的 403 在 Amane 的对应物是切浏览器而非冷却; 只做显式配置冷却（roadmap 方案「漏桶为主, 冷却作为补充」的最小实现） |
| 10 | 插件源 | 源家族插件经共享 `HttpClient`/`WebClient` 发请求（v1 纪律）, 天然落在 per-host 冷却通道内; 不为插件新增冷却声明字段（按 host 维度已覆盖） |

## 1. 目标与非目标

**目标**：① 命名模板可用 `{category}` 输出「正则规则 → 类型映射 → 枚举回退」三级解析的分类名，配置随 NamingConfig 逐库覆盖；② 站级显式冷却秒数使同 host 请求串行且满足最小间隔。

**非目标**：403 触发的动态冷却窗口；占位符 filter 注册；category_rules 的 DB 表化；冷却对代理出口/全局维度的扩展；播放插件（用户决策不做）。

## 2. 现状基线（引用 base_revision `fb9268b`）

- 分类: `parsing/file_info.py::infer_content_type(number, file_path)` 推断 ContentType（七成员）; `{content_type}` 占位符输出枚举值; 无任何映射/规则面。
- 占位符: `organize/template.py::TemplateVariables`（TypedDict → `PLACEHOLDERS` 自动派生）、`_CLIP_KEYS`（200 字节截断）、`_PATH_VALUED_PLACEHOLDERS`（含路径分隔符清单, 剧照名模板禁用）、`validate_template` 白名单与探针为「内置基座 + 插件参数并集」（P4 任务 6 已注册表化）。
- 限速: `net/http.py::WebClient` per-host `aiolimiter.AsyncLimiter`（`_limiters`, 构建优先级: 全局 `network.rate_limits` > `SiteConfig.rate_limit` > 默认）; 无显式冷却秒数概念。
- 每站配置: `config/manager.py::SiteConfig`（base_url/use_proxy/proxy/use_browser/browser_backend/cookie/rate_limit/languages）。
- 覆盖层: `config/overrides.py::_SECTION_BINDINGS` 五节（common/naming/nfo/metadata/watermark）。

## 3. 分类映射与规则（详细行为）

### 3.1 解析算法

```
resolve_category(number, file_path, naming) -> str:
  1. rules = naming.category_rules
     for rule in rules (列表序):
         if re.search(rule.pattern, number) or (file_path and re.search(rule.pattern, file_path)):
             return rule.category                      # 首条命中即停
  2. key = content_type.value                          # 七成员: censored/uncensored/chinese/western/fc2/amateur/hentai
     if key in naming.category_mapping:
         return naming.category_mapping[key]           # 映射值 (可能含路径分隔符)
  3. return key                                        # 回退枚举值 (现状 {content_type} 行为)
```

- `re.search` 用 `re.compile(rule.pattern)`（配置期已验证可编译）; `file_path` 为源文件路径字符串（与 `infer_content_type` 的输入面一致）。
- 映射值/规则 category 允许含路径分隔符（多级目录）; 经 `_PATH_VALUED_PLACEHOLDERS` 管道与 `_CLIP_KEYS` 截断。

### 3.2 配置模型

- `NamingConfig.category_mapping: dict[str, str] = {}` —— 键为 ContentType 值（校验器: 键必须 ∈ ContentType 七成员值 censored/uncensored/chinese/western/fc2/amateur/hentai, 值非空字符串）。
- `NamingConfig.category_rules: list[CategoryRule] = []` —— `CategoryRule(pattern: str, category: str)`, `pattern` 经 `re.compile` 校验（`field_validator` 即时编译验证, 失败 422）, `category` 非空。
- 逐库覆盖: 两字段随 NamingConfig 走既有覆盖层（payload/库行名单/覆盖表/全局）。

### 3.3 渲染接线

- `_build_variables` 增 `"category"` 键: 按 §3.1 解析（`file_info` 的 number 与源路径可用）。
- **穿线路径**: 分类解析需要 NamingConfig 的 mapping/rules, 而 `_build_variables` 现无 naming 入参 —— `resolve_paths`/`resolve_sidecar_paths` 增可选 `category_mapping`/`category_rules` 参数, 生产调用点四处全部注入生效值（naming preview 端点、NFO 重写、整理 `handlers/file.py`、清理足迹反解 —— 与 P4 任务 6 的占位符注册表透传同一点位, 同模式扩展）; `_build_variables` 收解析结果 `category: str`（由 `resolve_paths` 内部解析后传入, 解析函数纯函数化避免 template 层依赖配置）。
- 截断/路径清单: `category` 进 `_CLIP_KEYS` 与 `_PATH_VALUED_PLACEHOLDERS`。
- schema: `/path-template-schema` 的 placeholders 由基座自动派生（P4 注册表化成果）, 需在基座补 `category` 的描述文本; 探针变量集自动覆盖（TypedDict 派生）。
- 插件占位符: 名字空间独立（插件名禁与内置重名的发现期校验已覆盖 `category`）。

## 4. 源级冷却（详细行为）

### 4.1 配置与构建

- `SiteConfig.cooldown_seconds: float = Field(default=0, ge=0, le=3600)`。
- `WebClient` 构建时同 `_limiters` 模式从站点配置派生 `cooldowns: dict[host, float]` 与每 host 互斥锁; `network.rate_limits` 覆盖的是 req/s 不影响冷却（冷却只来自 `SiteConfig.cooldown_seconds`）。同 host 多站时按站点配置迭代序覆盖（与 `_limiters` 构建现状一致）。

### 4.2 请求路径

```
async with host_cooldown_lock(host):
    if host in last:  # 首请求无前驱不等待, 冷却等待仅对有前驱的请求生效
        wait = last[host] + cooldown[host] - now
        if wait > 0: sleep(wait)
    last[host] = monotonic()
    响应 = 发出请求
```

- 锁保证同 host 串行（MDC「冷却期间占用一个锁, 其它线程等待」）; sleep 保证间隔 ≥ cooldown。
- `cooldown=0` 的 host 无锁等待（直通, 现状行为）; 漏桶（aiolimiter）在锁外照常生效。
- 超时语义: 等待计入既有请求超时？**不计入** —— 冷却等待发生在发起请求之前, 请求自身的 timeout 从发出起算（冷却等待是调度行为, 不是请求耗时）。
- **通道覆盖范围与重入**: 冷却锁只包裹 WebClient 发出的单次目标站 HTTP 请求（临界区内无嵌套请求, 不可重入 —— 直连失败后的浏览器切换发生在锁释放之后, 切换引发的 solver/浏览器回源不进同 host 临界区）; 浏览器渲染与 solver 过墙不属 WebClient 目标站请求 —— solver 对其服务地址的 POST 虽经 WebClient 但该 host 不在冷却表（直通）, 浏览器渲染走浏览器自身网络栈不经 WebClient; `resource_store.acquire` 的 URL 级 `_serialized` 是缓存写入串行化, 与 host 级冷却锁分属两层, 叠加互不替代。

## 5. 不变量

1. 缺省配置（`cooldown_seconds=0`、`category_mapping={}`、`category_rules=[]`）下: 模板渲染产物、请求时序与 base_revision 逐行为一致。
2. `{content_type}` 占位符行为不变; `{category}` 为纯新增。
3. 分类映射值/规则 category 经与内置占位符相同的段归一 + 截断 + 逃逸防护管道（`_PATH_VALUED_PLACEHOLDERS`/`_CLIP_KEYS`/`resolve_rendered`）。
4. 漏桶限速（rate_limit）语义零扰动; 冷却是叠加约束。
5. 插件契约零改动（六类扩展点不动; 冷却按 host 对插件源透明生效）。

## 6. 测试策略

遵循 `docs/dev/testing.md`: 表测试优先、边界/非法用例必备。

| 测试对象 | 要点 |
|---|---|
| 分类解析三级 | 规则命中（number 命中 / file_path 命中 / 双匹配首条）→ 规则 category; 未命中 + 映射有键 → 映射值; 未命中 + 映射缺键 → 枚举值; 规则列表序（第一条命中即停, 第二条不再看）。键域 = ContentType 七成员 |
| 配置校验 | mapping 键非法 → 422; 值空串 → 422; rule.pattern 不可编译 → 422; rule.category 空串 → 422 |
| 占位符登记 | `{category}` 进 `PLACEHOLDERS`/`_CLIP_KEYS`/`_PATH_VALUED_PLACEHOLDERS`（剧照名模板禁用）; schema 端点派生含 category 与描述; 两后端渲染一致（native/jinja）; 截断 200 字节; 含路径分隔符的映射值产生多级目录 |
| 覆盖层 | NamingConfig.category_mapping/rules 逐库覆盖生效（库行覆盖全局） |
| 冷却配置 | `cooldown_seconds` 默认 0; 字段校验（负数/超上限 → 422）; 按 host 构建 cooldown 表 |
| 冷却行为 | 同 host 两请求间隔 ≥ cooldown（monotonic 断言, mock sleep 或短 cooldown 实测）; 不同 host 互不影响; cooldown=0 直通（无额外等待）; 漏桶与冷却叠加（rate_limit 仍生效） |
| 回归 | 无配置时整理/刮削/模板全部既有用例零断言改动全过; golden 逐字节不变 |

## 7. 实施顺序（供实现计划参考）

1. 分类映射与规则（NamingConfig + CategoryRule + `{category}` 占位符全链: 配置模型 → 解析 → 渲染 → 截断/路径清单 → schema/探针 → 覆盖层测试）。
2. 源级冷却（SiteConfig 字段 + WebClient 冷却通道 + 行为测试）。
3. 文档同步（`docs/user/organize.md` 命名分类、`docs/dev/` 冷却/分类跨模块契约核对）+ 全量验证。

## 8. 已知限制

- 正则规则的匹配对象限定 number 与 file_path（MDC 黑盒不可考的细节按 Amane 输入面收敛）。
- 分类映射键限定 ContentType 七成员（MDC 的自定义分类键无法表达）。
- 403 触发的动态冷却不做（浏览器切换已覆盖该场景）。
- 冷却按 host 维度: 同一 host 承载多源时共享冷却窗口（与 per-host 漏桶同维度, 对真实风控更准确）。
