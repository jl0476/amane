import {
  ActionIcon,
  Badge,
  Box,
  Button,
  Code,
  Collapse,
  Drawer,
  Group,
  Menu,
  Paper,
  ScrollArea,
  SimpleGrid,
  Stack,
  Text,
  Textarea,
  Title,
} from "@mantine/core";
import { notifications } from "@mantine/notifications";
import {
  IconDots,
  IconFilter,
  IconListDetails,
  IconPlayerPause,
  IconPlayerPlay,
  IconPlayerStop,
  IconPlus,
  IconRefresh,
  IconTrash,
} from "@tabler/icons-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createFileRoute, stripSearchParams } from "@tanstack/react-router";
import { Liquid } from "liquidjs";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { z } from "zod";
import {
  batchTasksMutation,
  getTaskWorkerOptions,
  getTaskWorkerQueryKey,
  listTasksOptions,
  pauseTaskWorkerMutation,
  resumeTaskWorkerMutation,
} from "@/client/@tanstack/react-query.gen";
import { batchSubmitTasks } from "@/client/sdk.gen";
import type { TaskBatchAction, TaskStatus, TaskType } from "@/client/types.gen";
import { HintedActionIcon } from "@/components/common/hinted-action-icon";
import { ListToolbar } from "@/components/common/list-toolbar";
import { PageSizeSelect } from "@/components/common/page-size-select";
import { APP_SHELL_MAIN_HEIGHT } from "@/components/layout/app-shell-metrics";
import { TaskSubmitModal } from "@/components/task/task-submit-modal";
import { TaskTable } from "@/components/task/task-table";
import { useNarrowViewport } from "@/hooks/use-narrow-viewport";
import { extractErrorMessage } from "@/lib/api-error";
import { confirm } from "@/lib/confirm";
import { invalidateTaskQueries } from "@/lib/connection";
import { TASK_STATUSES, TASK_TYPES } from "@/lib/exhaustive-maps";
import { TASK_ACTION_STATUSES } from "@/lib/task/display";
import { useProgressStore } from "@/stores/progress";
import { useUIStore } from "@/stores/ui";

/**
 * LiquidJS 批量刮削模板引擎, 用于将模板渲染为一组番号预览. 语法: https://liquidjs.com/
 * 例: {% for i in (1..50) %}\nMIDV-{{ i | plus: 100 }}\n{% endfor %}
 */
const engine = new Liquid();

/** 与 `POST /tasks/batch/submit` 的 `submissions` 上限一致; 超出后端直接 422. */
const MAX_BATCH_SUBMIT = 1000;

const tasksSearchSchema = z.object({
  status: z.array(z.enum(TASK_STATUSES)).optional(),
  type: z.array(z.enum(TASK_TYPES)).optional(),
  page: z.coerce.number().int().min(1).catch(1).default(1),
});

export const Route = createFileRoute("/tasks/")({
  validateSearch: tasksSearchSchema,
  search: { middlewares: [stripSearchParams({ page: 1 })] },
  component: TasksPage,
});

/** 批量动作的可执行状态集, 与后端 `_ACTION_STATUSES` 一致 (定义见 `lib/task/display.ts`). */
const CANCELABLE_STATUSES: TaskStatus[] = [...TASK_ACTION_STATUSES.cancel];
const RETRYABLE_STATUSES: TaskStatus[] = [...TASK_ACTION_STATUSES.retry];

/**
 * 「清除已完成」与「清除失败」是删除动作的两个分区.
 *
 * 某个状态不在后端可删除集合内时, 对应的分区不提供 —— 返回 `null` 而非空集:
 * 空集会让 `filterBatchBody` 返回 `{status: []}` (非 `null`), 按钮仍渲染, 点了
 * 只得到 `affected=0` 的提示.
 */
function deletableSubset(status: TaskStatus): TaskStatus[] | null {
  return (TASK_ACTION_STATUSES.delete as readonly TaskStatus[]).includes(status) ? [status] : null;
}

function intersectStatuses(
  current: TaskStatus[] | undefined,
  allowed: TaskStatus[],
): TaskStatus[] | null {
  if (current == null || current.length === 0) {
    return allowed;
  }
  const next = current.filter((status) => allowed.includes(status));
  return next.length === 0 ? null : next;
}

