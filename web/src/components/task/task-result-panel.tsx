import { Alert, Badge, Button, Group, Stack, Text, ThemeIcon } from "@mantine/core";
import {
  IconAlertCircle,
  IconAlertTriangle,
  IconCheck,
  IconDatabase,
  IconExternalLink,
  IconFileText,
  IconUser,
} from "@tabler/icons-react";
import { Link, useNavigate } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import type {
  OrganizeResult,
  SiteOutcomeKind,
  SiteOutcomeRecord,
  SubtitleFileOutcome,
  SubtitleOrigin,
} from "@/client/types.gen";
import { assertNever } from "@/lib/exhaustive";
import { SITE_OUTCOME_KINDS } from "@/lib/exhaustive-maps";
import type { TaskResult } from "@/lib/task/display";

interface TaskResultPanelProps {
  taskId: number;
  result: TaskResult | null;
  headline: string | null | undefined;
  failed: boolean;
}

export function TaskResultPanel({ taskId, result, headline, failed }: TaskResultPanelProps) {
  return (
    <Stack gap="md">
      <ResultHeadline headline={headline} failed={failed} />
      {result == null ? null : resultBranch(result, failed, taskId)}
    </Stack>
  );
}

/** 结果成员 → 面板分支: 新增成员时 `assertNever` 处编译报错. */
function resultBranch(result: TaskResult, failed: boolean, taskId: number): ReactNode {
  switch (result.type) {
    case "scrape": {
      const outcomes = result.outcomes ?? [];
      // 结果里的 id 可能是手写或坏行留下的 0 / 负数, 只给正数渲染链接.
      const metadataId =
        result.metadata_id != null && result.metadata_id > 0 ? result.metadata_id : null;
      return (
        <>
          <MetadataLink metadataId={metadataId} />
          <OutcomeGroups outcomes={outcomes} />
          <EmptyHint visible={!failed && metadataId == null && outcomes.length === 0} />
        </>
      );
    }
    case "actor_scrape": {
      const outcomes = result.outcomes ?? [];
      return (
        <>
          <ActorLink actorId={result.actor_id} />
          <OutcomeGroups outcomes={outcomes} />
          <EmptyHint visible={!failed && outcomes.length === 0} />
        </>
      );
    }
    case "organize": {
      const empty =
        result.organized === 0 &&
        result.skipped === 0 &&
        result.conflicted === 0 &&
        result.failed === 0;
      return (
        <>
          <OrganizeCounts result={result} />
          <OrganizeConflicts result={result} />
          <EmptyHint visible={!failed && empty} />
        </>
      );
    }
    case "semantic_index":
      return (
        <>
          <SemanticCounts result={result} />
          <EmptyHint visible={!failed} />
        </>
      );
    case "semantic_benchmark":
      return <BenchmarkFigures result={result} />;
    case "actor_push":
      return <ActorPushSummary result={result} />;
    case "actor_mapping_sync":
      return <ActorMappingSyncSummary result={result} />;
    case "cleanup": {
      const placeholders = result.placeholders_removed ?? 0;
      const empty =
        result.files_removed === 0 && result.resources_removed === 0 && placeholders === 0;
      return (
        <>
          <CleanupCounts result={result} />
          <EmptyHint visible={!failed && empty} />
        </>
      );
    }
    case "subtitle_fetch": {
      // 结果里的 id 可能是手写或坏行留下的 0 / 负数, 只给正数渲染链接.
      const metadataId = result.metadata_id > 0 ? result.metadata_id : null;
      const files = result.files ?? [];
      return (
        <>
          <MetadataLink metadataId={metadataId} />
          <SubtitleFetchSummary result={result} taskId={taskId} />
          <EmptyHint
            visible={!failed && metadataId == null && files.length === 0 && result.skipped == null}
          />
        </>
      );
    }
    case "refresh":
    case "upscale":
    case "r18_import":
    case "rescrape":
    case "scan_invalid":
    case "delete":
      return <EmptyHint visible={!failed} />;
    default:
      return assertNever(result, "TaskResult");
  }
}

