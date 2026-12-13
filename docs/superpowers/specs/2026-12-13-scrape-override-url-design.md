# 指定页面刮削（覆盖 URL）与番号反填 设计

> 日期: 2026-12-13 · 状态: 待审核
> 来源: MDC-NG v1.43.3 对照（`.research/mdc/v1433/comparison-amane.md` 项 F）。MDC 的 `task.override_url` 列自 2025-06-30 存在，v1.43 补 `manual_number`/`normalized_number` 并放开「番号可为空、抓取后反填」。

## 1. 目标

1. 用户可以直接给出某站点的**详情页 URL** 来刮削，无需番号能被自动解析。
2. 失败任务可只填 URL 重试（番号为空），抓取成功后把番号**反填**到任务行与元数据。
3. 不引入 SSRF 风险：只允许公网 http/https，内网/回环/保留地址一律拒绝。

非目标：批量重试带 URL（明确不支持，与 MDC 一致）；通用页面抓取器（不绕过站点解析规则）；代理/隧道地址。

## 2. 现状事实（设计依据）

- `Crawler.fetch(query, options)` 两段式：`_search(query) -> str | None` 得详情页 URL，再 `_scrape(url, options) -> MediaMetadata | None`（`src/amane/crawlers/base.py:58-113`）。基类注释明示「特殊源可直接 override `fetch()`」。各站点在 `_search` 内自行拼搜索 URL 与详情 URL（如 `sites/h4610.py:53-69`、`sites/mgstage.py:166-207`、`sites/dmm.py:213-218`）。
- `SearchQuery` 是 dataclass，字段 `number/file_path/file_hash/content_type/partial_result`（`src/amane/crawlers/models.py:17-24`）。
- `ScrapePayload` 为 `number/content_type/media_file_id/use_cache`（`src/amane/handlers/models.py:124-128`），`Task` 无 `override_url` 列（`src/amane/db/models.py:404-419`）。
- 提交契约 `ScrapeSubmission` 要求 `number` 或 `media_id`（`src/amane/api/models/tasks.py:168-231`）；`resolve_submission` 组 payload（`src/amane/api/support/task_resolve.py:61-106`）。
- 抓取入口统一走 `HttpClient`（`src/amane/crawlers/http.py`），站点通过 `self.client.get_html(...)` 取页面。
- 重试为「克隆 type/payload/priority 成新裸任务」（`src/amane/db/repos/tasks.py:556-574`），批量重试仅允许 FAILED（`src/amane/api/support/task_batch.py:13-21`）。

## 3. 数据模型

- `ScrapePayload` 增 `url: str | None = None`（描述：指定页面 URL；给出时优先于番号搜索）；`number` 由必填改为 `str = ""`（空串即「无番号」）。`ScrapeHandler` 入口校验「number 与 url 至少一个」，都空则任务失败并说明。
- `Task` 增 `override_url: str | None`（Alembic 迁移，nullable，`uv run alembic revision --autogenerate`）。**`Task` 表无 number 列**（番号在 payload 里），因此「反填」= 完成后把解析出的番号写回 `payload["number"]`，`content_type` 一并按番号重推断后写回（`infer_content_type`），另在 `override_url` 列保留用户输入的 URL 供列表显示与重试继承。
- 反填写入必须走 repo 的新方法（`update_task_payload_number`），只允许 `RUNNING` 行，避免覆盖终态。

## 4. URL 安全（新 `src/amane/net/url_guard.py`）

`async def validate_public_url(url: str) -> str`（返回归一化 URL，失败抛 `ValueError` 带明确原因）：

1. scheme 仅 `http`/`https`；其余拒绝。
2. 拒绝 URL 带 `user:pass`（凭据不外传，也不在日志中回显）。
3. `hostname` 解析（`getaddrinfo`）后，**任一** A/AAAA 记录落在下列集合即拒绝：IPv4 私有 `10/8`、`172.16/12`、`192.168/16`、`127/8`、`169.254/16`、`0/8`、`100.64/10`（CGNAT）、`224/4`、`240/4`；IPv6 `::1`、`fe80::/10`、`fc00::/7`、`::ffff:0:0/96` 映射段再按上述 IPv4 判定。
4. 重定向：`HttpClient` 该请求禁用自动重定向，改为手动跟随（最多 3 跳），**每一跳**都跑 1–3。超出跳数或任一跳非法即失败。
5. 提交期只做语法校验（scheme/凭据/可解析为绝对 URL）；DNS 与内网判定放在任务执行期（提交期做 DNS 会引入网络依赖与 TOCTOU，执行期拦截是最终防线）。

## 5. 抓取链改动

### 5.1 `SearchQuery` 增 `override_url: str | None`

`ScrapeHandler` 构造 `SearchQuery` 时透传 payload.url。

### 5.2 `Crawler.fetch` 前置覆盖分支（基类）

```
async def fetch(self, query, options=None):
    if query.override_url:
        if not self.accepts_override_url(query.override_url):
            return None                      # 不属于本站点, 静默不参与
        url = query.override_url
        self.logger.info("override url", url=url)
    else:
        url = await self._search(query, options)
        ...
    return await self._scrape(url, options)
```

