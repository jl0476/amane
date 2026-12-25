# 配置系统

> 入口: `src/amane/config/`. 本文记录 Cold / Hot 分层、进程内 rebuild 与配置项增补规范.
> 启动编排见 [architecture.md](architecture.md).

## Cold / Hot 分层

`src/amane/config/manager.py` 把配置划分为两份:

- **ColdSettings** (`AMANE_*` 环境变量) — 路径类、安全边界等进程级绑定. 修改后必须重启, 因为 `data_dir` 等会派生出 SQLite 路径、TOML 路径、resources 目录.
- **HotSettings** (TOML, 经 `PATCH /api/config` 写入) — 行为参数. 多数变更经由 `AppRuntime.apply_rebuild()`, 不重启进程.

`data_dir` 不允许放入热配置: 切换目录须迁移 DB、resources 与未完成任务. 判据是 Cold = 派生路径 / 进程级绑定, Hot = 行为参数.

## API token (`AMANE_TOKEN`, Cold)

API 鉴权是冷配置: 中间件在请求路径上, 不能在进程内 rebuild 中替换.

- **未设置 (auto, 默认)**: 启动时生成随机 token 并持久化到 `data_dir/token` (0600, 重启复用). 除 `middleware.py::_TOKEN_EXEMPT` 登记的路径外, `/api/*` 需 `Authorization: Bearer` 或中间件下发的 HttpOnly SameSite=Lax cookie; 浏览器侧全部经由 cookie, token 不落 localStorage, 不出现在 URL 与访问日志. 启动日志打印 token, 容器从 `docker logs` 取.
- **`AMANE_TOKEN=off`**: 显式关闭, 仅当反代已实现等价鉴权时使用.
- **`AMANE_TOKEN=<value>`**: 显式 token.

信任边界: 持有 token 即视为用户本人, `safe_dirs` 只作纵深防御, 同机能读 `data_dir/token` 视为已信任. `AMANE_SAFE_DIRS=ALLOW_ALL` 关闭路径边界 (桌面壳默认); Docker 与无哨兵时仍按目录名单约束. 桌面 argv 取得 token 的方式见 [desktop.md](desktop.md).

### 图片 token (`AMANE_IMAGE_TOKEN`)

无法附加请求头的消费方 (Jellyfin / Emby 宿主的裸 HttpClient、直嵌图片的浏览器) 使用独立凭证读取资源.

- 取值规则与 API token 相同: 未设置时自动生成并持久化到 `data_dir/image_token` (0600), `off` 关闭, 显式值直接采用; 启动日志打印. `AMANE_TOKEN=off` 时不生成.
- 只对 `/api/resources/*` 的 GET 请求生效, 经 query `token` 或 `Authorization: Bearer` 传递; 主 token 与 cookie 的行为不变, 且优先于图片 token.
- proxy 在该 token 下只从缓存读取, 契约见 [api.md](api.md).
- 该 token 出现在 URL 中 (浏览器历史、宿主数据库、反向代理访问日志); Amane 自身请求日志只记录路径.

## 进程内 rebuild

`AppRuntime._rebuild()` 重建依赖 HotSettings 的对象链:

```
RateLimiters → WebClient → HttpClient → CrawlerFactory
  → Handlers → AsyncWorker
  → PlaybackFactory (独立码流客户端)
  → AgentService.rebuild (仅换 Agent 工厂 / 缓存参数)
```

`logging.level` 在 rebuild 内直接修改 logger, 不依赖对象重建.

**不重建的对象**: `Repository`、`EventBus`、`WatcherService`、`FeedService`、`ResourceStore`、`TranslationCache`、`ProxyFailureCache`、`AgentService` 内的 `ResultCache` — 它们的状态是会话级的 (DB 连接池、WS 客户端、watchdog observer、feed 轮询循环、资源去重表、译文缓存、负缓存、交付结果缓存), 重建会切断现有连接或丢弃缓存句柄. `_rebuild()` 只把新 `WebClient` 交给 `FeedService.set_web_client`.