function CleanupCounts({ result }: { result: Extract<TaskResult, { type: "cleanup" }> }) {
  const { t } = useTranslation("tasks");
  const placeholders = result.placeholders_removed ?? 0;

  return (
    <Stack gap="xs">
      <Group gap="xs">
        <Badge color="teal" variant="light">
          {t("result.cleanup.filesRemoved", { value: result.files_removed })}
        </Badge>
        <Badge color="teal" variant="light">
          {t("result.cleanup.resourcesRemoved", { value: result.resources_removed })}
        </Badge>
        {placeholders > 0 && (
          <Badge color="yellow" variant="light">
            {t("result.cleanup.placeholdersRemoved", { value: placeholders })}
          </Badge>
        )}
      </Group>
      {placeholders > 0 && (
        <Text size="xs" c="dimmed">
          {t("result.cleanup.placeholderHint", { value: result.references_cleared ?? 0 })}
        </Text>
      )}
    </Stack>
  );
}

function SemanticCounts({ result }: { result: Extract<TaskResult, { type: "semantic_index" }> }) {
  const { t } = useTranslation("tasks");
  return (
    <Group gap="xs">
      <Badge variant="light" color="teal">
        {t("result.semanticIndexed", { value: result.indexed })}
      </Badge>
      <Badge variant="light" color="gray">
        {t("result.semanticSkipped", { value: result.skipped })}
      </Badge>
      {result.missing > 0 && (
        <Badge variant="light" color="yellow">
          {t("result.semanticMissing", { value: result.missing })}
        </Badge>
      )}
      {result.failed > 0 && (
        <Badge variant="light" color="red">
          {t("result.semanticFailed", { value: result.failed })}
        </Badge>
      )}
    </Group>
  );
}

function ActorPushSummary({ result }: { result: Extract<TaskResult, { type: "actor_push" }> }) {
  const { t } = useTranslation("tasks");
  return (
    <Stack gap="xs">
      <Group gap="xs">
        <Badge variant="light" color="blue">
          {t("result.actorPushMatched", { value: result.matched })}
        </Badge>
        <Badge variant="light" color="teal">
          {t("result.actorPushUpdated", { value: result.updated })}
        </Badge>
        <Badge variant="light" color="teal">
          {t("result.actorPushImages", { value: result.images })}
        </Badge>
        {result.skipped > 0 && (
          <Badge variant="light" color="gray">
            {t("result.actorPushSkipped", { value: result.skipped })}
          </Badge>
        )}
        {result.not_found > 0 && (
          <Badge variant="light" color="yellow">
            {t("result.actorPushNotFound", { value: result.not_found })}
          </Badge>
        )}
        {result.no_image > 0 && (
          <Badge variant="light" color="gray">
            {t("result.actorPushNoImage", { value: result.no_image })}
          </Badge>
        )}
        {result.missing > 0 && (
          <Badge variant="light" color="yellow">
            {t("result.actorPushMissing", { value: result.missing })}
          </Badge>
        )}
        {result.failed > 0 && (
          <Badge variant="light" color="red">
            {t("result.actorPushFailed", { value: result.failed })}
          </Badge>
        )}
      </Group>
      {result.failures.map((failure, index) => (
        <Text key={`${failure}-${index}`} size="sm" c="red">
          {failure}
        </Text>
      ))}
    </Stack>
  );
}

