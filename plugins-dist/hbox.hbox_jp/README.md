# hbox.hbox_jp — HBOX.JP 来源插件

## 插件 id

`hbox.hbox_jp`（命名空间 `hbox`，过 `validate_external_source_id`）。

## descriptor

| 字段 | 值 |
|------|-----|
| `capabilities` | `{film_metadata}` |
| `content_types` | `{censored, amateur}` |
| `urls` | `https://hbox.jp` |
| `traits` | `{multi_language}` |

站点地址可由 `scraping.site_config["hbox.hbox_jp"].base_url` 覆写；cookie 走同一份 `site_config`，由插件逐请求显式传给 `http_client.get_html`。

`content_types` 的依据是站内栏目：`/category/movie/av`（有码 AV）、`/category/movie/shirouto`（素人＆配信動画）、`/category/movie/gravure`（グラビア・着エロ）、`/category/woman/ladies_av`（女性向け AV）。这些栏目下的条目带厂商自有品番（如 `SDMU-321` / `MXGS-155` / `EQ-285`），属有码与素人链；站内另有漫画 / 动画 / 同人 / 应用等栏目，不带视频品番，本插件不覆盖。

## 年龄确认门

站点根路径与检索页在缺放行标记时 **302** 跳到 `/age_check?redirect=<原路径>`。跳转目标是一个 Next.js 应用壳（正文只有 spinner），年龄确认由前端脚本完成：

- 页面脚本读取 cookie **`age_check_ok`**；该 cookie **存在且非空即放行**并跳回原路径（站点不校验取值），为空或缺失才停在确认页。
- 该 cookie 是**站点自己的放行标记**，不涉及账号凭据 —— 插件每个请求都带上它。

实测（2026-11-19 直连）：

```bash
curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' 'https://hbox.jp/'
# 302 https://hbox.jp/age_check?redirect=%2F

curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' -H 'Cookie: age_check_ok=true' 'https://hbox.jp/'
# 200 https://hbox.jp/
```

插件把该标记与用户自带的 cookie 合并后逐请求显式传参（用户 cookie 优先，标记不覆盖它）。配置项 `age_gate_cookie` 可关掉该行为 —— 关掉后站点会 302 到确认页，拿到的正文不是条目页，留给需要手工处理该门的部署环境。

## config_model（`HboxConfig`）

| 字段 | 默认 | 范围 | 含义 |
|------|------|------|------|
| `result_limit` | 20 | 1–50 | 单次检索最多读取的结果条目数 |
| `age_gate_cookie` | true | 布尔 | 是否带上年龄确认门的放行 cookie |
| `use_search` | false | 布尔 | 是否先走检索页再取详情。**缺省关闭**：站点的 `robots.txt` 声明 `Disallow: /search_result/`，而检索走的正是该路径，启用需部署侧明确 opt-in。 |

`extra="forbid"`：多余键被拒绝；`result_limit` 越界被拒绝。布尔项按宿主既有口径（pydantic 默认宽松转换）处理。

`use_search=false` 时入参得是**站内影片 ID**（纯数字），插件直取 `/contents/<影片 ID>` —— 该地址与栏目无关，一次请求拿到条目，不受「品番是否出现在可检索文本里」的限制。给部署侧已知「番号 → 影片 ID」映射的场景用。

## User-Agent

宿主请求栈的浏览器指纹 UA **全是 macOS**（`Macintosh; Intel Mac OS X 10_15_7`），而站内对 macOS UA **一律 302 到 `/home/` 空壳页**（正文只有 spinner，没有条目数据）。不覆写 UA 时，检索页、详情页、`/contents/` 三条路径全部取不到内容。

插件因此逐请求显式给出 User-Agent：站点配置里的 `scraping.site_config["hbox.hbox_jp"].user_agent` 优先，未配置时用缺省值（Windows UA）。宿主侧 `SiteConfig.user_agent` 是按 host 键控的覆写通道（与 `proxy` 同层），调用方显式给的请求头优先于站点级覆写。

## 解析字段映射

站内条目按**影片 ID**（cid）组织，详情页地址是 `/category/<大类>/<子类>/=/cid/<影片 ID>`。条目数据来自详情页内嵌的 GTM 数据块（`gtmSetItemList(item_list_name, 0, {...})`）—— 该结构比 CSS 选择器稳（页面的可见规格表会缺行：没有演员的条目就没有「女優」行），故以它为主。

