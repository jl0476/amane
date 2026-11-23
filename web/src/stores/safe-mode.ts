import { create } from "zustand";

/**
 * 安全模式: 界面侧的隐私遮挡, 不涉及服务端.
 *
 * 开启后:
 * - 页面上所有图片统一模糊 (根元素挂 `data-amane-safe-mode`, 样式见 `global.css`);
 * - 视频播放被禁用: 播放面板不发起流探测, 播放器不挂载, 预告片不播放.
 *
 * 只作用于**本机浏览器**: 状态存于 localStorage, 不写服务端配置, 换浏览器即失效.
 * 目的是"给别人看屏幕时不必先关掉应用", 因此不提供全局开关, 也不与其它端同步.
 *
 * 状态**同步**读写 localStorage, 不走 zustand 的 persist 中间件: 那条路径的水合是异步的
 * (`Promise.then` 里才写入 store), 页面刚打开的一瞬会先渲染出清晰图片再被模糊.
 * 安全模式要挡的正是"被人扫一眼", 那一下必须是模糊的.
 */
const STORAGE_KEY = "amane-safe-mode";

interface SafeModeState {
  safeMode: boolean;
  setSafeMode: (safeMode: boolean) => void;
  toggleSafeMode: () => void;
}

/** 读取存储的状态; 未存储、损坏或存储不可用时返回 false (安全模式的缺省是关). */
function readStoredSafeMode(): boolean {
  try {
    return window.localStorage.getItem(STORAGE_KEY) === "true";
  } catch {
    // 无痕模式等场景下存储不可用, 状态仅在本次会话内生效.
    return false;
  }
}

function writeStoredSafeMode(safeMode: boolean): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, String(safeMode));
  } catch {
    // 存储不可用时静默忽略: 状态仍在本会话内生效.
  }
}

/**
 * 把安全模式状态写到根元素上, 由 `global.css` 据此模糊页面上的图片.
 *
 * 标记挂在 `<html>` 而不是某个容器: 剧照大图与灯箱是 Portal 到 `document.body` 的,
 * 容器内的标记覆盖不到它们.
 *
 * 模块加载时即写一次: 本模块被壳组件导入, 早于首次渲染, 页面打开的第一帧就是模糊的.
 */
function applySafeModeAttribute(safeMode: boolean): void {
  if (safeMode) {
    document.documentElement.dataset.amaneSafeMode = "";
  } else {
    delete document.documentElement.dataset.amaneSafeMode;
  }
}

export const useSafeModeStore = create<SafeModeState>((set) => ({
  safeMode: readStoredSafeMode(),
  setSafeMode: (safeMode) => {
    writeStoredSafeMode(safeMode);
    applySafeModeAttribute(safeMode);
    set({ safeMode });
  },
  toggleSafeMode: () =>
    set((s) => {
      const next = !s.safeMode;
      writeStoredSafeMode(next);
      applySafeModeAttribute(next);
      return { safeMode: next };
    }),
}));

applySafeModeAttribute(useSafeModeStore.getState().safeMode);
