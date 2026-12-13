# 指定页面刮削（覆盖 URL）与番号反填 设计

> 日期: 2026-12-14（rev12，依 review-R0011 修订） · 状态: 待审核
> 来源: MDC-NG v1.43.3 对照（`.research/mdc/v1433/comparison-amane.md` 项 F）。

## 0. 修订历史

- rev2（commit fa0961ae）：依 review-R0001 改为复用 `EgressPolicy`、URL 模式禁用渲染、`build_payload` 不推导番号。
- rev3（commit be0c04b9）：修正 run.json 交付错误；egress 改为 `FetchOptions` 传参；URL 模式不按 content_type 选路由。
- rev4（依 review-R0003）：见 §0.1。核心是两条 P1 级断点——egress 未接入 `aggregate` 调用链（`FetchOptions` 在引擎内部重建，参数根本没传下去）、`build_payload` 在父类读不到子类字段。

- **rev5（依 review-R0004，P1=0）**：
  - R4-P2-01 `ScrapePayload.content_type` 改为可空（现状 `ContentType = CENSORED`，URL 模式的 `None` 原不可达）。
  - R4-P2-02 `SearchQuery` 正式声明 `override_url` 字段（带默认值，兼容 `copy.copy` 与位置构造）。
  - R4-P2-03/04 §5.6 重写：候选集过滤在**建图前**完成，route 由过滤结果给出；启用判定与 `fetch` 读同一处逻辑（rev9 起为 `OVERRIDE_URL_SITES` 白名单）。
  - R4-P2-05 §9 增加端到端回归：断言 `_fetch_one` 传给 `fetch` 的 `options.egress is policy`，URL 模式 `language=None` 时 options 仍非空。
  - R4-P3-01..05：嵌套取页点透传、URL 模式跳过缓存复用、`multi_lang_sites=frozenset()`、`hbox`/`madv` 不存在于 `SiteName`、以链接重试须清空 number。
- **rev6（依 review-R0005，P1=0）**：`prestige` 移入不支持清单（`_scrape` 只接受 `/api/product/{uuid}` JSON，用户可得的是 `/goods/…` 页面）；支持清单改为闭集；`OverrideMode` 枚举登记进 §3 且 `OFF` 写法统一为 `UNSUPPORTED`；建图前过滤改为类级初筛；URL 模式下 `field_blacklist` 不生效；§9 补 handler→aggregate 段断言与黑名单用例；`ScrapePayload.content_type` 默认值变更涉及 9 处既有测试构造需一并调整。
- **rev7（依 review-R0006，P1=0）**：
  - R6-P2-01「番号+URL」时 `content_type` 仍按番号推断（此前无条件置 None，会让常规路由 `content_routes.get(None)` 直接失败，§8 的番号优先不可用）；仅「仅 URL」保持 None。
  - R6-P2-02 支持清单改为列举 `Crawler` 直接子类（`heyzo`/`caribbeancom`/`kin8` 等），删除错误的「h4610 子类」表述；`d2pass` 的不支持理由改为 `_load` 取末段。
  - R6-P2-03 建图前过滤改为「无实例化初筛 → 实例化后用实例 `declared_hosts()`（含用户自定义 base_url）→ 进 route」，避免镜像域被提前剔除。
  - R6-P3-01..05：`prestige`/`avsox`/`iqqtv` 不再要求透传；`number_source` 统一为 `sites_queried` 顺序；跳过缓存复用写入 §5.6 正文；`kin8` 明确支持；`getchu` 因番号不校验暂不支持。
- **rev8（依 review-R0007，P1=0）**：
  - R7-P2-01 URL 模式启用判定收敛为闭集（详见 rev9 的白名单方案）；`official`（29 厂牌域）与 `giga`（绕过 egress）两类副作用一并挡掉；新增 §5.3.1 多域集群来源说明。
  - R7-P2-02 §5.5 第 7 条改为「支持清单逐个核对取页调用并透传」。
  - R7-P3-01..04：修订历史按时间排序；§5.4 去重并删除迁移动机表述；§9 补 `content_type is not None` 断言；§5.3.1 说明多域来源归属。
- **rev9（依 review-R0008，P1=0）**：核实 `C0930Crawler`/`H0930Crawler` 确为 `H4610Crawler` 子类，放弃类属性方案，改用 `OVERRIDE_URL_SITES` 来源 id 白名单（§3/§5.2/§5.3/§5.6 引用同一常量）；§5.1 简版补白名单判定；`getchu` 与 `number_source` 说明去重。
- **rev10（本次，依 review-R0009，P1=0）**：
  - R9-P2-01 补「覆盖 `fetch()` 的来源须自行接入 `override_target`」义务（§5.2）——`h4610`/`heyzo`/`caribbeancom` 不调 `super().fetch`，原设计未写明，导致 URL 模式对三者静默失效（rev8 改写清单时丢失 rev2 的这条说明，现已恢复并加固）。
  - R9-P3-01 修订历史改为时间序。
  - R9-P3-02 §9 补元测试条目（`name in OVERRIDE_URL_SITES` 集合恰等于清单）。
  - R9-P3-03 `getchu` 索引指针清理。