- `accepts_override_url(url) -> bool` 默认实现：URL host 与 `self.base_url` host 相同，或在 `self.profile().urls` 声明域名内。特殊源（镜像域、API 域）覆盖该方法加白名单。
- 插件来源：`FilmSourceProvider` 走自己的抓取路径，不继承本基类；它的 `accepts_override_url` 由插件协议可选声明（默认不接受，`None` = 忽略 URL）。插件声明后其 `fetch` 实现自行使用该 URL——即「覆盖 URL 只对声明支持的来源生效」，未声明来源在有番号时正常搜索，无番号时无结果。
- 为什么不是「所有站点都抓这个 URL」：一次刮削会并行问多个站点，每个站点各抓同一任意 URL 会重复请求并互相污染聚合结果；按域名归属只让对应站点接管，其余站点回退到正常搜索（番号为空则无结果）。

### 5.3 番号反填

- `_scrape` 返回的 `MediaMetadata.number` 即反填来源；为空视为该站点失败。
- 聚合成功后（`ScrapeHandler` 已有 metadata 落库路径）：
  - 任务行写 `override_url`（保留用户输入）与 `number`（反填值）。
  - `upsert_metadata(number=...)` 使用反填番号（既有逻辑不变）。
- 全部站点都失败且番号为空 → 任务失败，error 含「未能从指定页面解析出番号」+ URL，用户可改 URL 重试。

### 5.4 SSRF 拦截点

`ScrapeHandler` 在决定使用 override url 前调用 `validate_public_url`；失败即该站点失败并记录原因（不抛到整个任务，与其它站点失败同级），若全部站点失败则任务失败。

## 6. 提交与重试

- `ScrapeSubmission` 增可选 `url: str | None`；校验「number 与 url 至少一个」（都空 422）。`resolve_submission` 把 url 写入 payload。
- 新提交（`POST /tasks`）与应用内「手动刮削」对话框：增加可选「详情页链接」输入；填了番号则番号优先（URL 仅记录），只填 URL 则走指定页面刮削。
- 单条重试：在任务详情/单行操作提供「指定链接重试」，可编辑 URL；重试克隆时**继承原任务 `override_url`**（payload 与列两处都有）。
- 批量重试**不接受** URL：`TaskBatchRequest` 不新增 url 字段；克隆既有 payload 时若其中含 `url`（来自单条 URL 提交的任务），批量重试**保留**该 payload 原样（与「重试继承原任务 URL」一致），但不提供逐行编辑。前端批量重试不显示 URL 输入。与 MDC「批量重试不支持手动指定番号或页面链接」的差异：MDC 是整批拒绝带 URL 的重试；Amane 选择「继承原值、不可编辑」，语义更保守（不丢用户已给的 URL），已在 `docs/dev/decisions.md` 记录该取舍。
- 「手动指定番号」与「指定链接」互斥提示：两者都填时以后端校验为准（番号优先），前端给出说明。

## 7. 前端

- 任务详情页：番号为空且 `override_url` 存在时显示「指定页面」行与链接；提供「以链接重试」按钮。
- 手动刮削对话框（`web/src/components/library/scrape-override-dialog.tsx`）：加「详情页链接（可选）」字段与说明「填写后直接抓取该页面，番号自动反填」。
- i18n：zh-CN 与 en 两侧补齐（严格类型）；任务列表番号列空值显示「—」并悬浮显示 URL（沿用现有表格列风格）。

## 8. 错误处理

| 场景 | 行为 |
|---|---|
| number 与 url 都空 | 提交期 422 |
| URL 非 http/https / 含凭据 / 非法 | 提交期 422 |
| URL 指向内网/保留地址 | 任务执行期该站点失败，error 明确「地址指向内网或保留地址」 |
| 重定向超 3 跳或跳转到内网 | 该站点失败 |
| 页面抓取失败 / 非详情页 | 该站点失败（`_scrape` 返回 None） |
| 抓取成功但结果无番号 | 该站点失败；若全部站点失败则任务失败并提示可改 URL 重试 |
| 有番号同时给了 URL | 番号优先，URL 仅记录到 `Task.override_url` |

## 9. 测试

- `tests/net/test_url_guard.py`（新，表测试）：scheme 拒绝、凭据拒绝、IPv4 各私有/保留段、IPv6 回环/链路本地/ULA/映射段、DNS 解析替身、合法公网通过。
- `tests/crawlers/test_override_url.py`（新，表测试）：`accepts_override_url` 默认域匹配与不匹配、镜像域覆盖、`fetch` 命中覆盖时**不调用** `_search`、不匹配时回退 `_search`。
- `tests/handlers/test_scrape_override.py`（新）：番号空+URL → 抓取成功反填任务行与元数据；URL 内网被拒；结果无番号 → 任务失败 error 含 URL；番号+URL 番号优先。
- `tests/api/test_tasks.py` 扩展：提交 URL-only 202、两者都空 422、非法 URL 422、重试继承 URL；批量重试保留 payload 内 url（新增用例断言克隆后的 payload.url 未丢）。
- `tests/crawlers/` 既有测试回归（`fetch` 改造不得影响正常搜索路径）。
- 前端：tsc -b 0 错、`just i18n` 严格键。

## 10. 文档

- `docs/dev/crawlers.md`：`SearchQuery.override_url` 与 `accepts_override_url` 契约（新增来源需声明域名）。
- `docs/dev/api.md`：提交契约增加 url、互斥与校验口径。
- `docs/dev/task-system.md`：重试继承 URL、`override_url` 列语义。
- `docs/user/scraping.md`：用户侧「指定页面刮削」说明（何时用、URL 必须属已配置站点、番号反填）。
- `docs/dev/decisions.md`：记录「不引入通用页面抓取器」「批量不支持 URL」的取舍。

## 11. 迁移

`Task.override_url`：`uv run alembic revision --autogenerate -m "task override url"`（仅加可空列，无数据回填）。
