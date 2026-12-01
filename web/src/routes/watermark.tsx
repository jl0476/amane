import { useQuery } from "@tanstack/react-query";
import { createFileRoute } from "@tanstack/react-router";
import {
  Alert,
  Button,
  Checkbox,
  Group,
  Loader,
  NumberInput,
  Paper,
  SegmentedControl,
  Select,
  Slider,
  Stack,
  Switch,
  Text,
  TextInput,
  Title,
} from "@mantine/core";
import { IconAlertCircle, IconPhoto } from "@tabler/icons-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  listLibrariesOptions,
  listMetadataOptions,
  listWatermarkStylesOptions,
} from "@/client/@tanstack/react-query.gen";
import type { WatermarkConfig, WatermarkCorner, WatermarkKind } from "@/client/types.gen";
import { useConfig, useUpdateConfig } from "@/hooks/use-config";
import { useNarrowViewport } from "@/hooks/use-narrow-viewport";
import { apiFetch } from "@/lib/api-token";
import { extractErrorMessage } from "@/lib/api-error";

export const Route = createFileRoute("/watermark")({
  component: WatermarkPage,
});

/** 预览相位四元组的界面形态: mosaic 用单选语义 (破解 / 流出互斥), 与 WatermarkPreviewPhase 同构. */
interface PreviewPhase {
  has_subtitle: boolean;
  uncensored: boolean;
  mosaic: "cracked" | "leaked" | null;
  definition: string | null;
}

const KINDS: WatermarkKind[] = ["subtitle", "uncensored", "cracked", "leaked", "definition"];
const CORNERS: WatermarkCorner[] = ["auto", "top_left", "top_right", "bottom_left", "bottom_right"];
const TARGETS: Array<NonNullable<WatermarkConfig["targets"]>[number]> = [
  "thumb",
  "poster",
  "fanart",
];
/** 内置章图覆盖的分辨率档 (media/watermarks/*.png); 预览相位按此枚举. */
const DEFINITIONS = ["480p", "720p", "1080p", "1440p", "4k", "8k", "hd", "sd"];

/** 预览防抖: 滑块拖动时不必每档都发请求. */
const PREVIEW_DEBOUNCE_MS = 350;

function defaultPhase(): PreviewPhase {
  return { has_subtitle: false, uncensored: false, mosaic: null, definition: null };
}

function defaultConfig(): WatermarkConfig {
  return {
    enabled: false,
    scale: 0.08,
    kinds: { subtitle: true, uncensored: true, cracked: true, leaked: true, definition: true },
    corners: {
      subtitle: "auto",
      uncensored: "auto",
      cracked: "auto",
      leaked: "auto",
      definition: "auto",
    },
    layout: "stack",
    offset_x: 0,
    offset_y: 0,
    gap: null,
    start: 0,
    targets: ["poster", "thumb"],
    style: "default",
    custom_folder: null,
  };
}