function ActorMappingSyncSummary({
  result,
}: {
  result: Extract<TaskResult, { type: "actor_mapping_sync" }>;
}) {
  const { t } = useTranslation("tasks");
  return (
    <Stack gap="xs">
      <Group gap="xs">
        <Badge variant="light" color="blue">
          {t("result.actorMappingGroups", { value: result.groups ?? 0 })}
        </Badge>
        <Badge variant="light" color="teal">
          {t("result.actorMappingRenamed", { value: result.actors_renamed ?? 0 })}
        </Badge>
        <Badge variant="light" color="teal">
          {t("result.actorMappingAliases", { value: result.aliases_added ?? 0 })}
        </Badge>
        {(result.skipped_no_hit ?? 0) > 0 && (
          <Badge variant="light" color="gray">
            {t("result.actorMappingNoHit", { value: result.skipped_no_hit ?? 0 })}
          </Badge>
        )}
        {(result.skipped_ambiguous ?? 0) > 0 && (
          <Badge variant="light" color="yellow">
            {t("result.actorMappingAmbiguous", { value: result.skipped_ambiguous ?? 0 })}
          </Badge>
        )}
        {(result.skipped_multi_group ?? 0) > 0 && (
          <Badge variant="light" color="yellow">
            {t("result.actorMappingMultiGroup", { value: result.skipped_multi_group ?? 0 })}
          </Badge>
        )}
        {(result.aliases_skipped ?? 0) > 0 && (
          <Badge variant="light" color="gray">
            {t("result.actorMappingAliasesSkipped", { value: result.aliases_skipped ?? 0 })}
          </Badge>
        )}
        {(result.skipped_name_conflict ?? 0) > 0 && (
          <Badge variant="light" color="yellow">
            {t("result.actorMappingNameConflict", { value: result.skipped_name_conflict ?? 0 })}
          </Badge>
        )}
        {(result.metadata_rows_updated ?? 0) > 0 && (
          <Badge variant="light" color="teal">
            {t("result.actorMappingRowsUpdated", { value: result.metadata_rows_updated ?? 0 })}
          </Badge>
        )}
      </Group>
      {(result.notices_truncated ?? 0) > 0 && (
        <Text size="sm" c="dimmed">
          {t("result.actorMappingNoticesTruncated", { value: result.notices_truncated ?? 0 })}
        </Text>
      )}
    </Stack>
  );
}

/** origin 值 → 文案键; 与后端 SubtitleOrigin 一一对应. */
const SUBTITLE_ORIGIN_KEYS = {
  native_chinese: "result.subtitle.originNativeChinese",
  native_foreign: "result.subtitle.originNativeForeign",
  machine: "result.subtitle.originMachine",
} as const satisfies Record<SubtitleOrigin, string>;

function SubtitleFetchSummary({
  result,
  taskId,
}: {
  result: Extract<TaskResult, { type: "subtitle_fetch" }>;
  taskId: number;
}) {
  const { t } = useTranslation("tasks");
  const navigate = useNavigate();
  const files = result.files ?? [];
  const written = files.filter((file) => file.status === "written");
  const skippedFiles = files.filter((file) => file.status === "skipped");
  const failedFiles = files.filter((file) => file.status === "failed");
  // 来源声明的原始语言码; 与归一语言一致时无需重复展示.
  const rawLanguage =
    result.raw_language != null && result.raw_language.toLowerCase() !== (result.language ?? "")
      ? result.raw_language
      : null;

  return (
    <Stack gap="xs">
      <Group gap="xs">
        {result.source != null && (
          <Badge variant="light" color="blue" tt="none">
            {t("result.subtitle.source", { value: result.source })}
          </Badge>
        )}
        {result.language != null && (
          <Badge variant="light" color="teal" tt="none">
            {t(`result.subtitle.language.${result.language}`)}
          </Badge>
        )}
        {result.origin != null && (
          <Badge variant="light" color="grape">
            {t(SUBTITLE_ORIGIN_KEYS[result.origin])}
          </Badge>
        )}
        {result.translated && (
          <Badge variant="light" color="violet">
            {t("result.subtitle.translated")}
          </Badge>
        )}
        {written.length > 0 && (
          <Badge variant="light" color="teal">
            {t("result.subtitle.files.written", { count: written.length })}
          </Badge>
        )}
        {skippedFiles.length > 0 && (
          <Badge variant="light" color="gray">
            {t("result.subtitle.files.skipped", { count: skippedFiles.length })}
          </Badge>
        )}
        {failedFiles.length > 0 && (
          <Badge variant="light" color="red">
            {t("result.subtitle.files.failed", { count: failedFiles.length })}
          </Badge>
        )}
      </Group>
      {result.translated && written.length > 0 && (
        <Group gap="xs">
          <Button
            size="xs"
            variant="light"
            leftSection={<IconFileText size={14} />}
            onClick={() =>
              void navigate({
                to: "/tasks/$taskId",
                params: { taskId: String(taskId) },
                search: { tab: "compare" },
              })
            }
          >
            {t("result.subtitle.viewCompare")}
          </Button>
        </Group>
      )}
      {rawLanguage != null && (
        <Text size="xs" c="dimmed">
          {t("result.subtitle.rawLanguage", { value: rawLanguage })}
        </Text>
      )}
      {result.skipped != null && (
        <Text size="sm" c="dimmed">
          {t(`result.subtitle.skip.${result.skipped}`)}
        </Text>
      )}
      {files.length > 0 && (
        <Stack gap={4}>
          {files.map((file) => (
            <SubtitleFileRow key={file.media_file_id} file={file} />
          ))}
        </Stack>
      )}
    </Stack>
  );
}

