# 夹具说明（carib.caribbeancom）

## 采集命令

站点直连可达（无需代理）。采集时显式按站点编码解码，再以 UTF-8 入库：

```bash
curl -s --compressed \
  -A 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36' \
  'https://www.caribbeancom.com/search/?q=120916-001' \
  | iconv -f EUC-JP -t UTF-8 > search.html
```

详情页与缺失页同理，地址取自检索结果里的 `/moviepages/<影片 ID>/index.html`。

## 编码

页面 `Content-Type` 与 `<meta charset>` 均声明 **euc-jp**。插件取页时用 `encoding="euc_jp"` 解码；夹具入库前已转成 UTF-8，因此夹具文件本身是 UTF-8，与站点原始字节不同 —— 这是有意的（便于入库与审阅），插件的解码路径由实连验证覆盖。

## 脱敏

| 夹具 | 内容 | 脱敏处理 |
|------|------|----------|
| `search.html` | 检索结果页 | 保留影片 ID、链接与结果结构；广告位与内联统计代码删除 |
| `detail.html` | 详情页（`120916-001`） | 保留片名、演员、标签、系列、时长、发行日与剧照路径；广告位与内联统计代码删除 |
| `missing.html` | 站内无该条目的页面 | 保留「404 NOT FOUND / ページが見つかりません」标记结构 |

页面里的 Google Tag Manager 容器 ID（`GTM-…`）与 Google Analytics 计量 ID（`G-…`）随 noscript 占位一起保留 —— 它们不是凭据，只标识站点的统计容器；除它们之外，页面无磁力链、无网盘链接、无提取码、无播放令牌、无会话 cookie。片名与演员名按原样保留 —— 解析规则依赖它们（`h1[itemprop=name]` 的文本、演员链接的 `itemprop=name`）。剧照与封面只保留站内相对路径形态，图片本身不入库。

## 覆盖的测试

`tests/plugins/test_site_plugins.py` 中 `test_carib_*` 系列：检索命中解析、番号归一与前缀剥除、非法番号返 None、缺失页返 None、结构不可解析抛 `SourceError`、config_model 边界、install 全链。