`watcher.use_polling` / `media_extensions` / `debounce_seconds` 在 `start_app` 构造时一次性注入, **不随 rebuild 更新**, 修改 TOML 后须重启; Library 级的 `automation` / `ingest` / `cloud_path` / 路径 / `trailer_pattern` 等由 libraries 路由热更新, 与这三项无关. 契约见 [watcher.md](watcher.md).

Worker 替换不取消运行中任务: `_rebuild()` 构建新 worker 后旧 worker `retire()` (停止认领并退出主循环), 新 worker 立即开始认领; 旧 worker 的已认领任务继续运行, 清零后由后台释放其持有的 r18 句柄与浏览器池, 连续变更可同时存在多个退役 worker. 配置 PATCH、插件启用 / 禁用、插件安装 / 卸载 / 重新扫描都经由 `AppRuntime.apply_rebuild()`, 串行化这段替换. 归属以认领开始时刻为准: 变更发生时尚未结算的认领属于旧 worker, 每次退役至多带走一个旧配置任务.

**r18 只读引擎**: 只在 `hot.r18` 实际变化时重建. 旧引擎由 `R18Handle` 标记所有权, 等使用它的退役 worker 排空且无其它 worker 引用后由后台关闭; `AppRuntime.stop_workers()` 在关闭时负责当前句柄. 契约见 [task-system.md](task-system.md).

**浏览器池**: 只在 `network.browser` (含 `use_proxy`) 或有效浏览器代理 (`network.browser.use_proxy` 开启时的 `network.proxy`, 否则 `None`) 变化时重建 (见 `src/amane/app/runtime.py::AppRuntime._rebuild`), 其余热重载复用同一实例以保留已解决的挑战会话; 被替换的旧池由 `_release_browser()` 在引用它的退役 worker 排空后关闭.

**`network.proxy` 只提供地址**: 站点请求、图片下载与订阅源拉取默认使用全局代理, `WebClient` 按 host 以 `scraping.site_config[site].proxy` / `use_proxy` 覆盖的口径不变; LLM 翻译、播放反代、更新检查与本地浏览器默认直连, 各按 `llm.use_proxy` / `network.playback_use_proxy` / `network.release_use_proxy` / `network.browser.use_proxy` 决定是否取 `network.proxy`. `network.playback_use_proxy` 只控制主机播放反代 `StreamClient` 的出站; 播放源插件经共享 `WebClient` 的请求不在其内 (见 [plugins.md](plugins.md) 的「proxy 腿」).

**代理地址的判定以消费端为准**: 代理有**两个消费端** —— 抓取的 libcurl 与播放的 httpx2, 两者接受的地址集不同且互不包含. 判定一律**问消费端自己** (`net/egress.py::proxy_accepted_by_httpx` / `proxy_accepted_by_curl`), 不手写字符清单 (那种清单必然漏, 也随库版本漂移).

`network.proxy` (全局) 的加载期判定降级为未配置, 不拒绝整份配置 —— 配置文件里的一个手误不该让服务起不来; 播放侧在**启动时**构造客户端, 任何它不接受的地址都会让服务起不来. 判定走四道, 缺一不可: 端口越界由 `urlsplit` 判 (httpx 构造期不查端口范围); 协议与主机字符由 httpx 判 (`urlsplit` 会剥掉 host 里的控制字符, 而 httpx 拿原串构造 —— 差异在启动期才暴露); 显式的协议集判定 (交集: http / https / socks5 / socks5h —— 不寄望于 httpx2 当前恰好只认这几个, 那是它的实现细节); 主机名形态判定 (与站点代理同一道, 见下).

站点代理只作用于抓取, 故协议集比全局代理多两个 (socks4 / socks4a), 但**同样要过 libcurl 那一道** —— libcurl 的语法要求比 httpx2 严 (host 含空格或特殊字符、password 含 `@` 等, httpx2 一律接受, libcurl 直接拒收). 两者的报错文案各自按**本校验器实际接受的集合**列出协议.

libcurl 判定只把**语法错**算作不可用: DNS 解析失败与连不上说明地址本身合法, 只是这台代理此刻不可达, 拒绝它会让"代理暂时离线"的实例连配置都保存不了.

