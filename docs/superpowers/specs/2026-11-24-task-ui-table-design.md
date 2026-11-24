# 任务页表格化与独立详情页 — 设计

## 目标

`/tasks` 页面改为表格呈现, 任务详情独立成路由, 任务级日志与单片刮削日志分离。界面参照 MDC-NG 的任务页。

## 需求来源

用户 2026-11-24 的三条指示, 逐条累积:

1. `http://192.168.50.144:8000/tasks` 重新设计, 参考 mdcng 页面; 每个任务详情做成独立跳转; 任务整体日志与每个影片刮削日志分开; 影片刮削日志参考 mdcng。
2. 追加: 不要树了, 非常不直观, 都做成表格。
3. 层级用 A 方案: 父任务单独一行, 子任务在详情页里看 (表格只列链根与裸任务)。
4. 追加: 任务表格 → 子任务表格 (番号、标题等) → 点击进入影片刮削详情 (参考 mdcng, 左边影片详情, 右边刮削明细, 暂时保留日志流)。
5. 追加: 详情页改成两个独立 tab 切换。

## 非目标

- 不做 MDC-NG 的阶段化竖向时间线。MDC-NG 的日志条目带 6 个阶段 (解析番号 100 / 刮削数据 200 / 创建目录 300 / 下载图片 400 / 转移文件 500 / 生成NFO 600 / 完成 1000), Amane 的日志条目没有 stage 字段, 实现它需要改动后端记录结构。用户选择暂时保留普通日志流 (`TaskLogView`, 按级别着色圆点)。
- 不做 MDC-NG 的 16 列表格与列显示状态持久化。Amane 的任务表列由任务类型决定可用字段, 不足以支撑同等的列配置需求。
- 不新增后端接口。现有接口已覆盖全部数据需求。

## 现状与问题

重做前的 `/tasks` (`routes/tasks.tsx`, 854 行) 是树形:

- 父任务 (链根, 一次批量刮削) 下挂子任务 (每个影片), 点击节点在树下方**内联展开** `TaskDetailPanel`。
- 一个面板内混合状态事实、进度、结果摘要、payload/result JSON 与任务日志。

两个具体问题:

1. **树形层级展开不直观** —— 用户明确否决。
2. **日志混在一处** —— 一次批量刮削的 418 个子任务, 每个都有自己的日志, 但界面上只有父任务的日志可见, 子任务日志需逐个展开面板查看。

## 后端数据事实

以下均为部署实例实测, 非文档摘抄。

| 需要 | 接口 / 字段 | 核实结果 |
| --- | --- | --- |
| 任务列表 | `GET /api/tasks` | 支持 status / type 筛选与 6 个排序字段 (type / status / priority / created_at / started_at / finished_at); `roots_only=true` 只返回链根 |
| 某任务的全部子任务 | `GET /api/tasks?root_task_id=N` | 返回整条链 |
| 直接子任务 | `GET /api/tasks/{id}/children` | 返回直接后继, 每项带 `link_key` |
| 任务详情 | `GET /api/tasks/{id}` | `TaskResponse` 带 payload 与 result |
| 任务日志 | `GET /api/tasks/{id}/log` | 返回 `task.log` 尾部, 元素为 `TaskLogEntry{timestamp, level, source, message, context}` |
| 来源级刮削明细 | `ScrapeResult.outcomes` | `list[SiteOutcomeRecord]`: site / outcome / reason / http_status / detail / detail_truncated |
| 字段级来源 | `ScrapeResult.field_sources` | `{"title": "missav.miss_av:zh_cn", ...}` |
| 子任务状态计数 | `TaskChildStatusCounts{queued, running, done, failed}` | `GET /api/tasks` 的 `child_status` 字段 |
| 影片元数据 | `GET /api/metadata/{id}` | `result.metadata_id` 指向它 |

实测样例 (部署实例 task 899 = MIDE-987): `GET /api/tasks/899/log` 的条目 `context` 已带 `number` 与 `site`; `result.outcomes` 为 `site=dmm outcome=failed reason=geo_restricted`、`site=javdb outcome=failed reason=network`、`site=missav outcome=ok`。

**关键推论: 不需要新接口。** 每个任务各有独立日志目录 `logs/tasks/task-{id}/task.log`, 因此"某部影片的刮削日志"就是那个子任务自己的日志 —— 进入它的详情页即是。任务级日志与单片日志的分离, 靠**每个任务一个详情页**自然成立。

## 设计

### 信息架构

```
/tasks                      任务表格 (链根 + 裸任务, 一行一个)
/tasks/$taskId              任务详情页
  ├ tab 详情                 影片详情 + 子任务表格 + 刮削明细
  └ tab 日志                 本任务自己的 task.log
```

**列表页与详情页是兄弟路由, 不是嵌套。** `routes/tasks.tsx` 只作布局层 (渲染 `<Outlet />`), 列表在 `routes/tasks.index.tsx`, 详情在 `routes/tasks.$taskId.tsx`。

理由: TanStack Router 的子路由必须由父路由的 `<Outlet />` 挂载。若列表页直接渲染在 `tasks.tsx` 而详情页是它的子路由, 少了 `<Outlet />` 则子路由不挂载 —— 表现是地址栏已变 (`/tasks/899`) 而页面内容仍是列表。该缺陷在实现中实际发生并修复 (提交 `fa79c23`)。

### 列表页