function SubtitleFileRow({ file }: { file: SubtitleFileOutcome }) {
  const { t } = useTranslation("tasks");
  // skipped 的原因是结构化枚举 (当前仅 "existing"), failed 的是原始错误文本.
  const reasonText =
    file.status === "skipped" && file.reason === "existing"
      ? t("result.subtitle.reason.existing")
      : file.reason;

  return (
    <Group gap="xs" wrap="nowrap" align="baseline">
      <Badge
        size="sm"
        variant="light"
        color={subtitleFileColor(file.status)}
        style={{ flexShrink: 0 }}
      >
        {t(`result.subtitle.fileStatus.${file.status}`)}
      </Badge>
      <div style={{ minWidth: 0 }}>
        {file.path != null ? (
          <>
            <Text size="sm" ff="monospace" style={{ wordBreak: "break-all" }}>
              {file.path}
            </Text>
            <Text size="xs" c="dimmed">
              #{file.media_file_id}
            </Text>
          </>
        ) : (
          <Text size="sm" c="dimmed">
            #{file.media_file_id}
          </Text>
        )}
      </div>
      {reasonText != null && (
        <Text
          size="sm"
          c={file.status === "failed" ? "red" : "dimmed"}
          style={{ wordBreak: "break-word" }}
        >
          {reasonText}
        </Text>
      )}
    </Group>
  );
}

function subtitleFileColor(status: SubtitleFileOutcome["status"]): string {
  switch (status) {
    case "written":
      return "teal";
    case "skipped":
      return "gray";
    case "failed":
      return "red";
    default:
      return assertNever(status, "SubtitleFileOutcome.status");
  }
}

function BenchmarkFigures({
  result,
}: {
  result: Extract<TaskResult, { type: "semantic_benchmark" }>;
}) {
  const { t } = useTranslation("tasks");
  return (
    <>
      <Text size="sm">
        {t("benchmark.imagesPerSecond", { value: result.images_per_second.toFixed(1) })}
      </Text>
      <Text size="sm">{t("benchmark.queryMs", { value: result.query_ms.toFixed(1) })}</Text>
      <Text size="sm" c="dimmed">
        {t("benchmark.samples", { count: result.samples })}
      </Text>
    </>
  );
}

function ResultHeadline({
  headline,
  failed,
}: {
  headline: string | null | undefined;
  failed: boolean;
}) {
  const { t } = useTranslation("tasks");

  if (headline == null) {
    return null;
  }

  return failed ? (
    <Alert
      color="red"
      variant="light"
      icon={<IconAlertCircle size={16} />}
      title={t("result.headline")}
    >
      <Text size="sm" style={{ whiteSpace: "pre-wrap" }}>
        {headline}
      </Text>
    </Alert>
  ) : (
    <Text size="sm" style={{ whiteSpace: "pre-wrap" }}>
      {headline}
    </Text>
  );
}

