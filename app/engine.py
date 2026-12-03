"""Движок: ведёт эпизоды от «готов к рендеру» до «загружен как private».

Один фоновый поток, тик раз в несколько секунд. В ComfyUI одновременно стоит
не больше одного нашего шота — так очередь можно остановить в конце ночного окна.
"""
from __future__ import annotations

import shutil
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import comfy as C
from . import comfy_proc
from . import media
from . import youtube as yt
from .config import Settings, load_settings
from .models import Episode, EpisodeStatus, ShotStatus, UploadInfo, now_iso
from .workspace import Workspace, read_json

TICK = 5.0
MAX_AUTO_RETRIES = 1  # ошибка рендера — один автоповтор с новым сидом, дальше решает Claude


def in_window(s: Settings, now: Optional[datetime] = None) -> bool:
    if s.render_window.mode == "always":
        return True
    now = now or datetime.now()
    cur = now.hour * 60 + now.minute

    def mins(t: str) -> int:
        h, m = t.split(":")
        return int(h) * 60 + int(m)

    a, b = mins(s.render_window.start), mins(s.render_window.end)
    return a <= cur < b if a <= b else (cur >= a or cur < b)


class Engine:
    def __init__(self, settings: Optional[Settings] = None):
        self.settings = settings or load_settings()
        self.ws = Workspace(self.settings.workspace)
        self.ws.ensure()
        self.comfy = C.ComfyClient(self.settings.comfy_url)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._busy: set[str] = set()  # эпизоды, которые сейчас собираются/грузятся
        self._last_comfy_start = 0.0
        self.paused = False
        self.comfy_alive = False
        self.current: Optional[dict] = None  # {"episode","shot","prompt_id","since","eta"}
        self._yt_ok = False
        self._yt_checked = 0.0
        self._stats_at = 0.0

    # ---------- жизненный цикл ----------

    def start(self) -> None:
        self._recover()
        self._thread = threading.Thread(target=self._loop, name="engine", daemon=True)
        self._thread.start()
        self.ws.log("Фабрика запущена")

    def stop(self) -> None:
        self._stop.set()

    def _recover(self) -> None:
        """После перезапуска приложения подхватить шот, который остался в ComfyUI."""
        for ep_id in self.ws.episode_ids():
            st = self.ws.load_status(ep_id)
            changed = False
            for sid, ss in st.shots.items():
                if ss.state not in ("queued", "rendering"):
                    continue
                if self.current is None and ss.prompt_id:
                    ep = self.ws.load_episode(ep_id)
                    shot = next((s for s in ep.shots if s.id == sid), None)
                    if shot:
                        dur = C.frames_for(shot.need) / 24
                        self.current = {"episode": ep_id, "shot": sid, "prompt_id": ss.prompt_id,
                                        "since": time.time(), "dur": dur, "refs": len(shot.refs), "seed": None,
                                        "eta": C.estimate_seconds(dur, len(shot.refs), self.settings.sec_per_video_sec)}
                        continue
                ss.state = "pending"  # второй и следующие — просто перезапустить
                changed = True
            if st.state == "uploading":  # загрузку прервал перезапуск — начать заново
                st.state = "uploaded" if st.upload.video_id else "ready"
                changed = True
            if changed:
                self.ws.save_status(ep_id, st)

    def youtube_ok(self) -> bool:
        if time.time() - self._yt_checked > 60:
            self._yt_ok = yt.connected()
            self._yt_checked = time.time()
        return self._yt_ok

    def reload_settings(self, s: Settings) -> None:
        self.settings = s
        self.comfy = C.ComfyClient(s.comfy_url)
        if Path(s.workspace) != self.ws.root:
            self.ws = Workspace(s.workspace)
            self.ws.ensure()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                self.ws.log("Ошибка движка: " + traceback.format_exc()[-1500:])
            self._stop.wait(TICK)

    # ---------- один шаг ----------

    def tick(self) -> None:
        self.comfy_alive = self.comfy.alive()
        for ep_id in self.ws.episode_ids():
            try:
                self._advance(ep_id)
            except Exception as e:
                self.ws.log(f"Эпизод {ep_id}: {e}", ep_id)
        self._poll_current()
        if not self.paused and self.current is None:
            self._submit_next()
        self._maybe_start_comfy()
        self._maybe_collect_stats()
        self._write_app_state()

    # ---------- состояние эпизода ----------

    def _advance(self, ep_id: str) -> None:
        if ep_id in self._busy:
            return
        try:
            ep = self.ws.load_episode(ep_id)
        except Exception as e:
            self.ws.log(f"episode.json не читается: {e}", ep_id)
            return
        st = self.ws.load_status(ep_id)

        if st.state == "draft":
            if not ep.ready_to_render:
                return
            st.shots = {s.id: ShotStatus() for s in ep.shots}
            st.state = "waiting"
            st.log.append(f"{now_iso()} в очереди: {len(ep.shots)} шотов")
            self.ws.save_status(ep_id, st)
            self.ws.log(f"Эпизод «{ep.title}» поставлен в очередь", ep_id)
            return

        # новые шоты, которые Claude дописал после постановки
        for s in ep.shots:
            st.shots.setdefault(s.id, ShotStatus())

        review = self.ws.load_review(ep_id)
        if review and st.state in ("waiting", "rendering", "review"):
            self._apply_review(ep, st, review)
            self.ws.archive_review(ep_id)
            self.ws.save_status(ep_id, st)

        if st.state in ("waiting", "rendering", "review"):
            states = [st.shots[s.id].state for s in ep.shots]
            if any(x in ("queued", "rendering") for x in states):
                st.state = "rendering"
            elif any(x == "pending" for x in states):
                st.state = "waiting"
            elif any(x in ("flagged", "failed") for x in states):
                if st.state != "review":
                    st.log.append(f"{now_iso()} нужна проверка Claude")
                    self.ws.log(f"Эпизод {ep_id}: есть шоты с флагами — ждём review.json", ep_id)
                st.state = "review"
            else:
                st.state = "assembling"
            self.ws.save_status(ep_id, st)

        if st.state == "assembling":
            self._spawn(ep_id, self._assemble)
        elif st.state == "ready" and self.youtube_ok():
            self._spawn(ep_id, self._upload)

    def _apply_review(self, ep: Episode, st: EpisodeStatus, review) -> None:
        by_id = {s.id: s for s in ep.shots}
        changed = False
        for d in review.decisions:
            ss = st.shots.get(d.shot)
            shot = by_id.get(d.shot)
            if not ss or not shot:
                continue
            if d.action == "accept":
                ss.state = "accepted"
            elif d.action == "trim" and d.trim:
                shot.trim = d.trim
                ss.state = "accepted"
                changed = True
            elif d.action == "regen":
                if d.text:
                    shot.text = d.text
                shot.seed = d.seed
                ss.state = "pending"
                ss.flags = []
                changed = True
            st.log.append(f"{now_iso()} {d.shot}: {d.action} {d.note}".strip())
        if changed:
            self.ws.save_episode(ep)
        if review.assemble:
            for ss in st.shots.values():
                if ss.state in ("done", "flagged"):
                    ss.state = "accepted"

    def _spawn(self, ep_id: str, fn) -> None:
        self._busy.add(ep_id)

        def run():
            try:
                fn(ep_id)
            except Exception as e:
                st = self.ws.load_status(ep_id)
                st.state = "error"
                st.error = str(e)[-1500:]
                self.ws.save_status(ep_id, st)
                self.ws.log(f"Эпизод {ep_id}: ошибка — {e}", ep_id)
            finally:
                self._busy.discard(ep_id)

        threading.Thread(target=run, daemon=True).start()

    # ---------- очередь рендера ----------

    def _pending_shots(self):
        """(эпизод, шот) в порядке: эпизоды по имени, внутри — priority, затем порядок в файле."""
        for ep_id in self.ws.episode_ids():
            st = self.ws.load_status(ep_id)
            if st.state not in ("waiting", "rendering", "review"):
                continue
            ep = self.ws.load_episode(ep_id)
            order = sorted(enumerate(ep.shots), key=lambda t: (-t[1].priority, t[0]))
            for _, shot in order:
                ss = st.shots.get(shot.id)
                if ss and ss.state == "pending" and self._deps_ready(ep, st, shot):
                    yield ep, st, shot

    @staticmethod
    def _deps_ready(ep: Episode, st: EpisodeStatus, shot) -> bool:
        for ref in (shot.first, shot.last):
            if ref and ref.startswith("shot:"):
                dep = st.shots.get(ref[5:])
                if not dep or dep.state not in ("done", "accepted", "flagged"):
                    return False
        return True

    def _submit_next(self) -> None:
        if not self.comfy_alive or not in_window(self.settings):
            return
        try:
            running, pending = self.comfy.queue_sizes()
        except Exception:
            return
        if running or pending:  # ComfyUI занят чем-то ещё (ручная работа) — не мешаем
            return
        for ep, st, shot in self._pending_shots():
            try:
                self._submit(ep, st, shot)
            except Exception as e:
                ss = st.shots[shot.id]
                ss.state = "failed"
                ss.error = str(e)[-800:]
                self.ws.save_status(ep.id, st)
                self.ws.log(f"{ep.id}/{shot.id}: не удалось поставить — {e}", ep.id)
                continue
            return

    def _template(self) -> dict:
        tpl = read_json(self.ws.path("templates", "h3_fast_api.json"))
        if not tpl:
            raise RuntimeError("нет templates/h3_fast_api.json (экспорт шаблона «h3 fast» в API-формате)")
        return tpl

    def _comfy_input(self, ep_id: str, src: Path) -> str:
        """Кладёт файл в ComfyUI/input/ и возвращает имя для LoadImage/LoadAudio."""
        # в корень input с префиксом: LoadImage/LoadAudio надёжно видят только его
        name = f"cf_{ep_id}_{src.name}"
        dst = Path(self.settings.comfy_root) / "input" / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists() or dst.stat().st_mtime < src.stat().st_mtime:
            shutil.copy2(src, dst)
        return name

    def _resolve_image(self, ep: Episode, st: EpisodeStatus, ref: Optional[str]) -> Optional[str]:
        if not ref:
            return None
        epdir = self.ws.episode_dir(ep.id)
        if ref.startswith("shot:"):
            dep = st.shots[ref[5:]]
            frame = media.last_frame(epdir / dep.clip, epdir / "refs" / f"_last_{ref[5:]}.png")
            return self._comfy_input(ep.id, frame)
        return self._comfy_input(ep.id, epdir / "refs" / ref)

    def _submit(self, ep: Episode, st: EpisodeStatus, shot) -> None:
        epdir = self.ws.episode_dir(ep.id)
        refs = [self._comfy_input(ep.id, epdir / "refs" / r) for r in shot.refs]
        audio_name = None
        if shot.audio:
            audio_name = self._comfy_input(ep.id, epdir / "audio" / shot.audio.file)
        ss = st.shots[shot.id]
        prompt, dur, seed = C.build_prompt(
            self._template(), text=shot.text, need=shot.need,
            prefix=f"cf/{ep.id}/{shot.id}_a{ss.attempts + 1}",
            refs=refs, first=self._resolve_image(ep, st, shot.first), last=self._resolve_image(ep, st, shot.last),
            audio_file=audio_name, audio_start=shot.audio.start if shot.audio else None,
            w=shot.w, h=shot.h, seed=shot.seed, loras=shot.loras, model=shot.model, sla=shot.sla,
            upscale=shot.upscale,
        )
        pid = self.comfy.submit(prompt)
        ss.prompt_id = pid
        ss.state = "queued"
        ss.attempts += 1
        ss.error = ""
        st.state = "rendering"
        self.ws.save_status(ep.id, st)
        eta = C.estimate_seconds(dur, len(shot.refs), self.settings.sec_per_video_sec)
        self.current = {"episode": ep.id, "shot": shot.id, "prompt_id": pid, "since": time.time(),
                        "eta": eta, "dur": dur, "refs": len(shot.refs), "seed": seed}
        self.ws.log(f"{ep.id}/{shot.id}: в рендере ({dur:.1f} с, seed {seed}, ~{eta / 60:.1f} мин)", ep.id)

    def _poll_current(self) -> None:
        cur = self.current
        if not cur or not self.comfy_alive:
            return
        try:
            h = self.comfy.history(cur["prompt_id"])
        except Exception:
            return
        if not h:
            # нет в истории: если и в очереди нет — потерян (перезапуск ComfyUI)
            try:
                if cur["prompt_id"] not in self.comfy.queued_ids():
                    self._finish_shot(cur, ok=False, err="задание пропало из ComfyUI (перезапуск?)")
            except Exception:
                pass
            return
        status, files, secs, err = C.history_result(h)
        if status == "success":
            self._finish_shot(cur, ok=True, files=files, secs=secs)
        elif status == "error":
            self._finish_shot(cur, ok=False, err=err or "ошибка рендера")

    def _finish_shot(self, cur: dict, ok: bool, files=None, secs=None, err: str = "") -> None:
        ep_id, shot_id = cur["episode"], cur["shot"]
        self.current = None
        ep = self.ws.load_episode(ep_id)
        st = self.ws.load_status(ep_id)
        ss = st.shots[shot_id]
        shot = next(s for s in ep.shots if s.id == shot_id)
        accepted = False
        if ok and files:
            try:
                self._accept_clip(ep_id, ss, shot, files[-1], secs, cur)
                accepted = True
            except Exception as e:
                err = f"клип не получен: {e}"
        if not accepted:
            ss.error = err or "нет видео в результате"
            if ss.attempts <= MAX_AUTO_RETRIES:
                ss.state = "pending"
                shot.seed = None
                self.ws.save_episode(ep)
                self.ws.log(f"{ep_id}/{shot_id}: {ss.error} — повтор с новым сидом", ep_id)
            else:
                ss.state = "failed"
                self.ws.log(f"{ep_id}/{shot_id}: {ss.error}", ep_id)
        self.ws.save_status(ep_id, st)

    def _accept_clip(self, ep_id: str, ss: ShotStatus, shot, f: dict, secs, cur: dict) -> None:
        shot_id = shot.id
        dest = self.ws.episode_dir(ep_id) / "clips" / f"{shot_id}_a{ss.attempts}.mp4"
        self.comfy.download(f["filename"], f.get("subfolder", ""), f.get("type", "output"), dest)
        ss.clip = str(dest.relative_to(self.ws.episode_dir(ep_id))).replace("\\", "/")
        ss.render_seconds = secs
        qc = media.qc_clip(dest, C.frames_for(shot.need) / 24, shot.expect_people)
        sheet = media.contact_sheet(dest, dest.with_name(dest.stem + "_sheet.jpg"))
        ss.sheet = str(sheet.relative_to(self.ws.episode_dir(ep_id))).replace("\\", "/")
        ss.flags = qc.flags
        ss.state = "flagged" if qc.flags else "done"
        self._calibrate(secs, cur)
        self.ws.log(f"{ep_id}/{shot_id}: готов{' с флагами: ' + '; '.join(qc.flags) if qc.flags else ''}", ep_id)

    def _calibrate(self, secs: Optional[float], cur: dict) -> None:
        """Скользящее среднее секунд счёта на 1 с видео (нормировано на число рефов)."""
        if not secs or cur["dur"] <= 0:
            return
        observed = max(secs - 10, 1) / cur["dur"] / C.ref_weight(cur["refs"])
        cal = self.ws.read_state("calibration", {"sec_per_video_sec": self.settings.sec_per_video_sec, "n": 0})
        n = cal.get("n", 0)
        alpha = 0.5 if n < 3 else 0.2
        cal["sec_per_video_sec"] = round((1 - alpha) * cal["sec_per_video_sec"] + alpha * observed, 2)
        cal["n"] = n + 1
        self.ws.write_state("calibration", cal)
        self.settings.sec_per_video_sec = cal["sec_per_video_sec"]

    # ---------- сборка и загрузка ----------

    def _assemble(self, ep_id: str) -> None:
        ep = self.ws.load_episode(ep_id)
        st = self.ws.load_status(ep_id)
        epdir = self.ws.episode_dir(ep_id)
        by_id = {s.id: s for s in ep.shots}
        order = ep.assembly.order or [s.id for s in ep.shots]
        segs = []
        for sid in order:
            shot, ss = by_id[sid], st.shots[sid]
            if not ss.clip:
                raise RuntimeError(f"у шота {sid} нет клипа")
            path = epdir / ss.clip
            info = media.probe(path)
            a, b = shot.trim or (0.0, info.duration)
            segs.append(media.Segment(path, a, min(b, info.duration), info.has_audio))
        vertical = ep.shots[0].h > ep.shots[0].w
        out = epdir / "out" / f"{ep_id}.mp4"
        media.assemble(
            segs, out, vertical=vertical,
            music=(epdir / "audio" / ep.assembly.music) if ep.assembly.music else None,
            music_volume=ep.assembly.music_volume, clip_volume=ep.assembly.clip_volume,
            fade_out=ep.assembly.fade_out,
            subtitles=(epdir / ep.assembly.subtitles) if ep.assembly.subtitles else None,
        )
        st.output = f"out/{ep_id}.mp4"
        st.shorts = {}
        for sh in ep.shorts:
            p = media.cut_short(out, epdir / "out" / "shorts" / f"{sh.name}.mp4", sh.start, sh.end, sh.crop_x)
            st.shorts[sh.name] = str(p.relative_to(epdir)).replace("\\", "/")
        info = media.probe(out)
        times = ep.metadata.thumbnail_times or [info.duration * x for x in (0.15, 0.4, 0.7)]
        st.thumbnails = []
        for i, t in enumerate(times, 1):
            p = media.thumbnail(out, epdir / "out" / f"thumb_{i}.jpg", min(t, max(info.duration - 0.1, 0)))
            st.thumbnails.append(str(p.relative_to(epdir)).replace("\\", "/"))
        st.chosen_thumbnail = st.chosen_thumbnail or (st.thumbnails[0] if st.thumbnails else None)
        st.state = "ready"
        st.log.append(f"{now_iso()} собрано: {info.duration:.1f} с, Shorts: {len(st.shorts)}")
        self.ws.save_status(ep_id, st)
        self.ws.log(f"Эпизод {ep_id} собран ({info.duration:.0f} с)", ep_id)

    def _upload(self, ep_id: str) -> None:
        ep = self.ws.load_episode(ep_id)
        st = self.ws.load_status(ep_id)
        epdir = self.ws.episode_dir(ep_id)
        st.state = "uploading"
        self.ws.save_status(ep_id, st)
        md = ep.metadata
        vid = yt.upload(epdir / st.output, title=md.title or ep.title, description=md.description, tags=md.tags,
                        category_id=self.settings.youtube_category_id, language=self.settings.default_language)
        st.upload.video_id = vid
        st.upload.privacy = "private"
        st.upload.url = f"https://youtu.be/{vid}"
        if st.chosen_thumbnail:
            try:
                yt.set_thumbnail(vid, epdir / st.chosen_thumbnail)
            except Exception as e:  # обложки доступны только подтверждённым каналам
                st.upload.error = f"обложка не загружена: {e}"[:400]
        playlist = md.playlist_id or self.settings.youtube_playlist_id
        if playlist:
            try:
                yt.add_to_playlist(vid, playlist)
            except Exception as e:
                st.upload.error += f" плейлист: {e}"[:300]
        for sh in ep.shorts:
            if sh.name not in st.shorts or sh.name in st.shorts_upload:
                continue
            sid = yt.upload(epdir / st.shorts[sh.name], title=sh.title or f"{ep.title} #shorts",
                            description=sh.description or md.description, tags=md.tags,
                            category_id=self.settings.youtube_category_id, language=self.settings.default_language)
            st.shorts_upload[sh.name] = UploadInfo(video_id=sid, privacy="private", url=f"https://youtu.be/{sid}")
        st.state = "uploaded"
        st.log.append(f"{now_iso()} загружено как private: {st.upload.url}")
        self.ws.save_status(ep_id, st)
        self.ws.log(f"Эпизод {ep_id} загружен как private — ждёт публикации", ep_id)

    # ---------- действия пользователя ----------

    def publish(self, ep_id: str) -> None:
        st = self.ws.load_status(ep_id)
        if st.state != "uploaded" or not st.upload.video_id:
            raise RuntimeError("эпизод ещё не загружен")
        yt.set_privacy(st.upload.video_id, "public")
        st.upload.privacy = "public"
        for info in st.shorts_upload.values():
            yt.set_privacy(info.video_id, "public")
            info.privacy = "public"
        st.state = "published"
        st.log.append(f"{now_iso()} опубликовано")
        self.ws.save_status(ep_id, st)
        self.ws.log(f"Эпизод {ep_id} опубликован", ep_id)

    def reject(self, ep_id: str, reason: str = "") -> None:
        st = self.ws.load_status(ep_id)
        st.state = "rejected"
        st.log.append(f"{now_iso()} отклонено: {reason}")
        self.ws.save_status(ep_id, st)
        self.ws.log(f"Эпизод {ep_id} отклонён: {reason}", ep_id)

    def retry(self, ep_id: str) -> None:
        """После ошибки: вернуть эпизод на предыдущий этап."""
        st = self.ws.load_status(ep_id)
        if st.state == "error":
            st.state = "uploaded" if st.upload.video_id else ("ready" if st.output else "waiting")
            if st.state == "waiting":
                for ss in st.shots.values():
                    if ss.state == "failed":
                        ss.state = "pending"
            st.error = ""
            self.ws.save_status(ep_id, st)

    def choose_thumbnail(self, ep_id: str, rel: str) -> None:
        st = self.ws.load_status(ep_id)
        if rel not in st.thumbnails:
            raise ValueError("нет такой обложки")
        st.chosen_thumbnail = rel
        if st.upload.video_id:
            yt.set_thumbnail(st.upload.video_id, self.ws.episode_dir(ep_id) / rel)
        self.ws.save_status(ep_id, st)

    # ---------- ComfyUI ----------

    def _has_work(self) -> bool:
        return any(True for _ in self._pending_shots())

    def _maybe_start_comfy(self) -> None:
        bat = self.settings.comfy_start_bat
        if self.comfy_alive or not bat or self.paused or not in_window(self.settings):
            return
        if time.time() - self._last_comfy_start < 600 or not Path(bat).exists():
            return
        if not self._has_work():
            return
        self._last_comfy_start = time.time()
        res = comfy_proc.start(bat, self.ws.root, self.settings.comfy_hidden)
        self.ws.log(f"ComfyUI не отвечал — {res}")

    # ---------- ручное управление ComfyUI ----------

    def comfy_port(self) -> int:
        try:
            return int(self.settings.comfy_url.rsplit(":", 1)[1].split("/")[0])
        except (IndexError, ValueError):
            return 8188

    def comfy_start(self) -> str:
        if self.comfy.alive():
            return "уже работает"
        self._last_comfy_start = time.time()
        res = comfy_proc.start(self.settings.comfy_start_bat, self.ws.root, self.settings.comfy_hidden)
        self.ws.log(f"ComfyUI {res}")
        return res

    def comfy_stop(self) -> str:
        self._last_comfy_start = time.time()  # не перезапускать автоматически 10 минут
        res = comfy_proc.stop(self.comfy_port())
        self.ws.log(f"ComfyUI {res}")
        return res

    def comfy_restart(self) -> str:
        self.comfy_stop()
        comfy_proc.wait_down(self.comfy.alive)
        return self.comfy_start()

    # ---------- статистика ----------

    def _maybe_collect_stats(self, force: bool = False) -> None:
        if not force and time.time() - self._stats_at < 6 * 3600:
            return
        if not self.youtube_ok():
            return
        self._stats_at = time.time()

        def run():
            try:
                self.collect_stats()
            except Exception as e:
                self.ws.log(f"Статистика не собрана: {e}")

        threading.Thread(target=run, daemon=True).start()

    def collect_stats(self) -> dict:
        videos: dict[str, dict] = {}
        for ep_id in self.ws.episode_ids():
            st = self.ws.load_status(ep_id)
            if st.upload.video_id:
                videos[st.upload.video_id] = {"episode": ep_id, "kind": "episode"}
            for name, info in st.shorts_upload.items():
                if info.video_id:
                    videos[info.video_id] = {"episode": ep_id, "kind": "short", "name": name}
        ids = list(videos)
        basic = yt.video_stats(ids) if ids else {}
        try:
            deep = yt.analytics(ids)
        except Exception as e:  # Analytics API иногда отстаёт на 1–2 дня
            deep = {}
            self.ws.log(f"Analytics API: {e}")
        for vid, meta in videos.items():
            meta.update(basic.get(vid, {}))
            meta["analytics_28d"] = deep.get(vid, {})
        data = {"updated": now_iso(), "videos": videos}
        self.ws.write_state("stats", data)
        self.ws.log(f"Статистика обновлена: {len(ids)} видео")
        return data

    # ---------- сводка для окна и для Claude ----------

    def queue_eta(self) -> dict:
        total = 0.0
        n = 0
        for ep, st, shot in self._pending_shots():
            total += C.estimate_seconds(C.frames_for(shot.need) / 24, len(shot.refs), self.settings.sec_per_video_sec)
            n += 1
        if self.current:
            left = max(self.current["eta"] - (time.time() - self.current["since"]), 0)
            total += left
            n += 1
        return {"shots": n, "seconds": round(total)}

    def _write_app_state(self) -> None:
        self.ws.write_state("app", {
            "updated": now_iso(),
            "comfy_alive": self.comfy_alive,
            "in_window": in_window(self.settings),
            "paused": self.paused,
            "current": self.current,
            "queue": self.queue_eta(),
            "youtube": self.youtube_ok(),
            "sec_per_video_sec": self.settings.sec_per_video_sec,
        })
