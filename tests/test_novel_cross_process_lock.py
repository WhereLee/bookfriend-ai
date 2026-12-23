from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path

from bookfriend.novel import store


def test_cross_process_write_lock_blocks_other_process(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    data_dir = tmp_path / "shared-data"
    script = (
        "import sys\n"
        f"sys.path.insert(0, {str(root / 'src')!r})\n"
        "from bookfriend.novel import store\n"
        "with store._data_dir_lock(sys.argv[1]):\n"
        "    print('READY', flush=True)\n"
        "    sys.stdin.readline()\n"
    )
    child = subprocess.Popen(
        [sys.executable, "-c", script, str(data_dir)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=root,
    )
    acquired = threading.Event()
    errors: list[BaseException] = []
    try:
        assert child.stdout is not None and child.stdin is not None
        ready = child.stdout.readline().strip()
        assert ready == "READY", child.stderr.read() if child.stderr else ""
        holder = threading.Thread(
            target=lambda: _acquire(data_dir, acquired, errors),
            daemon=True,
        )
        holder.start()
        assert not acquired.wait(0.3)
        child.stdin.write("\n")
        child.stdin.flush()
        child.stdin.close()
        assert acquired.wait(10.0), "parent did not acquire lock after child exited"
        holder.join(5.0)
        assert not holder.is_alive()
        assert errors == []
        child.wait(timeout=10.0)
        assert child.returncode == 0
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10.0)


def _acquire(data_dir: Path, acquired: threading.Event, errors: list[BaseException]) -> None:
    try:
        with store._data_dir_lock(str(data_dir)):
            acquired.set()
    except BaseException as exc:
        errors.append(exc)
