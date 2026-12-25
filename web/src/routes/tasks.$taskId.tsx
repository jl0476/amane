import {
  Badge,
  Box,
  Button,
  Code,
  Group,
  Paper,
  Stack,
  Table,
  Tabs,
  Text,
  Title,
} from "@mantine/core";
import { IconArrowLeft } from "@tabler/icons-react";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { createFileRoute, Link } from "@tanstack/react-router";
import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import { z } from "zod";
import {
  getMetadataOptions,
  getTaskChildrenInfiniteOptions,
  getTaskOptions,
} from "@/client/@tanstack/react-query.gen";
import type { TaskChildItem } from "@/client/types.gen";
import { InfiniteScrollSentinel } from "@/components/common/infinite-scroll-sentinel";
import { TaskLogView } from "@/components/log/task-log-view";
import { SubtitleComparePanel } from "@/components/task/subtitle-compare-panel";
import { TaskResultPanel } from "@/components/task/task-result-panel";
import { TaskVerifyButton } from "@/components/task/task-verify-button";
import { formatDuration } from "@/lib/format-duration";
import { nextOffsetPageParam } from "@/lib/infinite-list";
import { statusColor } from "@/lib/task/display";

/** 子任务表格每页条数. 后端 `/children` 的 limit 上限是 200. */
const CHILD_PAGE_SIZE = 200;

const taskDetailSearchSchema = z.object({
  tab: z.enum(["detail", "logs", "compare"]).catch("detail").default("detail"),
});

export const Route = createFileRoute("/tasks/$taskId")({
  validateSearch: taskDetailSearchSchema,
  component: TaskDetailPage,
});

/** 字段来源: 哪个字段来自哪个站. */
function FieldSources({ sources }: { sources: Record<string, string> }) {
  const { t } = useTranslation("tasks");
  const entries = Object.entries(sources ?? {});
  if (entries.length === 0) return null;
  return (
    <Box>
      <Text size="sm" fw={600} mb={4}>
        {t("detailPage.fieldSources")}
      </Text>
      <Group gap={4} wrap="wrap">
        {entries.map(([field, source]) => (
          <Badge key={field} size="xs" variant="light" color="gray" tt="none">
            {field}: {source}
          </Badge>
        ))}
      </Group>
    </Box>
  );
}

/** 子任务 (影片) 表格: 每行一个影片, 点进去进它自己的详情页. */
function ChildTaskTable({ items }: { items: readonly TaskChildItem[] }) {
  const { t } = useTranslation("tasks");
  if (items.length === 0) {
    return (
      <Text size="xs" c="dimmed">
        {t("detailPage.childTasksEmpty")}
      </Text>
    );
  }
  return (
    <Table.ScrollContainer minWidth={420}>
      <Table verticalSpacing="xs" highlightOnHover>
        <Table.Thead>
          <Table.Tr>
            <Table.Th>{t("detailPage.childTasksColumn")}</Table.Th>
            <Table.Th w={100}>{t("table.status")}</Table.Th>
            <Table.Th w={90}>{t("table.duration")}</Table.Th>
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {items.map((child) => {
            const duration = formatDuration(child.started_at, child.finished_at);
            return (
              <Table.Tr key={child.id}>
                <Table.Td>
                  <Group gap={6} wrap="nowrap" style={{ minWidth: 0 }}>
                    <Link
                      to="/tasks/$taskId"
                      params={{ taskId: String(child.id) }}
                      style={{ minWidth: 0, textDecoration: "none", color: "inherit" }}
                    >
                      <Text size="sm" fw={500} truncate>
                        {child.title ?? `#${child.id}`}
                      </Text>
                    </Link>
                    <Code fz={11}>{child.link_key}</Code>
                  </Group>
                </Table.Td>
                <Table.Td>
                  <Badge size="sm" variant="light" color={statusColor(child.status)}>
                    {t(`status.${child.status}`)}
                  </Badge>
                </Table.Td>
                <Table.Td>
                  <Text size="xs" c="dimmed">
                    {duration ?? "-"}
                  </Text>
                </Table.Td>
              </Table.Tr>
            );
          })}
        </Table.Tbody>
      </Table>
    </Table.ScrollContainer>
  );
}

