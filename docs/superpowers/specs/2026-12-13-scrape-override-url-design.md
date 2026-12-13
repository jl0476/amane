# 指定页面刮削（覆盖 URL）与番号反填 设计

> 日期: 2026-12-13（rev2, 2026-12-14 依 review-R0001 修订） · 状态: 待审核
> 来源: MDC-NG v1.43.3 对照（`.research/mdc/v1433/comparison-amane.md` 项 F）。

## 0. rev2 修订说明

review-R0001（P1×3、P2×9）逐项处理：

| 问题 | 处理 |
|---|---|
| P1-01 SSRF 清单窄于既有 `EgressPolicy` | **不复写判定**：直接复用 `net/egress.py::EgressPolicy(allow_private=False)`，它已覆盖 `::/128`、NAT64、非规范数值主机、百分号解码稳定性、解析失败 fail-closed |
| P1-02 浏览器渲染绕过校验 | 指定页面抓取**强制直连**：该次抓取 `browser_mode=off` 且禁止 solver / CDP 升级；需要渲染才能抓的站点在 URL 模式下不支持，明确写入非目标 |
| P1-03 URL 被番号推导吞掉 | `ScrapeRequest.build_payload`：显式 URL 优先——给了 URL 且未显式给番号时，**不推导**番号（见 §6.1） |
| P2-01 空番号来源误抓首条 | 基类总闸：`number` 为空且无 override → 来源直接不参与（不调 `_search`） |
| P2-02 §5 内部矛盾 | 统一语义：`number` 非空时不注入 override；不匹配来源=跳过不搜索；校验=任务级预检 |
| P2-03 自实现 `fetch` 的来源 | 抽出 `Crawler.resolve_override_url()`，列明必须调用的来源清单并加清单式测试 |
| P2-04 域名匹配语义 | 精确 host 相等，或 `.` 边界后缀；小写、去尾点；`base_url` 空则跳过 |
| P2-05 `override_url` 未接克隆 | **删除该列**，只保留 payload 单一真值（列表/详情/重试都读 payload） |
| P2-06 反填无数据通路 | 明确反填来源、`current_task_id()` 取 id、写入顺序与失败终态 |
| P2-07 批量被连带放开 | `url` 只加在单条端点模型 `ScrapeSubmission`（不加 `ScrapeRequest`）；批量解析拒绝 url 并计入 skipped |
| P2-08 §8 分支缺口 | 补解析失败/无来源接受/跨域跳转三行；egress 随请求下传；媒体物化按既有边界显式声明 |
| P2-09 测试覆盖 | 改为「复用 `tests/net/test_egress.py` + override 专项」两层，逐条列输入 |

## 1. 目标

1. 用户可直接给出某站点**详情页 URL** 刮削，无需番号可解析。
2. 失败任务可只填 URL 重试（番号为空），抓取成功后把番号**反填**到 payload 与元数据。
3. 不引入 SSRF 风险：复用既有 `EgressPolicy`，任何一跳都 fail-closed。

非目标：
- 批量提交/批量重试带 URL（明确不支持）。
- **需要浏览器渲染才能抓取的站点在 URL 模式下不支持**（P1-02 的取舍：浏览器导航无法逐跳校验）。这类站点仍可用番号正常刮削。
- 通用页面抓取器（不绕过站点解析规则）。
- 反填 `MediaFile.number`（文件行的番号仍是路径投影，见 §1 非目标；重扫/重新登记时按该文件自身路径得出）。
- 媒体物化（海报/缩略图下载）沿用既有「允许下载来源给出的任意 URL」边界（`docs/dev/api.md:87` 已声明），本设计不收紧它。

## 2. 现状事实（已对照源码核实）