function MetadataLink({ metadataId }: { metadataId: number | null }) {
  const { t } = useTranslation("tasks");

  if (metadataId == null) {
    return null;
  }

  return (
    <Group gap="sm" wrap="nowrap">
      <ThemeIcon size="md" radius="md" variant="light" color="teal">
        <IconExternalLink size={14} />
      </ThemeIcon>
      <div style={{ minWidth: 0 }}>
        <Text size="xs" c="dimmed" lh={1.3}>
          {t("result.metadata")}
        </Text>
        <Link
          to="/meta/$metadataId"
          params={{ metadataId: String(metadataId) }}
          style={{ textDecoration: "none" }}
        >
          <Text component="span" size="sm" fw={600} c="var(--mantine-color-anchor)">
            {t("result.viewMetadata", { id: metadataId })}
          </Text>
        </Link>
      </div>
    </Group>
  );
}

function ActorLink({ actorId }: { actorId: number | null | undefined }) {
  const { t } = useTranslation("tasks");

  if (actorId == null) {
    return null;
  }

  return (
    <Group gap="sm" wrap="nowrap">
      <ThemeIcon size="md" radius="md" variant="light" color="teal">
        <IconUser size={14} />
      </ThemeIcon>
      <div style={{ minWidth: 0 }}>
        <Text size="xs" c="dimmed" lh={1.3}>
          {t("result.actor")}
        </Text>
        <Link
          to="/actors/$actorId"
          params={{ actorId: String(actorId) }}
          style={{ textDecoration: "none" }}
        >
          <Text component="span" size="sm" fw={600} c="var(--mantine-color-anchor)">
            {t("result.viewActor", { id: actorId })}
          </Text>
        </Link>
      </div>
    </Group>
  );
}

function EmptyHint({ visible }: { visible: boolean }) {
  const { t } = useTranslation("tasks");

  if (!visible) {
    return null;
  }

  return (
    <Text size="sm" c="dimmed">
      {t("result.successEmpty")}
    </Text>
  );
}

function OrganizeCounts({ result }: { result: OrganizeResult }) {
  const { t } = useTranslation("tasks");

  return (
    <Group gap="xs">
      <Badge color="teal" variant="light">
        {t("result.organize.organized", { count: result.organized })}
      </Badge>
      {result.skipped > 0 ? (
        <Badge color="gray" variant="light">
          {t("result.organize.skipped", { count: result.skipped })}
        </Badge>
      ) : null}
      {result.conflicted > 0 ? (
        <Badge color="orange" variant="light">
          {t("result.organize.conflicted", { count: result.conflicted })}
        </Badge>
      ) : null}
      {result.failed > 0 ? (
        <Badge color="red" variant="light">
          {t("result.organize.failed", { count: result.failed })}
        </Badge>
      ) : null}
      {result.pruned_dirs > 0 ? (
        <Badge color="gray" variant="light">
          {t("result.organize.prunedDirs", { count: result.pruned_dirs })}
        </Badge>
      ) : null}
    </Group>
  );
}

function OrganizeConflicts({ result }: { result: OrganizeResult }) {
  const { t } = useTranslation("tasks");
  const conflicts = result.conflicts;

  if (conflicts.length === 0) {
    return null;
  }

  // 结果里的条目是 conflicted 计数的前缀, 差额只留在任务日志里.
  const dropped = result.conflicted - conflicts.length;

  return (
    <Stack gap={6}>
      <Group gap={6} wrap="nowrap">
        <ThemeIcon size={22} radius="sm" variant="light" color="orange">
          <IconAlertTriangle size={14} />
        </ThemeIcon>
        <Text size="sm" fw={600}>
          {t("result.organize.conflicts")}
        </Text>
      </Group>
      <Stack gap="xs">
        {conflicts.map((conflict) => (
          <div key={`${conflict.path}\u0000${conflict.target}`} style={{ minWidth: 0 }}>
            <Text size="xs" style={{ wordBreak: "break-all" }}>
              {conflict.path}
            </Text>
            <Text size="xs" c="dimmed" style={{ wordBreak: "break-all" }}>
              {conflict.target}
            </Text>
            <Text size="xs" c="orange">
              {t(`result.organize.reason.${conflict.reason}`)}
            </Text>
          </div>
        ))}
      </Stack>
      {dropped > 0 ? (
        <Text size="xs" c="dimmed">
          {t("result.organize.conflictsTruncated", { count: dropped })}
        </Text>
      ) : null}
    </Stack>
  );
}

