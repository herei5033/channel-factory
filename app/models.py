"""Модели файлового протокола (см. docs/PROTOCOL.md).

Claude пишет: ideas/proposed/*.json, episodes/<id>/episode.json, episodes/<id>/review.json.
Приложение пишет: episodes/<id>/status.json, state/*.json и двигает идеи между папками.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal, Optional

from pydantic import BaseModel, Field


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


# ---------- идеи ----------

class Idea(BaseModel):
    id: str
    title: str
    logline: str = ""
    hook: str = ""
    notes: str = ""
    created: str = Field(default_factory=now_iso)
    decided: Optional[str] = None
    user_comment: str = ""


# ---------- эпизод (пишет Claude) ----------

class AudioRef(BaseModel):
    file: str  # имя файла в episodes/<id>/audio/
    start: float = 0.0  # с какой секунды брать кусок трека


class Shot(BaseModel):
    id: str  # "s01"
    text: str  # полный промпт H3 (по правилам h3-video-studio)
    need: float  # нужная длина в секундах (helper сам округлит до 17k+5 кадров)
    refs: list[str] = []  # имена файлов в episodes/<id>/refs/, порядок = <Picture N>
    first: Optional[str] = None  # первый кадр: файл в refs/ или "shot:<id>" (последний кадр другого шота)
    last: Optional[str] = None
    audio: Optional[AudioRef] = None
    w: int = 1344
    h: int = 768
    seed: Optional[int] = None
    loras: list[tuple[str, float]] = []
    model: Literal["prism", "base"] = "prism"
    sla: bool = True
    upscale: bool = True
    expect_people: Optional[int] = None  # для проверки брака
    # Какой кусок клипа брать в монтаж: [начало, конец] в секундах клипа. None — весь.
    trim: Optional[tuple[float, float]] = None
    priority: int = 0  # больше — раньше в очереди (танцы и тяжёлые шоты)


class ShortSpec(BaseModel):
    name: str
    start: float  # секунды на таймлайне собранной серии
    end: float
    crop_x: float = 0.5  # центр вертикального кадра по горизонтали, 0..1
    title: str = ""
    description: str = ""


class Metadata(BaseModel):
    title: str = ""
    description: str = ""
    tags: list[str] = []
    playlist_id: str = ""
    thumbnail_times: list[float] = []  # секунды серии для вариантов обложки


class Assembly(BaseModel):
    order: list[str] = []  # id шотов по порядку; пусто — порядок из shots
    music: Optional[str] = None  # файл в episodes/<id>/audio/, подложка
    music_volume: float = 0.25
    clip_volume: float = 1.0
    fade_out: float = 1.0
    subtitles: Optional[str] = None  # .srt в папке эпизода (вшивается в видео)


class Episode(BaseModel):
    id: str
    title: str
    idea_id: Optional[str] = None
    shots: list[Shot]
    assembly: Assembly = Field(default_factory=Assembly)
    shorts: list[ShortSpec] = []
    metadata: Metadata = Field(default_factory=Metadata)
    # Claude ставит true, когда эпизод полностью описан и можно ставить в очередь.
    ready_to_render: bool = False


# ---------- решения Claude по проверке (review.json) ----------

class ShotDecision(BaseModel):
    shot: str
    action: Literal["accept", "regen", "trim"]
    text: Optional[str] = None  # новый промпт для regen
    seed: Optional[int] = None
    trim: Optional[tuple[float, float]] = None
    note: str = ""


class Review(BaseModel):
    decisions: list[ShotDecision] = []
    assemble: bool = False  # true — все шоты в порядке, можно собирать


# ---------- статус (пишет приложение) ----------

ShotState = Literal["pending", "queued", "rendering", "done", "flagged", "accepted", "failed"]

EpisodeState = Literal[
    "draft",  # Claude ещё пишет
    "waiting",  # готов к рендеру, ждёт окна/очереди
    "rendering",
    "review",  # есть шоты с флагами — ждём решения Claude
    "assembling",
    "ready",  # собрано, ждёт загрузки
    "uploading",
    "uploaded",  # загружено как private, ждёт тебя
    "published",
    "rejected",
    "error",
]


class ShotStatus(BaseModel):
    state: ShotState = "pending"
    prompt_id: Optional[str] = None
    attempts: int = 0
    clip: Optional[str] = None  # путь относительно папки эпизода
    sheet: Optional[str] = None  # контакт-лист
    flags: list[str] = []
    render_seconds: Optional[float] = None
    error: str = ""


class UploadInfo(BaseModel):
    video_id: str = ""
    privacy: str = ""
    url: str = ""
    error: str = ""


class EpisodeStatus(BaseModel):
    state: EpisodeState = "draft"
    shots: dict[str, ShotStatus] = {}
    output: Optional[str] = None
    shorts: dict[str, str] = {}  # name -> путь
    thumbnails: list[str] = []
    chosen_thumbnail: Optional[str] = None
    upload: UploadInfo = Field(default_factory=UploadInfo)
    shorts_upload: dict[str, UploadInfo] = {}
    updated: str = Field(default_factory=now_iso)
    error: str = ""
    log: list[str] = []
