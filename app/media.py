"""ffmpeg: проверка клипов, контакт-листы, сборка серии, Shorts, обложки."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Optional

_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0  # без мигающих консолей в Windows


@lru_cache(maxsize=1)
def ffmpeg_bin() -> str:
    env = os.environ.get("CF_FFMPEG")
    if env:
        return env
    try:
        import imageio_ffmpeg  # встроенный ffmpeg, едет внутри exe

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass
    found = shutil.which("ffmpeg")
    if not found:
        raise RuntimeError("ffmpeg не найден")
    return found


def run(args: list[str], timeout: Optional[float] = None) -> subprocess.CompletedProcess:
    return subprocess.run([ffmpeg_bin(), "-hide_banner", *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout, creationflags=_NO_WINDOW)


@dataclass
class ProbeInfo:
    duration: float = 0.0
    width: int = 0
    height: int = 0
    has_audio: bool = False
    fps: float = 0.0


_DUR = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VID = re.compile(r"Stream #.*?Video:.*?(\d{2,5})x(\d{2,5})")
_FPS = re.compile(r"(\d+(?:\.\d+)?)\s*fps")


def probe(path: Path) -> ProbeInfo:
    """Без ffprobe (его нет во встроенном ffmpeg): разбираем вывод `ffmpeg -i`."""
    p = run(["-i", str(path)])
    info = ProbeInfo()
    m = _DUR.search(p.stderr)
    if m:
        info.duration = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
    for line in p.stderr.splitlines():
        if "Video:" in line and not info.width:
            mv = _VID.search(line)
            if mv:
                info.width, info.height = int(mv[1]), int(mv[2])
            mf = _FPS.search(line)
            if mf:
                info.fps = float(mf[1])
        if "Audio:" in line:
            info.has_audio = True
    return info


# ---------- проверка брака ----------

@dataclass
class QCResult:
    flags: list[str] = field(default_factory=list)
    duration: float = 0.0


def qc_clip(path: Path, expected: float, expect_people: Optional[int] = None) -> QCResult:
    res = QCResult()
    info = probe(path)
    res.duration = info.duration
    if info.duration <= 0:
        res.flags.append("файл не читается")
        return res
    if info.duration < expected - 0.15:
        res.flags.append(f"короче ожидаемого: {info.duration:.2f} с из {expected:.2f}")
    p = run(["-i", str(path), "-vf", "scale=320:-2,freezedetect=n=0.002:d=0.5,blackdetect=d=0.4:pix_th=0.08",
             "-an", "-f", "null", "-"], timeout=300)
    starts = [float(x) for x in re.findall(r"freeze_start:\s*([\d.]+)", p.stderr)]
    durs = [float(x) for x in re.findall(r"freeze_duration:\s*([\d.]+)", p.stderr)]
    for i, t0 in enumerate(starts):
        # фриз до самого конца клипа ffmpeg не закрывает — длительность считаем сами
        d = durs[i] if i < len(durs) else info.duration - t0
        res.flags.append(f"фриз {d:.1f} с (с {t0:.1f} с)")
    blacks = re.findall(r"black_start:([\d.]+)\s+black_end:([\d.]+)", p.stderr)
    for a, b in blacks:
        res.flags.append(f"чёрный кадр {float(a):.1f}–{float(b):.1f} с")
    # Лица и подсчёт людей — версия 1.1 (InsightFace/YOLO); expect_people пока не проверяется.
    return res


def contact_sheet(path: Path, dest: Path, cols: int = 6, rows: int = 2) -> Path:
    info = probe(path)
    d = max(info.duration, 0.1)
    dest.parent.mkdir(parents=True, exist_ok=True)
    p = run(["-y", "-i", str(path), "-vf", f"fps={cols * rows}/{d:.3f},scale=320:-2,tile={cols}x{rows}",
             "-frames:v", "1", "-q:v", "4", str(dest)], timeout=300)
    if not dest.exists():
        raise RuntimeError(f"контакт-лист не создан: {p.stderr[-400:]}")
    return dest


def last_frame(path: Path, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    run(["-y", "-sseof", "-0.1", "-i", str(path), "-frames:v", "1", "-update", "1", str(dest)], timeout=120)
    if not dest.exists():
        raise RuntimeError("не удалось вытащить последний кадр")
    return dest


# ---------- сборка ----------

@dataclass
class Segment:
    path: Path
    start: float
    end: float
    has_audio: bool


def _encode_args(nvenc: bool) -> list[str]:
    if nvenc:
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "19", "-b:v", "0", "-pix_fmt", "yuv420p"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p"]


def _run_encode(args_before: list[str], args_after: list[str], timeout: float) -> subprocess.CompletedProcess:
    """Сначала NVENC (видеокарта), при ошибке — libx264 (процессор)."""
    p = run([*args_before, *_encode_args(True), *args_after], timeout=timeout)
    if p.returncode != 0:
        p = run([*args_before, *_encode_args(False), *args_after], timeout=timeout)
    return p


def _esc_filter_path(p: Path) -> str:
    s = str(p).replace("\\", "/")
    return s.replace(":", "\\:").replace("'", "\\'")


def assemble(segments: list[Segment], dest: Path, *, vertical: bool = False, music: Optional[Path] = None,
             music_volume: float = 0.25, clip_volume: float = 1.0, fade_out: float = 1.0,
             subtitles: Optional[Path] = None, timeout: float = 3600) -> Path:
    if not segments:
        raise ValueError("нет шотов для сборки")
    W, H = (1440, 2560) if vertical else (2560, 1440)
    args: list[str] = ["-y"]
    for s in segments:
        args += ["-i", str(s.path)]
    total = sum(s.end - s.start for s in segments)
    n = len(segments)
    chains = []
    for i, s in enumerate(segments):
        d = s.end - s.start
        chains.append(
            f"[{i}:v]trim=start={s.start:.3f}:end={s.end:.3f},setpts=PTS-STARTPTS,fps=24,"
            f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1[v{i}]"
        )
        if s.has_audio:
            chains.append(
                f"[{i}:a]atrim=start={s.start:.3f}:end={s.end:.3f},asetpts=PTS-STARTPTS,"
                f"aresample=48000,aformat=channel_layouts=stereo,apad=whole_dur={d:.3f}[a{i}]"
            )
        else:
            chains.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={d:.3f}[a{i}]")
    chains.append("".join(f"[v{i}][a{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[vc][ac]")
    vlast = "vc"
    if subtitles:
        chains.append(f"[vc]subtitles='{_esc_filter_path(subtitles)}'[vs]")
        vlast = "vs"
    alast = "ac"
    if music:
        args += ["-stream_loop", "-1", "-i", str(music)]
        chains.append(f"[ac]volume={clip_volume}[acv]")
        chains.append(f"[{n}:a]atrim=duration={total:.3f},volume={music_volume},aresample=48000,"
                      f"aformat=channel_layouts=stereo[am]")
        chains.append("[acv][am]amix=inputs=2:duration=first:normalize=0[amx]")
        alast = "amx"
    if fade_out > 0 and total > fade_out:
        chains.append(f"[{alast}]afade=t=out:st={total - fade_out:.3f}:d={fade_out}[af]")
        alast = "af"
    dest.parent.mkdir(parents=True, exist_ok=True)
    p = _run_encode(
        [*args, "-filter_complex", ";".join(chains), "-map", f"[{vlast}]", "-map", f"[{alast}]"],
        ["-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart", str(dest)],
        timeout,
    )
    if p.returncode != 0 or not dest.exists():
        raise RuntimeError(f"сборка не удалась: {p.stderr[-800:]}")
    return dest


def cut_short(src: Path, dest: Path, start: float, end: float, crop_x: float = 0.5, timeout: float = 900) -> Path:
    cx = min(max(crop_x, 0.0), 1.0)
    vf = (f"crop=trunc(ih*9/16/2)*2:ih:(iw-trunc(ih*9/16/2)*2)*{cx:.3f}:0,"
          f"scale=1080:1920,setsar=1")
    dest.parent.mkdir(parents=True, exist_ok=True)
    p = _run_encode(["-y", "-ss", f"{start:.3f}", "-to", f"{end:.3f}", "-i", str(src), "-vf", vf],
                    ["-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(dest)], timeout)
    if p.returncode != 0 or not dest.exists():
        raise RuntimeError(f"Shorts не нарезан: {p.stderr[-600:]}")
    return dest


def thumbnail(src: Path, dest: Path, t: float) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    run(["-y", "-ss", f"{t:.3f}", "-i", str(src), "-frames:v", "1",
         "-vf", "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720", "-q:v", "2", str(dest)],
        timeout=120)
    if not dest.exists():
        raise RuntimeError(f"обложка на {t} с не создана")
    return dest
