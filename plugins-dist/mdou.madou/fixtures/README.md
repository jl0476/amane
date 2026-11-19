# madou.club 夹具

录制时间: 2026-11-19 (经部署侧代理 `http://192.168.50.68:6789` 采集, 直连不可达).

采集命令 (每页一条, `-L` 跟随跳转):

```bash
curl -s -x http://192.168.50.68:6789 -A "Mozilla/5.0" "https://madou.club/?s=MD0362" -o search.html
curl -s -x http://192.168.50.68:6789 -A "Mozilla/5.0" "<搜索结果里的详情页 href 原样>" -o detail.html
curl -s -x http://192.168.50.68:6789 -A "Mozilla/5.0" "<详情页 iframe 的 dash 地址>" -o dash.html
curl -s -x http://192.168.50.68:6789 -A "Mozilla/5.0" "https://madou.club/md9999-notfound.html" -o missing.html
```

## 脱敏

- 磁力链接的 infohash 换成占位 hash.
- 播放 token 与分享 ID 换成占位串.
- 第三方广告位与统计脚本整块删除.
- 页面标题与条目标题里的中文片名保留 —— 解析规则 (标题以番号开头、演员名从 dash 标题末尾取)
  依赖它们; 演员名与题材标签同样保留, 演员判定依赖两者的区别.
- 封面地址保留 —— 解析只取地址形态, 不下载.
- 站方公告与发布页链接删除.

| 文件 | 页面 | 解析用途 |
| --- | --- | --- |
| `search.html` | `?s=MD0362` 搜索结果页 | 搜索命中判定 (结果条目里的详情链接) |
| `detail.html` | MD0362 详情页 | 番号 / 片名 / 标签 / 封面 / dash 地址 |
| `dash.html` | 详情页 iframe 指向的播放页 | 演员名 (标题末尾连续的一段标签词) |
| `missing.html` | 站内 404 页 | 未命中语义 (详情页没有该条目 → None) |