- **rev11（依 review-R0010，P1=0）**：
  - R10-P2-01 元测试写法修正：`registry.sites()` 返回 `str` 生成器，断言改为 `{s for s in registry.sites() if s in OVERRIDE_URL_SITES} == set(OVERRIDE_URL_SITES)`。
  - R10-P2-02 统一「番号必须与页面内容互相校验」标准：`heyzo` 的 `_number_from_url` 由 URL 末段直接拼番号不比对页面，与 `getchu` 同病，一并移出白名单；清单由 7 项减为 6 项（`javbus`/`mgstage`/`javdb`/`h4610`/`caribbeancom`/`kin8`）。
  - R10-P3 §5.3 措辞与 §9 同步为 `_scrape`/`_load`。
- **rev12（本次，依 review-R0011，P1=0）**：
  - R11-P2-01 纳入判据细化为两类并逐项标注：A 类「页面校验」（javbus/javdb 番号取自页面，caribbeancom `_confirms_number`、h4610 `_OWN_ID`）、B 类「严格路径正则」（mgstage `_DETAIL_PATH`、kin8 `_MOVIE_PATH`）。原单一判据「必须与页面互相校验」会误伤 mgstage/kin8，已替换。
  - R11-P3-01 §5.2 的「三者」改为「两项」（heyzo 已移出）。
  - R11-P3-02 §5.2 删除「7 支持 / 26 不支持」固定计数，改为不写死数字。

### 0.1 R0003 问题处理

| ID | 处理 |
|---|---|
| **R3-P1-01** egress 未接入 `aggregate` 调用链 | §5.5 重写：参数贯穿 `aggregate → execute_graph → _fetch_phase → _fetch_one`，URL 模式下 `FetchOptions` 恒构造；白名单内覆写 `fetch` 的来源 `_load(url)` 补 `options` 形参 |
| **R3-P2-01** 候选集与支持清单矛盾 | §5.6 改为「全部已启用来源」+ 来源白名单；`getchu` 移入支持；`madv` 删除（不存在于 `SiteName`）；不支持者不再靠域名判定 |
| **R3-P2-02** `build_payload` 读不到子类 `url` | §6.1：`url` 移到父类 `ScrapeRequest`，批量侧按行为剥离 |
| **R3-P2-03** `content_type=None` 与下游必需类型冲突 | 新增 §5.7：固定「反填番号 → `infer_content_type` → 物化/落库」顺序 |
| R3-P3-01 | `_load` 签名缺口 → §5.5 第 7 条 |
| R3-P3-02 | 未接受 URL 的来源不得计入 `failed_sites` → §5.6 |
| R3-P3-03 | `madv` 不存在 → §5.3 删除 |
| R3-P3-04 | `number_source` 取值细化 → §5.4（`number` 不在 `SCALAR_FIELDS`，需在聚合阶段单独采集） |
| R3-P3-05 | 插件描述符缺 `supports_override_url` 字段按 `False` 处理 → §5.3 |
| R3-P3-06 | 多语言来源在 URL 模式只请求一次（按来源去重，不按 `site:lang` 展开）→ §5.6 |

## 1. 目标

1. 用户可直接给出某站点**详情页 URL** 刮削，无需番号可解析。
2. 失败任务可只填 URL 重试（番号为空），抓取成功后把番号**反填**到 payload 与元数据。
3. 不引入 SSRF 风险：复用既有 `EgressPolicy`，URL 模式下该任务发出的**每个** HTTP 请求都携带同一策略，任何一跳 fail-closed。

非目标：
- 批量提交/批量重试带 URL（批量侧剥离并计 skipped）。
- **需要浏览器渲染才能抓取的站点在 URL 模式下不支持**（浏览器导航无法逐跳校验）。这类站点仍可用番号正常刮削。
- 只接受非详情页形态的来源（见 §5.3 不支持清单）不支持 URL 模式。
- 通用页面抓取器（不绕过站点解析规则）。
- 不反填 `MediaFile.number`（文件行番号是路径投影，重扫/重新登记时按该文件自身路径得出）。
- 媒体物化（海报/缩略图下载）沿用既有「允许下载来源给出的 URL」边界（`docs/dev/api.md` 已声明），本设计不收紧。
- 不校验「跳到其它公网主机」（见 §4 末段）。

## 2. 现状事实（已对照源码核实）

