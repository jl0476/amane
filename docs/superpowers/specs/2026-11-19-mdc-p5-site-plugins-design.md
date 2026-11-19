# 设计规格：P5 —— 站点源插件化（MDC 未迁移刮削源补齐）

> 日期: 2026-11-19
> 状态: 待审阅（第 2 版，按 R0001/R0002 审核修订；含 8 站可达性侦察结果）
> 范围: MDC 21 个刮削源中 Amane 未覆盖的 8 个站（Carib/Madou/Madouqu/Mmtv/avmoo/hbox_jp/miss_av/xiao_huang_shu）以**插件形态**补齐；前置接线 = 插件源的 per-source 网络策略（代理/cookie/浏览器渲染）
> 上游总纲: `docs/superpowers/mdc-roadmap.md`「P2 高清海报源」行「做成插件能力」取向的延伸 + 差距分析（25 缺口对照后发现的站点覆盖盲点）
> 前置: 基线 `feat/mdc-p1-followup` @ `30b0e4b`（P0–P4 与 P1 补遗全在；实现分支在其上新建；`SiteConfig.cooldown_seconds` 等依赖面以它为准）；MDC 语义以逆向材料 `docs/superpowers/mdc-research/config_api.md`/`scraping_orchestration.md`/`provider_config.md` 为准

## 0. 已定决策

| # | 决策 | 结论 |
|---|---|---|
| 1 | 站点源形态 | **全部走插件**（`FilmSourcePlugin`，v2 契约），不进树、不改核心代码；8 站中 avmoo 为 javbus 同库镜像（数据重复），默认放弃，其余 7 站实施 |
| 2 | 插件源 per-source 网络策略 | 三腿统一机制: **browser 腿** = `http_client` 为 `for_source(plugin_id, site_config.get(plugin_id))` 派生视图（use_browser/browser_backend 覆盖生效）; **cookie 腿** = `PluginContext` 注入 `site_config`（cookie 由插件读取后逐请求显式传参）; **proxy 腿** = host 键控自动（limiter/proxy/cooldown 按 `base_url` host 派生）。`site_config` 键域放宽为「内置 SiteName ∪ 合法 namespaced 插件 id」（放宽点在 `_complete_site_config` 补全校验器） |
| 3 | cookies 归属 | 站点 cookies 走 `SiteConfig.cookie`（宿主标准通道）；**送达通道 = PluginContext 暴露该插件 id 的 `SiteConfig`**（插件读取后逐请求显式传参, 与内置爬虫同语义）；插件 config_model 只放站点个性化参数（分类/排序/语言等），不重复建模 cookie |
| 4 | 浏览器渲染 | 插件内一律经 `http_client.get_html`（`for_source` 派生视图, AUTO 策略: CF 挑战自动切浏览器；后端由 `network.browser.backend` / `SiteConfig.browser_backend` 决定，CDP 仅源码安装可用）；插件不自带渲染逻辑 |
| 5 | 插件分发 | 站点插件源码**入库**（`plugins-dist/<ns.local>/` 目录，含 manifest 说明），部署经既有安装 API 安装到 `{data_dir}/plugins/sources/`；`plugins-dist/` 不被宿主 discover 直接扫描（宿主只扫 data 目录） |
| 6 | 实施分组 | T2 中文系（Madou/Madouqu/xiao_huang_shu，共享族码骨架）→ T3 Carib（无码链头部）→ T4 聚合站（Mmtv/miss_av）→ T5 hbox_jp（厂商站模式）→ T6 文档与收口；每任务含侦察步骤（页面结构 → fixture → 实现） |
| 7 | 侦察与放弃规则 | 每站实施期先侦察（可达性/页面结构/域名确认）；域名不可考、站点不可达（无可用代理出口）或反爬超出浏览器渲染能力的站 → **显式放弃**并记入交付报告（不硬凑） |
| 8 | 测试形态 | 解析逻辑用**录制的 HTML fixture**（不依赖实连）；网络行为用宿主既有 WebClient 替身模式；实连验证仅侦察阶段做一次 |
| 9 | 失败语义 | 插件源 fetch 未命中返 None、分类失败抛 SourceError（v1 纪律沿用）；站点被墙/超时由宿主重试与错误分类处理，插件不自建重试 |
| 10 | avmoo | 默认放弃（javbus 同库镜像，数据重复）；若实现期发现其独有数据面再评估 |

## 1. 目标与非目标

