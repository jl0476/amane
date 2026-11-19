# 夹具说明（missav.miss_av）

## 采集命令

站点直连可达（无需代理）。采集时带浏览器 UA，以 UTF-8 入库：

```bash
curl -s --compressed \
  -A 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36' \
  'https://missav.fans/zh/SSIS-276' > detail.html

curl -s --compressed \
  -A 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36' \
  'https://missav.fans/zh/search/SSIS-276' > search.html
```

缺失页与无结果页同理，地址取自探测记录：

```bash
# 站内没有该条目的详情页 (HTTP 404)
curl -s --compressed -A '...' 'https://missav.fans/zh/ABC-999' > missing.html

# 检索无结果的页面 (HTTP 200, 结果区为空)
curl -s --compressed -A '...' 'https://missav.fans/zh/search/ABC-999' > no_result.html
```

`missav.media` 是同源镜像，页面结构一致；本次只录 `missav.fans` 一侧。

## 编码

页面 `Content-Type` 与 `<meta charset>` 均声明 **utf-8**，插件取页时用默认编码解码；夹具入库前已是 UTF-8。

## 脱敏

| 夹具 | 内容 | 脱敏处理 |
|------|------|----------|
| `detail.html` | 详情页（`SSIS-276`，繁体中文） | 保留 `<head>` 的 meta 区（`og:*`）与条目正文区（`<h1>` 与规格表）；删除磁力下载 tab、外链下载条目、广告位、内联统计代码、页眉页脚 |
| `search.html` | 检索结果页 | 保留 `<head>` 与结果网格（`a[alt]` / `.thumbnail`）；删除页脚 |
| `missing.html` | 站内无该条目的 404 页 | 保留 `<head>` 与 `404` 数字标题及其容器；删除页脚 |
| `no_result.html` | 检索无结果的页面 | 保留 `<head>` 与结果区（空）；删除页脚 |

删除的敏感项：**磁力链**（`magnet:?xt=urn:btih:…`，含 infohash 与提取码）、**网盘外链**（`rapidgator.net` / `keepshare.org` 的条目地址与令牌）、**广告位与统计代码**（`<script>` 内联脚本、`ts_ad_*` / `container-*` 广告容器、`Trafficstars` 计量 meta、`cdn.tsyndicate.com` 样式）。

保留的项：番号、标题、演员、类型、片商、系列、导演、标签、发行日、时长、简介、封面与剧照的**站内相对路径与 CDN URL 形态**。图片本身不入库 —— 只保留 `https://fourhoi.mrstcdn.store/ssis-276/cover-n.jpg` 这类地址字符串。

女优名保留站内的别名写法（`乙白沙也加 (乙白さやか)`）—— 解析规则依赖该写法，落库时由宿主拆成规范名 + 别名。

夹具行尾统一 LF。

## 覆盖的测试

`tests/plugins/test_site_plugins.py` 中 `test_missav_*` 系列：检索命中解析（含番号 / 片名 / 日文原题 / 演员 / 类型 / 片商 / 发行商 / 导演 / 发行日 / 时长 / 封面）、config_model 边界、检索未命中返 `None`、详情页 404 返 `None`、结构不可解析抛 `SourceError`、install 全链。
