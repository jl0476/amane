# 夹具说明（hbox.hbox_jp）

## 采集命令

站点直连可达（无需代理）。年龄确认门要求带上放行 cookie `age_check_ok=true`（见插件 README 的「年龄确认门」一节）。页面是 UTF-8，入库前已转成 UTF-8：

```bash
# 检索页 (条目 EVIS-489)
curl -sS --compressed \
  -H 'Cookie: age_check_ok=true' \
  'https://hbox.jp/search_result/1/?q_array%5B%5D=EVIS-489' > search.html

# 详情页 (影片 ID 694195)
curl -sS --compressed \
  -H 'Cookie: age_check_ok=true' \
  'https://hbox.jp/category/movie/av/=/cid/694195' > detail.html

# 同一影片的「与栏目无关」详情页 (关掉检索后直取用)
curl -sS --compressed \
  -H 'Cookie: age_check_ok=true' \
  'https://hbox.jp/contents/694195' > contents.html

# 检索无结果的页面 (命中数 0)
curl -sS --compressed \
  -H 'Cookie: age_check_ok=true' \
  'https://hbox.jp/search_result/1/?q_array%5B%5D=ZZZZ-999' > no_result.html

# 站内没有该条目的 404 页
curl -sS --compressed \
  -H 'Cookie: age_check_ok=true' \
  'https://hbox.jp/category/movie/av/=/cid/999999999' > missing.html
```

采集日期：2026-11-19。

## 编码

页面 `Content-Type` 与 `<meta charset>` 均声明 **utf-8**，插件取页时用默认编码解码；夹具入库前已是 UTF-8。

## 脱敏

| 夹具 | 内容 | 脱敏处理 |
|------|------|----------|
| `detail.html` | 详情页（`EVIS-489`，影片 ID 694195） | 保留 `<head>` 的 meta 区、面包屑、`section.detailsMain` 的片名与规格表、样片图区，以及解析所需的 GTM 条目数据块；删除页眉（`#header`：logo / 导航 / 检索框）、右侧栏（`#rightarea`：登录 / 排行榜 / 评价列表）、页脚、广告位、统计与追踪代码、内联脚本 |
| `contents.html` | 同一影片的「与栏目无关」详情页（`/contents/694195`） | 同 `detail.html`（两条路径下发的是同一条目） |
| `search.html` | 检索结果页（命中 1 条） | 保留 `<head>`、检索条件区与结果区（`a[href*="/cid/"]`）；删除页眉、右侧栏、页脚、广告位、统计与追踪脚本 |
| `no_result.html` | 检索无结果的页面（命中数 0） | 保留 `<head>`、结果区（`resultbox` 为空）与命中数计数；删除页眉、右侧栏、页脚、广告位、统计与追踪脚本 |
| `missing.html` | 站内无该条目的 404 页 | 保留 `<head>` 与标题里的 `404 Not Found`（及正文里的同一标记）；删除页眉、右侧栏、页脚、广告位、统计与追踪脚本 |

删除的敏感项：**广告与联盟推广位**（`aff/banner_ctrl/click_redirect.php`、`aff/img/pac/*`、`apk/pickup/*`）、**统计与追踪代码**（Google Tag Manager / Optimize 片段、`dataLayer`、Sentry trace 数据）、**登录与会员信息区**（`#htop` 的登录框与用户菜单、页脚的登录/注册入口）、**右侧排行与评价区**（`#rightarea` 的「人気作品ランキング」「人気女優ランキング」「最新のレビュー」）。

保留的项：番号（`product_number`）、片名、简介、演员、标签、导演、系列、片商与发行方、发行日、时长、封面与剧照的**站内相对路径与站内绝对 URL 形态**。图片本身不入库 —— 只保留 `https://hbox.jp/image3/content/694195/cover.jpg` 这类地址字符串。

GTM 条目数据块保留原样：它是解析所需的字段来源（含 `product_number` / `title` / `description` / `casts` / `tags` / `directors` / `label_name` / `maker_name` / `series_name` / `release_date` / `screen_time` / `cover_*` / `galleries`）。该数据块里同时带站内的价格与库存字段（`price` / `hd_price` / `filesize` 等），解析不读它们，但为保持数据块完整未作删改。

夹具行尾统一 LF。

## 覆盖的测试

`tests/plugins/test_site_plugins.py` 中 `test_hbox_jp_*` 系列：检索命中解析（含番号 / 站内品番 / 片名 / 演员 / 标签 / 片商 / 发行方 / 系列 / 发行日 / 时长 / 封面 / 剧照）、config_model 边界、年龄确认门的放行 cookie（含与用户 cookie 合并）、descriptor 的 content_types、检索未命中返 `None`、详情页 404 返 `None`、详情页番号不一致返 `None`、结构不可解析抛 `SourceError`、番号折叠比较、按影片 ID 直取详情页、install 全链。