function OutcomeGroups({ outcomes }: { outcomes: SiteOutcomeRecord[] }) {
  return (
    <>
      {groupByOutcome(outcomes).map(({ kind, rows }) => (
        <OutcomeGroup key={kind} kind={kind} rows={rows} />
      ))}
    </>
  );
}

function OutcomeGroup({ kind, rows }: { kind: SiteOutcomeKind; rows: SiteOutcomeRecord[] }) {
  const { t } = useTranslation("tasks");
  const color = outcomeColor(kind);

  return (
    <Stack gap={6}>
      <Group gap={6} wrap="nowrap">
        <ThemeIcon size={22} radius="sm" variant="light" color={color}>
          {outcomeIcon(kind)}
        </ThemeIcon>
        <Text size="sm" fw={600}>
          {t(`result.group.${kind}`)}
        </Text>
        <Text size="xs" c="dimmed">
          {rows.length}
        </Text>
      </Group>

      {kind === "failed" ? (
        <Stack gap={4}>
          {rows.map((row) => (
            <FailedSiteRow key={row.site} row={row} />
          ))}
        </Stack>
      ) : (
        <Group gap={6}>
          {rows.map((row) => (
            <Badge key={row.site} size="sm" variant="light" color={color} tt="none" radius="sm">
              {row.site}
            </Badge>
          ))}
        </Group>
      )}
    </Stack>
  );
}

function FailedSiteRow({ row }: { row: SiteOutcomeRecord }) {
  const { t } = useTranslation("tasks");
  // 原因/状态码/详情均为结构化字段, 不做任何文本解析.
  const reasonText = row.reason != null ? t(`reason.${row.reason}`) : null;
  const statusText = row.http_status != null ? `HTTP ${row.http_status}` : null;
  const primary = reasonText ?? statusText ?? row.detail ?? t("result.detail.unknown");
  const suffix = row.detail && (reasonText || statusText) ? ` · ${row.detail}` : "";

  return (
    <Group gap="xs" wrap="nowrap" align="baseline">
      <Text size="sm" ff="monospace" style={{ flexShrink: 0, minWidth: "4.5rem" }}>
        {row.site}
      </Text>
      <Text size="sm" c="dimmed" style={{ wordBreak: "break-word" }}>
        {primary}
        {suffix}
      </Text>
      {row.detail_truncated ? (
        <Badge size="xs" variant="light" color="gray" tt="none" style={{ flexShrink: 0 }}>
          {t("result.detailTruncated")}
        </Badge>
      ) : null}
    </Group>
  );
}

function groupByOutcome(
  outcomes: SiteOutcomeRecord[],
): { kind: SiteOutcomeKind; rows: SiteOutcomeRecord[] }[] {
  const buckets: Record<SiteOutcomeKind, SiteOutcomeRecord[]> = {
    failed: [],
    ok: [],
    cache_hit: [],
  };
  for (const row of outcomes) {
    buckets[row.outcome].push(row);
  }
  return SITE_OUTCOME_KINDS.filter((kind) => buckets[kind].length > 0).map((kind) => ({
    kind,
    rows: buckets[kind].toSorted((a, b) => a.site.localeCompare(b.site)),
  }));
}

function outcomeColor(outcome: SiteOutcomeKind): string {
  switch (outcome) {
    case "failed":
      return "red";
    case "ok":
      return "green";
    case "cache_hit":
      return "gray";
    default:
      return assertNever(outcome);
  }
}

function outcomeIcon(outcome: SiteOutcomeKind) {
  switch (outcome) {
    case "failed":
      return <IconAlertCircle size={12} />;
    case "ok":
      return <IconCheck size={12} />;
    case "cache_hit":
      return <IconDatabase size={12} />;
    default:
      return assertNever(outcome);
  }
}