- `Crawler.fetch(query, options)` 两段式：`_search()` 得详情页 URL → `_scrape(url, options)`。`FetchOptions` 目前只有 `language` 一个字段（`crawlers/models.py`）。
- 自实现 `fetch` 且不调 `super().fetch` 的内置来源：`h4610`、`heyzo`、`caribbeancom`、`d2pass`、`theporndb`、`dmm`、`r18dev`。
- 各来源 `_scrape`/`_load` 使用的传输方法不同：`get_html`（多数）、`get_json`（`d2pass`、`prestige`）、`get_text`（`heyzo`）、`post_json`（`dmm`、`theporndb`）。
- `WebClient.request` 支持 `egress: EgressPolicy` 并逐跳复查；但 `WebClient.get_text` / `get_json` / `post_json` **均无** `egress` 形参，无 egress 时走会话默认 `max_redirects=20` 且不复查。`HttpClient.get_html/get_text/get_json` 同样无该形参。
- `net/egress.py::EgressPolicy.ensure_allowed` 已实现协议白名单、非规范数值主机拒绝、解析失败/无结果抛错（fail-closed）、任一地址落在 `_INTERNAL_NETWORKS`（含 `::/128`、NAT64 段、`fec0::/10`）即拒绝、IPv4 映射与 NAT64 拆解。
- `ScrapeRequest._check_source` 要求 number 或 media_id；`build_payload` 无 media_id 时 `assert number is not None`；`content_type` 缺省时 `infer_content_type(number)`，而 `infer_content_type("")` 得 `WESTERN`。
- `ScrapeHandler` 以 `content_type` 从 `scraping.content_routes` 取路由，只对路由内站点建爬虫。
- `AggregatedMetadata.number` 恒等于 `query.number`；各站番号在 `MediaMetadata.number`。
- `Task` 表无 `number`/`override_url` 列；`_insert_tasks` 固定列；`retry_tasks` 克隆 `type/payload/priority`。
- `ScrapeHandler` 无 task_id；`current_task_id()` 在 `organize/overwrite.py` 存在，刮削未用。
- `TaskListItem` 不含 payload；`_task_titles` 只从 payload 取 number。

## 3. 数据模型

- `ScrapePayload`：`number: str = ""`；`content_type: ContentType | None = None`（**改为可空**——现状是 `ContentType = CENSORED` 非可空，URL 模式需表达「尚未确定」）；新增 `url: str | None = None`（已校验的地址）。
- `SearchQuery`：新增 `override_url: str | None = None`（**必须带默认值**——`engine.py::_fetch_one` 用 `copy.copy(query)` 并就地改 `partial_result`，既有位置构造不传该字段）。
- `OVERRIDE_URL_SITES: frozenset[str]`：支持 URL 模式的来源 id 白名单（定义于 `crawlers/registry.py`，§5.3/§5.6 引用同一常量）。**不使用类属性**，以免子类继承导致集合记账失真（R8-P2-01）。
- 不新增 `Task.override_url` 列：URL 唯一真值是 payload。
- 反填写回 `payload["number"]` 与（仅当原值为空时）`payload["content_type"]`，经 `update_task_payload_number(task_id, number, content_type)`，仅允许 `RUNNING` 行。
- `AggregateResult` 增 `number_source: str | None`。

## 4. URL 校验（复用既有实现）

**不新建校验模块、不改 `EgressPolicy`。**

1. **提交期（语法层，无网络）**：`urlsplit` 成功、scheme ∈ {http,https}、无 `user:pass`。不合法 422。
2. **执行期（网络层，fail-closed）**：`EgressPolicy(allow_private=False, max_redirects=3).ensure_allowed(url)`，抛错即任务失败并给出原因。
3. **逐跳**：该任务所有出站请求（含 JSON 与表单）都携带同一策略，由 `WebClient.request` 的既有实现逐跳复查、超 3 跳报错（见 §5.5）。
4. 归一化：以 `ensure_allowed` 校验通过的同一字符串构造 `SearchQuery.override_url`，保证守卫与 `accepts_override_url` 看到同一值。

**沿用边界（如实声明）**：`EgressPolicy` 只对请求主机做解析判定；不覆盖百分号改写（该形态当前靠解析失败 fail-closed）、DNS rebinding、以及「由代理解析目标主机」三种情形（后两者既有文档已声明）。**不做终址复检**：跳转到其它公网主机的页面会被抓取，但内容若不符合该站解析规则即视为无结果——这是设计取舍，不宣称覆盖全部 SSRF 形态。

## 5. 抓取链改动

### 5.1 域名归属判定

```python
def declared_hosts(self) -> frozenset[str]:
    """base_url 的 host + profile().urls 各条目的 host; 统一小写、去尾部点; 空 base_url 跳过."""

def accepts_override_url(self, url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in self.declared_hosts())

def override_target(self, query: SearchQuery) -> str | None:
    """返回本次应直接抓取的 URL; None 表示"不适用覆盖模式".
    调用方在 None 时按 number 判空决定跳过或常规搜索 —— 本方法不表达这两者的区别.
    完整版(含 OVERRIDE_URL_SITES 白名单判定)见 §5.2."""
    if self.name not in OVERRIDE_URL_SITES:
        return None
    if not query.override_url:
        return None
    return query.override_url if self.accepts_override_url(query.override_url) else None
```

