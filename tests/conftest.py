import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def make_template() -> dict:
    """Упрощённая копия API-шаблона «h3 fast» с теми же номерами нод."""
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "x", "weight_dtype": "default"}},
        "2": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "lora_name": "turbo", "strength_model": 0.9}},
        "3": {"class_type": "PathchSageAttentionKJ", "inputs": {"model": ["2", 0], "sage_attention": "disabled", "allow_compile": True}},
        "5": {"class_type": "VAELoader", "inputs": {"vae_name": "v"}},
        "6": {"class_type": "AudioVAELoader", "inputs": {"vae_name": "a"}},
        "13": {"class_type": "MathExpression", "inputs": {"expression": "97"}},
        "19": {"class_type": "BasicScheduler", "inputs": {"model": ["3", 0], "scheduler": "simple", "steps": 8, "denoise": 1}},
        "20": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
        "21": {"class_type": "RandomNoise", "inputs": {"noise_seed": 1}},
        "22": {"class_type": "BasicGuider", "inputs": {"model": ["3", 0], "conditioning": ["118", 0]}},
        "23": {"class_type": "SamplerCustomAdvanced", "inputs": {"noise": ["21", 0], "guider": ["22", 0], "sampler": ["20", 0], "sigmas": ["19", 0], "latent_image": ["118", 1]}},
        "24": {"class_type": "VRAMCleanup", "inputs": {"anything": ["23", 0]}},
        "30": {"class_type": "VAEDecode", "inputs": {"samples": ["24", 0], "vae": ["5", 0]}},
        "116": {"class_type": "PrimitiveInt", "inputs": {"value": 4}},
        "118": {"class_type": "MiniMaxH3HybridRefAndKeyframe", "inputs": {"prompt": "", "width": 1344, "height": 768}},
        "121": {"class_type": "VHS_VideoCombine", "inputs": {"images": ["133", 0], "filename_prefix": "h3", "frame_rate": 24}},
        "133": {"class_type": "DenoRTXVFXVideoFinisher", "inputs": {"images": ["30", 0], "width": 2560, "height": 1464}},
        "149": {"class_type": "H3SLAAttention", "inputs": {"model": ["3", 0], "sparsity_ratio": 0.8, "block_size": "32"}},
    }


@pytest.fixture
def template():
    return make_template()


@pytest.fixture
def appdata(tmp_path, monkeypatch):
    d = tmp_path / "appdata"
    d.mkdir()
    monkeypatch.setenv("APPDATA", str(d))
    return d
