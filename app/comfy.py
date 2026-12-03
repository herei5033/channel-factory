"""ComfyUI: сборка промпта H3 (порт h3run из скилла h3-video-studio) и HTTP-клиент."""
from __future__ import annotations

import copy
import math
import random
import uuid
from pathlib import Path
from typing import Any, Optional

import requests

PRISM_UNET = "h3_prism_turbofusion_realism_int8_convrot.safetensors"
BASE_UNET = "minimax_h3_ref2va_pruned_int8_convrot.safetensors"
VIDEO_VAE = "minimax_h3_video_vae_int8_convrot.safetensors"


class TemplateError(Exception):
    pass


REQUIRED_NODES = ["1", "3", "5", "6", "13", "19", "20", "21", "22", "23", "116", "118", "121", "133"]


def check_template(tpl: dict) -> list[str]:
    """Что не так с шаблоном (пустой список — всё в порядке)."""
    problems = [f"нет ноды #{k}" for k in REQUIRED_NODES if k not in tpl]
    if "118" in tpl and tpl["118"].get("class_type") != "MiniMaxH3HybridRefAndKeyframe":
        problems.append("#118 не MiniMaxH3HybridRefAndKeyframe")
    if "121" in tpl and tpl["121"].get("class_type") != "VHS_VideoCombine":
        problems.append("#121 не VHS_VideoCombine")
    return problems


def frames_for(need: float) -> int:
    """Кадры 17k+5, не меньше need*24+1 (как в helper)."""
    f = max(5, round(need * 24) + 1)
    while f % 17 != 5:
        f += 1
    return f


def upscale_size(w: int, h: int) -> tuple[int, int]:
    if w >= h:
        return 2560, round(2560 * h / w / 8) * 8
    return round(2560 * w / h / 8) * 8, 2560


def build_prompt(
    tpl: dict,
    *,
    text: str,
    need: float,
    prefix: str,
    refs: list[str] = (),
    first: Optional[str] = None,
    last: Optional[str] = None,
    audio_file: Optional[str] = None,
    audio_start: Optional[float] = None,
    w: int = 1344,
    h: int = 768,
    seed: Optional[int] = None,
    loras: list = (),
    model: str = "prism",
    sla: bool = True,
    upscale: bool = True,
) -> tuple[dict, float, int]:
    """Возвращает (prompt в API-формате, длительность в секундах, seed)."""
    problems = check_template(tpl)
    if problems:
        raise TemplateError("; ".join(problems))
    P: dict[str, Any] = copy.deepcopy(tpl)
    F = frames_for(need)
    dur = F / 24
    P["13"]["inputs"]["expression"] = str(F)
    P["116"]["inputs"]["value"] = math.ceil(dur)
    P["118"]["inputs"]["prompt"] = text
    P["118"]["inputs"]["width"] = w
    P["118"]["inputs"]["height"] = h
    P["121"]["inputs"]["filename_prefix"] = prefix

    oW, oH = upscale_size(w, h)
    if P["133"].get("class_type") == "DenoRTXVFXVideoFinisher":
        P["133"]["inputs"]["width"] = oW
        P["133"]["inputs"]["height"] = oH
    else:
        P["133"] = {
            "class_type": "DenoRTXVFXVideoFinisher",
            "inputs": {
                "images": P["133"]["inputs"]["images"],
                "first_pass": "Deblur", "first_quality": "Medium",
                "upscale_pass": "VSR", "upscale_quality": "Ultra",
                "resize_type": "Manual", "scale": 2, "megapixels": 4,
                "width": oW, "height": oH, "divisible_by": "8",
                "ratio_preset": "16:9", "resize_method": "Fit (Letterbox/Pillarbox)",
            },
        }

    P["5"]["inputs"]["vae_name"] = VIDEO_VAE
    P["19"]["inputs"]["steps"] = 8
    prism = model == "prism"
    if prism:
        P["1"]["inputs"]["unet_name"] = PRISM_UNET
        P.pop("2", None)
        P["19"]["inputs"]["scheduler"] = "beta57"
        P["20"]["inputs"]["sampler_name"] = "lcm"
        prev: list = ["1", 0]
    else:
        if "2" not in P:
            raise TemplateError("для model=base нужна нода #2 (turbo LoRA)")
        P["1"]["inputs"]["unet_name"] = BASE_UNET
        P["19"]["inputs"]["scheduler"] = "simple"
        P["20"]["inputs"]["sampler_name"] = "res_multistep"
        prev = ["2", 0]

    P["3"]["inputs"]["sage_attention"] = "auto"
    P["3"]["inputs"]["allow_compile"] = False
    seed = seed if seed is not None else random.randrange(10**15)
    P["21"]["inputs"]["noise_seed"] = seed

    for i, (name, strength) in enumerate(loras):
        nid = str(800 + i)
        P[nid] = {"class_type": "LoraLoaderModelOnly",
                  "inputs": {"model": prev, "lora_name": name, "strength_model": float(strength)}}
        prev = [nid, 0]
    P["3"]["inputs"]["model"] = prev

    M: list = ["3", 0]
    if sla:
        if "149" not in P:
            P["149"] = {"class_type": "H3SLAAttention",
                        "inputs": {"model": ["3", 0], "sparsity_ratio": 0.8, "block_size": "32"}}
        M = ["149", 0]
    else:
        P.pop("149", None)
    P["19"]["inputs"]["model"] = M
    P["22"]["inputs"]["model"] = M

    k = 900
    for i, f in enumerate(refs):
        nid = str(k); k += 1
        P[nid] = {"class_type": "LoadImage", "inputs": {"image": f}}
        P["118"]["inputs"][f"ref_images.ref_image_{i}"] = [nid, 0]
    if first:
        nid = str(k); k += 1
        P[nid] = {"class_type": "LoadImage", "inputs": {"image": first}}
        P["118"]["inputs"]["first_frame"] = [nid, 0]
    if last:
        nid = str(k); k += 1
        P[nid] = {"class_type": "LoadImage", "inputs": {"image": last}}
        P["118"]["inputs"]["last_frame"] = [nid, 0]

    if audio_file is not None:
        P["950"] = {"class_type": "LoadAudio", "inputs": {"audio": audio_file}}
        P["951"] = {"class_type": "TrimAudioDuration",
                    "inputs": {"audio": ["950", 0], "start_index": float(audio_start or 0), "duration": dur}}
        P["118"]["inputs"]["ref_audios.ref_audio_0"] = ["951", 0]
        P["970"] = {"class_type": "PixaromaH3AudioSync",
                    "inputs": {"model": M, "latent": ["118", 1], "audio_vae": ["6", 0],
                               "track": ["951", 0], "H3SyncState": "{}"}}
        P["22"]["inputs"]["model"] = ["970", 0]
        P["23"]["inputs"]["latent_image"] = ["970", 1]

    if not upscale:
        src = P["133"]["inputs"]["images"]
        for node in P.values():
            for key, val in list(node.get("inputs", {}).items()):
                if isinstance(val, list) and len(val) == 2 and val[0] == "133":
                    node["inputs"][key] = src
        del P["133"]

    return P, dur, seed


