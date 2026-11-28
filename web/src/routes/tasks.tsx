import { createFileRoute, Outlet } from "@tanstack/react-router";

/**
 * `/tasks` 的布局层.
 *
 * 列表在 `tasks.index.tsx`, 任务详情在 `tasks.$taskId.tsx` —— 两者是**兄弟**路由, 不嵌套.
 * 文件名带点号即层级 (`tasks.index` 是 `/tasks` 的 index 路由, `tasks.$taskId` 是 `/tasks/$taskId`),
 * 两者都挂在 `/tasks` 这层布局下, 故此处只需一个 ``<Outlet />``.
 */
export const Route = createFileRoute("/tasks")({
  component: () => <Outlet />,
});
