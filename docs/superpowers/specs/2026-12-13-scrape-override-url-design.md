# 指定页面刮削（覆盖 URL）与番号反填 设计

> 日期: 2026-12-14（rev3，依 review-R0002 修订） · 状态: 待审核
> 来源: MDC-NG v1.43.3 对照（`.research/mdc/v1433/comparison-amane.md` 项 F）。

## 0. 修订历史

- rev2（commit fa0961ae）：依 review-R0001 改为复用 `EgressPolicy`、URL 模式禁用渲染、`build_payload` 不推导番号。
- **rev3（本次）**：
  - 先修正交付元数据错误：run.json 实际未写入 `egress.py`（rev2 的 `snapshot_sha256` 因此不可复现），已在本次交付中真正写入并两次重算取证。
  - P1-01（egress 未覆盖全部传输方法 + per-task 模式无载体）→ 改为**经 `FetchOptions.egress` 按调用传参**，并给 `WebClient` / `HttpClient` 的 `get_text`/`get_json`/`post_json` 补 `egress` 形参。
  - P1-02（URL-only 被推断成 WESTERN，站点不在路由内）→ URL 模式下**不按 content_type 选路由**，改为「全来源候选 + 域名归属过滤」。
  - P2-01..04 与 P3-01..05 逐项处理（见 §0.1 表）。

### 0.1 rev2 遗留问题处理

| ID | 处理 |
|---|---|
| P1-01 egress 未覆盖 get_json/post_json/get_text，实例状态被并发串扰 | §5.5 改为 `FetchOptions.egress` 参数通路 + 四个 `WebClient` 方法补 `egress`；不使用实例属性 |
| P1-02 URL-only 路由落空 | §5.6 新增：URL 模式候选集 = 全部已启用来源（并集去重），由 `accepts_override_url` 过滤；不依赖 `content_type` |
| P2-01 `_check_source`/`assert number` 拒绝 URL-only；批量 422 而非 skipped | §6.1/§6.2：`ScrapeSubmission` 覆盖校验；`build_payload` url 分支不 assert；批量在校验前剥离 url 条目并计 skipped |
| P2-02 7 来源清单与实际 `_scrape` 语义不符 | §5.3 改「支持清单 / 不支持清单」两组，明确 `r18dev`/`theporndb`/`d2pass`/`dmm` 排除及理由 |
| P2-03 跨域终址复检不可实现 | §4 删除复检要求，改为如实声明的已知边界（egress 只管内网；跳到其它公网主机的页面由该站解析规则自然判定成败） |
| P2-04 反填无半态不成立、番号来源未设计 | §5.4 改为「先 upsert 后写 payload」；`AggregateResult.number_source` 给出形状与取值时机 |
| P3-01 残留边界 | §4 末段写明「DNS rebinding、代理解析、百分号改写依赖解析失败 fail-closed」的沿用边界 |
| P3-02 `resolve_override_url` 语义重载 | §5.1 拆为 `override_target()` + 明确 `None` 唯一含义 |
| P3-03 列表悬浮缺数据源 | §7 改为「详情页展示」，不要求在列表悬浮（列表只显示 `—`） |
| P3-04 `for_source` 描述 | §5.5 改为「以 `use_browser=off` 的 `SiteConfig` 派生视图」 |
| P3-05 空番号的 content_type 默认 | §6.1 写明 URL 模式下不推断 `content_type`（置 `None`），由反填番号决定 |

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

**支持 URL 模式**（`_scrape`/`_load` 接受其自身详情页 URL）：基类派生来源（`javbus`、`mgstage`、`javdb`、`javlibrary`、`madv` 等走 `_search→_scrape` 的站点）、`h4610`、`heyzo`、`caribbeancom`、`prestige`。这些来源需改为调用 `override_target`，并把 `options.egress` 透传到其取页调用。

**不支持 URL 模式**（明确排除，理由写入 `docs/dev/crawlers.md`）：

| 来源 | 理由 |
|---|---|
| `r18dev` | `_scrape` 恒返回 `None`（本源无 HTTP 上游） |
| `theporndb` | `_scrape` 只接受 `gql://scene/<id>` 内部形态 |
| `d2pass` | 从 URL 末段取番号，用户给的详情页会取到文件片段 |
| `dmm` | `_scrape` 走 GraphQL API，不抓页面 |
| `getchu`/`giga` 等无番号判据来源 | 与 §5.2 空番号总闸冲突，URL 模式下不参与 |

