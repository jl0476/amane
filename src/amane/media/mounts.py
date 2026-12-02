"""远程挂载判定与网盘落盘闸 (令牌桶).

CloudDrive2 / rclone 等 FUSE 网盘对高频小 IO 敏感: 整理落盘的连续
unlink + copyfile + NFO 写会在几分钟内把挂载打到无响应 (Errno 131,
FUSE 会话失效), 整理任务随之中断 (2026-12-02 任务 955 实证).

闸的模型 (设计规格 2026-12-02 网盘整理落盘节流): 进程级单桶, 速率 =
1/间歇秒数; 每个落盘操作前 :meth:`RemoteWriteGate.acquire` —— 桶空则
子任务原地等待, 不发起上传. 多个子任务并发落盘时各自拿到错开的时间槽,
网盘写的发起频率被压到配置速率. 本地盘不进闸, 零开销.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path

#: 令牌桶默认间歇秒数; 运行期由 OrganizeCommonConfig.remote_throttle_interval 覆盖.
DEFAULT_INTERVAL = 0.4

_REMOTE_FSTYPES = frozenset(
    {"cloudfs", "rclone", "sshfs", "nfs", "nfs4", "cifs", "smbfs", "davfs", "webdav", "9p", "afs"}
)


def _parse_mounts(lines: Iterable[str]) -> tuple[tuple[str, str], ...]:
    """解析 /proc/mounts 行; 空格等特殊字符的八进制转义 (\040) 还原成真实路径."""
    rows: list[tuple[str, str]] = []
    for line in lines:
        parts = line.split()
        if len(parts) >= 3:
            rows.append((parts[1].replace("\\040", " ").replace("\\134", "\\"), parts[2]))
    return tuple(rows)


@lru_cache(maxsize=1)
def _mount_table() -> tuple[tuple[str, str], ...]:
    """(挂载点, 文件系统类型) 列表; 进程内缓存, 挂载点集合运行期基本不变."""
    try:
        with open("/proc/mounts", encoding="utf-8") as f:
            return _parse_mounts(f)
    except OSError:
        return ()


def is_remote_mount(path: Path) -> bool:
    """路径是否落在远程 / 虚拟文件系统挂载点下 (FUSE 网盘 / NFS / CIFS 等)."""
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    best_mount, best_fs = "", ""
    for mount_point, fstype in _mount_table():
        if resolved.is_relative_to(mount_point) and len(mount_point) > len(best_mount):
            best_mount, best_fs = mount_point, fstype
    return best_fs in _REMOTE_FSTYPES or best_fs.startswith("fuse")


class RemoteWriteGate:
    """网盘落盘令牌桶闸: 相邻两次放行的间隔不小于配置秒数."""

    def __init__(self) -> None:
        self._interval = DEFAULT_INTERVAL
        self._next_slot = 0.0
        self._lock = threading.Lock()

    def configure(self, interval: float) -> None:
        """更新放行间隔; 已排队的槽位不受影响."""
        with self._lock:
            self._interval = max(interval, 0.0)

    def acquire(self) -> None:
        """阻塞直到本操作的允许写出时刻; 间歇为 0 时立即放行."""
        with self._lock:
            now = time.monotonic()
            wait = self._next_slot - now
            self._next_slot = max(now, self._next_slot) + self._interval
        if wait > 0:
            time.sleep(wait)


gate = RemoteWriteGate()
"""进程级单例: 同一网盘实例的 IO 配额由所有库的落盘共享, 不按库拆桶."""