（落地须补全类型标注；伪代码仅为表达判定顺序。）

### 5.2 `Crawler.fetch` 统一结构

`override_target` 的完整定义（§5.1 简版以本节为准）：

```python
def override_target(self, query: SearchQuery) -> str | None:
    if self.name not in OVERRIDE_URL_SITES:      # 按来源 id 白名单, 不看继承
        return None
    if not query.override_url:
        return None
    return query.override_url if self.accepts_override_url(query.override_url) else None
```

```python
async def fetch(self, query: SearchQuery, options: FetchOptions | None = None) -> MediaMetadata | None:
    target = self.override_target(query)
    if target is not None:
        return await self._scrape(target, options)   # 只抓, 不搜索
    if query.override_url:
        return None                                  # 有 URL 但不属本站 → 跳过
    if not query.number:
        return None                                  # 空番号总闸: 不搜索(防误抓首条)
    url = await self._search(query, options)
    if not url:
        return None
    return await self._scrape(url, options)
```

语义唯一：有 URL 属本站 → 只抓；有 URL 不属本站 → 跳过；无 URL 无番号 → 跳过；其余 → 常规搜索。`number` 非空时 handler 不注入 `override_url`，故不存在 URL 压过番号。

**覆盖 `fetch()` 的来源须自行接入（R9-P2-01）**：白名单内 `h4610`、`caribbeancom` 两项自行实现 `fetch`（`_detail_url(query.number)` → `_load(url)`，不调 `super().fetch`），因此**不会经过**基类的 `override_target` 判定。这两项必须在 `fetch` 开头补：

```python
target = self.override_target(query)          # 命中 URL 模式即直接抓取
if target is not None:
    return await self._load(target, options)  # options 携带 egress, 见 §5.5
```

否则 URL 模式下 `_detail_url("")` 因番号格式不匹配返回 `None`，在读到 `override_url` 之前就提前返回——URL 模式对这两个来源静默失效。**新来源若覆写 `fetch` 并要进白名单，同样须遵守此义务**，§9 的清单式用例覆盖。

**为什么用 id 白名单而非类属性默认值（R8-P2-01）**：`C0930Crawler` 与 `H0930Crawler` 是 `H4610Crawler` 的子类（`sites/h4610.py`）——任何基于类属性继承的方案都会让子类意外继承父类的支持状态，使支持/不支持两组的记账与运行时不符。改用 `OVERRIDE_URL_SITES: frozenset[str]`（来源 id 集合，定义于 `crawlers/registry.py`），继承关系与判定完全解耦；该集合与 §5.3 清单是同一条事实，只定义一处。补元测试：运行时 `name in OVERRIDE_URL_SITES` 的集合恰等于 §5.3 清单。

### 5.3 支持清单（按各站 `_scrape` 真实语义）

**支持清单（闭集）**：即 `OVERRIDE_URL_SITES` 的内容（不靠类属性、不受子类继承影响，R8-P2-01）：

`javbus`、`mgstage`、`javdb`、`h4610`、`caribbeancom`、`kin8`。

`c0930`、`h0930` 虽继承 `H4610Crawler`，但**不**在白名单内，故不参与 URL 模式（它们的页面结构与 h4610 不同，未经验证）。

依 §5.3 的纳入判据逐项标注：`javbus`/`javdb` 属 A 类（番号取自页面）；`caribbeancom`/`h4610` 属 A 类（页面校验）；`mgstage`/`kin8` 属 B 类（严格路径正则限定详情页）。

`d2pass` 仍属不支持（其 `_load` 从 URL 末段取番号，用户详情页会取到文件片段），与其 `_load` 是否需加 `egress` 形参无关——它不进 URL 模式，无需该形参。

判定后不满足「`_scrape` 接受 URL 形态 = 用户可获得的详情页 URL」者，一律归入不支持清单。**注意**：`hbox`、`madv` 不存在于 `SiteName` / `registry.sites()`，不得写入清单（R4-P3-04）。

**不支持清单**：

| 来源 | 理由 |
|---|---|
| `r18dev` | `_scrape` 恒返回 `None`（本源无 HTTP 上游） |
| `theporndb` | `_scrape` 只接受 `gql://scene/<id>` 内部形态 |
| `d2pass` | `_load` 从 URL 末段取番号，用户给的详情页会取到文件片段 |
| `dmm` | `_scrape` 走 GraphQL API（`api.video.dmm.co.jp`），不抓页面 |
| `prestige` | `_scrape` 只接受 `/api/product/{uuid}` JSON；用户可获得的详情页是 `/goods/{uuid}?skuId=…`（`_goods_url` 产出的来源链接），提交必然失败（R5-P2） |
| `avsox` / `iqqtv` 等仅经内部取页方法且无番号判据的来源 | URL 模式下不参与 |

