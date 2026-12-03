"""YouTube Data API v3 + YouTube Analytics API v2.

Секреты (client_secret.json и токен) лежат в %APPDATA%\\ChannelFactory\\youtube — вне рабочей папки,
к которой есть доступ у Claude.
"""
from __future__ import annotations

import json
import threading
from datetime import date, timedelta
from pathlib import Path
from typing import Callable, Optional

from .config import app_data_dir

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]

_lock = threading.Lock()


def yt_dir() -> Path:
    d = app_data_dir() / "youtube"
    d.mkdir(parents=True, exist_ok=True)
    return d


def client_secret_path() -> Path:
    return yt_dir() / "client_secret.json"


def token_path() -> Path:
    return yt_dir() / "token.json"


def has_client_secret() -> bool:
    return client_secret_path().exists()


def _credentials():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    tp = token_path()
    if not tp.exists():
        return None
    creds = Credentials.from_authorized_user_file(str(tp), SCOPES)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        tp.write_text(creds.to_json(), encoding="utf-8")
    return creds if creds and creds.valid else None


def connected() -> bool:
    try:
        return _credentials() is not None
    except Exception:
        return False


def authorize() -> str:
    """Открывает браузер на ЭТОМ ПК для входа в Google. Делается один раз, сидя за домашним ПК."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    if not has_client_secret():
        raise RuntimeError("Сначала загрузи client_secret.json (Настройки → YouTube)")
    flow = InstalledAppFlow.from_client_secrets_file(str(client_secret_path()), SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent", open_browser=True)
    token_path().write_text(creds.to_json(), encoding="utf-8")
    return channel_title() or "подключено"


def disconnect() -> None:
    if token_path().exists():
        token_path().unlink()


def _yt():
    from googleapiclient.discovery import build

    creds = _credentials()
    if not creds:
        raise RuntimeError("YouTube не подключён")
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def _yta():
    from googleapiclient.discovery import build

    creds = _credentials()
    if not creds:
        raise RuntimeError("YouTube не подключён")
    return build("youtubeAnalytics", "v2", credentials=creds, cache_discovery=False)


def channel_title() -> str:
    r = _yt().channels().list(part="snippet", mine=True).execute()
    items = r.get("items", [])
    return items[0]["snippet"]["title"] if items else ""


def _status(privacy: str) -> dict:
    return {
        "privacyStatus": privacy,
        "selfDeclaredMadeForKids": False,
        # Фотореалистичный ИИ-видеоряд — отмечаем как синтетический контент.
        "containsSyntheticMedia": True,
    }


def upload(path: Path, *, title: str, description: str, tags: list[str], category_id: str = "24",
           language: str = "ru", progress: Optional[Callable[[float], None]] = None) -> str:
    """Загружает видео как private. Возвращает video_id."""
    from googleapiclient.http import MediaFileUpload

    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:5000],
            "tags": tags,
            "categoryId": category_id,
            "defaultLanguage": language,
            "defaultAudioLanguage": language,
        },
        "status": _status("private"),
    }
    media = MediaFileUpload(str(path), chunksize=8 * 1024 * 1024, resumable=True, mimetype="video/mp4")
    with _lock:
        req = _yt().videos().insert(part="snippet,status", body=body, media_body=media)
        resp = None
        while resp is None:
            st, resp = req.next_chunk()
            if st and progress:
                progress(st.progress())
    return resp["id"]


def set_thumbnail(video_id: str, image: Path) -> None:
    from googleapiclient.http import MediaFileUpload

    _yt().thumbnails().set(videoId=video_id, media_body=MediaFileUpload(str(image), mimetype="image/jpeg")).execute()


def add_to_playlist(video_id: str, playlist_id: str) -> None:
    _yt().playlistItems().insert(part="snippet", body={
        "snippet": {"playlistId": playlist_id, "resourceId": {"kind": "youtube#video", "videoId": video_id}}
    }).execute()


def set_privacy(video_id: str, privacy: str) -> None:
    """Публикация: вызывается только по кнопке пользователя в окне приложения."""
    _yt().videos().update(part="status", body={"id": video_id, "status": _status(privacy)}).execute()


def video_stats(video_ids: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    yt = _yt()
    for i in range(0, len(video_ids), 50):
        r = yt.videos().list(part="statistics,status,snippet", id=",".join(video_ids[i:i + 50])).execute()
        for it in r.get("items", []):
            s = it.get("statistics", {})
            out[it["id"]] = {
                "title": it["snippet"]["title"],
                "privacy": it["status"]["privacyStatus"],
                "views": int(s.get("viewCount", 0)),
                "likes": int(s.get("likeCount", 0)),
                "comments": int(s.get("commentCount", 0)),
            }
    return out


def analytics(video_ids: list[str], days: int = 28) -> dict[str, dict]:
    """Досмотр и подписки по видео. CTR обложек через API недоступен — только в YouTube Studio."""
    if not video_ids:
        return {}
    end = date.today()
    start = end - timedelta(days=days)
    metrics = "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,subscribersGained"
    out: dict[str, dict] = {}
    for i in range(0, len(video_ids), 200):
        chunk = video_ids[i:i + 200]
        r = _yta().reports().query(
            ids="channel==MINE", startDate=start.isoformat(), endDate=end.isoformat(),
            metrics=metrics, dimensions="video", filters="video==" + ",".join(chunk), maxResults=200,
        ).execute()
        names = [h["name"] for h in r.get("columnHeaders", [])]
        for row in r.get("rows", []) or []:
            d = dict(zip(names, row))
            out[d.pop("video")] = d
    return out


def save_client_secret(raw: bytes) -> None:
    data = json.loads(raw.decode("utf-8-sig"))
    if "installed" not in data and "web" not in data:
        raise ValueError("Это не client_secret.json (нужен OAuth-клиент типа «Desktop app»)")
    client_secret_path().write_bytes(raw)