/**
 * 批量动作的请求体: 筛选与允许的状态集求交, 空交则不提供该动作 (`null`).
 *
 * `allowed` 为 `null` 表示该动作对**当前状态**不可执行 (如删除只对 done/failed 可用) ——
 * 与「求交为空」同样处理, 区别在于前者是**状态不适用** (动作本身存在, 只是对这个状态
 * 没意义), 后者是**筛选不匹配** (动作对此状态可用, 但当前筛选下无事可做). 两者都不
 * 渲染按钮.
 *
 * 动作枚举本身少了成员属另一回事, 由 `TaskBatchAction` 联合类型在编译期拦截.
 */
function filterBatchBody(
  search: { status?: TaskStatus[]; type?: TaskType[] },
  allowed: TaskStatus[] | null,
): { status: TaskStatus[]; type?: TaskType[] } | null {
  if (allowed == null) {
    return null;
  }
  const status = intersectStatuses(search.status, allowed);
  if (status == null) {
    return null;
  }
  return search.type != null && search.type.length > 0 ? { status, type: search.type } : { status };
}

/** 状态筛选按钮: 宽屏在页内成行, 窄屏移入筛选抽屉. */
function StatusFilterChips({
  selected,
  onToggle,
}: {
  selected: readonly TaskStatus[];
  onToggle: (status: TaskStatus) => void;
}) {
  const { t } = useTranslation("tasks");
  return (
    <>
      {TASK_STATUSES.map((status) => (
        <Button
          key={status}
          size="xs"
          variant={selected.includes(status) ? "filled" : "light"}
          onClick={() => onToggle(status)}
        >
          {t(`status.${status}`)}
        </Button>
      ))}
    </>
  );
}

/** 类型筛选按钮: 宽屏在页内成行, 窄屏移入筛选抽屉. */
function TypeFilterChips({
  selected,
  onToggle,
}: {
  selected: readonly TaskType[];
  onToggle: (type: TaskType) => void;
}) {
  const { t } = useTranslation("tasks");
  return (
    <>
      {TASK_TYPES.map((type) => (
        <Button
          key={type}
          size="xs"
          variant={selected.includes(type) ? "filled" : "light"}
          color="grape"
          onClick={() => onToggle(type)}
        >
          {t(`filters.${type}`)}
        </Button>
      ))}
    </>
  );
}

interface BatchScrapePanelProps {
  template: string;
  onTemplateChange: (value: string) => void;
  preview: readonly string[];
  submitting: boolean;
  onSubmit: () => void;
  /** 宽屏为页内带边框面板; 窄屏置于抽屉内, 外框由抽屉提供. */
  framed: boolean;
}

/** 批量刮削表单: 宽屏在钉高容器内 Collapse 展开, 窄屏置于 Drawer. */
function BatchScrapePanel({
  template,
  onTemplateChange,
  preview,
  submitting,
  onSubmit,
  framed,
}: BatchScrapePanelProps) {
  const { t } = useTranslation(["tasks", "common"]);
  const overLimit = preview.length > MAX_BATCH_SUBMIT;
  return (
    <Paper withBorder={framed} radius="md" p={framed ? "md" : undefined}>
      <SimpleGrid cols={{ base: 1, md: 2 }} spacing="md">
        <Stack gap="xs">
          <Text size="sm" fw={600}>
            {t("batchScrape.templateLabel")}
          </Text>
          <Text size="xs" c="dimmed">
            {t("batchScrape.templateDescription")}
          </Text>
          <Textarea
            value={template}
            onChange={(e) => onTemplateChange(e.currentTarget.value)}
            placeholder={"{% for i in (1..50) %}\nMIDV-{{ i | plus: 100 }}\n{% endfor %}"}
            autosize
            minRows={8}
            maxRows={8}
            ff="monospace"
          />
        </Stack>
        <Stack gap="xs">
          <Group gap="xs">
            <Text size="sm" fw={600}>
              {t("batchScrape.previewLabel")}
            </Text>
            {preview.length > 0 && (
              <Badge size="sm" variant="light">
                {preview.length}
              </Badge>
            )}
          </Group>
          <ScrollArea.Autosize
            mah={220}
            type="auto"
            style={{
              border: "1px solid var(--mantine-color-default-border)",
              borderRadius: "var(--mantine-radius-sm)",
            }}
          >
            {preview.length > 0 ? (
              <Code block style={{ border: "none" }}>
                {preview.join("\n")}
              </Code>
            ) : (
              <Text size="sm" c="dimmed" p="sm">
                {t("batchScrape.previewEmpty")}
              </Text>
            )}
          </ScrollArea.Autosize>
        </Stack>
      </SimpleGrid>
      <Group justify="space-between" align="center" mt="md">
        {overLimit ? (
          <Text size="xs" c="red">
            {t("common:validation.maxItems", { limit: MAX_BATCH_SUBMIT })}
          </Text>
        ) : (
          <span />
        )}
        <Button
          onClick={onSubmit}
          loading={submitting}
          disabled={preview.length === 0 || overLimit}
        >
          {t("batchScrape.submit", { count: preview.length })}
        </Button>
      </Group>
    </Paper>
  );
}

