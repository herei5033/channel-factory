"""Настройки приложения.

Два места на диске:
- рабочая папка (workspace, по умолчанию C:\\ChannelFactory) — общая с Claude:
  задания, эпизоды, статусы. Сюда НЕ кладём секреты.
- папка приложения (%APPDATA%\\ChannelFactory) — пароль веб-окна, токены YouTube.
  Claude к ней доступа не имеет.
"""
from __future__ import annotations

import json
import os
import secrets
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


def app_data_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    d = Path(base) / "ChannelFactory"
    d.mkdir(parents=True, exist_ok=True)
    return d


def default_workspace() -> Path:
    if sys.platform == "win32":
        return Path("C:/ChannelFactory")
    return Path.home() / "ChannelFactory"


class RenderWindow(BaseModel):
    # "always" — рендерить в любое время; иначе окно по местному времени ПК.
    mode: str = "window"  # "window" | "always"
    start: str = "00:30"
    end: str = "08:30"


class Settings(BaseModel):
    workspace: str = Field(default_factory=lambda: str(default_workspace()))
    comfy_url: str = "http://127.0.0.1:8188"
    # Путь к папке ComfyUI (где лежат input/ и output/). Нужен, чтобы класть рефы в input.
    comfy_root: str = "C:/ComfyUI-Easy-Install/ComfyUI"
    # .bat для запуска ComfyUI, если он не отвечает. Пусто — не запускать.
    comfy_start_bat: str = "C:/ComfyUI-Easy-Install/Start ComfyUI SageAttention.bat"
    comfy_hidden: bool = True  # запускать ComfyUI без окна консоли, вывод — в state/comfyui.log
    render_window: RenderWindow = Field(default_factory=RenderWindow)
    # Скорость H3: секунд счёта на 1 с видео (калибруется по факту).
    sec_per_video_sec: float = 27.0
    port: int = 8765
    remote_access: bool = False  # True — слушать 0.0.0.0 (для Tailscale)
    autostart: bool = False
    youtube_playlist_id: str = ""
    youtube_category_id: str = "24"  # Entertainment
    default_language: str = "ru"


class Secrets(BaseModel):
    password_hash: str = ""
    session_key: str = Field(default_factory=lambda: secrets.token_hex(32))


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def settings_path() -> Path:
    return app_data_dir() / "settings.json"


def secrets_path() -> Path:
    return app_data_dir() / "secrets.json"


def load_settings() -> Settings:
    return Settings(**_read_json(settings_path(), {}))


def save_settings(s: Settings) -> None:
    from .workspace import atomic_write_json

    atomic_write_json(settings_path(), s.model_dump())


def load_secrets() -> Secrets:
    data = _read_json(secrets_path(), None)
    if data is None:
        s = Secrets()
        save_secrets(s)
        return s
    return Secrets(**data)


def save_secrets(s: Secrets) -> None:
    from .workspace import atomic_write_json

    atomic_write_json(secrets_path(), s.model_dump())
