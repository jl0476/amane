# 指定页面刮削（覆盖 URL）与番号反填 设计

> 日期: 2026-12-14（rev4，依 review-R0003 修订） · 状态: 待审核
> 来源: MDC-NG v1.43.3 对照（`.research/mdc/v1433/comparison-amane.md` 项 F）。

## 0. 修订历史

- rev2（commit fa0961ae）：依 review-R0001 改为复用 `EgressPolicy`、URL 模式禁用渲染、`build_payload` 不推导番号。
- rev3（commit be0c04b9）：修正 run.json 交付错误；egress 改为 `FetchOptions` 传参；URL 模式不按 content_type 选路由。
- **rev4（本次，依 review-R0003）**：见 §0.1。核心是两条 P1 级断点——egress 未接入 `aggregate` 调用链（`FetchOptions` 在引擎内部重建，参数根本没传下去）、`build_payload` 在父类读不到子类字段。

### 0.1 R0003 问题处理

| ID | 处理 |
|---|---|
| **R3-P1-01** egress 未接入 `aggregate` 调用链 | §5.5 重写：参数贯穿 `aggregate → execute_graph → _fetch_phase → _fetch_one`，URL 模式下 `FetchOptions` 恒构造；`h4610`/`caribbeancom`/`heyzo` 的 `_load(url)` 补 `options` 形参 |
| **R3-P2-01** 候选集与支持清单矛盾 | §5.6 改为「全部已启用来源」+ 来源自身 `override_mode` 标记；`getchu` 移入支持；`madv` 删除（不存在于 `SiteName`）；不支持者不再靠域名判定 |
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