**代理串本身**就是凭据 (userinfo 里常是口令), 凡打印它的地方一律脱敏 —— 实现只有一份, 在 `net/redact.py` (`redact_proxy` / `redact_proxy_in_message`), `observability/redact.py::redact_proxy` 由此转出. 触发面不止 libcurl 的报错: 浏览器池也会打印全局代理 (`net/browser.py` 的 "backend ignores global proxy" 警告), 而那个代理**完全合法**、不需要用户犯错. 新增打印代理串的地方一律走 `net/redact.py`, 不要就地写一份.

`redact_proxy_in_message` 对错误原文做两件事: 配置里的代理串按**原串**精确替换成脱敏形态 (保留 host/port 供排障), 消息里剩余的 `scheme://userinfo@` 形态**无条件**剥掉. 后者不依赖"回显与原串逐字相同"这个外部假设 —— libcurl 可能回显**解码后**的代理串 (口令里的 `%40` 已解成 `@`), 只做原串替换会漏.

站点代理还要过一道**主机名形态**判定 (`net/egress.py::proxy_host_accepted`): libcurl 对主机名里的若干字符是**静默剥离**而不是报错 —— ``ho\x00st`` 实际连 ``ho``, ``local\u200bhost`` 实际连 ``localhost`` (零宽空格 / 零宽连接符 / BOM / 软连字符这类格式字符是复制粘贴时极容易带进来的). 后果不是"抓取失败", 而是**流量走错出口** —— 比失败更坏. 判定问 httpx2 的 **URL 解析** (`httpx2.URL`): 它对控制字符与非法 IDNA 主机名一律拒绝, 而这些字符恰是 libcurl 会静默改写的那一类.

**不能用 `proxy_accepted_by_httpx` 整体照搬**: 它的协议白名单不认 socks4 / socks4a, 而站点代理**支持** socks4 —— 整体照搬会把合法的站点代理拒掉. `httpx2.URL` 只校验 URL 本身、不管协议, 正是这里要的.

`urlsplit` 不可用于这类判定: 它会剥掉这些字符, 正是问题所在.

**两个消费端对百分号编码形态的解读不同**: httpx2 保留主机名里已有的 `%xx` 转义, libcurl 则**先解码**再规范化 —— 于是 `local%E2%80%8Bhost` 在 httpx2 眼里是"一个含转义的主机名", 在 libcurl 眼里是"含零宽空格的主机名" (会被静默剥离, 实际连 `localhost`). 主机名形态判定因此额外问一道**解码后不变**: 解码会改变主机名的每一处都是**改写**, 用户填的就不是那个名字. IPv6 字面量的 zone id 另算 —— zone 选的是网卡而非主机, libcurl 连主机时把它整个丢掉, 主机身份不受影响, 故 zone 不参与该判定 (zone 本身是否合法由 libcurl 那一道判).

**这道判定只覆盖百分号这一条改写路径, 不是主机身份的全部保证**: IDNA 的大写折叠是另一条路径 (httpx2 走 IDNA2008 并先 `.lower()`, libcurl 走 IDNA2003 —— 两者对 U+1E9E 这类字符给出不同结果). 穷举全部非 ASCII 码点, 这种发散**只有 U+1E9E 一处**, 而它需要用户在代理地址里手工敲一个大写 ß 才会出现 (复制粘贴带不进) —— 触发概率极低, 故不额外判定.

**两处的反馈方式不同**: 站点代理保存时**拒绝并提示** (422); 全局代理**静默丢弃存成空值** (不落盘、无提示) —— 它写在配置文件里, 拒绝它等于让服务启动失败. 用户文档与前端字段描述都要写明这个差别 (见 `docs/user/network.md`).

## TOML 持久化

写 TOML 必须用临时文件 + `os.replace` 原子化 — 直接覆盖时写入中途进程中止会留下空文件. `tomli_w` 不接受 `None` / `set`, 持久化前须按 JSON 模式导出并剔除 `None` 与默认值.

