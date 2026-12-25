# 代理使用独立开关设计（按消费方启用）

> 日期: 2026-12-25（rev1） · 状态: 待审核
> 用户定案：`network.proxy` 只提供代理地址，不再隐含"所有消费方默认使用"；尚未有独立开关的四个消费方（LLM 翻译、播放反代、更新检查、本地浏览器）各增加一个「走代理」布尔开关，默认关闭（直连）；只要开关，不要每消费方独立代理地址。刮削站点（`SiteConfig.use_proxy`）与字幕源（`SubtitleSourceConfig.use_proxy`）的现有默认值保持不变；通知的 endpoint 级 `use_proxy` 已存在且默认关闭。

## 0. 修订历史

- rev1：首版，brainstorming 用户定案（方案 A：字段就近放在各自配置节 / `network`）。

## 1. 目标与非目标

目标：
1. 配置 `network.proxy` 后，LLM 翻译、播放反代、更新检查、本地浏览器默认直连；只有对应开关开启时才走 `network.proxy`。
2. `network.proxy` 为 `None` 时开关无副作用（恒直连）。
3. 开关热生效：PATCH 配置后按现有 `_rebuild()` 链重建对应对象，无需重启。

非目标：
- 不改变刮削站点（`SiteConfig.use_proxy` 默认 `true`）、字幕源（`SubtitleSourceConfig.use_proxy` 默认 `true`）、通知 endpoint（`use_proxy` 默认 `false`）的语义与默认值。
- 不为任何消费方增加独立代理地址（如 `llm.proxy`、`playback.proxy`）。
- 不改变 solver 后端（固定 `use_proxy=False` 调 solver 服务自身）与 cdp 后端（出站在远程浏览器一侧）的既有约定。
- 不改动 WebClient 的 host 级代理解析（`scraping.site_config[site].proxy` / `use_proxy` 覆盖全局）。
- 不改变 `network.proxy` 的加载期校验与降级（允许无效值降为未配置；站点代理保存期 422 拒绝）。

## 2. 现状事实（设计依据，已对照源码）

`network.proxy` 的消费点（`grep -rn "network\.proxy" src/amane`）：

| 消费方 | 位置 | 现状 | 开关 |
|---|---|---|---|
| WebClient（刮削站点、字幕源、图片、订阅源、r18） | `src/amane/app/runtime.py::build_network_stack` | `WebClient(proxy=hot.network.proxy, proxy_overrides=site_proxy_overrides(...))` | 站点有 `SiteConfig.use_proxy` / `SiteConfig.proxy`；字幕源有 `SubtitleSourceConfig.use_proxy`；订阅源/图片/r18 无独立开关，沿用 host 解析 |
| 本地浏览器池（patchright / camoufox） | `build_network_stack` | `BrowserPool(proxy=hot.network.proxy, ...)` | 无；`BrowserPool._create` 只在 `self._proxy` 非空时为 patchright / camoufox 传代理，并对 bsk / cdp 打 `backend ignores global proxy` 警告 |
| 播放反代 `StreamClient` | `runtime.py::AppRuntime._rebuild` 与 `app/bootstrap.py::start_app` 两处构造 `PlaybackFactory(proxy=hot.network.proxy, ...)` | 恒取全局 | 无 |
| LLM 翻译 | `runtime.py::build_handlers` 调 `build_translator(proxy=hot.network.proxy, ...)` | 恒取全局 | 无；`llm/translator.py::build_translator` 用该 proxy 构造自建 `httpx2.AsyncClient` |
| 更新检查 | `api/routes/system.py::get_release` 调 `release_checker.fetch(proxy=runtime.config.hot.network.proxy or None, url=...)` | 恒取全局 | 无；`release.py::ReleaseChecker.fetch` 用该 proxy 构造 `httpx.AsyncClient` |
| 通知 | `notifications/notifier.py` | 读取 endpoint 级 `NotificationEndpoint.use_proxy`（默认 `false`） | 已有 |
| 智能体 / 语义模型下载 / 超分工具下载 / 媒体服务器客户端 / 媒体服务器推送 | `agent/runtime.py`、`semantic/models.py`、`sr/binary.py`、`media_server.py` | 不传代理，恒直连 | 无需 |