**纳入判据（R10-P2-02 / R11-P2-01）：番号来源必须可约束，且分两类逐项标注**

反填的正确性取决于「该来源给出的番号能否被约束到用户提交的那一页」。判据分两类，任一成立即可纳入：

| 类别 | 判据 | 来源 |
|---|---|---|
| A. 页面校验 | 番号取自页面本身，或与页面内容互相比对 | `javbus`、`javdb`（番号直接取自页面）、`caribbeancom`（`_confirms_number`）、`h4610`（`_OWN_ID` 比对） |
| B. 严格路径正则 | 番号由 URL 造出，但正则**只匹配该站详情页路径**，非详情页 URL 无法产出番号 | `mgstage`（`_DETAIL_PATH`，页面仅提供 title）、`kin8`（`_MOVIE_PATH`） |

不纳入（两类都不成立）：

- `getchu`：`leading_token(title)` 从标题取首个词，任意同域页都能产出一个「番号」（R6-P3-05）。
- `heyzo`：`_number_from_url` 取 URL 末段无路径约束（`/movie/0001` 与 `/anything/xyz` 同样拼接），且不与页面比对（R10-P2-02）。

纳入条件补写：新来源须能归入 A 或 B 并在本节标注类别；若只有「任意 URL 末段/标题」式取号，一律不纳入。

**不支持来源**的通用处理：不在 `OVERRIDE_URL_SITES` 内即在 URL 模式下跳过（不报错、不计 `failed_sites`）。插件来源（`FilmSourceProvider`）不继承本基类；插件协议新增可选 `supports_override_url: bool = False`，未声明者同「不支持」；描述符加版本兼容判定（缺该字段按 `False`，R3-P3-05）。

**建图前的获取途径（R5-P3 / R6-P2-03）**：`OVERRIDE_URL_SITES` 是常量集合，可先做**无实例化初筛**；但 `declared_hosts()` **不能**纯类级判定——`SiteConfig.base_url` 是用户可配项（UI「自定义域名」），构造期由 `_resolve_config` 覆盖实例值。故流程为：

1. 无实例化初筛：`site_id not in OVERRIDE_URL_SITES` 直接剔除。
2. 实例化通过初筛者，用**实例的** `declared_hosts()`（含用户覆盖的 base_url）与 `accepts_override_url` 判定。
3. 只有通过第 2 步的来源进入 route。

这样既避免实例化全部站点，也不会把镜像域 URL 提前剔除（R6-P2-03）。

测试分两组：支持清单逐项断言「给定其域 URL 时 `_search` 未被调用且 `_scrape`/`_load` 收到该 URL」；不支持清单断言「给定其域 URL 时直接返回 `None` 且无出站请求」。

### 5.4 反填

- 反填来源：URL 模式下实际返回非空 `MediaMetadata.number` 的来源；多个命中时按 `ExecutionState.sites_queried` 顺序取首个非空。**`number` 不在 `SCALAR_FIELDS` 中**，故聚合阶段单独采集：`ExecutionState` 记录首个给出非空 number 的来源 id，汇总进 `AggregateResult.number_source: str | None`。
- URL 模式下 `AggregatedMetadata.number` 不用 `query.number`（此时为空串），而用 `number_source` 给出的番号；无任何来源给出番号 → 任务失败并提示可改 URL 重试。
- 写入顺序（P2-04 修正）：
  1. `upsert_metadata(number=反填番号, ...)`（元数据先落库）；
  2. `update_task_payload_number(task_id, 反填番号, content_type)`（RUNNING 守卫）；失败只记 warning，不影响任务成功——元数据已正确，重试用 URL 仍可重复执行；
  3. 正常完成。
  结论：任一步失败都不会出现「payload 有番号而元数据没有」导致重试丢 URL 的情形。
- `content_type`：URL 模式提交时置 `None`；反填番号后按 `infer_content_type(番号)` 得出，仅用于回写 payload 展示，不改写已存在条目（沿用 `upsert_metadata` 契约）。
- `current_task_id()` 为空时跳过第 2 步并记 warning。

### 5.5 egress 按调用传参（P1-01 / R3-P1-01）

**关键事实（R3 指出，已核实）**：handler 不直接调 `fetch`，而调 `aggregate(...)`（`handlers/scrape.py`），`FetchOptions` 在 `aggregate/engine.py::_fetch_one` 内部以 `FetchOptions(lang) if lang else None` 重建——因此只在 `fetch` 侧加 `egress` 不会生效（URL 模式 `lang` 通常为 None → `options=None` → egress 恒 None）。参数必须贯穿整条调用链。

改动点（按数据流）：

