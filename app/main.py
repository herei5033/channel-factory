"""Запуск: движок + веб-сервер + иконка в трее.

ChannelFactory.exe              — запустить и открыть окно в браузере
ChannelFactory.exe --background — запустить без открытия браузера (автозапуск)
"""
from __future__ import annotations

import logging
import socket
import sys
import threading
import webbrowser
from pathlib import Path

if __package__ in (None, ""):  # запуск как скрипт (PyInstaller)
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "app"

import uvicorn

from app import __version__
from app.config import app_data_dir, load_settings
from app.engine import Engine
from app.web import create_app


def _port_busy(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def _setup_logging() -> None:
    logging.basicConfig(filename=str(app_data_dir() / "app.log"), level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def _tray(url: str, on_exit, engine=None) -> None:
    try:
        import pystray
        from PIL import Image, ImageDraw
    except Exception:
        threading.Event().wait()  # без трея просто живём
        return
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((4, 4, 60, 60), radius=14, fill=(37, 99, 235, 255))
    d.polygon([(24, 18), (24, 46), (46, 32)], fill=(255, 255, 255, 255))
    icon = pystray.Icon("ChannelFactory", img, f"Channel Factory {__version__}", menu=pystray.Menu(
        pystray.MenuItem("Открыть окно", lambda: webbrowser.open(url), default=True),
        pystray.MenuItem("Перезапустить ComfyUI",
                         lambda: threading.Thread(target=engine.comfy_restart, daemon=True).start()),
        pystray.MenuItem("Остановить ComfyUI", lambda: engine.comfy_stop()),
        pystray.MenuItem("Выход", lambda: (icon.stop(), on_exit())),
    ))
    icon.run()


def main() -> None:
    _setup_logging()
    s = load_settings()
    url = f"http://127.0.0.1:{s.port}/"
    background = "--background" in sys.argv
    if _port_busy(s.port):  # уже запущено — просто открыть окно
        if not background:
            webbrowser.open(url)
        return

    engine = Engine(s)
    engine.start()
    app = create_app(engine)
    host = "0.0.0.0" if s.remote_access else "127.0.0.1"
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=s.port, log_config=None, access_log=False))
    threading.Thread(target=server.run, daemon=True).start()
    if not background:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()

    def on_exit():
        engine.stop()
        server.should_exit = True

    _tray(url, on_exit, engine)


if __name__ == "__main__":
    main()
