import {
  type Icon,
  IconArrowsDiagonal,
  IconCloudUpload,
  IconDatabase,
  IconEraser,
  IconFileText,
  IconFolder,
  IconGauge,
  IconRefresh,
  IconRepeat,
  IconSearch,
  IconSparkles,
  IconTrashX,
  IconUser,
  IconUserEdit,
  IconZoomExclamation,
} from "@tabler/icons-react";
import type {
  TaskBatchAction,
  TaskChildStatusCounts,
  TaskListItem,
  TaskResponse,
  TaskStatus,
  TaskType,
} from "@/client/types.gen";
import { assertNever, exhaustiveRecord } from "@/lib/exhaustive";

/** 任务结果: 详情响应里按类型判别的联合; 用其字段类型, 避免依赖内联联合的名字. */
export type TaskResult = NonNullable<TaskResponse["result"]>;

/** 任务类型 → 图标; 与 TaskType 穷尽对应. */
export const TASK_ICONS: Record<TaskType, Icon> = exhaustiveRecord<TaskType>()({
  refresh: IconRefresh,
  organize: IconFolder,
  cleanup: IconEraser,
  scrape: IconSearch,
  upscale: IconArrowsDiagonal,
  r18_import: IconDatabase,
  actor_scrape: IconUser,
  rescrape: IconRepeat,
  scan_invalid: IconZoomExclamation,
  delete: IconTrashX,
  semantic_index: IconSparkles,
  semantic_benchmark: IconGauge,
  actor_push: IconCloudUpload,
  actor_mapping_sync: IconUserEdit,
  subtitle_fetch: IconFileText,
});

const EMPTY_CHILD_STATUS: Required<TaskChildStatusCounts> = {
  queued: 0,
  running: 0,
  done: 0,
  failed: 0,
};

export function statusColor(status: TaskStatus): string {
  switch (status) {
    case "failed":
      return "red";
    case "done":
      return "teal";
    case "running":
      return "blue";
    case "queued":
      return "gray";
    default:
      return assertNever(status, "TaskStatus");
  }
}

/**
 * 批量动作可执行的状态集, 与后端 `api/support/task_batch.py` 的 `_ACTION_STATUSES` 一致.
 *
 * 前端据此决定行操作菜单的可用态: 状态不在集内的动作**不亮** —— 亮着而后端
 * 静默跳过 (`affected=0, skipped=1`) 只会得到一个计数为 0 的提示, 用户无从判断
 * 是否生效.
 *
 * 键类型是 `TaskBatchAction` (后端动作的联合): 后端新增动作时前端这里**编译报错**,
 * 而不是静默少一个键. 后端改动时此处须同步.
 */
export const TASK_ACTION_STATUSES = {
  cancel: ["queued", "running"],
  retry: ["failed"],
  delete: ["done", "failed"],
} as const satisfies Record<TaskBatchAction, readonly TaskStatus[]>;

/** 某动作在某状态下是否可执行. */
export function taskActionEnabled(action: TaskBatchAction, status: TaskStatus): boolean {
  return (TASK_ACTION_STATUSES[action] as readonly TaskStatus[]).includes(status);
}

export function childCountOf(task: TaskListItem): number {
  return task.child_count ?? 0;
}

export function childStatusOf(task: TaskListItem): Required<TaskChildStatusCounts> {
  const s = task.child_status;
  if (s == null) return EMPTY_CHILD_STATUS;
  return {
    queued: s.queued ?? 0,
    running: s.running ?? 0,
    done: s.done ?? 0,
    failed: s.failed ?? 0,
  };
}