`PATCH /api/config` 的 `_deep_merge` 只合并两层: 顶层 section 及其直接子对象. 更深的嵌套对象 (如 `network.browser`) 由 patch 整体替换, 未列出的子字段回退默认值. `site_config` / `rate_limits` 等字典依赖整体替换删除 key, 不允许改为递归合并.

## 库级配置覆盖 (DB, 与 Hot 并存)

覆盖层使单个库脱离全局值: `config_overrides` 表存稀疏 payload, `Library.template_overrides` 名单记录参与合成的库行模板字段, 经 `src/amane/config/overrides.py::ConfigResolver` 四层合成 (低到高): 全局 HotSettings → 库行 (仅名单内字段, `None` 是显式值) → 覆盖表 → 任务显式字段. dict 值逐键深合并, 其余 (含 list) 整体替换; 名单外字段视为继承. `common` 不含库行同义字段 (`move_mode` 等恒定生效), `nfo` / `metadata` 无库行对应.

名单只增不减: 历史库由数据迁移把全部 15 个模板字段写入名单 (迁移时刻的库行值就是生效输入, 全量保留才能保持落盘); 建库 / 改库请求中显式给出的模板字段由 `src/amane/api/routes/libraries.py` 按 `model_fields_set` 追加; 新建库名单为空, 全部跟随全局.

payload 键缺失 = 继承, 键存在 = 覆盖; 禁止 JSON null, 可空字段的「显式取空」写作空对象 `{}`, 解析期映射为 `None` — 与 HotSettings 落盘 `exclude_none` 的空语义一致. section 白名单 (`SECTION_MODELS`) 只含 common / naming / nfo / metadata / watermark, scope_type 只收 library, 预留节 (download / provider) 与 watch_dir 的写操作 (PUT / DELETE) 一律 422; parser 不是 section, 识别词存 `parse_rules` 表. `metadata.crop_type` 是稀疏矩阵, 缺键回退策略定义在 `src/amane/media/crop.py::resolve_crop_plan` (config 默认与该回退须一致, 不然跨层漂移). 覆盖 CRUD 与生效配置端点位于 `src/amane/api/routes/libraries.py` (overrides / effective-config), 写入校验经 `validate_override_payload`.

## 配置项增补规范

字段加在 `src/amane/config/manager.py` 对应 section model (全部配置 model 集中在该文件), 然后:

1. 需要 UI 展示时添加 `json_schema_extra` 的 `x-*` 扩展 (`x-*` 清单见 `web/src/components/schema-form/schema/types.ts`). 站点列表字段必须用 `site_roles` 的 schema 收窄 `items.enum`, 不允许直接暴露完整 `SiteName`; 站点级字段的 `x-visible-keys` 只列消费该字段的站点.
2. 若新字段影响限速 / HTTP / 爬虫 / LLM / handler 行为, 确认 `_rebuild()` 链能传播变更; 若影响 WatcherService 构造参数, 须标明「重启生效」.
3. `just generate` 同步前端 schema, 并补 `web/src/i18n/` 翻译, 否则构建失败.

`x-frozen-keys` 全量 dict (`site_config` / `content_routes` / `field_language`): `default_factory` 只在整段缺席时生效; 文件里已有该字段但缺 key 时, 校验按代码枚举补默认并丢弃未知 key. UI 不能加 key, 不补则新项无法配置. `GET /api/config` 始终返回全集. `site_config` 的键域例外: 除内置 `SiteName` 外还接受合法 namespaced 插件 id 键 (插件源的 per-source 网络策略), 该类键可写入; 存在性与启用性按调用路径分层校验 (见 [plugins.md](plugins.md) 的「配置」节).

`content_routes`、`field_priority` 与 `field_blacklist` 的值允许第三方 `namespace.local` 来源 ID, 实际可用性由 `PluginManager` 校验; 已禁用或未安装的来源可以留在路由里, 刮削时跳过, 不阻断启动或配置写入. 插件自己的配置放入 `plugins.<source_id>`, 由插件提供的 Pydantic model 校验; 插件源的站点网络参数 (cookie、域名、代理、User-Agent、浏览器渲染) 放入 `site_config.<plugin_id>`, 走与内置来源同一套 `SiteConfig` 模型. 其中 `user_agent` 只对插件源生效 —— 内置爬虫不读它, 内置站设置界面里出现该输入框没有实际用途.