**目标**：8 个 MDC 缺失源中 7 个以插件形态补齐，经既有聚合链参与调度（content_routes/field_priority 可配置）；插件源获得与内置站一致的 per-source 网络策略（代理/cookie/浏览器渲染）。

**非目标**：avmoo（默认放弃）；403 动态冷却；防盗链下载头（HD 海报源另行立项）；插件热更新站点定义（声明式引擎不做，见 §8）；cookie 自动登录流。

## 2. 侦察结果（2026-11-19，u01 实测）

| 站 | 候选域名 | 直连（u01 无代理） | CF | 备注 |
|---|---|---|---|---|
| Carib | caribbeancom.com | **200** | 是（2 处 CF 痕迹） | 可达; 页面结构侦察入任务 |
| hbox_jp | hbox.jp | **302** | 是（3 处） | 可达; 跳转目标入任务确认 |
| Mmtv | 7mmtv.tv | 000（连接超时） | — | 需站点代理; 备选域名任务期侦察 |
| miss_av | missav.ws / missav.ai | 000 | — | 需代理; 域名多变体任务期确认 |
| Madou | madou.club | 000 | — | 需代理; 麻豆系域名多变体 |
| Madouqu | madouqu.com | 000 | — | 同上 |
| xiao_huang_shu | www.xhsby.xyz | 000 | — | 需代理; 域名多变体 |
| avmoo | avmoo.com | 000 | — | 默认放弃 |

**结论**：u01 无本地代理服务（无 clash/v2ray 监听端口）；站点级可达依赖**部署侧代理配置**（`SiteConfig.proxy` / `network.proxy`，生产环境既有通道）。实现期测试全部用 fixture，不依赖实连；实连验证在生产/带代理环境做一次（记入实机验收清单）。

## 3. T1 —— 插件源 per-source 网络策略（前置接线）

### 3.1 现状缺口（base_revision 实码）

- `crawlers/factory.py`：内置爬虫走 `self._http.for_source(name, site_config)`（获得 proxy/cookie/browser 覆盖），**插件源拿根客户端**（`http_client=self._http`）—— 插件源无 per-source 网络策略。
- `config/manager.py::site_config: dict[str, SiteConfig]`：键域由 `_complete_site_config` 补全校验器收敛（内置 SiteName 补全 + 未知键丢弃）—— 插件 id 键会被丢弃，T1 接线的放宽点即在此。

### 3.2 接线内容

1. `site_config` 键域放宽：**放宽点在 `_complete_site_config` 补全校验器**（现状「未知 key 丢弃」会吞掉插件 id 键 —— 改为内置 SiteName 键维持补全语义, 合法 namespaced 插件 id 键**保留**直通, 其余未知键仍丢弃）；存在性/启用性校验沿用 `validate_hot_settings` 分层（不新增）。
2. `CrawlerFactory`：构建插件 context 时 —— `http_client` 改为 `self._http.for_source(plugin_id, site_config.get(plugin_id))` 派生视图（browser 腿: use_browser/browser_backend 覆盖生效）; 注入 `site_config=site_config.get(plugin_id)`（cookie 腿: `PluginContext` 新增字段, 未配置为 `None`）。proxy 腿由共享 WebClient 的 host 键控表自动承载。
3. 无站点配置的插件源 → context.site_config 为 `None`（行为与基线一致）。

### 3.3 测试

（browser 腿经 `for_source` 派生视图承载 —— 与 cookie 腿 `context.site_config`、proxy 腿 host 键控三腿并列, 见决策 2。）

- site_config 含插件 id（合法 namespaced）→ 422 不触发、插件源 http_client 为派生视图（browser 腿: use_browser/browser_backend 生效）; cookie 经 context.site_config 逐请求传参
- site_config 含未注册插件 id → strict 写入 ValueError（同构 face_detector 先例）；生命周期 warning 容忍
- 无站点配置插件 → 行为与基线一致

## 4. 站点插件通用范式（T2–T5 共用）