其它相关事实：
- `HotSettings` 顶层节（`config/manager.py::HotSettings`）：`scraping` / `common` / `naming` / `nfo` / `metadata` / `subtitle` / `media_server` / `actor_scraping` / `agent` / `network` / `sr` / `semantic` / `watermark` / `actor_mapping` / `notifications` / `llm` / `r18` / `watcher` / `worker` / `logging` / `plugins`。
- `PATCH /api/config` 的 `_deep_merge` 只合并两层：顶层 section 及其直接子对象；更深嵌套对象（如 `network.browser`）整对象替换，patch 里未列出的子字段回退默认值。`network` 的顶层键（`proxy` / `browser` / ...）按 patch 中的键替换。
- 浏览器池生命周期键 `AppRuntime._current_browser_key()` 当前为 `(network.browser.model_copy(deep=True), network.proxy)`；任一变化重建池（`_rebuild()`），否则复用（保留已解决的挑战会话）。
- 配置变更 → `AppRuntime.apply_rebuild()` → `_rebuild()`：重建 `WebClient` / `HttpClient` / `CrawlerFactory` / 浏览器池（按生命周期键）/ `build_handlers`（含 `translator`）/ `PlaybackFactory`；`get_release` 每次请求读取 `config.hot`。
- 前端「设置」页用 `SchemaForm` 按 `GET /api/config/schema` 自动渲染；对象类型字段渲染为内联子字段，布尔字段为开关，无需新增组件。
- 现有 `tests/api/test_site_proxies.py::test_browser_pool_keeps_global_proxy` 断言：`network.proxy` 非空且站点 `use_proxy=false` 时 `stack.browser._proxy == _GLOBAL_PROXY`。该断言在默认 `browser.use_proxy=false` 后需更新为显式开启。

## 3. 配置字段与数据契约

新增四个布尔字段（均为 Hot，保存后热生效；默认 `false`）：

| 配置路径 | 模型 / 位置 | 默认 | 含义 |
|---|---|---|---|
| `llm.use_proxy` | `LLMConfig`（`config/manager.py`） | `false` | LLM 翻译的自建传输客户端经 `network.proxy` 出站；`false` 直连 |
| `network.browser.use_proxy` | `BrowserConfig`（`config/manager.py`） | `false` | 本地浏览器后端（patchright / camoufox）使用 `network.proxy`；`false` 直连。对 solver / cdp / bsk 后端无影响（其既有行为不变） |
| `network.playback_use_proxy` | `NetworkConfig`（`config/manager.py`） | `false` | 播放反代 `StreamClient`（上游取流、HLS 分片、字幕/密钥等全部经 `StreamClient` 的出站）使用 `network.proxy`；`false` 直连 |
| `network.release_use_proxy` | `NetworkConfig`（`config/manager.py`） | `false` | 版本检查 `GET /api/system/release` 的发布列表请求使用 `network.proxy`；`false` 直连 |

字段说明（docstring）：
- 四个字段的 docstring 写清「仅在 `network.proxy` 非空且本开关为真时经全局代理出站；默认直连」。
- `llm.use_proxy` 不得影响 `agent`（智能体有自己的 `agent` 配置节，仍恒直连）。
- 不新增跨节校验：开关与 `network.proxy` 是否为空互相独立。

集成方式（不新增抽象）：各接线点用 `hot.network.proxy if <开关> else None` 计算有效代理，保持显式可读：
- `build_handlers` 的 `build_translator(..., proxy=hot.network.proxy if hot.llm.use_proxy else None, ...)`。
- `PlaybackFactory(..., proxy=hot.network.proxy if hot.network.playback_use_proxy else None, ...)`（`runtime._rebuild` 与 `bootstrap.start_app` 两处）。
- `build_network_stack` 的 `BrowserPool(..., proxy=hot.network.proxy if hot.network.browser.use_proxy else None, ...)`。
- `get_release` 的 `release_checker.fetch(proxy=runtime.config.hot.network.proxy if runtime.config.hot.network.release_use_proxy else None, ...)`。
- WebClient 的 `proxy=hot.network.proxy` 保持不变（站点/字幕源已有独立开关，覆盖规则不变）。

不新增派生的 `effective_proxy` 函数或属性：四处接线点各一行条件表达式，避免为单表达式引入跨模块接口。