def ref_weight(n_refs: int) -> float:
    if n_refs >= 6:
        return 2.3
    if n_refs >= 4:
        return 1.4
    return 1.0


def estimate_seconds(dur: float, n_refs: int, sec_per_video_sec: float) -> float:
    """ETA одного шота: длина × база × коэффициент рефов + апскейл/запись."""
    return dur * sec_per_video_sec * ref_weight(n_refs) + 10


class ComfyClient:
    def __init__(self, url: str, timeout: float = 10):
        self.url = url.rstrip("/")
        self.timeout = timeout
        self.client_id = uuid.uuid4().hex

    def alive(self) -> bool:
        try:
            return requests.get(f"{self.url}/system_stats", timeout=3).ok
        except requests.RequestException:
            return False

    def submit(self, prompt: dict) -> str:
        r = requests.post(f"{self.url}/prompt", json={"prompt": prompt, "client_id": self.client_id},
                          timeout=self.timeout)
        if not r.ok:
            raise RuntimeError(f"ComfyUI отказал: {r.status_code} {r.text[:500]}")
        return r.json()["prompt_id"]

    def history(self, prompt_id: str) -> Optional[dict]:
        r = requests.get(f"{self.url}/history/{prompt_id}", timeout=self.timeout)
        r.raise_for_status()
        return r.json().get(prompt_id)

    def queue_sizes(self) -> tuple[int, int]:
        r = requests.get(f"{self.url}/queue", timeout=self.timeout)
        r.raise_for_status()
        q = r.json()
        return len(q.get("queue_running", [])), len(q.get("queue_pending", []))

    def queued_ids(self) -> set[str]:
        r = requests.get(f"{self.url}/queue", timeout=self.timeout)
        r.raise_for_status()
        q = r.json()
        ids = set()
        for item in q.get("queue_running", []) + q.get("queue_pending", []):
            if len(item) > 1:
                ids.add(item[1])
        return ids

    def interrupt(self) -> None:
        requests.post(f"{self.url}/interrupt", timeout=self.timeout)

    def free(self) -> None:
        requests.post(f"{self.url}/free", json={"unload_models": True, "free_memory": True}, timeout=self.timeout)

    def download(self, filename: str, subfolder: str, kind: str, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with requests.get(f"{self.url}/view", params={"filename": filename, "subfolder": subfolder, "type": kind},
                          stream=True, timeout=120) as r:
            r.raise_for_status()
            with open(dest, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
        return dest


def history_result(h: dict) -> tuple[str, list[dict], Optional[float], str]:
    """(status: success|error|running, видеофайлы, секунды счёта, текст ошибки)."""
    st = h.get("status", {}) or {}
    status = st.get("status_str") or ("success" if st.get("completed") else "running")
    files: list[dict] = []
    for out in (h.get("outputs") or {}).values():
        for key in ("gifs", "videos", "images"):
            for item in out.get(key, []) or []:
                fn = item.get("filename", "")
                if fn.lower().endswith((".mp4", ".webm", ".mov", ".mkv")):
                    files.append(item)
    t0 = t1 = None
    err = ""
    for msg in st.get("messages", []) or []:
        if not isinstance(msg, list) or len(msg) < 2:
            continue
        name, data = msg[0], msg[1] or {}
        if name == "execution_start":
            t0 = data.get("timestamp")
        elif name in ("execution_success", "execution_error", "execution_interrupted"):
            t1 = data.get("timestamp")
            if name != "execution_success":
                err = str(data.get("exception_message") or name)[:500]
    secs = (t1 - t0) / 1000 if (t0 and t1) else None
    return status, files, secs, err