function WatermarkPage() {
  const { t } = useTranslation("settings");
  const narrow = useNarrowViewport("md");
  const { data: config, isLoading: configLoading, error: configError } = useConfig();
  const updateConfig = useUpdateConfig();

  // 表单态与初始值分开留: 初始值既做「放弃更改」的回退, 也做 dirty 判定.
  const [form, setForm] = useState<WatermarkConfig | null>(null);
  const [saved, setSaved] = useState<WatermarkConfig | null>(null);
  const [phase, setPhase] = useState<PreviewPhase>(defaultPhase);
  const [sourceUrl, setSourceUrl] = useState<string | null>(null);
  const [libraryId, setLibraryId] = useState<number | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);

  // 配置加载完成后初始化一次; 保存成功后的缓存刷新不回写表单 (用户可能已继续编辑).
  const bootstrapped = useRef(false);
  useEffect(() => {
    if (bootstrapped.current || configLoading || config == null) return;
    bootstrapped.current = true;
    const watermark = (config as Record<string, WatermarkConfig>)["watermark"] ?? defaultConfig();
    setForm(structuredClone(watermark));
    setSaved(structuredClone(watermark));
  }, [config, configLoading]);

  const { data: libraries } = useQuery(listLibrariesOptions());
  // 默认值渲染期派生 (首个库 / 首张样图), 不用 effect 回写 state.
  const effectiveLibraryId = libraryId ?? libraries?.items?.[0]?.id ?? null;

  // 预览源图从真实条目取: 预览要近似整理产物, 占位图看不出章的真实观感.
  const { data: samples } = useQuery(listMetadataOptions({ query: { limit: 50 } }));
  const { data: styleCatalog } = useQuery(listWatermarkStylesOptions());
  const styleLabel = useCallback(
    (name: string): string => {
      const known: Record<string, string> = {
        default: t("fields.watermark.style.options.default"),
        clean1: t("fields.watermark.style.options.clean1"),
        clean2: t("fields.watermark.style.options.clean2"),
        oldred: t("fields.watermark.style.options.oldred"),
        oldgreen: t("fields.watermark.style.options.oldgreen"),
      };
      return known[name] ?? name;
    },
    [t],
  );
  const styleOptions = useMemo(
    () => [
      { value: "default", label: styleLabel("default") },
      ...(styleCatalog?.styles ?? [])
        .filter((s) => s.name !== "default")
        .map((s) => ({ value: s.name, label: styleLabel(s.name) })),
    ],
    [styleCatalog, styleLabel],
  );
  const sampleOptions = (samples?.items ?? [])
    .filter((item) => (item.thumb_urls?.length ?? 0) > 0 || (item.poster_urls?.length ?? 0) > 0)
    .map((item) => ({
      // 预览源优先 poster (干净原图): thumb 已叠过水印, 叠加预览会双重水印.
      value: item.poster_urls?.[0] ?? item.thumb_urls![0]!,
      label: item.number ?? String(item.id),
    }));
  const effectiveSourceUrl = sourceUrl ?? sampleOptions[0]?.value ?? null;

  const dirty = form != null && saved != null && JSON.stringify(form) !== JSON.stringify(saved);

  // 实时预览: 表单值直接随请求下发 (未保存也能看效果), 防抖合并连续调整.
  useEffect(() => {
    if (form == null || effectiveLibraryId == null || effectiveSourceUrl == null) return;
    const ac = new AbortController();
    const timer = window.setTimeout(() => {
      setPreviewing(true);
      setPreviewError(null);
      void (async () => {
        try {
          const res = await apiFetch(`/api/libraries/${effectiveLibraryId}/preview/watermark`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              url: effectiveSourceUrl,
              phase: {
                has_subtitle: phase.has_subtitle,
                uncensored: phase.uncensored,
                mosaic: phase.mosaic,
                definition: phase.definition,
              },
              config: form,
            }),
            signal: ac.signal,
          });
          if (!res.ok) {
            const detail = (await res.json().catch(() => null)) as { detail?: string } | null;
            throw new Error(detail?.detail ?? `HTTP ${res.status}`);
          }
          const blob = await res.blob();
          const url = URL.createObjectURL(blob);
          setPreviewUrl((old) => {
            if (old != null) URL.revokeObjectURL(old);
            return url;
          });
          setPreviewError(null);
        } catch (err) {
          if (!ac.signal.aborted)
            setPreviewError(extractErrorMessage(err, t("watermarkPage.previewError")));
        } finally {
          if (!ac.signal.aborted) setPreviewing(false);
        }
      })();
    }, PREVIEW_DEBOUNCE_MS);
    return () => {
      ac.abort();
      window.clearTimeout(timer);
    };
  }, [form, phase, effectiveSourceUrl, effectiveLibraryId, t]);

  const patch = useCallback((values: Partial<WatermarkConfig>) => {
    setForm((old) => (old == null ? old : { ...old, ...values }));
  }, []);

  const patchKind = useCallback((kind: WatermarkKind, value: boolean) => {
    setForm((old) => (old == null ? old : { ...old, kinds: { ...old.kinds, [kind]: value } }));
  }, []);

  const patchCorner = useCallback((kind: WatermarkKind, value: WatermarkCorner) => {
    setForm((old) => (old == null ? old : { ...old, corners: { ...old.corners, [kind]: value } }));
  }, []);

  const patchTarget = useCallback((target: (typeof TARGETS)[number], value: boolean) => {
    setForm((old) => {
      if (old == null) return old;
      const current = new Set(old.targets ?? []);
      if (value) current.add(target);
      else current.delete(target);
      return { ...old, targets: TARGETS.filter((item) => current.has(item)) };
    });
  }, []);

  const save = useCallback(() => {
    if (form == null) return;
    updateConfig.mutate(
      { body: { watermark: form } },
      {
        onSuccess: () => setSaved(structuredClone(form)),
      },
    );
  }, [form, updateConfig]);

  const reset = useCallback(() => {
    if (saved != null) setForm(structuredClone(saved));
  }, [saved]);

  if (configError != null) {
    return (
      <Stack gap="md" maw={1120} mx="auto" w="100%">
        <Title order={2}>{t("watermarkPage.title")}</Title>
        <Alert icon={<IconAlertCircle size={18} />} color="red" variant="light">
          {extractErrorMessage(configError, t("config.loadError"))}
        </Alert>
      </Stack>
    );
  }

  if (configLoading || form == null) {
    return (
      <Stack h={200} justify="center" align="center">
        <Loader size="sm" />
      </Stack>
    );
  }

  const kindOptions = KINDS.map((kind) => ({
    value: kind,
    label: t(`fields.watermark.kinds.options.${kind}`),
  }));

  return (
    <Stack gap="md" pb={160}>
      <Group justify="space-between" wrap="nowrap">
        <Stack gap={4}>
          <Title order={2}>{t("watermarkPage.title")}</Title>
          <Text c="dimmed" size="sm">
            {t("watermarkPage.subtitle")}
          </Text>
        </Stack>
        <Group gap="xs" wrap="nowrap">
          {dirty && (
            <Text c="orange" size="sm">
              {t("watermarkPage.dirty")}
            </Text>
          )}
          <Button variant="default" onClick={reset} disabled={!dirty}>
            {t("watermarkPage.reset")}
          </Button>
          <Button onClick={save} loading={updateConfig.isPending} disabled={!dirty}>
            {t("watermarkPage.save")}
          </Button>
        </Group>
      </Group>

      <Group align="flex-start" gap="lg" wrap={narrow ? "wrap" : "nowrap"}>
        <Paper withBorder p="md" w={narrow ? "100%" : 400} style={{ flexShrink: 0 }}>
          <Stack gap="md">
            <Switch
              label={t("fields.watermark.enabled.label")}
              checked={form.enabled ?? false}
              onChange={(event) => patch({ enabled: event.currentTarget.checked })}
            />
            <Stack gap={4}>
              <Text size="sm" fw={500}>
                {t("fields.watermark.layout.label")}
              </Text>
              <SegmentedControl
                data={[
                  { value: "stack", label: t("fields.watermark.layout.options.stack") },
                  { value: "clockwise", label: t("fields.watermark.layout.options.clockwise") },
                ]}
                value={form.layout ?? "stack"}
                onChange={(value) => patch({ layout: value as WatermarkConfig["layout"] })}
                fullWidth
              />
            </Stack>
            {(form.layout ?? "stack") === "clockwise" && (
              <Select
                label={t("fields.watermark.start.label")}
                description={t("fields.watermark.start.description")}
                data={[
                  { value: "0", label: t("watermarkPage.corners.top_left") },
                  { value: "1", label: t("watermarkPage.corners.top_right") },
                  { value: "2", label: t("watermarkPage.corners.bottom_right") },
                  { value: "3", label: t("watermarkPage.corners.bottom_left") },
                ]}
                value={String(form.start ?? 0)}
                onChange={(value) => patch({ start: Number(value) })}
                allowDeselect={false}
              />
            )}
            <Stack gap={4}>
              <Slider
                min={0.03}
                max={0.25}
                step={0.01}
                value={form.scale ?? 0.08}
                onChange={(value) => patch({ scale: value })}
              />
              <Text size="xs" c="dimmed">
                {t("fields.watermark.scale.label")} ({form.scale ?? 0.08}) —{" "}
                {t("fields.watermark.scale.description")}
              </Text>
            </Stack>
            <Group gap="sm" wrap="nowrap">
              <NumberInput
                label={t("fields.watermark.offset_x.label")}
                min={0}
                value={form.offset_x ?? 0}
                onChange={(value) => patch({ offset_x: Number(value) || 0 })}
                style={{ flex: 1 }}
              />
              <NumberInput
                label={t("fields.watermark.offset_y.label")}
                min={0}
                value={form.offset_y ?? 0}
                onChange={(value) => patch({ offset_y: Number(value) || 0 })}
                style={{ flex: 1 }}
              />
              <NumberInput
                label={t("fields.watermark.gap.label")}
                description={t("fields.watermark.gap.description")}
                min={0}
                value={form.gap ?? ""}
                onChange={(value) =>
                  patch({ gap: value === "" || value == null ? null : Number(value) })
                }
                style={{ flex: 1 }}
              />
            </Group>

            <Checkbox.Group
              label={t("fields.watermark.targets.label")}
              value={form.targets ?? []}
              onChange={() => {}}
            >
              <Group gap="xs">
                {TARGETS.map((target) => (
                  <Checkbox
                    key={target}
                    value={target}
                    label={t(`fields.watermark.targets.$.options.${target}`)}
                    checked={(form.targets ?? []).includes(target)}
                    onChange={(event) => patchTarget(target, event.currentTarget.checked)}
                  />
                ))}
              </Group>
            </Checkbox.Group>

            <Stack gap="xs">
              <Text size="sm" fw={500}>
                {t("fields.watermark.kinds.label")}
              </Text>
              {kindOptions.map((kind) => (
                <Switch
                  key={kind.value}
                  label={kind.label}
                  checked={form.kinds?.[kind.value as WatermarkKind] ?? true}
                  onChange={(event) =>
                    patchKind(kind.value as WatermarkKind, event.currentTarget.checked)
                  }
                />
              ))}
            </Stack>

            <Stack gap="xs">
              <Text size="sm" fw={500}>
                {t("fields.watermark.corners.label")}
              </Text>
              {kindOptions.map((kind) => (
                <Select
                  key={kind.value}
                  label={kind.label}
                  data={CORNERS.map((corner) => ({
                    value: corner,
                    label:
                      corner === "auto"
                        ? t("fields.watermark.corners.$.options.auto")
                        : t(`fields.watermark.corners.$.options.${corner}`),
                  }))}
                  value={form.corners?.[kind.value as WatermarkKind] ?? "auto"}
                  onChange={(value) =>
                    patchCorner(kind.value as WatermarkKind, (value ?? "auto") as WatermarkCorner)
                  }
                  allowDeselect={false}
                />
              ))}
            </Stack>

            <Select
              label={t("fields.watermark.style.label")}
              description={t("fields.watermark.style.description")}
              data={styleOptions}
              value={form.style ?? "default"}
              onChange={(value) => patch({ style: value ?? "default" })}
              allowDeselect={false}
            />
            <Select
              label={t("fields.watermark.resolutionStyle.label")}
              description={t("fields.watermark.resolutionStyle.description")}
              data={styleOptions}
              value={form.resolution_style ?? "default"}
              onChange={(value) => patch({ resolution_style: value ?? "default" })}
              allowDeselect={false}
            />
            <TextInput
              label={t("fields.watermark.custom_folder.label")}
              description={t("fields.watermark.custom_folder.description")}
              value={form.custom_folder ?? ""}
              onChange={(event) => patch({ custom_folder: event.currentTarget.value || null })}
            />
          </Stack>
        </Paper>

        <Paper
          withBorder
          p="md"
          style={
            narrow
              ? { flex: 1, minWidth: 0 }
              : // sticky: 左列表单远长于预览, 滚动时预览保持可见而非跟滚到看不见
                { flex: 1, minWidth: 0, position: "sticky", top: 72, alignSelf: "flex-start" }
          }
        >
          <Stack gap="md">
            <Group gap="sm" wrap={narrow ? "wrap" : "nowrap"}>
              <Select
                label={t("watermarkPage.previewLibrary")}
                data={(libraries?.items ?? []).map((library) => ({
                  value: String(library.id),
                  label: library.name,
                }))}
                value={effectiveLibraryId == null ? null : String(effectiveLibraryId)}
                onChange={(value) => setLibraryId(value == null ? null : Number(value))}
                allowDeselect={false}
                style={{ flex: 1 }}
              />
              <Select
                label={t("watermarkPage.previewSource")}
                leftSection={<IconPhoto size={14} />}
                data={sampleOptions}
                value={effectiveSourceUrl}
                onChange={(value) => setSourceUrl(value)}
                searchable
                style={{ flex: 2 }}
              />
            </Group>

            <Group gap="sm" wrap={narrow ? "wrap" : "nowrap"}>
              <Checkbox
                label={t("watermarkPage.phaseOptions.subtitle")}
                checked={phase.has_subtitle}
                onChange={(event) => {
                  // updater 延迟执行, 届时 React 已置空 event.currentTarget, 须同步取值
                  const { checked } = event.currentTarget;
                  setPhase((old) => ({ ...old, has_subtitle: checked }));
                }}
              />
              <Checkbox
                label={t("watermarkPage.phaseOptions.uncensored")}
                checked={phase.uncensored}
                onChange={(event) => {
                  const { checked } = event.currentTarget;
                  setPhase((old) => ({ ...old, uncensored: checked }));
                }}
              />
              <Checkbox
                label={t("watermarkPage.phaseOptions.cracked")}
                checked={phase.mosaic === "cracked"}
                onChange={(event) => {
                  const { checked } = event.currentTarget;
                  setPhase((old) => ({ ...old, mosaic: checked ? "cracked" : null }));
                }}
              />
              <Checkbox
                label={t("watermarkPage.phaseOptions.leaked")}
                checked={phase.mosaic === "leaked"}
                onChange={(event) => {
                  const { checked } = event.currentTarget;
                  setPhase((old) => ({ ...old, mosaic: checked ? "leaked" : null }));
                }}
              />
              <Select
                label={t("watermarkPage.phaseDefinition")}
                data={[
                  { value: "", label: t("watermarkPage.definitionNone") },
                  ...DEFINITIONS.map((def) => ({ value: def, label: def.toUpperCase() })),
                ]}
                value={phase.definition ?? ""}
                onChange={(value) =>
                  setPhase((old) => ({ ...old, definition: value === "" ? null : value }))
                }
                allowDeselect={false}
                w={140}
              />
              <Button
                variant="light"
                onClick={() =>
                  setPhase({
                    has_subtitle: true,
                    uncensored: true,
                    mosaic: "cracked",
                    definition: "4k",
                  })
                }
              >
                {t("watermarkPage.showAll")}
              </Button>
            </Group>

            <Stack align="center" justify="center" mih={320}>
              {previewError != null ? (
                <Alert icon={<IconAlertCircle size={18} />} color="red" variant="light" w="100%">
                  {previewError}
                </Alert>
              ) : previewUrl != null ? (
                <img
                  src={previewUrl}
                  alt={t("watermarkPage.preview")}
                  style={{ maxWidth: "100%", maxHeight: 480, objectFit: "contain" }}
                />
              ) : (
                <Text c="dimmed">{t("watermarkPage.previewEmpty")}</Text>
              )}
              {previewing && <Loader size="xs" />}
            </Stack>
          </Stack>
        </Paper>
      </Group>
    </Stack>
  );
}