不支持来源在 URL 模式下按「不属本站」处理（跳过），不报错。插件来源（`FilmSourceProvider`）不继承本基类；插件协议新增可选 `supports_override_url: bool = False`，未声明者同「不属本站」。

测试分两组：支持清单逐项断言「给定其域 URL 时 `_search` 未被调用且 `_scrape` 收到该 URL」；不支持清单断言「给定其域 URL 时直接返回 `None` 且无出站请求」。

### 5.4 反填

- 反填来源：URL 模式下实际返回非空 `MediaMetadata.number` 的来源；多个命中时取字段优先级链上首个（由 `AggregateResult.number_source` 承载，在 `_resolve_scalars` 之后取值）。
- URL 模式下 `AggregatedMetadata.number` 不用 `query.number`（此时为空串），而用 `number_source` 给出的番号；无任何来源给出番号 → 任务失败并提示可改 URL 重试。
- 写入顺序（P2-04 修正）：
  1. `upsert_metadata(number=反填番号, ...)`（元数据先落库）；
  2. `update_task_payload_number(task_id, 反填番号, content_type)`（RUNNING 守卫）；失败只记 warning，不影响任务成功——元数据已正确，重试用 URL 仍可重复执行；
  3. 正常完成。
  结论：任一步失败都不会出现「payload 有番号而元数据没有」导致重试丢 URL 的情形。
- `content_type`：URL 模式提交时置 `None`；反填番号后按 `infer_content_type(番号)` 得出，仅用于回写 payload 展示，不改写已存在条目（沿用 `upsert_metadata` 契约）。
- `current_task_id()` 为空时跳过第 2 步并记 warning。

### 5.5 egress 按调用传参（P1-01）

```python
@dataclass
class FetchOptions:
    language: Language | None = None
    egress: EgressPolicy | None = None   # 新增: URL 模式的出站策略
```

- `ScrapeHandler` 在 URL 模式构造 `FetchOptions(egress=policy)` 传给 `fetch`；各来源 `_scrape`/`_load` 把 `options.egress` 透传给取页方法。
- `WebClient.get_text` / `get_json` / `post_json` 增加 `egress: EgressPolicy | None = None` 形参，内部转交 `request(..., egress=egress)`；`get_bytes`/`download` 已有。
- `HttpClient.get_html` / `get_text` / `get_json` / `post_json` 增加同名形参并透传。
- **不使用实例属性或 `Crawler` 状态**：`Crawler` 无状态且工厂缓存实例、worker 并发默认 10，实例字段会被并发串扰。
- 浏览器：URL 模式下以 `use_browser=off` 的 `SiteConfig` 派生 `HttpClient` 视图（`HttpClient.for_source(source, config)` 的 `browser_mode` 来自 `config.use_browser`），并令 `egress` 非空时跳过 `should_render` 与升级分支；solver / CDP 同属渲染通道，一并禁用。
- 后果（§1 非目标）：需要 Cloudflare 渲染的站点在 URL 模式失败，改用番号。

### 5.6 URL 模式的候选集（P1-02）

`ScrapeHandler` 在 URL 模式下**不按 content_type 选路由**：

- 候选来源 = `content_routes` 全部值的并集（去重、保持配置顺序），再按 `plugins` 启用状态过滤。
- 每个候选来源用 `accepts_override_url` 自筛；不匹配即跳过（不发出任何请求）。
- 若没有任何来源接受该 URL → 任务失败，error 明确「没有来源声明支持该地址」。
- 反填番号得出后才确定 `content_type`（仅用于 payload 展示与后续常规任务）。

## 6. 提交与重试

### 6.1 `build_payload` 规则

```
if self.url:
    number = self.number or ""              # 不推导
    content_type = self.content_type        # 保持 None, 不 infer
else:
    number = self.number or 推导(media.path)
    content_type = self.content_type or infer_content_type(number)
```

- 提交期校验（`ScrapeSubmission` 覆盖 `_check_source`）：`number`、`media_id`、`url` 三者至少一个；`number=="" and not url and not media_id` → 422。
- 显式番号 + URL → 番号优先：handler 不注入 `override_url`，URL 仅随 payload 保存。

### 6.2 入口与批量

- `url` 只加在 `ScrapeSubmission`（单条端点模型）；`ScrapeRequest` 不加。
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