| 字段 | 来源 |
|------|------|
| 番号 | 数据块的 `product_number`（站内品番），另存 `external_id`；`MediaMetadata.number` 报入参写法 |
| 片名 | 数据块的 `title` |
| 简介 | 数据块的 `description` |
| 女优 | 数据块 `casts` 里的 `cast_name`（性别 female） |
| 标签 | 数据块 `tags` 里的 `tag_name` |
| 导演 | 数据块 `directors` 里的 `director_name` |
| 系列 | 数据块的 `series_name` |
| 片商 | 数据块的 `label_name`（站内「メーカー」行） |
| 发行方 | 数据块的 `maker_name`（数据块里的「メーカー」是发行方，站内页面的「メーカー」行是片商，两者含义不同） |
| 发行日 | 数据块的 `release_date`（`2023-10-03`） |
| 时长 | 数据块的 `screen_time`（秒），换算成**分钟**，秒不进位（与宿主 runtime 口径一致） |
| 封面 | 数据块的 `cover_url_root` + `cover_file` |
| 剧照 | 数据块 `galleries` 里的 `image_url_root` + `image_file` |

### 番号归一

站内品番是**厂商自有品番**，写法不统一：

| 形态 | 例子 |
|------|------|
| 字母段 + 连字符 + 数字段 | `SDMU-321` / `TENN-005` / `EQ-285` |
| 字母段 + 数字段（无分隔符） | `MXGS070` / `evis00489` / `SAK8456` |
| 分卷尾段 | `SDMM-132-01` |
| DMM 风格（带服务号前缀） | `h_910vrtm00141`（剥掉 `h_` 与服务号后是 `VRTM-00141`） |
| 纯数字前缀 | `13gvg00816` / `dlpn00007` |

折叠比较只取**字母段 + 数字段**（字母段大写、数字段去前导零）：分隔符、字母段大小写、数字段前导零都不参与比较 —— 站内同一部的写法差异只在这几处。分卷尾段单独参与比较：两侧都写了尾段且不同则不是同一部。

**检索词用入参原样写法**：站内检索匹配的是标题与简介正文，折叠写法（`EVIS489`）在标题里不存在，折了反而检索不到。命中判定以详情页读回的 `product_number` 为准。

## 已知限制

- **站内的品番不是通用 JAV 番号**：hbox 收的是厂商自有品番（`SDMU-321` / `MXGS-155`），与 `ABF-123` 这类通用番号没有一一对应关系。插件按入参与站内品番折叠比较，通用番号的条目多半检索不到。
- **站内检索索引标题与简介正文，不索引数据块里的 `product_number` 字段**：同一条目数据块写作 `evis00489`、标题写作 `EVIS-489`，用后者命中 1 条、用前者命中 0 条。检索**确实按词过滤**（`SDMU-321` 命中 1 条 / `SDMU` 2 条 / `321` 28 条 / 无此词 0 条），但能否按番号命中取决于**该番号是否出现在标题文本里**：标题带番号的条目用标题写法 100% 命中，番号只在数据块字段里的条目检索不到。
- **多数条目的品番不在可检索文本里**：对 AV 分类首屏逐条全量抽查（2026-11-19 采集，条目数随站内更新变动），标题与简介里出现品番的为 **0 条**；已验证的命中样例（`SDMU-321` / `EVIS-489` / `SDMM-132-01`）恰好都是标题带番号的条目。这是站点形态决定的（站内把品番放在数据块字段里，标题只偶尔带），不是插件可以补的。
- **因此本插件的实际用途受限**：它能可靠解析站内条目，但「由番号定位条目」这一步除标题带番号者外均不成立。若要在 hbox 上按番号可用，需要部署侧另外提供「番号 → 影片 ID」映射（配合 `use_search=false` 直取 `/contents/<影片 ID>`），或由人工按标题检索。
- 站内没有该条目时下发 404 页（`<title>` 含 `404 Not Found`），据此返 `None`（未命中），不抛异常。
- 详情页缺条目数据结构时抛 `SourceError`（分类失败）；详情页的站内品番与入参不一致时返回 `None`，不会把另一部片当命中返回。
- 演员栏只有名字，没有性别字段 —— 一律按女优（female）记。
- 站点的可见规格表会缺行（无演员的条目没有「女優」行）；插件不依赖它。
- 站内没有 JSON-LD / microdata 结构可用；GTM 数据块是唯一完整的字段来源。
- `robots.txt` 禁止 `/search_result/` 路径。该路径是站内自带的公开检索入口，但被 robots 声明为禁止抓取 —— 因此 `use_search` **缺省关闭**，启用需部署侧明确 opt-in。