1. `FetchOptions` 增加 `egress: EgressPolicy | None = None`（`crawlers/models.py`）。
2. `aggregate(...)` 增加关键字参数 `egress: EgressPolicy | None = None`，透传给 `execute_graph`（`aggregate/engine.py::aggregate`）。
3. `execute_graph(...)` 增加 `egress` 参数并透传给 `_fetch_phase` / `_fetch_one`。
4. `_fetch_one` 构造选项改为 `FetchOptions(lang, egress)`；即 options 在 URL 模式下**恒非 None**（egress 与 lang 两个来源独立，任一非空即构造）。
5. `ScrapeHandler` 在 URL 模式构造 `EgressPolicy(allow_private=False, max_redirects=3)`，经 `aggregate(..., egress=policy)` 下传。
6. `WebClient.get_text` / `get_json` / `post_json` 及 `HttpClient.get_html` / `get_text` / `get_json` / `post_json` 补 `egress` 形参并转交 `request`。
7. **支持清单 6 项逐个核对取页调用并透传 `options.egress`（R7-P2-02）**：`h4610`/`caribbeancom` 的 `_load(self, url)` 需加 `options` 形参；`kin8`/`javbus`/`mgstage`/`javdb` 的 `_scrape` 直接取页处同样透传。实现期逐个核对并列出清单（计划任务内）。`prestige`/`avsox`/`iqqtv` 已在不支持清单，不要求（R6-P3-01）。
8. 不使用实例属性或 `Crawler` 状态（无状态 + 工厂缓存 + 并发 10，会串扰）。

浏览器：URL 模式下以 `use_browser=off` 的 `SiteConfig` 派生 `HttpClient` 视图（`for_source(source, config)` 的 `browser_mode` 来自 `config.use_browser`），并令 `egress` 非空时跳过 `should_render` 与升级分支；solver / CDP 同属渲染通道，一并禁用。后果：需要 Cloudflare 渲染的站点在 URL 模式失败，改用番号（§1 非目标）。

### 5.6 URL 模式的候选集、route 与建图（P1-02 / R4-P2-03/04）

`compile_priority(route, ...)` 以 route 为**资格真值**（`aggregate/engine.py::compile_priority`），`ScrapeHandler` 现状从 `content_routes[content_type]` 取 route。URL 模式下 content_type 未知，故 route 的确定规则为：

1. **候选集** = 全部内置站点 + 已启用插件来源（不经 `content_routes`）。
2. **来源自筛（建图前完成）**：按 `OVERRIDE_URL_SITES` + `declared_hosts()` + `accepts_override_url` 判定，**在构造 route 前**过滤。不入 route 的来源根本进不了图，因此不会被 `_fetch_phase` 记失败——解决「不计 `failed_sites`」与「进图后跳过」的矛盾（R4-P2-03）。
3. **route** = 过滤后的来源列表（保持内置注册顺序）；`compile_priority` 用它建图。
4. 若 route 为空 → 任务失败，error「没有来源声明支持该地址」。**注意 `field_blacklist`**：`compile_priority` 会按字段黑名单剔除来源（`ScrapeHandler` 已传 `field_blacklist`），可能把唯一匹配该 URL 的来源剔掉，退化为「未找到 的元数据」。故 URL 模式下 `field_blacklist` **不生效**（用户已明确指定站点，屏蔽无意义），§9 补一条黑名单不生效用例（R5-P3）。
5. 多语言来源：URL 模式传 `multi_lang_sites=frozenset()`，使 `build_graph` 不按 `site:lang` 展开（R4-P3-03）。
6. **跳过缓存复用（R6-P3-03）**：URL 模式下 `use_metadata_cache` 强制关闭（用户明确指定页面应真实抓取）；`db_cache` 为空，`_fetch_one` 不会走「命中缓存不调 `fetch`」路径，也不会产生 `number_source`。
7. **反填番号后确定 `content_type`**：仅用于 payload 展示与后续常规任务。

**`OVERRIDE_URL_SITES` 白名单（R8-P2-01，取代此前的 `override_mode` 类属性方案）**：

```python
# crawlers/registry.py —— 与 §5.3 支持清单是同一条事实, 只定义一处
OVERRIDE_URL_SITES: frozenset[str] = frozenset({
    "javbus", "mgstage", "javdb", "h4610", "caribbeancom", "kin8",
})
```

判定在 `override_target`（§5.2）：`self.name not in OVERRIDE_URL_SITES` 即 `None`。**不使用类属性**，因此 `c0930`/`h0930` 继承 `H4610Crawler` 也不会被误纳入。

`registry.sites()` 共 33 项，白名单 6 项之外其余 27 项（含 `airav`/`avbase`/`c0930`/`dahlia`/`faleno`/`fc2*`/`freejavbt`/`giga`/`h0930`/`jav321`/`javlibrary`/`official`/`xcity` 等）均不参与。这同时挡掉两类已知副作用：

