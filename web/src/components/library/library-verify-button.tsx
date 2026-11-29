import { Badge, Button, Group, Loader, Modal, Stack, Text, Tooltip } from "@mantine/core";
import { IconShieldCheck } from "@tabler/icons-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import type { LibraryResponse } from "@/client/types.gen";
import { verifyLibrary } from "@/client/sdk.gen";
import { extractErrorMessage } from "@/lib/api-error";

interface VerifyIssue {
  kind: string;
  path: string;
  detail: string;
}

interface VerifyReport {
  issues: VerifyIssue[];
  scanned_dirs: number;
}

const KIND_LABEL_KEYS = {
  missing: "verify.issues.missing",
  empty: "verify.issues.empty",
  not_image: "verify.issues.notImage",
  nfo_unparseable: "verify.issues.nfoUnparseable",
  nfo_ref_missing: "verify.issues.nfoRefMissing",
  orphan_dir: "verify.issues.orphanDir",
  db_path_missing: "verify.issues.dbPathMissing",
} as const;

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
      <Modal opened={opened} onClose={() => setOpened(false)} title={t("verify.title")} size="lg">
        <Stack gap="sm">
          {error != null && (
            <Text c="red" size="sm">
              {error}
            </Text>
          )}
          {report != null && (
            <>
              <Group justify="space-between">
                <Text size="sm" c="dimmed">
                  {t("verify.scannedDirs", { count: report.scanned_dirs })}
                </Text>
                {report.issues.length === 0 ? (
                  <Badge color="green">{t("verify.healthy")}</Badge>
                ) : (
                  <Badge color="orange">
                    {t("verify.issueCount", { count: report.issues.length })}
                  </Badge>
                )}
              </Group>
              {report.issues.map((issue, index) => (
                <Stack
                  key={`${issue.path}-${index}`}
                  gap={0}
                  bd="1px solid var(--mantine-color-default-border)"
                  p="xs"
                  style={{ borderRadius: 8 }}
                >
                  <Group gap="xs">
                    <Badge size="sm" variant="light">
                      {issue.kind in KIND_LABEL_KEYS
                        ? t(KIND_LABEL_KEYS[issue.kind as keyof typeof KIND_LABEL_KEYS])
                        : issue.kind}
                    </Badge>
                    {issue.detail != "" && (
                      <Text size="xs" c="dimmed">
                        {issue.detail}
                      </Text>
                    )}
                  </Group>
                  <Text size="xs" ff="monospace" truncate="end" title={issue.path}>
                    {issue.path}
                  </Text>
                </Stack>
              ))}
            </>
          )}
        </Stack>
      </Modal>
    </>
  );
}