`AMANE_SUPERVISED=1` 声明进程外监督者在场 (compose 与桌面壳设置). 不允许在无监督循环的 `amane.server` 内设置该变量, 否则 `exit 3` 会使进程退出且无人再次启动. 为真时 `POST /api/system/restart` 可用. 不探测 cgroup, 以免在 K8s 里误开应用内重启.

`AMANE_UPDATE_URL` 覆盖版本检查的 GitHub 地址 (空 = 官方 API 的发布列表; 指向镜像的 `/releases/latest` 也可以, 单条发布的响应同样接受).

## `scraping` 影片路由 (Hot)

`content_routes` 是按内容类型的**有序站点链**: 资格真值 + 该类型默认字段顺序. 实际请求的站点 ⊆ 此表, 空表则该类型刮削直接失败. 关闭某类型刮削须把该项设为空列表, 不允许删除 key.

`field_priority` 是稀疏字段例外: 只写需要提前尝试的站; 编译时与该类型路由求交后前置, 其余路由站点保序回退. `field_blacklist` 是稀疏字段排除: 只写该字段不采用的站. 二者同时列出同一站时以字段排除为准. 不在该类型路由中的站无效, 也不额外发请求. 取值顺序与空值回退见 [task-system.md](task-system.md).

外部影片来源的 descriptor 参与路由校验: 声明 `content_types` 时路由类型必须在声明集合内, 声明 `metadata_fields` 时字段优先级与字段排除只能选择声明过的字段; `traits` 决定来源的多语言节点展开与聚合分段.

建图对编译后站点链的消费见 [task-system.md](task-system.md), 默认表取舍见 [content-routes.md](content-routes.md).

## `subtitle` (Hot)

在线字幕源与翻译策略: `sources` 为列表, 内置 `avsubtitles` 与 `subtitlecat` 两源, 均默认 `enabled=false`; `avsubtitles.allow_download=false`、`subtitlecat.allow_download=true` (robots 限制与显式确认见 [crawlers.md](crawlers.md)). 校验约束: `sources` 的 `id` 与 `kind` 一一对应 (`id == kind`, 不可同 kind 多实例, `id` 唯一); `cookie` 仅 `kind=avsubtitles` 可配; `allow_machine_translated` 仅 `kind=subtitlecat` 可用.

**Cookie 响应掩码与 PATCH 回填** (`src/amane/api/routes/config.py`): GET / PATCH `/config` 的响应不返回 cookie 原值, 非空统一回显 `***`、空为 `null`; 写入按来源 `id` (非下标) 匹配当前配置: cookie 为 `***` 且 id 存在 → 回填已存值; `null` / 空串 / 缺键 → 清除; 其它字符串按新值; patch 中 `subtitle.sources` 整列表替换 (两级 `_deep_merge` 不合并列表), 不在列表内的来源连同 cookie 删除; 未知 id 配 `***` 返回 422. 来源顺序变化不影响回填. 既有 `api_key` 等字段不做响应脱敏.

**任务记录脱敏**: `subtitle.sources[*].cookie` 随 `redact_hot` / `needs_secrets_file` 脱敏与旁路保存, 契约见 [observability.md](observability.md).

**冷却状态对账**: `AppRuntime` 持有会话级 `SubtitleSourceState` (键与失效规则见 [crawlers.md](crawlers.md)), `_rebuild()` 按当前 `hot.subtitle.sources` 调 `reconcile` — 删除的源、cookie 指纹变化的源都清除冷却 (保存 / 更换 / 清除 Cookie 后冷却立即失效), 匿名与已配置之间的切换同样失效.

## `notifications` (Hot)

出站通知: SCRAPE 任务到达 `finished` / `failed` 终态时向 endpoint 列表发送 HTTP 请求 (MDC webhook 的对应物). `events` 与 `categories` 双重过滤, `categories` 空集 = 全部.

**body 契约**: 模板渲染文本经 `data=` 原文发出, 请求头内置 `Content-Type: application/json` (endpoint `headers` 可覆盖). 不得改用 `json=` —— 那会把渲染字符串再 JSON 编码一次, 接收方拿到的是字符串字面量而非对象.

