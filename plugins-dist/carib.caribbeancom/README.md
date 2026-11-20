# carib.caribbeancom — カリビアンコム 来源插件

## 插件 id

`carib.caribbeancom`（命名空间 `carib`，过 `validate_external_source_id`）。

## descriptor

| 字段 | 值 |
|------|-----|
| `capabilities` | `{film_metadata}` |
| `content_types` | `{uncensored, amateur}` |
| `urls` | `https://www.caribbeancom.com` |

站点地址可由 `scraping.site_config["carib.caribbeancom"].base_url` 覆写；cookie 走同一份 `site_config`，由插件逐请求显式传给 `http_client.get_html`。

## config_model（`CaribConfig`）

| 字段 | 默认 | 范围 | 含义 |
|------|------|------|------|
| `search_variants` | 2 | 1–5 | 检索词尝试次数上限：站内写法在前，入参原样随后，命中即止 |
| `result_limit` | 10 | 1–50 | 单次检索最多读取的结果条目数 |
| `studio` | 无 | 非空字符串 | 片商覆写值；设置后取代站内频道名 |
| `channels` | `("10musume", "mura", "paco")` | 非空 | 兄弟频道的列表页路径段；主站检索未命中时逐个翻它们的列表页。站内路径段与频道名不同（天然むすめ → `10musume`、ムラムラ → `mura`、パコパコママ → `paco`）。配错的路径段拿到 404，检索跳过该频道继续翻下一个 |
| `channel_list_pages` | 3 | 1–20 | 每个兄弟频道翻多少页列表页（每页 31 条，按发布日期倒序） |

`extra="forbid"`：多余键被拒绝。

## 解析字段映射

| 字段 | 来源 |
|------|------|
| 番号 | 站内影片 ID（`120916-001` / `032913_849` / `071426_01`），入参前缀 `caribbeancom-` / `caribbeancom_` 被剥除 |
| 片名 | `h1[itemprop=name]` |
| 演员 | 规格表「出演」行的 `a[itemprop=actor] span[itemprop=name]` |
| 标签 | 规格表「タグ」行的 `a.spec-item` |
| 系列 | 规格表「シリーズ」行的链接文本 |
| 发行日 | 规格表「配信日」行的 `span[itemprop=uploadDate]`（`2026/07/14` 形态，落库前由宿主归一）；主频道详情页没有这一行 |
| 时长 | `span[itemprop=duration]` 的 ISO 8601 时长（站点形态 `T00H17M50S`，无 `P` 前缀），规格表文本 `00:17:50` 为后备；换算成**分钟**，秒不进位（与宿主 runtime 口径一致） |
| 简介 | `p[itemprop=description]` |
| 封面 | 主频道 `/moviepages/<ID>/images/l_l.jpg`；兄弟频道 `<频道站>/assets/sample/<ID>/<文件名>`（频道域名与文件名取自页面脚本的 `site_name` / `image_name`） |
| 剧照 | `a.gallery-item` 的 `href` |

站内影片 ID 恒带分隔符：连字符是主频道写法，下划线是兄弟频道（天然むすめ / ムラムラ / パコパコママ）的真实写法。分隔符与序号段位数都按入参原样保留 —— 序号段位数站内不固定（兄弟频道两位 `101526_01`，主频道三位 `120916-001`），补足位数得到的是不存在的 ID。

## 检索

主站检索 `/search/?q=<ID>` **覆盖不到兄弟频道条目** —— 实测该路径对兄弟频道 ID 返回的全是主频道结果。兄弟频道条目只在各频道的列表页里：`/listpages/<频道>/all<N>.htm`（每页 31 条，按发布日期倒序）。因此检索分两段：主站检索未命中时，逐个翻兄弟频道列表页（`channels` 配置项给出频道名，`channel_list_pages` 给出每个频道翻多少页）。兄弟频道的条目地址与主频道同形态（`/moviepages/<ID>/index.html`）。

## 已知限制

- 站点响应是 **EUC-JP**，取页显式按该编码解码，否则片名与演员名全是乱码。
- 站点无「片商」字段：`studio` 只能由配置覆写。
- **主频道详情页没有任何日期字段**：规格表只有「出演 / 再生時間 / シリーズ / タグ / ユーザー評価」五行，`uploadDate` / `datePublished` 计数为 0，因此主频道条目的 `release` 恒为 `None`。只有兄弟频道的页面带「配信日」行。
- 详情页若缺片名结构，抛 `SourceError`（分类失败）；站内没有该条目时返回 `None`（未命中）。
- 详情页番号与入参不一致时返回 `None`，不会把另一部片当命中返回。
- **兄弟频道检索只覆盖近期条目**：列表页每页 31 条，`channel_list_pages` 默认翻 3 页（约 93 条/频道）；更早的条目需要提高该配置值，否则检索不到。
