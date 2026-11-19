# madouqu.com 夹具

录制时间: 2026-11-19 (经部署侧代理 `http://192.168.50.68:6789` 采集, 直连不可达).

采集命令 (每页一条, `-L` 跟随跳转):

```bash
curl -s -x http://192.168.50.68:6789 -A "Mozilla/5.0" "https://madouqu.com/?s=MD-0362" -o search.html
curl -s -x http://192.168.50.68:6789 -A "Mozilla/5.0" "https://madouqu.com/video/md-0362/" -o detail.html
curl -s -x http://192.168.50.68:6789 -A "Mozilla/5.0" "https://madouqu.com/video/md-9999/" -o missing.html
```

## 脱敏

- 磁力链接的 infohash 换成占位 hash.
- 第三方广告位与统计脚本整块删除.
- 页面标题与条目标题里的中文片名保留 —— 解析规则 (正文首行的番号 / 片名 / 出演者) 依赖它们.
- 演员名保留 —— 解析的最小字段集含演员.
- 封面地址保留 —— 解析只取地址形态, 不下载.
- 站方公告与发布页链接删除.

| 文件 | 页面 | 解析用途 |
| --- | --- | --- |
| `search.html` | `?s=MD-0362` 搜索结果页 | 搜索命中判定 (结果条目里的详情链接) |
| `detail.html` | MD-0362 详情页 | 番号 / 片名 / 演员 / 分类 / 发行日 / 封面 |
| `missing.html` | 站内 404 页 | 未命中语义 (详情页没有该条目 → None) |
