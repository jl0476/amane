# missav.miss_av — MissAV 来源插件

## 插件 id

`missav.miss_av`（命名空间 `missav`，过 `validate_external_source_id`）。

## descriptor

| 字段 | 值 |
|------|-----|
| `capabilities` | `{film_metadata}` |
| `content_types` | `{censored, uncensored, amateur, fc2, chinese}` |
| `urls` | `https://missav.fans`、`https://missav.media`（同源镜像） |
| `traits` | `{multi_language}` |

站点地址可由 `scraping.site_config["missav.miss_av"].base_url` 覆写；cookie 走同一份 `site_config`，由插件逐请求显式传给 `http_client.get_html`。

`content_types` 的依据是站内栏目：首页导航同时有 `FC2`（`jav_fc2` 链）、`Caribbeancom` / `10musume` / `pacopacomama` / `Gachinco` / `XXX-AV`（无码与素人链）、`麻豆傳媒`（中文系，条目番号是 `cus-` 前缀的中文系番号），以及常规有码番号（`jav_censored` 链）。

`chinese` 的依据是**内容性质**，不是宿主对番号前缀的判定：`麻豆傳媒` 栏目下的条目是国产片（实测条目番号为 `cus-` 前缀，如 `CUS-2585`「撩對點 她會主動把腿打開」，详情页 `/{语种}/cus-2585` 可访问）。

注意宿主的**内容类型判定**与**来源声明**是两件事：宿主按番号形态判定条目内容类型（`src/amane/parsing/file_info.py::_identify` 里 `MD` 前缀番号归 `ContentType.CHINESE`），那是给**入库条目**用的；来源侧声明的 `content_types` 是**过滤器** —— `scraping.content_routes` 把某个内容类型路由到本源时，未声明该类型会被拒（`src/amane/plugins/manager.py`）。因此来源要承接国产路由，就得声明 `chinese`，否则该路由配不上本源。

站内另有 `chinese-subtitle`（中文字幕）栏目，那是**有码片配中文字幕**，不是国产片，不单列类型。

## 语种前缀

站内详情页地址是 `/{语种}/{番号}`，检索页是 `/{语种}/search/{番号}`。语种前缀只决定**页面文案语言**，条目数据本身与语种无关（番号、演员、类型、片商在所有语种下取值相同）。

插件声明 `multi_language` trait，宿主按 (来源, 语种) 展开取节点时，`FetchOptions.language` 映射到站内语种前缀（`zh_cn` → `cn`、`zh_tw` → `zh`、`jp` → `ja`、`en` → `en`）；宿主未指定语种时用配置项 `locale`（缺省 `zh`，繁体中文是站点内容最多的语种）。站点支持的语种前缀全集取自页面脚本里的 `supportedLocales`。

## config_model（`MissavConfig`）

| 字段 | 默认 | 范围 | 含义 |
|------|------|------|------|
| `result_limit` | 20 | 1–50 | 单次检索最多读取的结果条目数 |
| `use_search` | true | 布尔 | 是否先走检索页再取详情；关掉后直接拼 `/{语种}/{番号}` |
| `locale` | `zh` | 站点支持的语种名 | 宿主未指定语种时的缺省语种前缀 |

`extra="forbid"`：多余键被拒绝；`locale` 不在站点语种集合内时拒绝。

## 解析字段映射

站内规格表每一行是 `<div class="text-secondary">`，首个 `<span>` 是**本地化标签**（`番號` / `品番` / `Code` 各语种不同），取值在标签之后。字段取值不靠标签名，靠**链接路径段**——路径段不随语种变化，是字段的稳定标识。

| 字段 | 来源 |
|------|------|
| 番号 | `og:title` 的首段（各语种一致，站内大写写法） |
| 片名 | `og:title` 首段之后的部分（随语种变化） |
| 日文原题 | 规格表里唯一**不带链接**且不是番号/发行日的那一行；各语种下该行都是日文原题 |
| 女优 | 规格表链接路径段为 `/actresses/` 的链接文字（性别 female） |
| 男优 | 规格表链接路径段为 `/actors/` 的链接文字（性别 male） |
| 类型 | 规格表链接路径段为 `/genres/` 的链接文字 |
| 片商 | 规格表链接路径段为 `/makers/` 的链接文字 |
| 发行商（标签） | 规格表链接路径段为 `/labels/` 的链接文字 |
| 系列 | 规格表链接路径段为 `/series/` 的链接文字 |
| 导演 | 规格表链接路径段为 `/directors/` 的链接文字 |
| 发行日 | `<time datetime="2021-12-24T11:00:31+08:00">` 的日期部分 |
| 时长 | `og:video:duration`（秒），换算成**分钟**，秒不进位（与宿主 runtime 口径一致） |
| 简介 | `og:description`（随语种变化；站点不并列多语简介，故不声明日文原简介） |
| 封面 | `og:image` |

站内番号**无站名前缀**，形态是纯 `<字母><数字>`（`SSIS-276` / `PONDO-102026_001` / `FC2-PPV-5006733`）；入参大小写差异按站内写法归一。

## 已知限制

- **检索结果里有同番号的兄弟条目**：站内给同一部片挂了多个版本（`ssis-276` / `ssis-276-uncensored-leak` / `ssis-276-english-subtitle`）。命中判定按 slug 的番号部分，兄弟条目取第一个命中。
- **`og:url` 不可用于取详情地址**：详情页的 `og:url` 指向 `/dm83/SSIS-276` 这类**带数字段**的地址，与实际可访问的 `/{语种}/{番号}` 不同。
- **站内没有该条目时下发 404 页**（HTTP 404），判据是页面上的数字标题 `404`——它不随语种变化（旁边的文字随语种变）。据此返 `None`（未命中），不抛异常。
- **详情页缺片名结构时抛 `SourceError`**（分类失败）；详情页番号与入参不一致时返回 `None`，不会把另一部片当命中返回。
- **`use_search=false` 时**，站内没有该条目只能靠 404 页判定，且拿不到同番号的兄弟条目。
- **站点响应可能截断**：实测偶发只返回约一半正文的响应。插件不自行重试（重试归宿主），截断导致片名结构缺失时按分类失败抛 `SourceError`。
- **无码流出版**（`-uncensored-leak`）的详情页 `og:video:release_date` 与规格表发行日不同；插件取规格表的值。