## 4. 行为约定

### 4.1 有效代理

对每个消费方：`effective = network.proxy if 开关 else None`。
- `network.proxy is None`：无论开关真假均为 `None`（直连）。
- `network.proxy` 非空且开关为 `false`：该消费方构造客户端 / 实例时传 `None`，不读取全局代理。
- `network.proxy` 非空且开关为 `true`：与改动前行为相同。

### 4.2 浏览器池与生命周期键

`BrowserConfig` 新增 `use_proxy` 后：
- `_current_browser_key()` 改为 `(network.browser.model_copy(deep=True), effective_browser_proxy)`，其中 `effective_browser_proxy = network.proxy if network.browser.use_proxy else None`。
  - 语义：`use_proxy=false` 时仅改 `network.proxy` 不改变有效代理，浏览器池不重建（复用同一实例，保留已解决的挑战会话）；`use_proxy=true` 时改 `network.proxy` 或切换 `use_proxy` 都会换新池。
  - `network.browser` 本身在键内（含 `use_proxy`、`backend`、`timeout`、`solver_url`、`cdp_endpoint`），其余浏览器设置变更仍照旧重建。
- `build_network_stack` 构造 `BrowserPool` 时传 `effective_browser_proxy`，故 `use_proxy=false` 时 `pool._proxy is None`：不再为 patchright / camoufox 传代理，也不再对 bsk / cdp 打「ignores global proxy」告警（告警条件 `self._proxy` 非空，逻辑不改）。

### 4.3 播放反代

- `PlaybackFactory` 的 `proxy` 参数语义不变（`StreamClient(proxy=proxy)`）；仅在构造点改为传有效代理。
- 首次启动（`bootstrap.start_app`）与热重建（`runtime._rebuild`）两处必须一致，使用同一表达式；`PlaybackFactory` 每次 `_rebuild` 都重建（现有行为），故切换 `network.playback_use_proxy` 后新请求即按新开关出站，旧 `PlaybackFactory` 由现有 `_apply_rebuild_unlocked` 调 `aclose()`。
- 播放中的长连接不迁移：配置变更只影响之后经新 `StreamClient` 发起的请求（与现有热重载语义一致）。

### 4.4 LLM 翻译

- `build_translator` 的 `proxy` 参数语义不变（传给 `httpx2.AsyncClient(proxy=proxy, ...)`）；`build_handlers` 传入有效代理。
- `_rebuild()` 每次重建 `build_handlers` 与 `translator`（现有行为），故开关切换后新任务 / 新翻译按新设置执行，运行中的旧 worker 继续使用旧配置（现有退役语义）。
- 注释 `runtime.py`「代理沿用 network.proxy」与 `docs/dev/llm.md` 对应句同步修改为按 `llm.use_proxy`。

### 4.5 更新检查

- `get_release` 每次请求读取 `config.hot` 决定传给 `ReleaseChecker.fetch` 的 `proxy`。
- `ReleaseChecker` 的内部缓存与 ETag 逻辑不变；`proxy` 变化不影响缓存键（缓存键为 `url`）——与现状一致，配置切换后命中缓存的 1 小时内不会重新请求。

### 4.6 PATCH 语义边界

- `network.playback_use_proxy` / `network.release_use_proxy` 是 `network` 节一级键：`PATCH {"network": {"playback_use_proxy": true}}` 只改该键，保留 `network.proxy`、`network.browser` 等（`_deep_merge` 两层合并）。
- `llm.use_proxy` 是 `llm` 节一级键：只改该键。
- `network.browser.use_proxy` 位于两级嵌套对象内：`PATCH {"network": {"browser": {...}}}` 整对象替换（现有契约），前端提交 browser 子表单的 patch 时只把有变化的字段放入 `network.browser` 子对象会重置未列出的 browser 字段为默认值（如 `timeout` 回 30000、`use_proxy` 回 false）。这是既有行为，本设计不修正；文档与测试沿用现有口径；前端 `SchemaForm` 的 patch 模式只提交相对初值有变化的字段，`network.browser` 作为一个整体字段参与 diff，只要修改任一 browser 子字段就会提交整个 `network.browser` 对象（包含当前表单里的全部子字段），不会丢值。
  - 核对：`SchemaForm` 的 `encodeFormBody` 输出 `browser: {backend, bsk_path, timeout, solver_url, cdp_endpoint, use_proxy}` 全字段，diff 以 `network.browser` 为键比较；故从设置页保存不会丢子字段。仅直接 API PATCH 传部分 `browser` 对象会重置其它 browser 字段（既有行为）。

