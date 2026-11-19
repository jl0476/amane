# 放弃的来源

本文件记录 P5 站点源补齐中**未实现**的来源与原因. 按本迭代设计规格 §0 决策 7: 域名不可考、站点不可达
(无可用代理出口) 或反爬超出浏览器渲染能力的来源显式放弃, 不硬凑实现.

设计规格是本地文档 (不随仓库入库), 仓库内以本文件为准.

## xiao_huang_shu (xhs)

- **站点**: 小黄书 (`xhsby.xyz` 一族域名)
- **对应 MDC 源**: `xiao_huang_shu` (MDC `cn` 链第 3 位)
- **放弃原因**: 域名全族 SSL 连接失败, 页面结构不可考.
- **实测证据** (2026-11-19, u01 侧):
  - 直连: 全部候选域名 (`www.xhsby.xyz` 及其同族变体) 连接失败, 无 HTTP 响应.
  - 经部署侧代理 `http://192.168.50.68:6789`: 同样连接失败 (SSL 握手不完成), 未取得任何页面正文.
  - 因此既无法确认页面结构, 也无法录制解析所需的夹具.
- **判定依据**: 本迭代设计规格 §0 决策 7 (侦察失败 → 显式放弃记录) 与 §5.1 (T2 中文系分组).
- **影响**: MDC `cn` 链 4 源中, 本迭代补齐 2 个 (Madouqu / Madou); xhs 与 Mmtv (任务 4) 未覆盖.
  `cn` 链仍有 Madouqu → Madou 两个来源可用.

## mmtv (7mmtv)

- **站点**: 7mmtv (`7mmtv.tv` 一族域名)
- **对应 MDC 源**: `mmtv` (MDC `cn` 链第 4 位, `jav_censored` / `jav_uncensored` / `jav_amateur` / `jav_fc2` 四链亦有)
- **放弃原因**: 域名族已不可考 —— 原域名不可达, 其余同名域名已易主为博彩站, 站点内容无从取得.
- **实测证据** (2026-11-19, u01 侧):
  - 直连: `7mmtv.tv` 连接超时 (无 HTTP 响应); 同族其余 17 个变体 (`7mmtv.net` / `.live` / `.pro` /
    `.vip` / `.sbs` / `.so` / `.online` / `.cc` / `.mobi` / `.site` / `.info` / `.la` / `.work` /
    `.cn` / `.io` / `.xyz` / `.me`) 同样不可达.
  - 可达的少数域名 (`.net` / `.pro` / `.vip` / `.live`) 已是博彩站: 页面标题分别为
    `7mmtv - Casino Live Malaysia, Baccarat, 4D` / `7mmtv – Sportsbook, Live Casino & Slot Online Hàng Đầu` /
    `7mmtv - Trải nghiệm giải trí trực tuyến đỉnh cao dành cho người Việt`; `.live` 302 跳到 `ww38.7mmtv.live`.
  - 经部署侧代理 `http://192.168.50.68:6789`: `7mmtv.tv` 仍无响应.
  - 因此无法确认页面结构, 也无法录制解析所需的夹具.
- **判定依据**: 本迭代设计规格 §0 决策 7 (侦察失败 → 显式放弃记录) 与 §5.3 (T4 聚合站分组).
- **影响**: MDC `cn` 链 4 源中, 本迭代补齐 2 个 (Madouqu / Madou); xhs 与 Mmtv 均未覆盖.
  `cn` 链仍有 Madouqu → Madou 两个来源可用. T4 的另一站 (miss_av) 已实现.
