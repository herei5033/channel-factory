import sys
import time

import pytest

from app import comfy_proc


@pytest.mark.skipif(sys.platform == "win32", reason="на Windows проверяет сборка exe")
def test_hidden_start_log_stop(tmp_path):
    bat = tmp_path / "start.sh"
    bat.write_text("echo 'Starting server'\nfor i in 1 2 3; do printf 'step %s\\r' $i; done\necho\necho 'To see the GUI go to: http://127.0.0.1:8188'\nsleep 60\n")
    ws = tmp_path / "ws"
    assert comfy_proc.start(str(bat), ws) == "запущен скрыто"
    assert comfy_proc.start(str(bat), ws) == "уже запущен этой программой"
    for _ in range(50):
        if "GUI" in comfy_proc.tail(ws):
            break
        time.sleep(0.1)
    log = comfy_proc.tail(ws)
    assert "Starting server" in log and "step 3" in log and "step 1" not in log
    res = comfy_proc.stop(port=1)
    assert "свой процесс" in res
    assert comfy_proc._proc is None
    # повторный запуск: прошлый журнал уходит в .prev.log
    comfy_proc.start(str(bat), ws)
    time.sleep(0.5)
    assert comfy_proc.log_path(ws).with_suffix(".prev.log").exists()
    comfy_proc.stop(port=1)


def test_missing_bat(tmp_path):
    with pytest.raises(RuntimeError):
        comfy_proc.start(str(tmp_path / "nope.bat"), tmp_path)
