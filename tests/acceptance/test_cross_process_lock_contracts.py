"""独立验收：跨进程共享读 / 独占写互斥探针（task-12 缺口 5）。

契约锚点：
- docs/novel.md §1 锁：`store.py` 按规范化 `data_dir` 维护进程内读写锁 + 跨进程
  共享/独占文件锁（Windows `LockFileEx`/`UnlockFileEx`；Unix `fcntl.flock`）。
- docs/verification.md §4 验收缺口：现有 `tests/test_novel_cross_process_lock.py`
  只覆盖跨进程独占写阻塞；本文件补真实子进程的共享读-共享读、共享读-独占写、
  独占写-共享读组合，以及释放后可获取。

说明：`store._data_dir_lock(data_dir, shared=...)` 是内部锁协议探针（非公开业务
API），用于验证真实跨进程锁实现；期望值全部为独立字面量，不 import 生产常量。
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[2]

_CHILD_SCRIPT = (
    "import sys\n"
    "from pathlib import Path\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from bookfriend.novel import store\n"
    "data_dir, mode, started_path, acquired_path, hold = sys.argv[2:7]\n"
    "Path(started_path).write_text('started', encoding='utf-8')\n"
    "shared = mode == 'shared'\n"
    "with store._data_dir_lock(data_dir, shared=shared):\n"
    "    Path(acquired_path).write_text('acquired', encoding='utf-8')\n"
    "    if hold == '1':\n"
    "        sys.stdin.readline()\n"
    "print('DONE', flush=True)\n"
)


def _spawn(
    data_dir: Path,
    mode: str,
    started: Path,
    acquired: Path,
    *,
    hold: bool = True,
) -> subprocess.Popen[str]:
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            _CHILD_SCRIPT,
            str(ROOT / "src"),
            str(data_dir),
            mode,
            str(started),
            str(acquired),
            "1" if hold else "0",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=ROOT,
    )
    return proc


def _wait_until(predicate: Callable[[], bool], timeout: float, label: str) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {label}")


def _release(proc: subprocess.Popen[str], *, timeout: float = 10.0) -> None:
    assert proc.stdin is not None
    try:
        proc.stdin.close()
    except OSError:
        pass
    proc.wait(timeout=timeout)


def _force_stop(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    try:
        if proc.stdin is not None:
            proc.stdin.close()
    except OSError:
        pass
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10.0)


def _expect_blocked_until_release(
    tmp_path: Path,
    *,
    holder_mode: str,
    contender_mode: str,
) -> None:
    data_dir = tmp_path / "shared-data"
    data_dir.mkdir()
    holder_started = tmp_path / "holder.started"
    holder_acquired = tmp_path / "holder.acquired"
    contender_started = tmp_path / "contender.started"
    contender_acquired = tmp_path / "contender.acquired"
    processes: list[subprocess.Popen[str]] = []
    try:
        holder = _spawn(
            data_dir, holder_mode, holder_started, holder_acquired
        )
        processes.append(holder)
        _wait_until(
            lambda: holder_acquired.exists(),
            10.0,
            f"{holder_mode} holder lock acquisition",
        )
        assert holder.poll() is None

        contender = _spawn(
            data_dir, contender_mode, contender_started, contender_acquired
        )
        processes.append(contender)
        _wait_until(
            lambda: contender_started.exists(), 10.0, "contender start marker"
        )
        time.sleep(0.6)
        assert not contender_acquired.exists(), (
            f"{contender_mode} acquired while {holder_mode} holder was active"
        )
        assert contender.poll() is None

        _release(holder)
        assert holder.returncode == 0
        _wait_until(
            lambda: contender_acquired.exists(),
            10.0,
            f"{contender_mode} acquisition after {holder_mode} release",
        )
        assert contender.poll() is None

        _release(contender)
        assert contender.returncode == 0
    finally:
        for proc in processes:
            _force_stop(proc)


def test_two_processes_hold_shared_read_lock_concurrently(tmp_path: Path) -> None:
    data_dir = tmp_path / "shared-data"
    data_dir.mkdir()
    first_started = tmp_path / "first.started"
    first_acquired = tmp_path / "first.acquired"
    second_started = tmp_path / "second.started"
    second_acquired = tmp_path / "second.acquired"
    processes: list[subprocess.Popen[str]] = []
    try:
        first = _spawn(data_dir, "shared", first_started, first_acquired)
        processes.append(first)
        _wait_until(
            lambda: first_acquired.exists(), 10.0, "first shared reader"
        )
        assert first_started.exists() and first_acquired.exists()

        second = _spawn(data_dir, "shared", second_started, second_acquired)
        processes.append(second)
        _wait_until(
            lambda: second_acquired.exists(), 10.0, "second shared reader"
        )

        assert first.poll() is None, "first shared reader exited before release"
        assert second.poll() is None, "second shared reader exited before release"
        assert first_acquired.exists() and second_acquired.exists()

        _release(first)
        _release(second)
        assert first.returncode == 0
        assert second.returncode == 0
    finally:
        for proc in processes:
            _force_stop(proc)


def test_shared_reader_blocks_writer_until_reader_releases(tmp_path: Path) -> None:
    _expect_blocked_until_release(
        tmp_path, holder_mode="shared", contender_mode="exclusive"
    )


def test_writer_blocks_reader_until_writer_releases(tmp_path: Path) -> None:
    _expect_blocked_until_release(
        tmp_path, holder_mode="exclusive", contender_mode="shared"
    )


def test_lock_is_reacquirable_after_release(tmp_path: Path) -> None:
    data_dir = tmp_path / "shared-data"
    data_dir.mkdir()
    started = tmp_path / "started"
    acquired = tmp_path / "acquired"
    holder = _spawn(data_dir, "exclusive", started, acquired)
    try:
        _wait_until(lambda: acquired.exists(), 10.0, "exclusive holder")
        _release(holder)
        assert holder.returncode == 0

        acquired.unlink()
        second = _spawn(
            data_dir, "exclusive", tmp_path / "second.started", acquired
        )
        try:
            _wait_until(
                lambda: acquired.exists(), 10.0, "exclusive reacquisition"
            )
            assert second.poll() is None
            _release(second)
            assert second.returncode == 0
        finally:
            _force_stop(second)
    finally:
        _force_stop(holder)
