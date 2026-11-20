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

兄弟频道的列表页与详情页同理，地址形态：

```bash
curl -s --compressed \
  -A 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36' \
  'https://www.caribbeancom.com/listpages/10musume/all1.htm' \
  | iconv -f EUC-JP -t UTF-8 > sibling-list.html
```

## 编码

页面 `Content-Type` 与 `<meta charset>` 均声明 **euc-jp**。插件取页时用 `encoding="euc_jp"` 解码；夹具入库前已转成 UTF-8，因此夹具文件本身是 UTF-8，与站点原始字节不同 —— 这是有意的（便于入库与审阅），插件的解码路径由实连验证覆盖。

## 脱敏

| 夹具 | 内容 | 脱敏处理 |
|------|------|----------|
| `search.html` | 检索结果页 | 保留影片 ID、链接与结果结构；广告位与内联统计代码删除 |
| `detail.html` | 详情页（`120916-001`，主频道） | 保留片名、演员、标签、系列、时长与剧照路径；广告位与内联统计代码删除 |
| `sibling-list.html` | 兄弟频道列表页（`/listpages/10musume/all1.htm`，天然むすめ） | 保留 31 个条目的影片 ID 与链接结构；广告位、统计代码与 HTML 注释删除 |
| `sibling-list-mura.html` | 兄弟频道列表页（`/listpages/mura/all1.htm`，ムラムラ） | 同上；该频道在缺省 `channels` 里排第二位，用于覆盖「非首个频道也能命中」 |
| `sibling-detail-101526.html` | 详情页（`101526_01`，天然むすめ频道） | 同 `detail.html`，另含「配信日」行与频道域名 / 封面文件名 |
| `sibling-detail.html` | 详情页（`071426_01`，天然むすめ频道） | 同上；该条目在列表页第 4 页，端到端用例改用第 1 页的 `101526_01` |
| `missing.html` | 站内无该条目的页面 | 保留「404 NOT FOUND / ページが見つかりません」标记结构 |

主频道与兄弟频道的详情页结构不同：主频道规格表只有「出演 / 再生時間 / シリーズ / タグ / ユーザー評価」五行，**没有**「配信日」行（`uploadDate` / `datePublished` 计数为 0）；兄弟频道多一行「配信日」，封面也在各自频道站点（页面脚本的 `site_name` / `image_name`）。

页面里的 Google Tag Manager 容器 ID（`GTM-…`）与 Google Analytics 计量 ID（`G-…`）随 noscript 占位一起保留 —— 它们不是凭据，只标识站点的统计容器；除它们之外，页面无磁力链、无网盘链接、无提取码、无播放令牌、无会话 cookie。片名与演员名按原样保留 —— 解析规则依赖它们（`h1[itemprop=name]` 的文本、演员链接的 `itemprop=name`）。剧照与封面只保留站内相对路径形态，图片本身不入库。

## 覆盖的测试

`tests/plugins/test_site_plugins.py` 中 `test_carib_*` 系列：检索命中解析、番号归一与前缀剥除、非法番号返 None、缺失页返 None、结构不可解析抛 `SourceError`、config_model 边界、install 全链。
