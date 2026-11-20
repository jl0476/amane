import { Button, Group, Loader, Stack, Text, TextInput, ThemeIcon } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { IconPlayerPlay, IconPlus, IconRefresh, IconTrash } from "@tabler/icons-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import {
  createScanJobMutation,
  deleteScanJobMutation,
  listScanJobRunsOptions,
  listScanJobsOptions,
  listScanJobsQueryKey,
  runScanJobMutation,
} from "@/client/@tanstack/react-query.gen";
import { extractErrorMessage } from "@/lib/api-error";

interface ScanJobsPanelProps {
  libraryId: number;
}

/** 扫描作业: 列表 + 新建 + 复跑 + 删除. 复跑派生 REFRESH 任务, 作业只是参数快照. */
export function ScanJobsPanel({ libraryId }: ScanJobsPanelProps) {
  const { t } = useTranslation(["library", "common"]);
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [expanded, setExpanded] = useState<number | null>(null);

  const jobsQuery = useQuery({ ...listScanJobsOptions({ query: { library_id: libraryId } }) });

  const invalidate = () =>
    void queryClient.invalidateQueries({
      queryKey: listScanJobsQueryKey({ query: { library_id: libraryId } }),
    });

  const createMutation = useMutation({
    ...createScanJobMutation(),
    onSuccess: () => {
      setName("");
      invalidate();
    },
    onError: (error) =>
      notifications.show({
        color: "red",
        message: extractErrorMessage(error, t("scanJobs.error")),
      }),
  });

  const runMutation = useMutation({
    ...runScanJobMutation(),
    onSuccess: () => invalidate(),
  });

  const deleteMutation = useMutation({
    ...deleteScanJobMutation(),
    onSuccess: () => invalidate(),
  });

  const jobs = jobsQuery.data?.items ?? [];

  const onCreate = () => {
    if (name.trim())
      createMutation.mutate({ body: { library_id: libraryId, name: name.trim(), paths: [] } });
  };

  return (
    <Stack gap="sm" data-testid="scan-jobs-panel">
      <Group gap="xs">
        <TextInput
          flex={1}
          placeholder={t("scanJobs.namePlaceholder")}
          value={createMutation.isPending ? "" : name}
          onChange={(e) => setName(e.currentTarget.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") onCreate();
          }}
          data-testid="scan-job-name-input"
        />
        <Button
          leftSection={<IconPlus size={14} />}
          variant="light"
          loading={createMutation.isPending}
          disabled={!name.trim()}
          onClick={onCreate}
        >
          {t("scanJobs.create")}
        </Button>
      </Group>

      {jobsQuery.isPending ? (
        <Group justify="center" py="sm">
          <Loader size="sm" />
        </Group>
      ) : jobs.length === 0 ? (
        <Text size="sm" c="dimmed">
          {t("scanJobs.empty")}
        </Text>
      ) : (
        <Stack gap={6}>
          {jobs.map((job) => (
            <Group key={job.id} justify="space-between" gap="xs" wrap="nowrap">
              <Group gap="xs" wrap="nowrap">
                <ThemeIcon variant="subtle" color="teal" size="sm">
                  <IconRefresh size={14} />
                </ThemeIcon>
                <Stack gap={0}>
                  <Text size="sm">{job.name}</Text>
                  <Text size="xs" c="dimmed">
                    {job.paths.length === 0
                      ? t("scanJobs.wholeLibrary")
                      : job.paths.map((p) => p.split("/").pop()).join(", ")}
                    {job.scrape_pending ? "" : ` · ${t("scanJobs.noScrape")}`}
                  </Text>
                </Stack>
              </Group>
              <Group gap={4} wrap="nowrap">
                <Button
                  size="compact-xs"
                  variant="light"
                  leftSection={<IconPlayerPlay size={12} />}
                  loading={
                    runMutation.isPending && runMutation.variables?.path.scan_job_id === job.id
                  }
                  onClick={() => runMutation.mutate({ path: { scan_job_id: job.id } })}
                >
                  {t("scanJobs.run")}
                </Button>
                <Button
                  size="compact-xs"
                  variant="subtle"
                  color="red"
                  leftSection={<IconTrash size={12} />}
                  loading={
                    deleteMutation.isPending &&
                    deleteMutation.variables?.path.scan_job_id === job.id
                  }
                  onClick={() => deleteMutation.mutate({ path: { scan_job_id: job.id } })}
                >
                  {t("scanJobs.delete")}
                </Button>
                <Button
                  size="compact-xs"
                  variant="subtle"
                  onClick={() => setExpanded(expanded === job.id ? null : job.id)}
                >
                  {expanded === job.id ? t("scanJobs.hideRuns") : t("scanJobs.showRuns")}
                </Button>
              </Group>
            </Group>
          ))}
        </Stack>
      )}

      {expanded !== null && <ScanJobRuns jobId={expanded} />}
    </Stack>
  );
}

function ScanJobRuns({ jobId }: { jobId: number }) {
  const { t } = useTranslation(["library", "common"]);
  const runsQuery = useQuery({ ...listScanJobRunsOptions({ path: { scan_job_id: jobId } }) });
  const items = runsQuery.data?.items ?? [];
  if (items.length === 0) {
    return (
      <Text size="xs" c="dimmed" pl="lg">
        {t("scanJobs.noRuns")}
      </Text>
    );
  }
  return (
    <Stack gap={2} pl="lg">
      {items.map((item) => (
        <Text key={item.id} size="xs" c="dimmed">
          #{item.id} · {String(item.status)} · {item.created_at}
        </Text>
      ))}
    </Stack>
  );
}