发送 best-effort: `max_attempts=1` 不重试, 渲染与出站失败仅记 warning, 不影响任务终态 (worker 在终态落库**之后**调用). 不挂钩的出口: 取消分支 (`CancelledError`) 与 worker 领取期的两种前置失败 (无处理器 / 参数无效) —— 后者发生在 `start_time` 之前, 无 duration 语境.

模板变量表见 [../user/notifications.md](../user/notifications.md); 挂钩点与任务终态的关系见 [task-system.md](task-system.md).

## `media_server` (Hot)

单服务器, `url` 与 `api_key` 齐备才启用; `kind` 标识 Emby / Jellyfin, 两家接口同源. 客户端不读 `network.proxy`, 单请求超时固定 30s; `api_key` 与其他密钥一样进 secrets 脱敏. 配置变更经 `_rebuild()` 重建 handler 后对新任务生效, 运行中的推送继续使用旧客户端.

## `actor_scraping` (Hot)

演员刮削与影片 `scraping` 分 section: 影片管线不读演员站列表, 演员任务也不读 `field_priority` / `field_blacklist`. 契约 (实现见 `ActorScrapeHandler` / `aggregate.actor`):

- **`profile_sites`** / **`image_sites`**: 资料来源与头像来源的顺序 (单源字段填空优先级, 头像优先于资料来源附图). 默认与静态 schema 枚举都是内置注册表里声明了对应能力的插入序, `augment_config_schema` 再把已启用的演员插件 id 按字典序追加进枚举, 不在配置层手写站点名单.
- **`download_images`**: 是否经 ResourceStore 缓存头像 (URL 仍为远端 locator).
- **`auto_scrape`**: 影片刮削成功后自动链式入队该片演员的 `ACTOR_SCRAPE` 任务; 见 [task-system.md](task-system.md).
- **`auto_push`**: 演员刮削成功后链式入队该演员的 `ACTOR_PUSH`; `media_server` 未配置时静默跳过, 推送失败不回溯父任务.
- **`gfriends_repo`**: gFriends 仓库 URL, Filetree 缓存与 ETag 记录都位于 `data_dir`.

跨角色站点的内置站名仍被 section validator 拒绝; 插件 id 在解析期只做格式校验 (合法 namespaced id), 存在性 / 能力 / 启用性在显式写入期由 `validate_hot_settings` 的 strict 引用校验拒绝, 生命周期路径仅记录 warning (分层契约见 [plugins.md](plugins.md)). 发请求前仍按 `Actor.gender` 与站点性别覆盖再过滤 (见 [crawlers.md](crawlers.md)).

## `actor_mapping` (Hot)

演员名映射同步的开关与数据源: `enabled` 关闭时不拉取不同步; `jam` / `mdc` 各含 `enabled` 与 `url` (可覆盖默认地址). 同步周期不落配置, 走 schedules 系统 (`ACTOR_MAPPING_SYNC` routine), 见 [task-system.md](task-system.md).

两源**均无开放许可**, 因此 amane 不内置、不分发映射数据 —— URL 只是「用户实例自己去哪拉」的默认地址. 默认值填的是社区仓库的 raw 地址, 用户可换成镜像或自建副本.

## `semantic` (Hot)

只有 `auto_maintain`: 打开且视觉塔就绪时, 图片变化的条目立即增量重算且视觉塔常驻; 否则只删变动图片的旧向量, 等下次索引重建.

模型身份是代码常量 (`src/amane/semantic/models.py` 的 `DEFAULT_SPEC`), 不进配置: 换模型 = 换清单, 旧模型的向量按清单的 `(name, version)` 保留. 两个塔分别判断就绪 — 检索要 tokenizer + 文本塔, 索引要视觉塔, `/semantic/diagnostics` 的 `search_ready` / `index_ready` 各对应一个; 检索未就绪时 503. 只有 `SEMANTIC_INDEX` 任务会下载缺失文件到 `{data_dir}/models/` (断点续传 + SHA256 校验), 检索与增量维护只认本地文件. 后端按平台决定 (macOS Core ML, 其余 ONNX Runtime); 分发精度: 视觉塔只发 fp16 (量化后余弦明显掉点), 文本塔 Core ML 用 8bit palettization (p8)、ONNX 用 fp16. 文本塔空闲超时后释放.