- `official` 的 `base_url=""` 且 `urls` 含 29 个厂牌域，若纳入会接受任意厂牌站 URL，与「只让对应站点接管」相悖；
- `giga` 的年龄门直调 `web_client.request`（不经 `get_html`），会绕过 egress 逐跳校验。

将来要把某站纳入，须：加入该 frozenset、确认其 `_scrape` 接受用户可得的详情页 URL、并让全部取页调用透传 `options.egress`。

### 5.3.1 多域集群来源

`official` 这类一个来源覆盖多个厂牌域的站点，`declared_hosts()` 会返回 29 个域。它不在白名单，故不受影响；若将来启用，须额外限定更强判据（例如页面结构校验），否则会把任意厂牌页当成该站详情页。本设计不启用它。

### 5.7 `content_type` 为 None 的下游顺序（R3-P2-03）

URL 模式 `content_type` 初始为 `None`，而 `materialize_images` 形参是必需 `ContentType`、`resolve_crop_plan` 会以它查表。顺序固定为：

1. 抓取与聚合阶段不依赖 `content_type`（URL 模式不做路由、不做裁剪）；
2. 反填出番号后 `ct = infer_content_type(号)`；
3. `upsert_metadata(content_type=ct)`（仅新建时生效）；
4. 图片物化与裁剪使用同一个 `ct`。

故 `content_type=None` 不会流入 `materialize_images` / `resolve_crop_plan`。测试补一条「URL 模式全链跑通且物化收到非 None 类型」。

## 6. 提交与重试

### 6.1 `build_payload` 规则

`build_payload` 定义在父类 `ScrapeRequest` 上，而 `url` 字段在子类 `ScrapeSubmission`（R3-P2-02：父类读不到子类字段，禁止 `getattr` 绕过）。因此：

- `url` 字段移到**父类 `ScrapeRequest`**（而非子类），并在批量解析侧显式拒绝/剥离带 url 的条目（§6.2）——这满足「批量不支持 URL」的**行为**约束，同时避免父类读子类字段。
- 这样 `build_payload` 可直接读 `self.url`，类型检查通过。

```
number: str | None
if self.number:                     # 显式番号优先: 常规路径(含 URL 时也只记录)
    number = self.number
    content_type = self.content_type or infer_content_type(number)
elif self.url:                      # 仅 URL: 不推导番号, content_type 保持 None
    number = ""
    content_type = self.content_type
else:
    number = 推导(media.path)
    content_type = self.content_type or infer_content_type(number)
```

关键修正（R6-P2-01）：**「番号 + URL」时仍按番号推断 `content_type`**，走常规路由（URL 仅随 payload 保存、不注入 `SearchQuery`）；否则 `content_type=None` 会让 `content_routes.get(None)` 直接报「内容类型 None 没有可用来源」，§8 的「番号优先」变成不可用。**只有「仅 URL」才保持 `None`**。

- 提交期校验（`ScrapeRequest._check_source` 放宽）：`number`、`media_id`、`url` 三者至少一个；三者全空 → 422。
- handler 判据：`payload.number` 非空 → 常规路径；`payload.number == "" and payload.url` → URL 模式。

### 6.2 入口与批量

- `url` 加在 `ScrapeRequest`（父类，见 §6.1）；单条端点天然支持。
- 批量提交：解析 `TaskSubmission` 联合前先剥离带 `url` 的条目，计入 `skipped` 并给出原因（不整批 422）；去重键在番号为空时追加 URL 分量。
- 单条重试：`retry_tasks` 克隆 payload（含 url）→ URL 自动继承；前端「以链接重试」**必须同时清空 number**（否则按 §6.1 番号优先规则，URL 被静默忽略，R4-P3-05）。
- 批量重试：不提供 url 输入，克隆保留原值不可编辑。

## 7. 前端

- 任务详情页：`payload.number` 为空且 `payload.url` 存在时显示「指定页面」行与链接，并提供「以链接重试」。
- 任务列表：番号列空显示 `—`（不悬浮显示 URL——`TaskListItem` 无 payload）。
- 手动刮削对话框（`scrape-override-dialog.tsx`）：加「详情页链接（可选）」与说明「填写后直接抓取该页面并自动反填番号；需要浏览器渲染或仅接受番号检索的站点请改用番号」。
- i18n zh-CN/en 两侧补齐；前端检查命令为 `pnpm check`（含 `i18n:ci`）。

## 8. 错误处理