## 5. 测试

配置模型与接口：
1. 默认值：`HotSettings()` 的 `llm.use_proxy is False`、`network.browser.use_proxy is False`、`network.playback_use_proxy is False`、`network.release_use_proxy is False`。
2. TOML 往返与加载：写入四个字段为 `true` 后重新加载仍为 `true`；缺省加载为 `false`。
3. `PATCH /config` 部分更新：`llm.use_proxy`、`network.playback_use_proxy`、`network.release_use_proxy` 单独 patch 不改同节其它字段；`network.browser` 整对象语义（patch 传完整 browser 对象含 `use_proxy` 时保留；传部分对象按既有整对象替换语义）；非法类型（如 `"yes"` 字符串）返回 422。
4. 现有 `test_config_routes.py::test_get_patch_schema` 的 `HotSettings.model_validate(resp.json()) == hot_for_tests()` 仍通过（新字段默认值一致）。

接线（真实构造，非只测内部变量）：
5. 浏览器池：`build_network_stack` 在 `network.proxy` 非空时：
   - 默认（`browser.use_proxy=false`）→ `stack.browser._proxy is None`；
   - `browser.use_proxy=true` → `stack.browser._proxy == 全局代理`；
   - `network.proxy=None` 且开关 true → `_proxy is None`。
   同步更新 `tests/api/test_site_proxies.py::test_browser_pool_keeps_global_proxy`（显式置 `browser.use_proxy=True` 后再断言站点设置不改变浏览器代理）。
6. 浏览器池重建键：通过 `AppRuntime` + `PATCH /config`（或直接改 `config.hot` 后调 `runtime._rebuild()`）：
   - `browser.use_proxy=false` 时改 `network.proxy` → `runtime.browser` 为同一实例；
   - `browser.use_proxy=true` 时改 `network.proxy` → 换新实例（旧池待退役任务关闭，沿用现有 `test_browser_change_rebuilds_pool_and_unrelated_change_keeps_it` 的等待方式）；
   - 切换 `browser.use_proxy` 本身 → 换新实例。
7. LLM 翻译接线：在 `build_handlers` / `runtime._rebuild` 测试中用 monkeypatch 捕获 `build_translator` 的 `proxy` 参数（或检查构造出的 translator 传输客户端的代理挂载），断言：
   - `llm.use_proxy=false` → `proxy is None`（即使 `network.proxy` 非空）；
   - `llm.use_proxy=true` 且 `network.proxy` 非空 → `proxy == network.proxy`；
   - `network.proxy=None` → `proxy is None`。
8. 播放反代接线：`PlaybackFactory` 构造点（`_rebuild` 与 `start_app`）在 `network.proxy` 非空时按 `network.playback_use_proxy` 传 `None` 或全局代理；可通过 monkeypatch `PlaybackFactory` 捕获 `proxy` kwarg，或断言 `runtime.playback_factory._stream` 的客户端代理挂载（二选一，以不依赖 httpx 内部字段为优先）。`playback_use_proxy` 默认 false 时，现有不传 `network.proxy` 的播放端到端测试不变。
9. 更新检查：`GET /api/system/release` 在 `network.proxy` 非空时：
   - 默认 `release_use_proxy=false` → `release_checker.fetch` 收到 `proxy=None`；
   - `release_use_proxy=true` → 收到 `proxy == network.proxy`；
   - `network.proxy=None` → 收到 `None`。
   扩展现有 `test_check_release` 或新增表驱动用例。
10. 回归：站点 `SiteConfig.use_proxy` / 字幕源 `SubtitleSourceConfig.use_proxy` / 通知 `use_proxy` 的现有测试全部保持通过（默认值未变）。WebClient 的 `proxy=hot.network.proxy` 与站点覆盖逻辑不变（`test_site_proxies.py` 其它用例仍通过）。

## 6. 前端与文案

