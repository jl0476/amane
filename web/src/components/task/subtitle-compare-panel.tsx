import { Alert, Badge, Group, Loader, Stack, Table, Text } from "@mantine/core";
import { IconAlertCircle } from "@tabler/icons-react";
import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { getTaskSubtitleCompareOptions } from "@/client/@tanstack/react-query.gen";
import type { SubtitleCompareResponse } from "@/client/types.gen";
import { extractErrorMessage } from "@/lib/api-error";

/** orig_source 值 → 文案键; 与后端 SubtitleCompareResponse.orig_source 一一对应. */
const ORIG_SOURCE_KEYS = {
  snapshot: "compare.origSourceSnapshot",
  ref_download: "compare.origSourceRefDownload",
  missing: "compare.origSourceMissing",
} as const satisfies Record<SubtitleCompareResponse["orig_source"], string>;

export function SubtitleComparePanel({ taskId }: { taskId: number }) {
  const { t } = useTranslation("tasks");
  const { data, isLoading, isError, error } = useQuery(
    getTaskSubtitleCompareOptions({ path: { task_id: taskId } }),
  );

  if (isLoading) {
    return <Loader size="sm" />;
  }

  if (isError || data == null) {
    return (
      <Alert color="red" variant="light" icon={<IconAlertCircle size={16} />}>
        {extractErrorMessage(error, t("compare.loadFailed"))}
      </Alert>
    );
  }

  const cues = data?.cues ?? [];

  return (
    <Stack gap="md">
      <Text size="sm" fw={600}>
        {t("compare.title")}
      </Text>
      <Group gap="xs">
        {data.source != null && (
          <Badge variant="light" color="blue" tt="none">
            {t("compare.source", { value: data.source })}
          </Badge>
        )}
        {data.orig_language != null && (
          <Badge variant="light" color="teal" tt="none">
            {t("compare.origLanguage", { value: data.orig_language })}
          </Badge>
        )}
        {data.translated_language != null && (
          <Badge variant="light" color="violet" tt="none">
            {t("compare.translatedLanguage", { value: data.translated_language })}
          </Badge>
        )}
        <Badge variant="light" color="gray">
          {t(ORIG_SOURCE_KEYS[data.orig_source])}
        </Badge>
      </Group>
      {data.translated_path != null && (
        <Text size="xs" c="dimmed" ff="monospace" style={{ wordBreak: "break-all" }}>
          {data.translated_path}
        </Text>
      )}
      {data.orig_source === "missing" ? (
        <Alert color="yellow" variant="light" icon={<IconAlertCircle size={16} />}>
          {t("compare.missingOrig")}
        </Alert>
      ) : (
        <Table.ScrollContainer minWidth={640}>
          <Table verticalSpacing="xs">
            <Table.Thead>
              <Table.Tr>
                <Table.Th w={56}>{t("compare.index")}</Table.Th>
                <Table.Th w={160}>{t("compare.timecode")}</Table.Th>
                <Table.Th>{t("compare.orig")}</Table.Th>
                <Table.Th>{t("compare.translated")}</Table.Th>
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {cues.map((cue, rowIndex) => (
                <Table.Tr key={`${rowIndex}-${cue.index}`}>
                  <Table.Td>{cue.index}</Table.Td>
                  <Table.Td>
                    <Text size="xs" ff="monospace">
                      {cue.timecode}
                    </Text>
                  </Table.Td>
                  <Table.Td
                    style={{ whiteSpace: "pre-wrap", wordBreak: "break-word", maxWidth: 480 }}
                  >
                    {cue.orig}
                  </Table.Td>
                  <Table.Td
                    style={{ whiteSpace: "pre-wrap", wordBreak: "break-word", maxWidth: 480 }}
                  >
                    {cue.translated}
                  </Table.Td>
                </Table.Tr>
              ))}
            </Table.Tbody>
          </Table>
        </Table.ScrollContainer>
      )}
    </Stack>
  );
}
