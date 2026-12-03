"""Запуск ComfyUI без окна консоли: вывод идёт в state/comfyui.log, управление — кнопками в окне фабрики."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

_lock = threading.Lock()
_proc: Optional[subprocess.Popen] = None
_log_file = None

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
NEW_CONSOLE = 0x00000010 if sys.platform == "win32" else 0


def log_path(workspace: Path) -> Path:
    return Path(workspace) / "state" / "comfyui.log"


def _cmd(b: Path) -> list[str]:
    return ["cmd", "/c", str(b)] if sys.platform == "win32" else ["sh", str(b)]


def start(bat: str, workspace: Path, hidden: bool = True) -> str:
    """Запускает .bat. hidden=True — без окна, вывод в журнал."""
    global _proc, _log_file
    b = Path(bat)
    if not b.exists():
        raise RuntimeError(f"нет файла запуска: {bat}")
    with _lock:
        if _proc and _proc.poll() is None:
            return "уже запущен этой программой"
        if not hidden:
            subprocess.Popen(_cmd(b), cwd=str(b.parent), creationflags=NEW_CONSOLE)
            return "запущен в окне консоли"
        lp = log_path(workspace)
        lp.parent.mkdir(parents=True, exist_ok=True)
        if lp.exists():  # прошлый запуск — в .prev, чтобы ошибку можно было посмотреть
            shutil.move(lp, lp.with_suffix(".prev.log"))
        if _log_file:
            _log_file.close()
        _log_file = open(lp, "ab", buffering=0)
        env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
        # stdin пустой: `pause` в конце .bat не повиснет
        _proc = subprocess.Popen(_cmd(b), cwd=str(b.parent), stdin=subprocess.DEVNULL,
                                 stdout=_log_file, stderr=subprocess.STDOUT, env=env, creationflags=NO_WINDOW)
        return "запущен скрыто"


def _port_pid(port: int) -> Optional[int]:
    try:
        import psutil

        for c in psutil.net_connections(kind="tcp"):
            if c.laddr and c.laddr.port == port and c.status == psutil.CONN_LISTEN and c.pid:
                return c.pid
    except Exception:
        return None
    return None


def _kill_tree(pid: int) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=NO_WINDOW)
    else:
        try:
            import psutil

            p = psutil.Process(pid)
            for ch in p.children(recursive=True):
                ch.kill()
            p.kill()
        except Exception:
            pass


def stop(port: int = 8188) -> str:
    """Останавливает ComfyUI: свой процесс или тот, что слушает порт (запущенный вручную)."""
    global _proc
    done = []
    with _lock:
        if _proc and _proc.poll() is None:
            _kill_tree(_proc.pid)
            done.append("свой процесс")
        _proc = None
    pid = _port_pid(port)  # после перезапуска через Manager PID другой
    if pid:
        _kill_tree(pid)
        done.append(f"PID {pid}")
    return "остановлен: " + ", ".join(done) if done else "не был запущен"


def wait_down(alive, timeout: float = 30) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout:
        if not alive():
            return True
        time.sleep(1)
    return False


def tail(workspace: Path, lines: int = 300) -> str:
    p = log_path(workspace)
    if not p.exists():
        return ""
    with open(p, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - 200_000))
        data = f.read().decode("utf-8", errors="replace")
    # прогресс-бары tqdm пишут через \r — оставляем последнее состояние строки
    out = [ln.rstrip("\r").split("\r")[-1] for ln in data.split("\n")]
    return "\n".join(out[-lines:])