- `Crawler.fetch` 两段式：`_search()` 得详情页 URL → `_scrape(url)`（`crawlers/base.py::Crawler.fetch`）。基类注释允许特殊源 override `fetch`。
- 自实现 `fetch` 的内置来源：`h4610`、`heyzo`、`caribbeancom`、`d2pass`、`theporndb`、`dmm`、`r18dev`（均不调 `super().fetch`）。
- `SearchQuery` dataclass 字段：`number/file_path/file_hash/content_type/partial_result`（`crawlers/models.py`）。
- `ScrapePayload`：`number/content_type/media_file_id/use_cache`（`handlers/models.py`），`number: str` 必填。
- `Task` 表**无** `number`/`override_url` 列；`_insert_tasks` 插入参数固定 `id/type/payload/priority/root_task_id`；`retry_tasks` 只克隆 `type/payload/priority`。
- `HttpClient.get_html` 在 `use_browser=prefer/always`（默认 `AUTO`）时走 `_render` → `page.goto`，**不经** `WebClient.request` 的 egress 逐跳校验；`HttpClient.get_text/get_html` 目前**无** `egress` 形参。
- `WebClient.request` 已支持 `egress: EgressPolicy`，与 `max_redirects` 配合逐跳 `ensure_allowed`。
- `net/egress.py::EgressPolicy.ensure_allowed` 已实现：协议白名单、非规范数值主机拒绝、`resolve_addresses` 失败与无结果**抛错（fail-closed）**、任一地址落在 `_INTERNAL_NETWORKS`（含 `::/128`、NAT64 段、`fec0::/10`）即拒绝；`is_internal_address` 处理 IPv4 映射与 NAT64 拆解；另有百分号解码稳定性判定。
- `ScrapeRequest.build_payload`：带 `media_id` 且未给 number 时用 `parse_file_info(media.path)` 推导番号。
- 批量提交去重键：`(type, payload.number.casefold(), media_file_id)`。
- 聚合结果 `AggregatedMetadata.number` 恒等于 `query.number`；站点番号在各站 `MediaMetadata.number`。
- `ScrapeHandler` 无 task_id；`current_task_id()` 在 `organize/overwrite.py` 存在但刮削未用。

## 3. 数据模型

- `ScrapePayload`：`number: str = ""`（默认空串）；新增 `url: str | None = None`（指定页面地址，需已通过校验的归一化值）。
- **不新增 `Task.override_url` 列**（P2-05）。URL 的唯一真值是 payload：列表/详情/重试继承都从 payload 读，避免列与 payload 双真值不一致。
- 反填写回 `payload["number"]` 与 `payload["content_type"]`（按反填番号 `infer_content_type` 重推断），经新 repo 方法 `update_task_payload_number(task_id, number, content_type)`，仅允许 `RUNNING` 行。

## 4. URL 校验（复用既有实现）

**不新建 `net/url_guard.py`，不改 `EgressPolicy`。** 指定页面抓取的校验流程：

1. **提交期（语法层，无网络）**：`urlsplit` 成功、scheme ∈ {http,https}、无 `user:pass`（`parsed.username is None and parsed.password is None`）。不合法 422。
2. **执行期（网络层，fail-closed）**：`EgressPolicy(allow_private=False, max_redirects=3).ensure_allowed(url)`。凡它抛错（含解析失败、`::/128`、NAT64、非规范数值主机、内网地址）→ 任务失败，error 明确原因。
3. **跳转逐跳**：抓取时把该策略作为 `egress` 传给 `WebClient.request`（§5.5），由既有实现逐跳复查、超 3 跳报错。跳转到非声明域的公网主机**由域名归属另行判定**（§5.1 `accepts_override_url`，见 P2-08-4）。
4. 归一化：以 `EgressPolicy` 校验后的 URL 字符串构造 `SearchQuery.override_url`（只做 `urlsplit` 往返，不改写 host），保证守卫与 `accepts_override_url` 看到同一字符串（P3-06）。

## 5. 抓取链改动

### 5.1 `Crawler.accepts_override_url` 与 `resolve_override_url`

```python
def declared_hosts(self) -> frozenset[str]:
    """本站点接受的 host: base_url 的 host + profile().urls 各条目的 host.
    统一小写、去尾部点; 空 base_url 跳过."""

def accepts_override_url(self, url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in self.declared_hosts())
```

- 精确相等或 `.` 边界后缀（P2-04）：`evil-example.com`、`example.com.evil.com` 均不通过。
- 特殊源（镜像域）覆盖 `declared_hosts()` 加白名单。

```python
async def resolve_override_url(self, query: SearchQuery) -> tuple[str, bool] | None:
    """返回 (url, 是否为 override) 或 None(不参与本次抓取).
    - query.override_url 且 accepts: 返回 (url, True) —— 不调 _search
    - query.override_url 但不 accepts: None（跳过，不搜索）
    - 无 override 且 number 为空: None（P2-01 总闸，防止空检索词误抓首条）
    - 否则: None 表示"走常规 _search"  (调用方据 None+number 判断)
    """
```

### 5.2 `Crawler.fetch` 统一结构