- `ScrapePayload`：`number: str = ""`；新增 `url: str | None = None`（已校验的地址）。
- 不新增 `Task.override_url` 列：URL 唯一真值是 payload。
- 反填写回 `payload["number"]` 与（仅当原值为空时）`payload["content_type"]`，经 `update_task_payload_number(task_id, number, content_type)`，仅允许 `RUNNING` 行。
- `AggregateResult` 增 `number_source: str | None`（给出番号的来源 id；无来源给出则为 `None`）。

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
    调用方在 None 时按 number 判空决定跳过或常规搜索 —— 本方法不表达这两者的区别."""
    if not query.override_url:
        return None
    return query.override_url if self.accepts_override_url(query.override_url) else None
```

（落地须补全类型标注；伪代码仅为表达判定顺序。）

### 5.2 `Crawler.fetch` 统一结构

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

### 5.3 支持清单（按各站 `_scrape` 真实语义）

**支持 URL 模式**（`_scrape`/`_load` 接受其自身详情页 URL）：基类派生来源（`javbus`、`mgstage`、`javdb`、`hbox` 等走 `_search→_scrape` 且从页面提取字段的站点）、`h4610`、`heyzo`、`caribbeancom`、`prestige`、`getchu`。这些来源需改为调用 `override_target`，并把 `options.egress` 透传到其取页调用（`h4610`/`caribbeancom`/`heyzo` 的 `_load` 需加 `options` 形参）。

**不支持 URL 模式**（来源自身以 `override_mode = OFF` 表达，引擎据此跳过，理由写入 `docs/dev/crawlers.md`）：

| 来源 | 理由 |
|---|---|
| `r18dev` | `_scrape` 恒返回 `None`（本源无 HTTP 上游） |
| `theporndb` | `_scrape` 只接受 `gql://scene/<id>` 内部形态 |
| `d2pass` | 从 URL 末段取番号，用户给的详情页会取到文件片段 |
| `dmm` | `_scrape` 走 GraphQL API，不抓页面 |
| 无番号判据的检索型来源 | 例如直接把检索页首条当命中的站点；URL 模式下不参与 |

不支持来源在 URL 模式下跳过（不报错、不计 `failed_sites`）。插件来源（`FilmSourceProvider`）不继承本基类；插件协议新增可选 `supports_override_url: bool = False`，未声明者同「不支持」；描述符加版本兼容判定（旧描述符缺该字段按 `False` 处理，P3-05）。

测试分两组：支持清单逐项断言「给定其域 URL 时 `_search` 未被调用且 `_scrape` 收到该 URL」；不支持清单断言「给定其域 URL 时直接返回 `None` 且无出站请求」。

### 5.4 反填

- 反填来源：URL 模式下实际返回非空 `MediaMetadata.number` 的来源；多个命中时取字段优先级链上首个。**`number` 不在 `SCALAR_FIELDS` 中**，故聚合阶段需单独采集：`ExecutionState` 记录「首个给出非空 number 的来源 id」（按 `sites_queried` 顺序），汇总进 `AggregateResult.number_source: str | None`。实现不得依赖 `_resolve_scalars`。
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
7. 各支持 URL 模式的来源把 `options.egress` 透传给取页调用；**`h4610` / `caribbeancom` / `heyzo` 的 `_load(self, url)` 需增加 `options` 形参**（R3 指出的签名缺口），其 `_scrape` 同步传参。
8. 不使用实例属性或 `Crawler` 状态（无状态 + 工厂缓存 + 并发 10，会串扰）。

浏览器：URL 模式下以 `use_browser=off` 的 `SiteConfig` 派生 `HttpClient` 视图（`for_source(source, config)` 的 `browser_mode` 来自 `config.use_browser`），并令 `egress` 非空时跳过 `should_render` 与升级分支；solver / CDP 同属渲染通道，一并禁用。后果：需要 Cloudflare 渲染的站点在 URL 模式失败，改用番号（§1 非目标）。

### 5.6 URL 模式的候选集（P1-02）

`ScrapeHandler` 在 URL 模式下**不按 content_type 选路由**，但候选集**不用 `content_routes` 并集**（R3 指出默认并集不含 `prestige`/`javlibrary`/`jav321`/`avbase`/`kin8`/`xcity`/`giga`，与该并集绑定会漏掉支持 URL 模式的来源）。改为：

- 候选来源 = **全部已启用来源**（内置注册表中的全部站点 + 已启用插件来源），按 `declared_hosts()` 与 `accepts_override_url` 自筛；不匹配即跳过且**不发出任何请求**，也**不计入 `failed_sites`**（避免污染失败明细，R3-P3-02）。
- **多语言来源**（`multi_lang_sites`）在 URL 模式按来源去重只请求一次，不按 `site:lang` 展开（R3-P3-06）：语义上只抓用户给的那一个页面。
- 若没有任何来源接受该 URL → 任务失败，error「没有来源声明支持该地址」。
- 这样 `dmm` / `theporndb` 的**本站 URL** 也会通过域名判定——故「不支持 URL 模式」必须由来源自身表达，不能只靠域名：`Crawler.override_mode` 类属性（或 `override_target` 覆写返回 `None`）标记不支持者，引擎据此跳过。§5.3 的不支持清单据此实现，而非仅文档约定。
- 反填番号得出后才确定 `content_type`（仅用于 payload 展示与后续常规任务）。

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
if self.url:
    number = self.number or ""              # 不推导
    content_type = self.content_type        # 保持 None, 不 infer
else:
    number = self.number or 推导(media.path)
    content_type = self.content_type or infer_content_type(number)
```

- 提交期校验（`ScrapeRequest._check_source` 放宽）：`number`、`media_id`、`url` 三者至少一个；三者全空 → 422。
- 显式番号 + URL → 番号优先：handler 不注入 `override_url`，URL 仅随 payload 保存。

### 6.2 入口与批量

- `url` 加在 `ScrapeRequest`（父类，见 §6.1）；单条端点天然支持。
- 批量提交：解析 `TaskSubmission` 联合前先剥离带 `url` 的条目，计入 `skipped` 并给出原因（不整批 422）；去重键在番号为空时追加 URL 分量。
- 单条重试：`retry_tasks` 克隆 payload（含 url）→ URL 自动继承；前端「以链接重试」可编辑 url 后新建单条任务。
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
- 支持清单逐项：给定其域 URL → `_search` 未调用、`_scrape` 收到该 URL。
- 不支持清单逐项：给定其域 URL → 返回 `None` 且零出站。
- 空番号总闸：无 URL 无番号 → 全部来源不调 `_search`。
- egress 传输覆盖：对 `get_html`、`get_json`、`get_text`、`post_json` 四条路径各一条用例——本地监听内网端口、上游返回 302 到该端口，断言零连接且任务失败。
- 路由：URL 指向 `javbus` 域且不传 `content_type` → 该站点被请求并反填成功（P1-02 回归）。
- `build_payload` 表测试：`media_id`+`url`（不推导、number 空、content_type 保持 None）、`media_id`+`url`+`number`（番号优先）、仅 url、全空 422。
- 反填：成功路径（payload 与元数据同时更新）；upsert 成功而 payload 写失败 → 任务仍成功；无来源给出番号 → 任务失败。
- 批量：带 url 条目 skip、去重键含 URL 分量、重试克隆保留 url。

## 10. 文档

- `docs/dev/crawlers.md`：`override_target` / `accepts_override_url` / `declared_hosts` / `FetchOptions.egress` 契约；支持与不支持 URL 模式的来源清单及理由；新增来源须声明。
- `docs/dev/api.md`：单条提交 url 字段、批量剥离语义、校验与优先级；egress 随 URL 模式请求逐跳生效、渲染通道在 URL 模式禁用（更新既有表述）。
- `docs/dev/task-system.md`：重试继承 payload.url；反填顺序（先元数据后 payload）与失败处理。
- `docs/user/scraping.md`：指定页面刮削说明（URL 必须属已配置站点、需要渲染或仅支持番号检索的站点不可用、抓取后自动反填）。
- `docs/dev/decisions.md`：记录「URL 模式禁用渲染」「批量不支持 URL」「不反填 MediaFile.number」「不做终址复检」「媒体物化沿用既有边界」五项取舍。

## 11. 迁移

无 schema 变更。