- **表格**, 一行一个任务, 列: 任务 (标题) / 类型 / 状态 / 子任务 (完成数徽章) / 耗时 / 创建时间 / 操作。
  **不单独列番号**: 后端 `TaskListItem` 没有 `number` 字段, 对 scrape 类任务 `title` 本身就是番号 (实测「MIDE-987」); 完整番号在详情页的影片详情卡片里给 (`metadata.number`)。
- **父任务的子任务不在列表里展开。** 层级展开在表格里不直观; 子任务在详情页看。链根自身的 `child_count` 与 `child_status` 以汇总徽章呈现, 不逐行展开。
- 标题是链接, 指向 `/tasks/$taskId`。
- 操作列是菜单 (重试 / 取消 / 删除), 点击不触发行的导航。
- 状态徽章按状态着色; 子任务计数徽章在计数为零时不渲染。

### 详情页

- **两个独立 tab**: 「详情」与「日志」。一次只显示其一。
- tab 状态存 URL (`?tab=detail|logs`), 缺省「详情」。非法值按 zod 的 `.catch("detail")` 回落并改写地址。
- **「详情」tab**: 影片详情卡片 (番号 / 标题 / 演员 / 发行 / 制作, 经 `result.metadata_id` 取) + 子任务表格 + 刮削明细。
- **子任务表格分页续取**: 一次批量刮削的父任务可有数百个子任务 (实测 task 87 有 418 个), 后端 `/children` 的 `limit` 上限是 200。表格经 `useInfiniteQuery` 取, 末尾挂 `InfiniteScrollSentinel` 续取并显示「已加载 N / 总数」—— **截断而不提示等于丢数据**。
- **「日志」tab**: 本任务自己的 `task.log` (`TaskLogView`)。
- 顶部是返回列表、任务标题、状态徽章、ID / 耗时 / 创建时间。
- **不做「上一条 / 下一条」**。这两个按钮要有意义, 前提是详情页带着列表上下文进来 (从列表的第几项、当时的筛选与排序)。本详情页的入口不止列表一处 (父任务的子任务表格、深链、其它页面的跳转), 列表上下文并非总有 —— 做成恒灰的按钮比不做更差。故列为非目标。
  **代价**: 详情页内没有相邻任务的导航手段 —— 从列表点开第 37 行, 想看第 36 行只能回列表。已知取舍, 后续若要补, 须先给详情页一个可携带的列表上下文 (如来源筛选与排序的搜索参数)。

### 复用与不重写

- 刮削明细复用 `components/task/task-result-panel.tsx` (`TaskResultPanel`), 不另写一份来源级表格。
- 日志复用 `components/log/task-log-view.tsx` (`TaskLogView`), 它已合并历史 (`GET /tasks/{id}/log`) 与实时 (WebSocket store) 两个来源并按记录去重。
- 列表页沿用既有的 `ListToolbar` (分页固定于视口底) 与 `PageSizeSelect`。

### i18n

新增命名空间 `tasks.detailPage` (详情页专用) 与 `tasks.table` (列表表格列头)、`tasks.childStatus` (子任务计数状态)。中英文两套文件同步新增。

### 路由与状态

- `routes/tasks.index.tsx` 路径 `createFileRoute("/tasks/")`, 与 `meta.index.tsx` / `actors.index.tsx` 等既有 index 路由写法一致。
- `routes/tasks.$taskId.tsx` 搜索参数 `tab: z.enum(["detail", "logs"]).catch("detail").default("detail")`。
- 列表页沿用既有搜索参数 `status` / `type` / `page`。

## 契约

| 契约 | 责任方 | 说明 |
| --- | --- | --- |
| 任务级日志 = 本任务的 `task.log` | 后端已有 | `GET /api/tasks/{id}/log` |
| 单片刮削日志 = 该子任务的 `task.log` | 后端已有 | 无新接口 |
| 来源级明细 = `ScrapeResult.outcomes` | 后端已有 | 复用 `TaskResultPanel` |
| 布局层必须渲染 `<Outlet />` | 前端 | 缺它则子路由不挂载 |
| index 路由路径写尾斜杠 | 前端 | `createFileRoute("/tasks/")` |
| tab 非法值必须回落 | 前端 | `.catch("detail")`, 不留空白页 |
| 批量动作的可执行状态集 | 前后端各持一份 | 前端 `lib/task/display.ts` 的 `TASK_ACTION_STATUSES` 与后端 `api/support/task_batch.py` 的 `_ACTION_STATUSES` 一致; 行操作菜单据此决定可用态, 否则点了只得到 `affected=0` 的提示 |

## 验证要求

- `pnpm check` (oxlint + oxfmt --check + `tsc -b --noEmit` + `i18next-cli extract --ci`) 零 error, i18n 无漂移。
- `pnpm build` 成功。
- 实机 (远程浏览器) 验证: 列表 → 任务详情 → 子任务详情的三级跳转; 两个 tab 切换; 深链 `?tab=logs`; 非法 `?tab=bogus` 回落; 详情页日志渲染。

## 风险

| 风险 | 缓解 |
| --- | --- |
| 路由层级错误导致点击不跳转 | 布局层用 `<Outlet />`; 实机验证三级跳转 |
| 索引路由路径写法不一致导致生成路由树异常 | 沿用既有 index 路由写法; 构建后核对 `routeTree.gen.ts` 的父子关系 |
| tab 非法值使界面空白 | zod `.catch()` 回落; 实机验证 `?tab=bogus` |
| 子任务表格列头与段落标题重复 | 列头另用独立 i18n 键 |
| 子任务超 200 条被静默截断 | 无限分页 + `InfiniteScrollSentinel` 显示已加载数与总数 |
