import { Button, Loader } from "@mantine/core";
import { IconShieldCheck } from "@tabler/icons-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { verifyTask } from "@/client/sdk.gen";
import { VerifyReportModal } from "@/components/common/verify-report-modal";
import { extractErrorMessage } from "@/lib/api-error";

/**
 * 整理任务产物的定向巡检: 只扫该任务写出条目的目录 (秒级), 与全库巡检互补.
 * 仅 organize 任务显示 (result 带 organized_dirs); 抓落盘之后才发生的丢失.
 */
export function TaskVerifyButton({ taskId }: { taskId: number }) {
  const { t } = useTranslation("library");
  const [opened, setOpened] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [report, setReport] = useState<{
    issues: { kind: string; path: string; detail: string }[];
    scanned_dirs: number;
  } | null>(null);

  const run = async () => {
    setLoading(true);
    setError(null);
    setReport(null);
    setOpened(true);
    try {
      const { data } = await verifyTask({ path: { task_id: taskId }, throwOnError: true });
      setReport(
        (data ?? null) as {
          issues: { kind: string; path: string; detail: string }[];
          scanned_dirs: number;
        } | null,
      );
    } catch (err) {
      setError(extractErrorMessage(err, t("verify.failed")));
    } finally {
      setLoading(false);
    }
  };

  return (
    <>
      <Button
        variant="light"
        size="compact-sm"
        leftSection={loading ? <Loader size={12} /> : <IconShieldCheck size={14} />}
        loading={loading}
        onClick={() => void run()}
      >
        {t("verify.taskButton")}
      </Button>
      <VerifyReportModal
        opened={opened}
        onClose={() => setOpened(false)}
        report={report}
        error={error}
        loading={loading}
      />
    </>
  );
}
