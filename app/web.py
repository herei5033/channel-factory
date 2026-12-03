"""Веб-окно фабрики: FastAPI + статическая страница. Вход по паролю."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from fastapi import Body, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from starlette.middleware.sessions import SessionMiddleware

from . import __version__
from . import youtube as yt
from .config import Settings, load_secrets, save_secrets, save_settings
from .engine import Engine, in_window
from .workspace import atomic_write_json

STATIC = Path(getattr(sys, "_MEIPASS", Path(__file__).parent.parent)) / "app" / "static"
if not STATIC.exists():
    STATIC = Path(__file__).parent / "static"

_fails: dict[str, list[float]] = {}


def hash_password(pw: str, salt: Optional[str] = None) -> str:
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 200_000)
    return f"{salt}${dk.hex()}"


def check_password(pw: str, stored: str) -> bool:
    if "$" not in stored:
        return False
    salt, _ = stored.split("$", 1)
    return hmac.compare_digest(hash_password(pw, salt), stored)


def create_app(engine: Engine) -> FastAPI:
    secrets_ = load_secrets()
    app = FastAPI(title="Channel Factory", docs_url=None, redoc_url=None)

    def ws():
        return engine.ws

    @app.middleware("http")
    async def auth(request: Request, call_next):
        path = request.url.path
        open_paths = ("/", "/app.js", "/style.css", "/api/auth", "/api/login", "/api/setup", "/favicon.ico")
        if path in open_paths or request.session.get("ok"):
            return await call_next(request)
        return JSONResponse({"error": "нужен вход"}, status_code=401)

    # добавлен после auth → внешний слой: сессия доступна в auth
    app.add_middleware(SessionMiddleware, secret_key=secrets_.session_key, max_age=30 * 24 * 3600,
                       same_site="strict", https_only=False)

    # ---------- статика ----------

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/app.js")
    def js():
        return FileResponse(STATIC / "app.js", media_type="application/javascript")

    @app.get("/style.css")
    def css():
        return FileResponse(STATIC / "style.css", media_type="text/css")

    # ---------- вход ----------

    @app.get("/api/auth")
    def auth_state(request: Request):
        return {"ok": bool(request.session.get("ok")), "has_password": bool(load_secrets().password_hash),
                "version": __version__}

    @app.post("/api/setup")
    def setup(request: Request, password: str = Body(..., embed=True)):
        s = load_secrets()
        if s.password_hash:
            raise HTTPException(403, "пароль уже задан")
        if len(password) < 8:
            raise HTTPException(400, "пароль минимум 8 символов")
        # первый пароль можно задать только с самого ПК — чтобы никто из сети не успел раньше
        if request.client and request.client.host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            raise HTTPException(403, "первый пароль задаётся на самом ПК")
        s.password_hash = hash_password(password)
        save_secrets(s)
        request.session["ok"] = True
        return {"ok": True}

    @app.post("/api/login")
    def login(request: Request, password: str = Body(..., embed=True)):
        ip = request.client.host if request.client else "?"
        now = time.time()
        recent = [t for t in _fails.get(ip, []) if now - t < 600]
        if len(recent) >= 8:
            raise HTTPException(429, "слишком много попыток, подожди 10 минут")
        if not check_password(password, load_secrets().password_hash):
            _fails[ip] = recent + [now]
            raise HTTPException(401, "неверный пароль")
        _fails.pop(ip, None)
        request.session["ok"] = True
        return {"ok": True}

    @app.post("/api/logout")
    def logout(request: Request):
        request.session.clear()
        return {"ok": True}

    @app.post("/api/password")
    def change_password(old: str = Body(...), new: str = Body(...)):
        s = load_secrets()
        if not check_password(old, s.password_hash):
            raise HTTPException(401, "неверный текущий пароль")
        if len(new) < 8:
            raise HTTPException(400, "пароль минимум 8 символов")
        s.password_hash = hash_password(new)
        save_secrets(s)
        return {"ok": True}

    # ---------- сводка ----------

    @app.get("/api/state")
    def state():
        w = ws()
        episodes = []
        for ep_id in reversed(w.episode_ids()):
            try:
                ep = w.load_episode(ep_id)
                st = w.load_status(ep_id)
            except Exception as e:
                episodes.append({"id": ep_id, "title": ep_id, "state": "error", "error": str(e)})
                continue
            counts: dict[str, int] = {}
            for ss in st.shots.values():
                counts[ss.state] = counts.get(ss.state, 0) + 1
            episodes.append({
                "id": ep_id, "title": ep.title, "state": st.state, "shots": len(ep.shots), "counts": counts,
                "output": st.output, "thumbnails": st.thumbnails, "chosen_thumbnail": st.chosen_thumbnail,
                "upload": st.upload.model_dump(), "shorts": st.shorts, "error": st.error, "updated": st.updated,
                "metadata": ep.metadata.model_dump(),
            })
        return {
            "app": w.read_state("app", {}),
            "episodes": episodes,
            "ideas": {b: [i.model_dump() for i in w.ideas(b)] for b in ("proposed", "approved", "rejected")},
            "log": list(reversed(w.tail_log(80))),
            "template_ok": w.path("templates", "h3_fast_api.json").exists(),
            "workspace": str(w.root),
        }

    @app.get("/api/episodes/{ep_id}")
    def episode(ep_id: str):
        w = ws()
        if ep_id not in w.episode_ids():
            raise HTTPException(404)
        return {"episode": w.load_episode(ep_id).model_dump(), "status": w.load_status(ep_id).model_dump()}

    @app.get("/files/{ep_id}/{rel:path}")
    def files(ep_id: str, rel: str):
        w = ws()
        if ep_id not in w.episode_ids():
            raise HTTPException(404)
        base = w.episode_dir(ep_id).resolve()
        target = (base / rel).resolve()
        if base not in target.parents or not target.is_file():
            raise HTTPException(404)
        return FileResponse(target)

    @app.get("/api/stats")
    def stats():
        return ws().read_state("stats", {"videos": {}})

    # ---------- действия ----------

    @app.post("/api/ideas/{idea_id}/decide")
    def decide(idea_id: str, approve: bool = Body(...), comment: str = Body("")):
        try:
            return ws().decide_idea(idea_id, approve, comment).model_dump()
        except FileNotFoundError:
            raise HTTPException(404, "идея не найдена")

    def _act(fn, *args):
        try:
            fn(*args)
        except (RuntimeError, ValueError) as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @app.post("/api/episodes/{ep_id}/publish")
    def publish(ep_id: str):
        return _act(engine.publish, ep_id)

    @app.post("/api/episodes/{ep_id}/reject")
    def reject(ep_id: str, reason: str = Body("", embed=True)):
        return _act(engine.reject, ep_id, reason)

    @app.post("/api/episodes/{ep_id}/retry")
    def retry(ep_id: str):
        return _act(engine.retry, ep_id)

    @app.post("/api/episodes/{ep_id}/thumbnail")
    def thumb(ep_id: str, rel: str = Body(..., embed=True)):
        return _act(engine.choose_thumbnail, ep_id, rel)

    @app.post("/api/comfy/{action}")
    def comfy_action(action: str):
        fn = {"start": engine.comfy_start, "stop": engine.comfy_stop, "restart": engine.comfy_restart}.get(action)
        if not fn:
            raise HTTPException(404)
        try:
            return {"result": fn()}
        except RuntimeError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/comfy/log")
    def comfy_log(lines: int = 300):
        from . import comfy_proc

        return {"log": comfy_proc.tail(ws().root, min(max(lines, 10), 2000)), "hidden": engine.settings.comfy_hidden}

    @app.post("/api/engine/pause")
    def pause(paused: bool = Body(..., embed=True)):
        engine.paused = paused
        ws().log("Очередь на паузе" if paused else "Очередь снята с паузы")
        return {"paused": engine.paused}

    # ---------- настройки ----------

    @app.get("/api/settings")
    def get_settings():
        return {"settings": engine.settings.model_dump(), "youtube": {
            "client_secret": yt.has_client_secret(), "connected": engine.youtube_ok()},
            "in_window": in_window(engine.settings)}

    @app.post("/api/settings")
    def set_settings(data: dict = Body(...)):
        try:
            s = Settings(**{**engine.settings.model_dump(), **data})
        except Exception as e:
            raise HTTPException(400, str(e))
        save_settings(s)
        engine.reload_settings(s)
        _apply_autostart(s.autostart)
        return {"settings": s.model_dump(), "restart_needed": "port" in data or "remote_access" in data}

    @app.post("/api/template")
    async def template(file: UploadFile = File(...)):
        import json

        raw = await file.read()
        try:
            data = json.loads(raw.decode("utf-8-sig"))
        except Exception:
            raise HTTPException(400, "не JSON")
        from .comfy import check_template

        problems = check_template(data)
        if problems:
            raise HTTPException(400, "шаблон не подходит: " + "; ".join(problems))
        atomic_write_json(ws().path("templates", "h3_fast_api.json"), data)
        return {"ok": True}

    @app.post("/api/youtube/client_secret")
    async def client_secret(file: UploadFile = File(...)):
        try:
            yt.save_client_secret(await file.read())
        except Exception as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @app.post("/api/youtube/authorize")
    def authorize():
        def run():
            try:
                name = yt.authorize()
                engine._yt_checked = 0
                ws().log(f"YouTube подключён: {name}")
            except Exception as e:
                ws().log(f"YouTube не подключён: {e}")

        threading.Thread(target=run, daemon=True).start()
        return {"ok": True, "note": "На домашнем ПК открылось окно входа Google — заверши вход там."}

    @app.post("/api/youtube/disconnect")
    def disconnect():
        yt.disconnect()
        engine._yt_checked = 0
        return {"ok": True}

    @app.post("/api/stats/refresh")
    def refresh_stats():
        try:
            return engine.collect_stats()
        except Exception as e:
            raise HTTPException(400, str(e))

    return app


def _apply_autostart(enabled: bool) -> None:
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return
    import winreg

    key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0,
                         winreg.KEY_SET_VALUE)
    try:
        if enabled:
            winreg.SetValueEx(key, "ChannelFactory", 0, winreg.REG_SZ, f'"{sys.executable}" --background')
        else:
            try:
                winreg.DeleteValue(key, "ChannelFactory")
            except FileNotFoundError:
                pass
    finally:
        winreg.CloseKey(key)