| 场景 | 行为 |
|---|---|
| number / media_id / url 全空 | 提交期 422 |
| URL scheme 非 http(s) / 含凭据 / 无法解析 | 提交期 422 |
| 执行期 URL 校验抛错（解析失败、`::/128`、NAT64、非规范数值主机、内网地址） | 任务失败，error 带 URL 与原因 |
| 任一请求重定向超 3 跳或跳到内网 | 任务失败（egress 逐跳） |
| 无任何来源声明该 URL 域 | 任务失败，error「没有来源声明支持该地址」 |
| 页面抓取失败 / 页面不是详情页 / 结果无番号 | 任务失败，提示可改 URL 重试 |
| 有番号同时给了 URL | 番号优先，URL 仅保存不生效 |
| payload 反填写入失败（任务已非 RUNNING） | 记 warning，不失败 |
| 批量条目带 url | 计 skipped 并说明，不影响同批其它条目 |

## 9. 测试

**A. 复用既有 egress 测试**：`tests/net/test_egress.py` 已覆盖段判定与解析失败；本设计只加接线用例——断言 `HttpClient` / `WebClient` 四个取页方法把 `egress` 传到 `request`，且 `browser_mode=off` 时不进 `_render`。

**B. override 专项**：
- `accepts_override_url` / `override_target` 表测试：精确、子域、`evil-example.com`、`example.com.evil.com`、尾点、大小写、空 `base_url`、镜像域。
- **元测试（R9-P3-02 / R10-P2-01）**：`registry.sites()` 返回 `str` 生成器（`registry.py::CrawlerRegistry.sites`），故断言写作 `{s for s in registry.sites() if s in OVERRIDE_URL_SITES} == set(OVERRIDE_URL_SITES)`，并另有一条断言该集合恰等于 §5.3 清单。
- 支持清单逐项：给定其域 URL → `_search` 未调用、`_scrape`/`_load` 收到该 URL（含覆盖 `fetch` 的 `h4610`/`caribbeancom` 两项）。
- 不支持清单逐项：给定其域 URL → 返回 `None` 且零出站。
- 空番号总闸：无 URL 无番号 → 全部来源不调 `_search`。
- egress 传输覆盖：对 `get_html`、`get_json`、`get_text`、`post_json` 四条路径各一条用例——本地监听内网端口、上游返回 302 到该端口，断言零连接且任务失败。
- 路由：URL 指向 `javbus` 域且不传 `content_type` → 该站点被请求并反填成功（P1-02 回归）。
- `build_payload` 表测试：`media_id`+`url`（不推导、number 空、content_type 为 None）、`media_id`+`url`+`number`（**断言 `content_type is not None`**——R7-P3-03 锁定本轮修复点）、仅 url、全空 422。
- 反填：成功路径（payload 与元数据同时更新）；upsert 成功而 payload 写失败 → 任务仍成功；无来源给出番号 → 任务失败。
- **端到端回归（R4-P2-05，必测）**：`aggregate(..., egress=policy)` 后，断言 `_fetch_one` 传给 `fetch` 的 `options.egress is policy`，且 URL 模式 `language=None` 时 `options` 仍非 None。这是上轮漏掉断点的形态——单方法级断言全绿也发现不了 `options` 恒 None。
- **handler→aggregate 段断言（R5-P3）**：`ScrapeHandler` 在 URL 模式下确实把策略传进 `aggregate`（断言 `aggregate` 收到的 `egress` 非 None），补上端到端链路的另一半。
- **`field_blacklist` 不生效**：URL 模式下把该来源加入字段黑名单，仍应命中并反填（R5-P3）。
- **`content_type` 默认值变更的既有用例**：`test_auto_organize.py`（8 处）与 `test_write_capabilities.py` 中构造 `ScrapePayload` 处需同步核对，避免因默认值从 `CENSORED` 变 `None` 造成断言漂移。
- 缓存命中路径（`_fetch_one` 走 `db_cache` 不调 `fetch`）：URL 模式下应**跳过缓存复用**（用户明确指定页面，应真实抓取），并据此不产生 `number_source`（R4-P3-02）。补一条用例。
- 批量：带 url 条目 skip、去重键含 URL 分量、重试克隆保留 url。

## 10. 文档

- `docs/dev/crawlers.md`：`override_target` / `accepts_override_url` / `declared_hosts` / `FetchOptions.egress` 契约；支持与不支持 URL 模式的来源清单及理由；新增来源须声明。
- `docs/dev/api.md`：单条提交 url 字段、批量剥离语义、校验与优先级；egress 随 URL 模式请求逐跳生效、渲染通道在 URL 模式禁用（更新既有表述）。
- `docs/dev/task-system.md`：重试继承 payload.url；反填顺序（先元数据后 payload）与失败处理。
- `docs/user/scraping.md`：指定页面刮削说明（URL 必须属已配置站点、需要渲染或仅支持番号检索的站点不可用、抓取后自动反填）。
- `docs/dev/decisions.md`：记录「URL 模式禁用渲染」「批量不支持 URL」「不反填 MediaFile.number」「不做终址复检」「媒体物化沿用既有边界」五项取舍。

## 11. 迁移

无 schema 变更。