## `metadata` (Hot)

图片策略节: 策略矩阵、比例三值、候选下载策略与低清阈值的判定语义见 `src/amane/media/crop.py::resolve_crop_plan` (缺键回退与 config 默认须一致, 见上文覆盖层). `face` 策略依赖可选 extra `[opencv]`, 未装或后端失败时按 Right 执行并告警 (契约见 `src/amane/media/crop.py::resolve_face_execution`), 桌面与容器装配必须带该 extra 与模型数据 (见 [desktop.md](desktop.md)). `crop_low_res_height` 启用时取代 `scraping.poster_crop_skip_ratio` 的短路判定. `image_strict_mode` 未实现 — 行为语义未调研, 不臆造 (设计规格 §7), 下载策略只有 priority / quality. `thumb_download_strategy` 名为缩略图, quality 比较键是图片分辨率, 实际只作用于封面 / 海报的候选获取; 剧照与预告片不参与择优 (契约见 [task-system.md](task-system.md)).

Face 检测器是进程内共享的单实例 (`src/amane/media/crop.py::_load_detector`), 实例持有可变状态: 输入尺寸与 `dnn::Net` 的推理缓冲. 因此 "设置尺寸 + 检测" 与实例创建都必须在 `src/amane/media/crop.py::_detector_lock` 的互斥区内完成 — 不允许绕开互斥区直接使用该实例. 多个任务并发时检测串行执行, 单次检测耗时因此叠加, 但每个检出框严格对应其输入图.

Face 裁剪的检测与裁剪必须读同一份源: 两者之间源被换新时, 检出框与裁剪输入不同源, 产物即错配. 派生物化入口 (`src/amane/media/crop.py::acquire_face_crop`) 因此先固定源快照, 检测与裁剪都基于该快照, 源版本标记也取该快照的字节. 快照取不到时放弃本轮派生, 不绕开快照直接用源文件 —— 绕开即容许混用两个版本的源.

## `watermark` (Hot)

只在 ORGANIZE 落盘时按 `targets` 叠印 (thumb / poster 沿本轮写出判定, fanart 为剧照逐张, 分派契约见 [task-system.md](task-system.md)), 不修改 Resource; 片库 CSS overlay 不读 `enabled`. 支持库级覆盖: 任务入口经 `resolve_effective_config` 合成后随 `EffectiveOrganizeConfig` 下传 `src/amane/handlers/file.py::_place_library_images`, 未注入时回全局; 预览端点按同一合成口径试算, 契约见 [api.md](api.md). quality 择优 (`thumb_download_strategy`, 见上文 `metadata` 节) 只挑选图片候选, 与叠印互不影响. 角标高度 = 图高 × `scale` (不按宽、不按 PNG 原图像素); `kinds` / `corners` 是 `x-frozen-keys` 五类映射 — `kinds` 为逐类开关, false 的相位不取章; `corners` 值取四角或 `auto`: 显式角位钉死, `auto` 在 stack 下解析为左上, clockwise 下按相位序自 `start` 起顺时针轮转 (显式角位同时占据其角位, 同角多枚仍向内叠). `offset_x` / `offset_y` 在自动 pad 落点上向内叠加; `gap` 缺省自动推导 `max(4, target_h // 10)`, 显式值对两种布局同义. PNG 覆盖查找链见 `src/amane/media/watermarks/__init__.py::load_stamp`: `custom_folder` 非 None 时完全替代 (仅该目录与内置包); 否则 `style` ≠ default 走 `{data_dir}/watermarks/{style}/`, default 走旧位置 `{data_dir}/watermarks/{stem}.png`, style ≠ default 不回退旧位置; 未命中时查询插件样式 (样式名按发现期声明的 `style_names` 命中, `default` 是内置保留名不可能命中插件), 最后回退内置包.
