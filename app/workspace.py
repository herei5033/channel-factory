"""Рабочая папка — общий файловый интерфейс между приложением и Claude."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Any, Optional

from pydantic import ValidationError

from .models import Episode, EpisodeStatus, Idea, Review, now_iso

_lock = threading.RLock()

SUBDIRS = [
    "canon",
    "ideas/proposed",
    "ideas/approved",
    "ideas/rejected",
    "episodes",
    "state",
    "templates",
]


def atomic_write_json(path: Path, data: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def read_json(path: Path, default: Any = None) -> Any:
    try:
        # utf-8-sig: файлы, сохранённые в Блокноте, бывают с BOM
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return default


class Workspace:
    def __init__(self, root: Path | str):
        self.root = Path(root)

    # ---------- структура ----------

    def ensure(self) -> None:
        for d in SUBDIRS:
            (self.root / d).mkdir(parents=True, exist_ok=True)
        readme = self.root / "README.txt"
        if not readme.exists():
            readme.write_text(
                "Рабочая папка Channel Factory.\n"
                "Формат файлов описан в docs/PROTOCOL.md репозитория.\n"
                "Секретов здесь нет: пароль и токены YouTube лежат в %APPDATA%\\ChannelFactory.\n",
                encoding="utf-8",
            )

    def path(self, *parts: str) -> Path:
        return self.root.joinpath(*parts)

    # ---------- лог ----------

    def log(self, msg: str, episode: Optional[str] = None) -> None:
        line = {"t": now_iso(), "msg": msg}
        if episode:
            line["episode"] = episode
        p = self.path("state", "log.jsonl")
        p.parent.mkdir(parents=True, exist_ok=True)
        with _lock, open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")

    def tail_log(self, n: int = 200) -> list[dict]:
        p = self.path("state", "log.jsonl")
        if not p.exists():
            return []
        lines = p.read_text(encoding="utf-8").splitlines()[-n:]
        out = []
        for ln in lines:
            try:
                out.append(json.loads(ln))
            except json.JSONDecodeError:
                pass
        return out

    # ---------- идеи ----------

    def ideas(self, bucket: str) -> list[Idea]:
        res = []
        for f in sorted(self.path("ideas", bucket).glob("*.json")):
            try:
                res.append(Idea(**read_json(f)))
            except (ValidationError, TypeError, json.JSONDecodeError) as e:
                self.log(f"Плохой файл идеи {f.name}: {e}")
        return res

    def decide_idea(self, idea_id: str, approve: bool, comment: str = "") -> Idea:
        with _lock:
            src = self.path("ideas", "proposed", f"{idea_id}.json")
            data = read_json(src)
            if data is None:
                raise FileNotFoundError(idea_id)
            idea = Idea(**data)
            idea.decided = now_iso()
            idea.user_comment = comment
            dst = self.path("ideas", "approved" if approve else "rejected", f"{idea_id}.json")
            atomic_write_json(dst, idea.model_dump())
            src.unlink()
        self.log(f"Идея {idea_id} {'одобрена' if approve else 'отклонена'}")
        return idea

    # ---------- эпизоды ----------

    def episode_ids(self) -> list[str]:
        d = self.path("episodes")
        if not d.exists():
            return []
        return sorted(p.name for p in d.iterdir() if p.is_dir() and (p / "episode.json").exists())

    def episode_dir(self, ep_id: str) -> Path:
        return self.path("episodes", ep_id)

    def load_episode(self, ep_id: str) -> Episode:
        return Episode(**read_json(self.episode_dir(ep_id) / "episode.json"))

    def save_episode(self, ep: Episode) -> None:
        atomic_write_json(self.episode_dir(ep.id) / "episode.json", ep.model_dump())

    def load_status(self, ep_id: str) -> EpisodeStatus:
        data = read_json(self.episode_dir(ep_id) / "status.json")
        return EpisodeStatus(**data) if data else EpisodeStatus()

    def save_status(self, ep_id: str, st: EpisodeStatus) -> None:
        st.updated = now_iso()
        st.log = st.log[-100:]
        with _lock:
            atomic_write_json(self.episode_dir(ep_id) / "status.json", st.model_dump())

    def load_review(self, ep_id: str) -> Optional[Review]:
        data = read_json(self.episode_dir(ep_id) / "review.json")
        return Review(**data) if data else None

    def archive_review(self, ep_id: str) -> None:
        p = self.episode_dir(ep_id) / "review.json"
        if p.exists():
            n = len(list(self.episode_dir(ep_id).glob("review_done_*.json"))) + 1
            shutil.move(p, self.episode_dir(ep_id) / f"review_done_{n:02d}.json")

    # ---------- состояние приложения ----------

    def write_state(self, name: str, data: Any) -> None:
        atomic_write_json(self.path("state", f"{name}.json"), data)

    def read_state(self, name: str, default: Any = None) -> Any:
        return read_json(self.path("state", f"{name}.json"), default)