function TasksPage() {
  // 本次改动禁止新增 i18n key: 窄屏图标按钮的说明复用 feeds 命名空间的通用标签.
  const { t } = useTranslation(["tasks", "common", "feeds"]);
  const search = Route.useSearch();
  const navigate = Route.useNavigate();
  const queryClient = useQueryClient();
  const progressByTask = useProgressStore((s) => s.byTask);
  const limit = useUIStore((s) => s.pageSizes.tasks);

  const [submitOpen, setSubmitOpen] = useState(false);
  const [batchOpen, setBatchOpen] = useState(false);
  const [filterOpen, setFilterOpen] = useState(false);
  const [template, setTemplate] = useState("");
  const [preview, setPreview] = useState<string[]>([]);
  const [batchSubmitting, setBatchSubmitting] = useState(false);
  const narrow = useNarrowViewport();
  const debounceRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  const offset = (search.page - 1) * limit;
  const { data, isLoading, isError, error, refetch } = useQuery(
    listTasksOptions({
      query: {
        status: search.status,
        type: search.type,
        offset,
        limit,
        sort_by: "created_at",
        order: "desc",
      },
    }),
  );

  const { data: worker } = useQuery(getTaskWorkerOptions());
  const paused = worker?.paused === true;

  const invalidate = () => {
    invalidateTaskQueries(queryClient);
  };

  const batchMutation = useMutation({
    ...batchTasksMutation(),
    onSuccess: (res, vars) => {
      const action: TaskBatchAction = vars.body.action;
      notifications.show({
        message: t(`batch.${action}`, { count: res.affected ?? 0 }),
        color: "blue",
      });
      invalidate();
    },
    onError: (err) =>
      notifications.show({
        message: extractErrorMessage(err, t("common:toast.operationFailed")),
        color: "red",
      }),
  });
  const pauseMutation = useMutation({
    ...pauseTaskWorkerMutation(),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: getTaskWorkerQueryKey() });
    },
  });
  const resumeMutation = useMutation({
    ...resumeTaskWorkerMutation(),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: getTaskWorkerQueryKey() });
    },
  });

  const cancelFilter = filterBatchBody(search, CANCELABLE_STATUSES);
  const retryFilter = filterBatchBody(search, RETRYABLE_STATUSES);
  const deleteDoneFilter = filterBatchBody(search, deletableSubset("done"));
  const deleteFailedFilter = filterBatchBody(search, deletableSubset("failed"));

  async function handleDeleteTask(taskId: number) {
    const ok = await confirm({
      title: t("confirm.deleteTitle"),
      message: t("confirm.deleteMessage"),
      confirmLabel: t("common:actions.delete"),
    });
    if (!ok) return;
    batchMutation.mutate({ body: { action: "delete", task_ids: [taskId] } });
  }

  async function handleFilterBatch(
    action: TaskBatchAction,
    body: { status: TaskStatus[]; type?: TaskType[] },
    title: string,
    message: string,
    confirmLabel: string,
  ) {
    const ok = await confirm({ title, message, confirmLabel });
    if (!ok) return;
    batchMutation.mutate({ body: { action, ...body } });
  }

  function toggleStatus(status: TaskStatus) {
    const current = search.status ?? [];
    const next = current.includes(status)
      ? current.filter((s) => s !== status)
      : [...current, status];
    void navigate({
      search: (prev) => ({ ...prev, status: next.length ? next : undefined, page: 1 }),
    });
  }

  function toggleType(type: TaskType) {
    const current = search.type ?? [];
    const next = current.includes(type) ? current.filter((tt) => tt !== type) : [...current, type];
    void navigate({
      search: (prev) => ({ ...prev, type: next.length ? next : undefined, page: 1 }),
    });
  }

  function runCancelFilter() {
    if (cancelFilter == null) return;
    void handleFilterBatch(
      "cancel",
      cancelFilter,
      t("confirm.cancelTitle"),
      t("confirm.cancelFilterMessage"),
      t("actions.cancelTask"),
    );
  }

  function runRetryFilter() {
    if (retryFilter == null) return;
    void handleFilterBatch(
      "retry",
      retryFilter,
      t("confirm.retryFilterTitle"),
      t("confirm.retryFilterMessage"),
      t("common:actions.retry"),
    );
  }

  function runClearDoneFilter() {
    if (deleteDoneFilter == null) return;
    void handleFilterBatch(
      "delete",
      deleteDoneFilter,
      t("confirm.clearDoneTitle"),
      t("confirm.clearDoneMessage"),
      t("common:actions.delete"),
    );
  }

  function runClearFailedFilter() {
    if (deleteFailedFilter == null) return;
    void handleFilterBatch(
      "delete",
      deleteFailedFilter,
      t("confirm.clearFailedTitle"),
      t("confirm.clearFailedMessage"),
      t("common:actions.delete"),
    );
  }

  useEffect(() => {
    if (debounceRef.current) clearTimeout(debounceRef.current);
    debounceRef.current = setTimeout(() => {
      if (!template.trim()) {
        setPreview([]);
        return;
      }
      engine
        .parseAndRender(template)
        .then((result: string) => {
          const lines = result
            .split("\n")
            .map((l: string) => l.trim())
            .filter((l: string) => l.length > 0);
          // 同番号去重: 后端按 casefold 判重, 这里先对齐, 免得提交数少于预览数.
          setPreview([...new Map(lines.map((line) => [line.toUpperCase(), line])).values()]);
        })
        .catch(() => setPreview([]));
    }, 300);
    return () => {
      if (debounceRef.current) clearTimeout(debounceRef.current);
    };
  }, [template]);

  async function handleBatchSubmit() {
    setBatchSubmitting(true);
    try {
      const { data: result } = await batchSubmitTasks({
        body: { submissions: preview.map((number) => ({ type: "scrape", number })) },
        throwOnError: true,
      });
      if (result.submitted > 0) {
        notifications.show({
          message: t("common:toast.batchScrapeStarted", { count: result.submitted }),
          color: "blue",
        });
      }
      if (result.missing + result.skipped > 0) {
        notifications.show({
          message: t("common:toast.batchScrapeFailed", { count: result.missing + result.skipped }),
          color: "red",
        });
      }
      setTemplate("");
      setPreview([]);
      setBatchOpen(false);
      invalidate();
    } catch (err) {
      notifications.show({
        message: extractErrorMessage(err, t("common:toast.batchScrapeFailed")),
        color: "red",
      });
    } finally {
      setBatchSubmitting(false);
    }
  }

  const items = data?.items ?? [];
  const total = data?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(total / limit));
  const hasBatchActions =
    cancelFilter != null ||
    retryFilter != null ||
    deleteDoneFilter != null ||
    deleteFailedFilter != null;
  const hasActiveFilter = (search.status?.length ?? 0) > 0 || (search.type?.length ?? 0) > 0;

  const statusChips = <StatusFilterChips selected={search.status ?? []} onToggle={toggleStatus} />;
  const typeChips = <TypeFilterChips selected={search.type ?? []} onToggle={toggleType} />;

  const batchActionButtons = (
    <Group gap="xs">
      {cancelFilter != null && (
        <Button
          size="xs"
          variant="light"
          color="orange"
          leftSection={<IconPlayerStop size={14} />}
          loading={batchMutation.isPending}
          onClick={runCancelFilter}
        >
          {t("toolbar.cancel")}
        </Button>
      )}
      {retryFilter != null && (
        <Button
          size="xs"
          variant="light"
          leftSection={<IconRefresh size={14} />}
          loading={batchMutation.isPending}
          onClick={runRetryFilter}
        >
          {t("toolbar.retryFailed")}
        </Button>
      )}
      {deleteDoneFilter != null && (
        <Button
          size="xs"
          variant="light"
          color="red"
          leftSection={<IconTrash size={14} />}
          loading={batchMutation.isPending}
          onClick={runClearDoneFilter}
        >
          {t("toolbar.clearDone")}
        </Button>
      )}
      {deleteFailedFilter != null && (
        <Button
          size="xs"
          variant="light"
          color="red"
          leftSection={<IconTrash size={14} />}
          loading={batchMutation.isPending}
          onClick={runClearFailedFilter}
        >
          {t("toolbar.clearFailed")}
        </Button>
      )}
    </Group>
  );

  const renderBatchPanel = (framed: boolean) => (
    <BatchScrapePanel
      template={template}
      onTemplateChange={setTemplate}
      preview={preview}
      submitting={batchSubmitting}
      onSubmit={() => void handleBatchSubmit()}
      framed={framed}
    />
  );

  return (
    <Stack gap="md" style={{ height: APP_SHELL_MAIN_HEIGHT, overflow: "hidden" }}>
      {narrow ? (
        // 窄屏: 标题行只留必需的图标按钮, 筛选与批量操作分别移入 Drawer 与 Menu.
        // 钉高容器内不再展开图表面板, 表体因此保持可视高度.
        <Group justify="space-between" wrap="wrap" gap="xs" style={{ flexShrink: 0 }}>
          <Group gap="xs" wrap="nowrap" style={{ minWidth: 0 }}>
            <Title order={2}>{t("title")}</Title>
            <Text size="sm" c="dimmed" truncate style={{ minWidth: 0 }}>
              {t("total", { count: total })}
            </Text>
          </Group>
          <Group gap={4} wrap="nowrap" ml="auto" style={{ flexShrink: 0 }}>
            <HintedActionIcon
              label={paused ? t("worker.resume") : t("worker.pause")}
              variant={paused ? "filled" : "light"}
              size="lg"
              loading={pauseMutation.isPending || resumeMutation.isPending}
              onClick={() => (paused ? resumeMutation.mutate({}) : pauseMutation.mutate({}))}
            >
              {paused ? <IconPlayerPlay size={16} /> : <IconPlayerPause size={16} />}
            </HintedActionIcon>
            <HintedActionIcon
              label={t("feeds:filter.title")}
              variant={hasActiveFilter ? "filled" : "light"}
              size="lg"
              onClick={() => setFilterOpen(true)}
            >
              <IconFilter size={16} />
            </HintedActionIcon>
            <Menu position="bottom-end" width={220} shadow="md">
              <Menu.Target>
                <ActionIcon variant="light" size="lg" aria-label={t("feeds:columns.actions")}>
                  <IconDots size={16} />
                </ActionIcon>
              </Menu.Target>
              <Menu.Dropdown>
                <Menu.Item
                  leftSection={<IconListDetails size={14} />}
                  onClick={() => setBatchOpen(true)}
                >
                  {t("batchScrape.toggle")}
                </Menu.Item>
                {hasBatchActions && <Menu.Divider />}
                {cancelFilter != null && (
                  <Menu.Item
                    color="orange"
                    leftSection={<IconPlayerStop size={14} />}
                    disabled={batchMutation.isPending}
                    onClick={runCancelFilter}
                  >
                    {t("toolbar.cancel")}
                  </Menu.Item>
                )}
                {retryFilter != null && (
                  <Menu.Item
                    leftSection={<IconRefresh size={14} />}
                    disabled={batchMutation.isPending}
                    onClick={runRetryFilter}
                  >
                    {t("toolbar.retryFailed")}
                  </Menu.Item>
                )}
                {deleteDoneFilter != null && (
                  <Menu.Item
                    color="red"
                    leftSection={<IconTrash size={14} />}
                    disabled={batchMutation.isPending}
                    onClick={runClearDoneFilter}
                  >
                    {t("toolbar.clearDone")}
                  </Menu.Item>
                )}
                {deleteFailedFilter != null && (
                  <Menu.Item
                    color="red"
                    leftSection={<IconTrash size={14} />}
                    disabled={batchMutation.isPending}
                    onClick={runClearFailedFilter}
                  >
                    {t("toolbar.clearFailed")}
                  </Menu.Item>
                )}
              </Menu.Dropdown>
            </Menu>
            <Button
              size="sm"
              leftSection={<IconPlus size={14} />}
              onClick={() => setSubmitOpen(true)}
            >
              {t("common:actions.submit")}
            </Button>
          </Group>
        </Group>
      ) : (
        <>
          <Group justify="space-between" wrap="wrap" style={{ flexShrink: 0 }}>
            <Title order={2}>{t("title")}</Title>
            <Group gap="sm">
              <Text size="sm" c="dimmed">
                {t("total", { count: total })}
              </Text>
              <Button
                size="sm"
                variant={paused ? "filled" : "light"}
                leftSection={paused ? <IconPlayerPlay size={14} /> : <IconPlayerPause size={14} />}
                loading={pauseMutation.isPending || resumeMutation.isPending}
                onClick={() => (paused ? resumeMutation.mutate({}) : pauseMutation.mutate({}))}
              >
                {paused ? t("worker.resume") : t("worker.pause")}
              </Button>
              <Button
                size="sm"
                variant={batchOpen ? "filled" : "light"}
                leftSection={<IconListDetails size={14} />}
                onClick={() => setBatchOpen((v) => !v)}
              >
                {t("batchScrape.toggle")}
              </Button>
              <Button
                size="sm"
                leftSection={<IconPlus size={14} />}
                onClick={() => setSubmitOpen(true)}
              >
                {t("actions.submit")}
              </Button>
            </Group>
          </Group>

          <Group gap="xs" wrap="wrap" style={{ flexShrink: 0 }}>
            {statusChips}
          </Group>
          <Group align="flex-end" justify="space-between" wrap="wrap" style={{ flexShrink: 0 }}>
            <Group gap="xs" wrap="wrap">
              {typeChips}
            </Group>
            <PageSizeSelect
              sizeKey="tasks"
              onChanged={() => void navigate({ search: (prev) => ({ ...prev, page: 1 }) })}
            />
          </Group>

          <Box style={{ flexShrink: 0 }}>
            <Collapse expanded={batchOpen}>{renderBatchPanel(true)}</Collapse>
          </Box>
        </>
      )}

      <ListToolbar
        totalPages={totalPages}
        page={search.page}
        onChange={(page) => void navigate({ search: (prev) => ({ ...prev, page }) })}
        header={narrow || !hasBatchActions ? undefined : batchActionButtons}
      >
        <TaskTable
          tasks={items}
          progressByTask={progressByTask}
          actions={{
            onCancel: (taskId) =>
              batchMutation.mutate({ body: { action: "cancel", task_ids: [taskId] } }),
            onRetry: (taskId) =>
              batchMutation.mutate({ body: { action: "retry", task_ids: [taskId] } }),
            onDelete: (taskId) => void handleDeleteTask(taskId),
            pending: batchMutation.isPending,
          }}
        />

        {isError && (
          <Stack align="center" gap="xs" py="xl">
            <Text c="red" size="sm">
              {t("listLoadFailed")}
            </Text>
            <Text
              c="dimmed"
              size="xs"
              ta="center"
              style={{ whiteSpace: "pre-wrap", wordBreak: "break-word" }}
            >
              {extractErrorMessage(error, t("common:toast.operationFailed"))}
            </Text>
            <Button size="xs" variant="light" onClick={() => void refetch()}>
              {t("common:actions.retry")}
            </Button>
          </Stack>
        )}

        {!isLoading && !isError && items.length === 0 && (
          <Text c="dimmed" size="sm" ta="center" py="xl">
            {t("empty")}
          </Text>
        )}
      </ListToolbar>

      {narrow ? (
        <>
          <Drawer
            opened={filterOpen}
            onClose={() => setFilterOpen(false)}
            title={t("feeds:filter.title")}
            position="bottom"
            size="65%"
          >
            <Stack gap="md">
              <Stack gap="xs">
                <Text size="sm" fw={600}>
                  {t("detail.status")}
                </Text>
                <Group gap="xs" wrap="wrap">
                  {statusChips}
                </Group>
              </Stack>
              <Stack gap="xs">
                <Text size="sm" fw={600}>
                  {t("submit.typeLabel")}
                </Text>
                <Group gap="xs" wrap="wrap">
                  {typeChips}
                </Group>
              </Stack>
              <PageSizeSelect
                sizeKey="tasks"
                onChanged={() => void navigate({ search: (prev) => ({ ...prev, page: 1 }) })}
              />
            </Stack>
          </Drawer>

          <Drawer
            opened={batchOpen}
            onClose={() => setBatchOpen(false)}
            title={t("batchScrape.toggle")}
            position="bottom"
            size="65%"
          >
            {renderBatchPanel(false)}
          </Drawer>
        </>
      ) : null}

      <TaskSubmitModal opened={submitOpen} onClose={() => setSubmitOpen(false)} />
    </Stack>
  );
}
