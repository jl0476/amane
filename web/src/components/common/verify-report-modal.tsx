import { Badge, Group, Modal, Stack, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";

export interface VerifyIssue {
  kind: string;
  path: string;
  detail: string;
}

export interface VerifyReport {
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

/** 巡检报告弹窗: 库级与任务域巡检共用一份问题清单展示. */
export function VerifyReportModal({
  opened,
  onClose,
  report,
  error,
  loading,
}: {
  opened: boolean;
  onClose: () => void;
  report: VerifyReport | null;
  error: string | null;
  loading: boolean;
}) {
  const { t } = useTranslation("library");
  return (
    <Modal opened={opened} onClose={onClose} title={t("verify.title")} size="lg">
      <Stack gap="sm">
        {error != null && (
          <Text c="red" size="sm">
            {error}
          </Text>
        )}
        {loading && (
          <Text size="sm" c="dimmed">
            {t("verify.running")}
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
                  {issue.detail !== "" && (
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
  );
}