- **结构**: 每站一个 `plugins-dist/<ns.local>/`（`plugin.py` 导出 `Plugin(FilmSourcePlugin)`；`config_model` 声明站点个性化参数）；descriptor 声明 capabilities=`{film_metadata}`、content_types、urls、traits（多语言/needs_partial 按站实测）。
- **context 契约（T1）**: `PluginContext` 新增 `site_config: SiteConfig | None` —— **cookie 腿**的唯一宿主送达通道（cookie 由插件读取后逐请求显式传参）; browser 腿由 `for_source` 派生视图承载、proxy 腿由 host 键控自动承载（三腿分工见决策 2）。
- **fetch**: `http_client.get_text/get_html(search_url)` → 详情链接（parsel selector 或正则）→ 详情页字段抽取 → `MediaMetadata`（number/title/actor/…/poster_urls/thumb_urls）；未命中 None；分类失败抛 SourceError。
- **番号归一**: 沿用 `parsing` 既有工具（站点前缀剥离参考 airav 的 caribbeancom 先例）。
- **fixture**: 录制 search/detail 两页 HTML 入插件目录 `fixtures/`（脱敏）；测试经 `http_client` 替身回放。
- **侦察步骤**: 每站实施期第一步 —— 确认域名/可达性（部署侧代理）、页面结构、番号形态；产出记录进任务报告。

## 5. 站点分组与实现要点

### 5.1 T2 中文系（Madou/Madouqu/xiao_huang_shu）

- 麻豆系两站共享族码骨架（同一制作方，页面结构相近）→ 一个基础 provider + 每站差异配置；xhs 独立。
- content_types = {chinese}；**MDC `cn` 链的 4 个源（Madouqu/Madou/xiao_huang_shu/Mmtv）Amane 均未覆盖** —— 本任务补齐其中 3 个（Mmtv 归任务 4）。
- 域名多变体：走 `site_config[插件 id].base_url`（宿主 host 键控通道 —— proxy/limiter/cooldown 均按 `base_url` 的 host 派生, 与内置站同语义; config_model 配 base_url 会绕开这三条通道）；`config_model` 只放站点个性化参数。

### 5.2 T3 Carib

- content_types = {uncensored, amateur}（MDC 无码链头部 + amateur 链第二位）；`caribbeancom` 番号前缀剥离复用 airav/iqqtv 先例。
- CF 保护: 实现走 `get_html`（AUTO 渲染），fixture 用侦察录制的渲染后 HTML。

### 5.3 T4 聚合站（Mmtv/miss_av）

- 两站均为聚合/列表形态（多语言、分页），结构相近 → 共享骨架 + 每站差异；MDC 路由中两站横跨 `jav_censored`/`jav_uncensored`/`jav_amateur`/`jav_fc2`/`cn` 五链（provider_config），content_types 以实机侦察为准。
- content_types 按站点实测（跨 censored/uncensored）。

### 5.4 T5 hbox_jp

- 厂商站模式（同 official.py 的制造商官网形态）; MDC 实际在 `jav_censored` 链第 5 位（provider_config 全局优先级）; content_types 实测定（censored 系）。

## 6. 不变量

1. 无插件安装时全部行为与基线一致（聚合链/配置校验/schema）。
2. 插件源 per-source 策略只影响插件源；内置站 `for_source` 语义零改动。
3. 插件失败不中断聚合（v1 纪律: 未命中 None、分类失败 SourceError、宿主记 failed）。
4. 冷却/限速对插件源按 host 透明生效（P1 补遗迭代的 `HostCooldowns` + 漏桶既有）。
5. `plugins-dist/` 仅源码分发; 宿主 discover 只扫 `{data_dir}/plugins/sources/` —— 分发与装载边界不变。

## 7. 测试策略

遵循 `docs/dev/testing.md`：表测试优先、边界/非法用例必备。

| 测试对象 | 要点 |
|---|---|
| T1 接线 | site_config 插件 id 键（strict/生命周期/生效三态）；插件源三腿（browser=派生视图 / cookie=context.site_config 逐请求 / proxy=host 键控）；无配置回退基线 |
| 每站插件 | descriptor 校验；search→detail 两页解析（fixture 回放）；字段完整性（number/actor/poster_urls 最小集）；番号归一（前缀剥离/变体）；未命中 None；SourceError 分类；config_model 参数边界 |
| 跨插件 | 多插件同时装载互不干扰；content_routes 引用插件 id 端到端（P4 先例延续） |

## 8. 已知限制

- 中文系/聚合站从 u01 直连不可达 —— 实连验证依赖部署侧代理，开发期以 fixture 为准；**实连抽验列入实机验收清单**。
- avmoo 默认放弃（javbus 镜像）。
- 站点改版导致的解析失效按插件独立修复（zip 重装），不建声明式引擎（用户未选择路线 B）。
- 插件无第三方依赖边界沿用（parsel/宿主依赖可用）。
