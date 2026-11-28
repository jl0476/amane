import { ActionIcon, Badge, Group, Menu, Table, Text, Tooltip } from "@mantine/core";
import { IconDots, IconPlayerStop, IconRefresh, IconTrash } from "@tabler/icons-react";
import { useTranslation } from "react-i18next";
import { Link } from "@tanstack/react-router";
import type { TaskListItem } from "@/client/types.gen";
import { formatDuration } from "@/lib/format-duration";
import {
  childCountOf,
  childStatusOf,
  statusColor,
  TASK_ICONS,
  taskActionEnabled,
} from "@/lib/task/display";
import type { TaskProgress } from "@/stores/progress";

export interface TaskTableActions {
  onCancel: (taskId: number) => void;
  onRetry: (taskId: number) => void;
  onDelete: (taskId: number) => void;
  pending: boolean;
}

interface TaskTableProps {
  tasks: readonly TaskListItem[];
  progressByTask: Readonly<Record<number, TaskProgress | undefined>>;
  actions: TaskTableActions;
}

/** 子任务状态计数徽章: 只显示非零项. */
function ChildStatusCell({ task }: { task: TaskListItem }) {
  const { t } = useTranslation("tasks");
  const count = childCountOf(task);
  if (count === 0)
    return (
      <Text size="xs" c="dimmed">
        -
      </Text>
    );
  const s = childStatusOf(task);
  const items = [
    { label: t("childStatus.done"), value: s.done, color: "teal" },
    { label: t("childStatus.failed"), value: s.failed, color: "red" },
    { label: t("childStatus.running"), value: s.running, color: "blue" },
    { label: t("childStatus.queued"), value: s.queued, color: "gray" },
  ].filter((item) => item.value > 0);
  return (
    <Group gap={4} wrap="nowrap">
      {items.map((item) => (
        <Badge key={item.label} size="xs" variant="light" color={item.color}>
          {item.value}
        </Badge>
      ))}
    </Group>
  );
}

/** 状态徽章: 失败时把原因挂在 title 上 (徽章本身只留状态). */
function StatusCell({ task }: { task: TaskListItem }) {
  const { t } = useTranslation("tasks");
  return (
    <Badge
      size="sm"
      variant="light"
      color={statusColor(task.status)}
      title={task.error ?? undefined}
    >
      {t(`status.${task.status}`)}
    </Badge>
  );
}

function TaskRowActions({ task, actions }: { task: TaskListItem; actions: TaskTableActions }) {
  const { t } = useTranslation(["tasks", "common"]);
  return (
    <Menu position="bottom-end" width={160} shadow="md">
      <Menu.Target>
        <ActionIcon
          variant="subtle"
          color="gray"
          size="sm"
          aria-label={t("table.more")}
          onClick={(e) => e.stopPropagation()}
        >
          <IconDots size={16} />
        </ActionIcon>
      </Menu.Target>
      <Menu.Dropdown>
        <Menu.Item
          leftSection={<IconRefresh size={14} />}
          disabled={!taskActionEnabled("retry", task.status) || actions.pending}
          onClick={() => actions.onRetry(task.id)}
        >
          {t("common:actions.retry")}
        </Menu.Item>
        <Menu.Item
          color="orange"
          leftSection={<IconPlayerStop size={14} />}
          disabled={!taskActionEnabled("cancel", task.status) || actions.pending}
          onClick={() => actions.onCancel(task.id)}
        >
          {t("actions.cancelTask")}
        </Menu.Item>
        <Menu.Item
          color="red"
          leftSection={<IconTrash size={14} />}
          disabled={!taskActionEnabled("delete", task.status) || actions.pending}
          onClick={() => actions.onDelete(task.id)}
        >
          {t("common:actions.delete")}
        </Menu.Item>
      </Menu.Dropdown>
    </Menu>
  );
}

/**
 * 任务列表 (表格).
 *
 * 每行是一个任务; **标题列**是链接, 点进该任务的详情页 (`/tasks/$taskId`).
 * 行本身不可点 —— 其余列是状态与计数, 点击无意义, 整行可点会与行内菜单抢事件.
 *
 * 父任务 (一次批量刮削) 的子任务不在这里展开 —— 它们在详情页里以表格列出,
 * 各自也能点进自己的详情页.
 */
export function TaskTable({ tasks, progressByTask, actions }: TaskTableProps) {
  const { t } = useTranslation("tasks");
  return (
    <Table.ScrollContainer minWidth={760}>
      <Table verticalSpacing="xs" highlightOnHover>
        <Table.Thead>
          <Table.Tr>
            <Table.Th w={260}>{t("table.task")}</Table.Th>
            <Table.Th w={120}>{t("table.type")}</Table.Th>
            <Table.Th w={100}>{t("table.status")}</Table.Th>
            <Table.Th w={130}>{t("table.children")}</Table.Th>
            <Table.Th w={90}>{t("table.duration")}</Table.Th>
            <Table.Th w={170}>{t("table.createdAt")}</Table.Th>
            <Table.Th w={50} />
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {tasks.map((task) => {
            const TypeIcon = TASK_ICONS[task.type];
            const duration = formatDuration(task.started_at, task.finished_at);
            const progress = progressByTask[task.id];
            return (
              <Table.Tr key={task.id}>
                <Table.Td>
                  <Group gap={6} wrap="nowrap" style={{ minWidth: 0 }}>
                    <TypeIcon size={15} style={{ flexShrink: 0 }} />
                    <Link
                      to="/tasks/$taskId"
                      params={{ taskId: String(task.id) }}
                      style={{ minWidth: 0, textDecoration: "none", color: "inherit" }}
                    >
                      <Text size="sm" fw={500} truncate>
                        {task.title ?? `#${task.id}`}
                      </Text>
                    </Link>
                    {task.status === "running" && progress && progress.total > 0 ? (
                      <Tooltip label={`${progress.current} / ${progress.total}`}>
                        <Text size="xs" c="dimmed">
                          {progress.current}/{progress.total}
                        </Text>
                      </Tooltip>
                    ) : null}
                  </Group>
                </Table.Td>
                <Table.Td>
                  <Text size="xs" c="dimmed">
                    {t(`filters.${task.type}`)}
                  </Text>
                </Table.Td>
                <Table.Td>
                  <StatusCell task={task} />
                </Table.Td>
                <Table.Td>
                  <ChildStatusCell task={task} />
                </Table.Td>
                <Table.Td>
                  <Text size="xs" c="dimmed">
                    {duration ?? "-"}
                  </Text>
                </Table.Td>
                <Table.Td>
                  <Text size="xs" c="dimmed">
                    {task.created_at ? new Date(task.created_at).toLocaleString() : "-"}
                  </Text>
                </Table.Td>
                <Table.Td>
                  <TaskRowActions task={task} actions={actions} />
                </Table.Td>
              </Table.Tr>
            );
          })}
        </Table.Tbody>
      </Table>
    </Table.ScrollContainer>
  );
}