- 无组件改动：`SchemaForm` 自动渲染布尔开关。
- `web/src/i18n/locales/{zh-CN,en}/settings.json` 增字段文案（键路径按 schema）：
  - `fields.llm.use_proxy`：zh「走代理」/「经全局代理访问 LLM 端点；默认直连」；en 对应。
  - `fields.network.browser.use_proxy`：zh「走代理」/「本地浏览器后端经全局代理出站；默认直连；对 Solver 与远程浏览器后端无影响」；en 对应。
  - `fields.network.playback_use_proxy`：zh「播放走代理」/「播放上游请求经全局代理出站；默认直连」；en 对应。
  - `fields.network.release_use_proxy`：zh「更新检查走代理」/「版本检查请求经全局代理出站；默认直连」；en 对应。
- `just generate` 重导 OpenAPI 与 TS client（`web/openapi.json`、`web/src/client/*`）。

## 7. 文档

- `docs/dev/config.md`：
  - 「浏览器池」段改为 `network.browser`（含 `use_proxy`）/ 有效代理变化时重建；
  - 新增一段说明 `network.proxy` 只提供地址、四个消费方各有 `use_proxy` 开关且默认直连；`WebClient` 的站点覆盖口径不变。
- `docs/dev/crawlers.md`：「浏览器通道」句改为本地浏览器只有 `network.browser.use_proxy` 开启时使用全局代理；solver/cdp 不变。
- `docs/dev/llm.md`：「传输客户端归属」句改为代理取 `network.proxy` 当 `llm.use_proxy` 为真，否则直连。
- `docs/dev/api.md`：若 `/system/release` 的说明提到代理则同步（当前 api.md 未提代理，可不改）；「配置项增补规范」无需改。
- `docs/user/network.md`：
  - 「全局代理用于…」改为「`network.proxy` 只提供地址；站点请求、图片下载、订阅源拉取默认使用；LLM 翻译、播放、更新检查与本地浏览器默认直连，需在各自设置中开启『走代理』」；列出四个开关的位置（设置 → LLM 翻译 → 走代理；设置 → 网络 → 浏览器渲染 → 走代理；设置 → 网络 → 播放走代理；设置 → 网络 → 更新检查走代理）。
  - 「经由浏览器的请求」句同步：本地浏览器仅在开启「走代理」时使用全局代理。
  - 「修改浏览器渲染或全局代理设置时重新启动浏览器」句补充：开启浏览器「走代理」时改全局代理会重启浏览器；关闭时不重启。
- `docs/user/scraping.md`：字幕源「每个源可单独设置是否使用代理」保持不变；可在网络页说明中提及。
- 用户可见行为变化需在更新后提示？不新增 CHANGELOG 条目（发版流程统一撰写）；规格与实现提交说明中写明默认值变化。

## 8. 兼容性与迁移

- 默认值变化是**预期的行为变更**：已配置 `network.proxy` 的实例升级后，LLM 翻译、播放反代、更新检查、本地浏览器默认直连；需要走代理时在对应设置项打开「走代理」。
- 无需 DB 迁移、无需配置文件迁移（未知旧配置不受影响，新字段缺省取 false）。
- 刮削站点、字幕源、通知的代理语义与默认值不变；`network.proxy` 的加载期静默降级不变。
- `network.browser` 整对象 PATCH 语义为既有行为，本设计不改。

## 9. 边界与已知限制

- `network.proxy` 变化但 `browser.use_proxy=false` 时不重建浏览器池（不丢失挑战会话）；若此时浏览器池已存在且曾用旧全局代理启动过，新的 `use_proxy` 切换为 true 时会重建（键变化）并按新代理启动。
- 播放中的流不迁移到新代理（既有限制）。
- `ReleaseChecker` 1 小时缓存不因开关变化失效（与现状一致）。
- 运行中的任务（旧 worker）使用其认领时的 translator / PlaybackFactory；新配置只影响之后的任务（既有退役语义）。
- 订阅源拉取、图片下载、r18 导入等仍只受 `network.proxy` 控制（无独立开关，本次范围外）。

## 10. 验收

- 新增与更新的测试全部通过；`ruff`、`pyright`、`pnpm check` 通过；`just generate` 后端与前端无漂移；全量 pytest 对比既有基线不新增失败。
- 文档更新与实现同步；前端设置页四个开关可见、可保存、热生效（无新组件，人工/实机检查可选）。
