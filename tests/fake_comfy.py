"""Имитация ComfyUI для тестов: принимает /prompt, «рендерит» клип через ffmpeg, отдаёт /history и /view."""
from __future__ import annotations

import threading
import uuid
from pathlib import Path

import uvicorn
from fastapi import Body, FastAPI
from fastapi.responses import FileResponse

from app import media


class FakeComfy:
    def __init__(self, out_dir: Path, port: int = 8899, freeze: bool = False):
        self.out = out_dir
        self.port = port
        self.freeze = freeze
        self.prompts: dict[str, dict] = {}
        self.history: dict[str, dict] = {}
        self.queue: list[str] = []
        app = FastAPI()

        @app.get("/system_stats")
        def stats():
            return {"system": {"comfyui_version": "fake"}}

        @app.post("/prompt")
        def prompt(data: dict = Body(...)):
            pid = uuid.uuid4().hex
            self.prompts[pid] = data["prompt"]
            self.queue.append(pid)
            threading.Thread(target=self._render, args=(pid,), daemon=True).start()
            return {"prompt_id": pid}

        @app.get("/queue")
        def queue():
            return {"queue_running": [[0, p] for p in self.queue], "queue_pending": []}

        @app.get("/history/{pid}")
        def hist(pid: str):
            return {pid: self.history[pid]} if pid in self.history else {}

        @app.get("/view")
        def view(filename: str, subfolder: str = "", type: str = "output"):
            return FileResponse(self.out / subfolder / filename)

        self.app = app
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))

    def _render(self, pid: str) -> None:
        P = self.prompts[pid]
        frames = int(P["13"]["inputs"]["expression"])
        dur = frames / 24
        prefix = P["121"]["inputs"]["filename_prefix"]
        sub, name = prefix.rsplit("/", 1)
        dest = self.out / sub / f"{name}_00001.mp4"
        dest.parent.mkdir(parents=True, exist_ok=True)
        w, h = (2560, 1464) if "133" in P else (P["118"]["inputs"]["width"], P["118"]["inputs"]["height"])
        src = "color=c=gray:s=320x180:r=24" if self.freeze else "testsrc2=s=320x180:r=24"
        media.run(["-y", "-f", "lavfi", "-i", f"{src}:d={dur:.3f}", "-f", "lavfi", "-i",
                   f"sine=frequency=440:duration={dur:.3f}", "-vf", f"scale={w}:{h}", "-c:v", "libx264",
                   "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(dest)])
        self.queue.remove(pid)
        self.history[pid] = {
            "status": {"status_str": "success", "completed": True, "messages": [
                ["execution_start", {"timestamp": 1000}], ["execution_success", {"timestamp": 1000 + int(dur * 27000)}]]},
            "outputs": {"121": {"gifs": [{"filename": dest.name, "subfolder": sub, "type": "output"}]}},
        }

    def start(self) -> None:
        threading.Thread(target=self.server.run, daemon=True).start()
        import time
        for _ in range(50):
            if self.server.started:
                return
            time.sleep(0.1)

    def stop(self) -> None:
        self.server.should_exit = True