```python
async def fetch(self, query: SearchQuery, options: FetchOptions | None = None) -> MediaMetadata | None:
    resolved = await self.resolve_override_url(query)
    if resolved is not None:
        url, _ = resolved
        return await self._scrape(url, options)
    if query.override_url:
        return None            # 有 URL 但不属于本站 → 跳过
    if not query.number:
        return None            # P2-01 总闸
    url = await self._search(query, options)
    if not url:
        return None
    return await self._scrape(url, options)
```

- 语义唯一（P2-02）：有 URL 不属于本站 → 跳过；有 URL 属本站 → 只抓该 URL、不搜索；无 URL 且无番号 → 跳过；其余 → 常规搜索。
- `number` 非空时**不注入** `SearchQuery.override_url`（在 handler 侧保证），故不存在「URL 压过番号」（P2-02-1）。

### 5.3 自实现 `fetch` 的来源（P2-03）

必须改为调用 `resolve_override_url`：`h4610`、`heyzo`、`caribbeancom`、`d2pass`、`theporndb`、`dmm`、`r18dev`。

保留方式：各 `fetch` 开头

```python
override = await self.resolve_override_url(query)
if override is not None:
    return await self._scrape(override[0], options)
```

并提供**清单式表测试**：上列每个来源 + 基类，给定其域名的 URL 时断言 `_search` 未被调用（用替身记录调用）。未列入的插件来源（`FilmSourceProvider`）不继承本基类，插件协议新增可选能力 `supports_override_url: bool = False`；未声明者收到 URL 时行为等同「无番号」——有番号照常搜索，无番号返回无结果。

### 5.4 反填（P2-06）

- 反填来源：本次抓取中 `accepts_override_url` 为真且返回非空 `MediaMetadata.number` 的来源；多个命中时按字段优先级链首个非空（与聚合的字段选择顺序一致，实现时由聚合结果携带所选番号来源，避免引入第二套排序）。
- handler 取 `task_id`：`current_task_id()`（与 organize 同源），为空则跳过反填并记 warning（不失败）。
- 写入顺序（明确）：① `update_task_payload_number`（RUNNING 守卫；失败→任务失败，元数据不落库）；② `upsert_metadata(number=反填番号)`；③ 正常完成。任一步失败按既有失败路径终结，不留「元数据已写而任务行空」的半态。
- `content_type`：仅在**新建**条目时按反填番号生效；已存在条目不改写（沿用 `upsert_metadata` 既有契约），设计明确写出该限制。

### 5.5 egress 下传（P1-02、P2-08-1）

`HttpClient.get_text` / `get_html` 增加 `egress: EgressPolicy | None = None` 形参：

- 直连路径：`self._web.get_text(..., egress=egress)`（`WebClient.request` 已支持）。
- 渲染路径：override 抓取时**不渲染**（见下），因此 `get_html` 在 `egress` 非空时直接跳过 `should_render` 分支与升级分支，一律直连。

指定页面抓取把 `browser_mode` 强制为 `off`：

- `Crawler._scrape` 调 `self.client.get_html(url, egress=self._override_egress)`；`HttpClient` 实例在 URL 模式下由工厂派生 `browser_mode=off`（`HttpClient.for_source` 已有此参数），且 `_policy.escalate` 不触发。
- solver / CDP 后端同属渲染通道，随 `browser_mode=off` 一并禁用。
- 后果（写入 §1 非目标）：需要 Cloudflare 渲染的站点在 URL 模式下会失败，用户改用番号。

## 6. 提交与重试

### 6.1 `ScrapeRequest.build_payload`（P1-03）

```
if self.url:                      # 显式 URL
    number = self.number or ""    # 不推导；显式番号仍优先记录
else:
    number = self.number or 推导(media.path)
    ...
payload = ScrapePayload(number=number, content_type=..., media_file_id=..., url=self.url)
```

规则：
- **显式 URL 且未显式给番号** → `number=""`，`url` 生效（URL 模式，抓取后反填）。
- 显式番号 + URL → 番号优先（`number` 非空，URL 仅随 payload 保存但**不注入** `SearchQuery`，见 §5.2）。
- 提交期校验：`number == "" and not url` → 422。

### 6.2 入口范围

- `url` **只加到单条端点模型**（P2-07）：`ScrapeSubmission` 自有字段；`ScrapeRequest` 不加，故 `TaskBatchSubmitRequest` 的 `TaskSubmission` 联合不表达 URL。批量解析遇到条目带 url → 计入 `skipped` 并给原因（不改去重键；去重键在番号为空时加 URL 分量，避免塌缩）。
- 新提交（`POST /tasks`）与手动刮削对话框均支持「详情页链接（可选）」。
- 单条重试：重试走 `retry_tasks` 克隆 payload（含 url），因此 URL 自动继承（P2-05 由 payload 单真值自然满足）；前端「指定链接重试」可编辑 url 后重新提交单条任务。
- 批量重试：不新增 url 输入；克隆保留原 payload.url（不可编辑）。

