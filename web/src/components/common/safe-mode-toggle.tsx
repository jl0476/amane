import { IconEye, IconEyeOff } from "@tabler/icons-react";
import { useTranslation } from "react-i18next";
import { HintedActionIcon } from "@/components/common/hinted-action-icon";
import { useSafeModeStore } from "@/stores/safe-mode";

/**
 * 安全模式开关: 顶栏的一个图标按钮.
 *
 * 开启时界面上的图片全部模糊、视频不能播放; 关闭即恢复. 状态只存在本机浏览器里
 * (见 `stores/safe-mode.ts`), 换浏览器或清除站点数据后回到关闭.
 *
 * 模糊的生效由 store 一并处理 (写根元素标记), 因此切换与模糊同帧 —— 关掉开关后的
 * 一瞬不会仍是模糊的.
 */
export function SafeModeToggle() {
  const { t } = useTranslation("common");
  const safeMode = useSafeModeStore((s) => s.safeMode);
  const toggleSafeMode = useSafeModeStore((s) => s.toggleSafeMode);

  return (
    <HintedActionIcon
      variant="subtle"
      color={safeMode ? "brand" : "gray"}
      size="lg"
      onClick={toggleSafeMode}
      label={t(safeMode ? "safeMode.on" : "safeMode.off")}
    >
      {safeMode ? <IconEyeOff size={18} /> : <IconEye size={18} />}
    </HintedActionIcon>
  );
}
