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

- 页面脚本读取 cookie **`age_check_ok`**；值为 `"true"` 才放行并跳回原路径，否则停在确认页。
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
| `use_search` | true | 布尔 | 是否先走检索页再取详情 |

`extra="forbid"`：多余键被拒绝；`result_limit` 越界被拒绝。布尔项按宿主既有口径（pydantic 默认宽松转换）处理。

`use_search=false` 时入参得是**站内影片 ID**（纯数字），插件直取 `/contents/<影片 ID>` —— 该地址与栏目无关，一次请求拿到条目，不受「品番是否出现在可检索文本里」的限制。给部署侧已知「番号 → 影片 ID」映射的场景用。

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
- **站内检索不索引 `product_number` 字段**：检索走的是标题与简介正文的全文索引，品番本身只是详情页数据块里的一个字段。实测（SOD / MAXING / FIRST STAR / SODVR 四个片商各 57 条 + AV 分类随机 400 条）：以 `product_number` 原样检索，命中 **0 条**；以品番出现在标题里的写法检索，命中 **100%**。差别在于**品番是否出现在可检索文本里**。
- **多数条目的品番不在可检索文本里**：AV 分类全量扫描 400 页共 20000 条，标题里带「字母段-数字段」形态的只有 **32 条（0.16%）**；随机抽样 199 条里，品番出现在可见标题或简介里的为 **0 条**。也就是说插件的检索路径对绝大多数条目无效 —— 这是站点形态决定的（站内把品番放在数据块字段里，标题只偶尔带），不是插件可以补的。
- **因此本插件的实际用途受限**：它能可靠解析站内条目，但「由番号定位条目」这一步对大多数条目不成立。若要在 hbox 上真正可用，需要部署侧另外提供「番号 → 影片 ID」映射（配合 `use_search=false` 直取 `/contents/<影片 ID>`），或由人工按标题检索。
- 站内没有该条目时下发 404 页（`<title>` 含 `404 Not Found`），据此返 `None`（未命中），不抛异常。
- 详情页缺条目数据结构时抛 `SourceError`（分类失败）；详情页的站内品番与入参不一致时返回 `None`，不会把另一部片当命中返回。
- 演员栏只有名字，没有性别字段 —— 一律按女优（female）记。
- 站点的可见规格表会缺行（无演员的条目没有「女優」行）；插件不依赖它。
- 站内没有 JSON-LD / microdata 结构可用；GTM 数据块是唯一完整的字段来源。
- `robots.txt` 禁止 `/search_result/` 路径。插件的检索是站内自带的公开检索入口，但该路径被 robots 声明为禁止抓取 —— 部署侧若要遵守 robots，应把 `use_search` 关掉并另行提供「番号 → 影片 ID」映射。
