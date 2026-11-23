import { Button, Group, Text } from "@mantine/core";
import { IconPlayerPlay } from "@tabler/icons-react";
import { useMutation } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { probeBackendEndpoint } from "@/client";
import type { BrowserBackendName } from "@/client/types.gen";

interface ProbeButtonProps {
  /** 后端枚举名 (solver / cdp), 与后端 schema 的 `x-probe-backend` 一致. */
  backend: BrowserBackendName;
  /** 当前输入框里的地址; 空串时不发请求. */
  url: string;
}

/**
 * 地址字段旁的「测试」按钮: 按当前输入值探测一次, 不读也不写已保存配置.
 *
 * 结论就地显示 —— 可用给出版本, 不可用给环境抛出的原文 (连接失败 / 应答错误),
 * 不做本地化: 原文本身就是排障要看的细节.
 */
export function ProbeButton({ backend, url }: ProbeButtonProps) {
  const { t } = useTranslation("networkCheck");
  const mutation = useMutation({
    mutationFn: async () => {
      const resp = await probeBackendEndpoint({
        body: { backend, url },
      });
      return resp.data;
    },
  });

  const trimmed = url.trim();

  return (
    <Group gap="xs" wrap="nowrap" align="center">
      <Button
        type="button"
        variant="outline"
        size="compact-sm"
        leftSection={<IconPlayerPlay size={14} />}
        loading={mutation.isPending}
        disabled={trimmed.length === 0}
        onClick={() => mutation.mutate()}
      >
        {t("probe.test")}
      </Button>
      {mutation.data && (
        <Text size="xs" c={mutation.data.available ? "teal" : "red"}>
          {mutation.data.available
            ? t("probe.available", { detail: mutation.data.detail ?? "" })
            : (mutation.data.detail ?? t("probe.unavailable"))}
        </Text>
      )}
      {mutation.isError && (
        <Text size="xs" c="red">
          {t("probe.requestFailed")}
        </Text>
      )}
    </Group>
  );
}
