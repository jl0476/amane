import { Button, Loader, Tooltip } from "@mantine/core";
import { IconShieldCheck } from "@tabler/icons-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import type { LibraryResponse } from "@/client/types.gen";
import { verifyLibrary } from "@/client/sdk.gen";
import { VerifyReportModal, type VerifyReport } from "@/components/common/verify-report-modal";
import { extractErrorMessage } from "@/lib/api-error";

/**
 * 完整性检查: 对库产物做一次只读巡检 (四件套 / NFO 引用 / 孤儿目录 / 登记路径在盘),
 * 弹窗列出问题. 网盘挂载上是重操作, 按需点击.
 */
export function LibraryVerifyButton({ library }: { library: LibraryResponse }) {
  const { t } = useTranslation("library");
  const [opened, setOpened] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [report, setReport] = useState<VerifyReport | null>(null);

  const run = async () => {
    setLoading(true);
    setError(null);
    setReport(null);
    setOpened(true);
    try {
      const { data } = await verifyLibrary({
        path: { library_id: library.id },
        throwOnError: true,
      });
      setReport((data ?? null) as VerifyReport | null);
    } catch (err) {
      setError(extractErrorMessage(err, t("verify.failed")));
    } finally {
      setLoading(false);
    }
  };

  return (
    <>
      <Tooltip label={t("verify.tooltip")}>
        <Button
          variant="light"
          size="compact-sm"
          leftSection={loading ? <Loader size={12} /> : <IconShieldCheck size={14} />}
          loading={loading}
          onClick={() => void run()}
        >
          {t("verify.button")}
        </Button>
      </Tooltip>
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
