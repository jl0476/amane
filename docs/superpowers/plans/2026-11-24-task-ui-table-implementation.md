# 任务页表格化与独立详情页 — 实现计划

设计基线: [`../specs/2026-11-24-task-ui-table-design.md`](../specs/2026-11-24-task-ui-table-design.md)

## 任务分解

依赖顺序: T1 → T2 → T3 → T4 → T5 → T6 → T7。

### T1 列表表格组件

**产物**: `web/src/components/task/task-table.tsx` (新建)

一行一个任务。列: 任务 (标题链接) / 类型 / 状态 / 子任务 (计数徽章) / 耗时 / 创建时间 / 操作。

- 标题是 `<Link to="/tasks/$taskId" params={{ taskId: String(task.id) }}>` —— **只有标题列可点**, 行本身不绑定导航 (其余列点击无意义, 且会与行内菜单抢事件)。
- 子任务计数徽章: 非零才渲染 (done=teal / failed=red / running=blue / queued=gray)。
- 菜单**触发钮** (`Menu.Target` 的 `ActionIcon`) 的 `onClick` 调 `e.stopPropagation()` —— 防御性: 该钮在行内, 冒泡不应触发行上任何处理器. 下拉经 Mantine 默认 portal 渲染到 `body`, 三个菜单项不在行的 DOM 子树内, 无需该调用.
- **各菜单项的可用态按后端的可执行状态集判定** (`lib/task/display.ts` 的 `TASK_ACTION_STATUSES`, 与后端 `api/support/task_batch.py` 的 `_ACTION_STATUSES` 一致): 状态不在集内的动作不亮 —— 亮着而后端静默跳过只会得到计数为 0 的提示。

**依赖**: 无。

### T2 详情页组件

**产物**: `web/src/routes/tasks.$taskId.tsx` (新建)

初始为两栏 (`SimpleGrid cols={{ base: 1, lg: 2 }}`): 左栏影片详情 + 子任务表格 + 刮削明细, 右栏任务日志。

- 子任务表格 `ChildTaskTable`: 每行一个影片, 标题链接到 `/tasks/$taskId` (子任务自己的 id), 附 `link_key` 徽章。
- 子任务经 `useInfiniteQuery` 分页取 (`limit` 200, 后端上限), 表格末尾挂 `InfiniteScrollSentinel` 续取 —— 一次批量刮削的父任务可有数百个子任务, 截断而不提示等于丢数据。
- 刮削明细复用 `TaskResultPanel`; 字段来源用 `FieldSources` 渲染 `result.field_sources`。
- 影片详情经 `result.metadata_id` 取 `GET /api/metadata/{id}`。
- **不做「上一条 / 下一条」** —— 详情页没有列表上下文 (入口不止列表一处), 恒灰按钮比不做更差。

**依赖**: T1 (共用列样式与 i18n 键)。

### T3 列表页改造

**产物**: `web/src/routes/tasks.tsx` (改造)

- 去掉 `TaskTree` / `useResettingState` / `childCountOf`、展开-收起按钮与菜单项、`opened` / `focusId` 状态。
- 改渲染 `TaskTable`。
- 删除随之无用的文件: `components/task/task-tree.tsx`、`components/task/task-tree.module.css`、`components/task/task-detail-panel.tsx`、`lib/task/focus-pane.ts`。
- 清理死 i18n 键: `expandAll` / `collapseAll` / `childrenCount*` / `loadMoreChildren*` / `tree`。

**依赖**: T1。

### T4 路由层级修正

**产物**: `web/src/routes/tasks.tsx` (改为布局层)、`web/src/routes/tasks.index.tsx` (新建, 承载列表)

- `tasks.tsx` 只渲染 `<Outlet />`; 列表移入 `tasks.index.tsx`。
- `tasks.index.tsx` 的路由路径写 `createFileRoute("/tasks/")` (尾斜杠, 与 `meta.index.tsx` 等一致)。
- 重新生成路由树后核对 `routeTree.gen.ts`: `TasksIndexRoute` 与 `TasksTaskIdRoute` 的 `getParentRoute` 均为 `TasksRoute` (兄弟)。

**依赖**: T3。

**注意**: `pnpm build` 的脚本是 `tsc -b && vite build`, 路由树由 vite 插件生成但 `tsc -b` 跑在前面 —— 改了路由文件后第一次构建会拿**旧**的 `routeTree.gen.ts` 报级联类型错。**先单独执行 `pnpm exec vite build` 重新生成路由树, 再执行 `pnpm check`**。

### T5 详情页 tab 改造

**产物**: `web/src/routes/tasks.$taskId.tsx` (改造)

- 两栏改为两个独立 tab: 「详情」与「日志」。
- tab 状态入 URL: 搜索参数 `tab: z.enum(["detail", "logs"]).catch("detail").default("detail")`。
- `keepMounted={false}` —— 不切到日志就不渲染日志区。

**依赖**: T2, T4。

### T6 i18n

**产物**: `web/src/i18n/locales/{zh-CN,en}/tasks.json`

新增 `table` (列头)、`childStatus` (子任务状态)、`detailPage` (详情页) 三组键。两套文件同步新增。

i18n 键是严格类型 —— 新键必须**先**加进两套 locale 文件, 否则 `ts()` 报 `not assignable to type`。加完执行 `pnpm i18n:ci` 确认无漂移。

**依赖**: T1, T2。

### T7 文档与门禁

**产物**: `docs/dev/frontend.md`

- 路由表补 `/tasks` 与 `/tasks/$taskId` 两行。
- 新增「任务页」小节: 表格而非树、独立详情路由、两处日志分开、复用 `task-result-panel.tsx`、兄弟路由与 `<Outlet />` 的约定。

门禁: `pnpm check` 与 `pnpm build` 均须通过。

**依赖**: T4, T5, T6。

## 验证

### 自动化

```
cd web
pnpm exec vite build     # 先重建, 重新生成 routeTree.gen.ts
pnpm check               # oxlint + oxfmt --check + tsc -b --noEmit + i18next-cli extract --ci
```

预期: 零 error; `i18next-cli extract --ci` 输出 `No files were updated`; `oxlint` 的 warning 数与基线相同 (10 个, 均在 `components/media/comment-body.tsx`, 与本功能无关)。

### 实机 (远程浏览器)

部署 `web/dist` 到运行中的实例, 用远程 CDP 验证:

| 场景 | 预期 |
| --- | --- |
| 打开 `/tasks` | 表格, 每行一个任务, 标题为链接 |
| 点击任务标题 | 地址变 `/tasks/{id}`, 渲染详情页 (不是列表) |
| 详情页点子任务 | 地址变 `/tasks/{子任务id}`, 渲染子任务详情页 |
| 详情页切 tab | 地址变 `?tab=logs`, 子任务表格消失、任务日志出现 |
| 深链 `/tasks/87?tab=logs` | 直接进日志 tab |
| `/tasks/87?tab=bogus` | 回落「详情」, 地址改写为 `?tab=detail` |

## 不做的事

- 不新增后端接口。
- 不做阶段化日志时间线 (需要后端加 stage 字段)。
- 不做列显示状态持久化。