function TaskDetailPage() {
  const { t } = useTranslation(["tasks", "common"]);
  const { taskId } = Route.useParams();
  const search = Route.useSearch();
  const navigate = Route.useNavigate();
  const id = Number(taskId);

  const detailQuery = useQuery({
    ...getTaskOptions({ path: { task_id: id } }),
    enabled: Number.isFinite(id),
  });
  const childrenQuery = useInfiniteQuery({
    ...getTaskChildrenInfiniteOptions({
      path: { task_id: id },
      query: { limit: CHILD_PAGE_SIZE },
    }),
    enabled: Number.isFinite(id),
    initialPageParam: 0,
    getNextPageParam: nextOffsetPageParam,
  });

  const detail = detailQuery.data;
  const children = useMemo(
    () => childrenQuery.data?.pages.flatMap((page) => page.items) ?? [],
    [childrenQuery.data],
  );
  const childrenTotal = childrenQuery.data?.pages[0]?.total ?? 0;
  const duration = formatDuration(detail?.started_at, detail?.finished_at);
  const result = detail?.result ?? null;
  const fieldSources =
    result != null && "field_sources" in result && result.field_sources != null
      ? result.field_sources
      : {};
  const metadataId =
    result != null && "metadata_id" in result && typeof result.metadata_id === "number"
      ? result.metadata_id
      : null;

  const metadataQuery = useQuery({
    ...getMetadataOptions({ path: { metadata_id: metadataId ?? 0 } }),
    enabled: metadataId != null && metadataId > 0,
  });
  const metadata = metadataQuery.data?.metadata;

  if (detailQuery.isError) {
    return (
      <Stack gap="md" p="md">
        <Title order={2}>{t("detailPage.notFound")}</Title>
        <Link to="/tasks">
          <Button variant="subtle" leftSection={<IconArrowLeft size={16} />}>
            {t("detailPage.back")}
          </Button>
        </Link>
      </Stack>
    );
  }

  return (
    // 不用 `overflow: hidden`: 本页没有钉高容器 (内容随内容自然增高, 滚动交给 AppShell.Main),
    // 限制溢出反而会在布局变化时裁掉内容.
    <Stack gap="md" p="md">
      <Group justify="space-between" wrap="wrap" gap="xs">
        <Group gap="xs">
          <Link to="/tasks">
            <Button variant="subtle" size="xs" leftSection={<IconArrowLeft size={14} />}>
              {t("detailPage.back")}
            </Button>
          </Link>
          <Title order={3}>{detail?.title ?? `#${id}`}</Title>
          {detail ? (
            <Badge variant="light" color={statusColor(detail.status)}>
              {t(`status.${detail.status}`)}
            </Badge>
          ) : null}
        </Group>
      </Group>

      <Group gap="lg" wrap="wrap">
        <Text size="xs" c="dimmed">
          {t("detail.id")}: #{id}
        </Text>
        <Text size="xs" c="dimmed">
          {t("detail.duration")}: {duration ?? "-"}
        </Text>
        <Text size="xs" c="dimmed">
          {t("detail.created")}:{" "}
          {detail?.created_at ? new Date(detail.created_at).toLocaleString() : "-"}
        </Text>
      </Group>

      <Tabs
        value={search.tab}
        onChange={(value) => {
          const next = value === "logs" || value === "compare" ? value : "detail";
          void navigate({ search: (prev) => ({ ...prev, tab: next }) });
        }}
        keepMounted={false}
      >
        <Tabs.List mb="sm">
          <Tabs.Tab value="detail">{t("detailPage.tabDetail")}</Tabs.Tab>
          <Tabs.Tab value="logs">{t("detailPage.tabLogs")}</Tabs.Tab>
          <Tabs.Tab value="compare">{t("detailPage.tabCompare")}</Tabs.Tab>
        </Tabs.List>

        <Tabs.Panel value="detail">
          <Stack gap="md">
            {metadata != null ? (
              <Paper withBorder radius="md" p="md">
                <Text size="sm" fw={600} mb={4}>
                  {t("detailPage.metadata")}
                </Text>
                <Stack gap={2}>
                  <Text size="sm" ff="monospace">
                    {metadata.number ?? "-"}
                  </Text>
                  <Text size="sm">{metadata.title ?? "-"}</Text>
                  {metadata.actors != null && metadata.actors.length > 0 ? (
                    <Text size="xs" c="dimmed">
                      {metadata.actors.join(", ")}
                    </Text>
                  ) : null}
                  <Text size="xs" c="dimmed">
                    {metadata.release ?? "-"} · {metadata.studio ?? "-"}
                  </Text>
                </Stack>
              </Paper>
            ) : null}

            <Box>
              <Text size="sm" fw={600} mb={4}>
                {t("detailPage.childTasks")}
              </Text>
              <ChildTaskTable items={children} />
              {children.length > 0 && (
                <InfiniteScrollSentinel
                  hasNextPage={Boolean(childrenQuery.hasNextPage)}
                  isFetchingNextPage={childrenQuery.isFetchingNextPage}
                  fetchNextPage={() => void childrenQuery.fetchNextPage()}
                  loadedLabel={t("common:pagination.loadedOfTotal", {
                    loaded: children.length,
                    total: childrenTotal,
                  })}
                />
              )}
            </Box>

            <Box>
              <Text size="sm" fw={600} mb={4}>
                {t("detailPage.scrapeDetail")}
              </Text>
              {result != null && "organized_dirs" in result && (
                <Group gap="xs" mb="sm">
                  <TaskVerifyButton taskId={id} />
                </Group>
              )}
              <TaskResultPanel
                taskId={id}
                result={result}
                headline={detail?.error}
                failed={detail?.status === "failed"}
              />
              <Box mt="sm">
                <FieldSources sources={fieldSources} />
              </Box>
            </Box>
          </Stack>
        </Tabs.Panel>

        <Tabs.Panel value="logs">
          <TaskLogView taskId={id} height={480} />
        </Tabs.Panel>

        <Tabs.Panel value="compare">
          <SubtitleComparePanel taskId={id} />
        </Tabs.Panel>
      </Tabs>
    </Stack>
  );
}