## 7. 前端

- 任务详情页：`payload.number` 为空且 `payload.url` 存在时显示「指定页面」行与链接；提供「以链接重试」。
- 手动刮削对话框（`scrape-override-dialog.tsx`）：加「详情页链接（可选）」与说明「填写后直接抓取该页面并自动反填番号；需要浏览器渲染的站点请改用番号」。
- 任务列表：番号空显示「—」；悬浮显示 URL。
- i18n zh-CN/en 两侧补齐；前端检查命令为 `pnpm check` 内的 `i18n:ci`（P3-02）。

## 8. 错误处理

| 场景 | 行为 |
|---|---|
| number 与 url 都空 | 提交期 422 |
| URL scheme 非 http(s) / 含凭据 / 无法解析 | 提交期 422 |
| 执行期 URL 校验抛错（解析失败、`::/128`、NAT64、非规范数值主机、内网地址） | 任务失败，error 带 URL 与原因（fail-closed） |
| 重定向超 3 跳或跳到内网 | 任务失败（egress 逐跳） |
| 重定向跳到非声明域公网主机 | 该跳被 egress 放行但域名归属不匹配 → 抓取内容不被接受；实现上以 `accepts_override_url(final_url)` 复检，不匹配即任务失败 |
| 无任何来源声明该 URL 域 | 任务失败，error「没有来源声明支持该地址」 |
| 页面抓取失败 / 非详情页 / 结果无番号 | 任务失败，提示可改 URL 重试 |
| 有番号同时给了 URL | 番号优先，URL 仅保存不生效 |
| 反填写库前任务行已非 RUNNING | 跳过反填并记 warning，不失败 |

媒体物化（海报等）不传 egress：沿用既有「来源给的 URL 允许下载」边界，在 §1 非目标显式声明，不以「不引入 SSRF」笼统表述（P2-08-5）。

## 9. 测试

两层（P2-09）：

**A. 复用既有 egress 测试**（`tests/net/test_egress.py` 已覆盖段判定与解析失败）；本设计新增仅覆盖「override 抓取接线」：断言 `HttpClient.get_html(egress=...)` 把策略传给 `WebClient.request`、且 `browser_mode` 为 off 时不进 `_render`。

**B. override 专项**：
- `accepts_override_url` 表测试：精确匹配、子域、`evil-example.com`、`example.com.evil.com`、尾点、大小写、空 `base_url`、镜像域覆盖。
- 清单式：`h4610/heyzo/caribbeancom/d2pass/theporndb/dmm/r18dev/` 基类，给定其域 URL 时 `_search` 未被调用；空番号时全部来源 `_search` 未被调用（P2-01）。
- `build_payload` 表测试：`media_id`+`url`（不推导、number 空）、`media_id`+`url`+`number`（番号优先）、仅 `number`、仅 `media_id`、全空 422。
- handler：URL 模式抓取成功反填（payload 与元数据同时更新）；egress 拒绝 → 任务失败且消息明确；无来源声明域 → 任务失败；多来源返回不同番号取优先级首个。
- API：单条 URL 提交 202、批量提交带 url 计入 skipped、去重键含 URL 分量、重试克隆保留 url。
- 媒体库入口：`media_id`+`url` 且文件名可解析时仍走 URL（P1-03 回归用例）。

## 10. 文档

- `docs/dev/crawlers.md`：`resolve_override_url` / `accepts_override_url` / `declared_hosts` 契约；新增来源须实现。
- `docs/dev/api.md`：单条提交 url 字段、批量不支持、校验与优先级口径；egress 随 override 抓取下传、浏览器渲染在 URL 模式禁用（更新既有的「浏览器通道不受判定约束」表述）。
- `docs/dev/task-system.md`：重试继承 payload.url；反填写回 payload.number 与写入顺序。
- `docs/user/scraping.md`：指定页面刮削使用说明（URL 必须属已配置站点、需要渲染的站点请用番号、抓取后自动反填）。
- `docs/dev/decisions.md`：记录「URL 模式禁用浏览器渲染」「批量不支持 URL」「媒体物化沿用既有边界」三项取舍。

## 11. 迁移

无 schema 变更（不新增 `Task.override_url`）。
