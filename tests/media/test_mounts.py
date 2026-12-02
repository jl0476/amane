"""网盘挂载判定与落盘闸 (media/mounts.py): 探测表测试 + 令牌桶速率行为."""

from pathlib import Path

import pytest

from amane.media import mounts


@pytest.fixture
def mount_table(monkeypatch: pytest.MonkeyPatch):
    """注入受控挂载表, 返回更新函数."""

    def _set(rows: list[tuple[str, str]]) -> None:
        monkeypatch.setattr(mounts, "_mount_table", lambda: tuple(rows))

    return _set


@pytest.mark.parametrize(
    ("rows", "path", "expected"),
    [
        pytest.param([("/mnt/115", "cloudfs")], "/mnt/115/下载/a.mp4", True, id="cloudfs 挂载命中"),
        pytest.param([("/mnt/115", "fuse.rclone")], "/mnt/115/a.mp4", True, id="fuse 前缀命中"),
        pytest.param([("/mnt/115", "nfs4")], "/mnt/115/a.mp4", True, id="nfs 命中"),
        pytest.param([("/", "ext4")], "/mnt/115/a.mp4", False, id="本地盘不误判"),
        pytest.param([("/data", "ext4")], "/data/apps/x", False, id="本地数据目录"),
        pytest.param([("/mnt/115", "ext4")], "/mnt/other/a.mp4", False, id="另一挂载点不命中"),
    ],
)
def test_is_remote_mount(mount_table, rows: list[tuple[str, str]], path: str, expected: bool, tmp_path: Path) -> None:
    mount_table(rows)
    assert mounts.is_remote_mount(Path(path)) is expected


def test_parse_mounts_restores_escapes() -> None:
    """/proc/mounts 的空格八进制转义 (\040) 须还原成真实路径."""
    rows = mounts._parse_mounts(["none /mnt/my\\040disk cloudfs 0 0"])
    assert rows == (("/mnt/my disk", "cloudfs"),)


def test_gate_serializes_writes_by_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    """闸按间隔串行放行: 相邻两次等待各占一个间隔槽."""
    gate = mounts.RemoteWriteGate()
    gate.configure(0.5)
    clock = {"t": 100.0}
    sleeps: list[float] = []
    monkeypatch.setattr(mounts.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(mounts.time, "sleep", lambda s: (sleeps.append(s), clock.__setitem__("t", clock["t"] + s)))

    gate.acquire()  # 首个立即放行
    gate.acquire()  # 第二个须等 0.5
    gate.acquire()  # 第三个再等 0.5

    assert sleeps == [0.5, 0.5]


def test_gate_zero_interval_passes_through(monkeypatch: pytest.MonkeyPatch) -> None:
    """interval=0 (不限流) 时不产生任何等待."""
    gate = mounts.RemoteWriteGate()
    gate.configure(0)
    sleeps: list[float] = []
    monkeypatch.setattr(mounts.time, "monotonic", lambda: 0.0)
    monkeypatch.setattr(mounts.time, "sleep", lambda s: sleeps.append(s))
    for _ in range(3):
        gate.acquire()
    assert sleeps == []


def test_gate_configure_uses_latest_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    """configure 更新后续放行间隔; 负值按 0 处理."""
    gate = mounts.RemoteWriteGate()
    sleeps: list[float] = []
    clock = {"t": 0.0}
    monkeypatch.setattr(mounts.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(mounts.time, "sleep", lambda s: (sleeps.append(s), clock.__setitem__("t", clock["t"] + s)))

    gate.configure(-1)
    gate.acquire()  # interval 0: 立即放行
    gate.configure(1.0)
    gate.acquire()  # 前一槽即刻可用, 仍立即放行; 再下一次才落 1.0 槽
    gate.acquire()
    assert sleeps == [1.0]
