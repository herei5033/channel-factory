import pytest

from app import comfy as C


def test_frames_rule():
    for need in (1.0, 2.0, 2.3, 4.0, 5.4, 7.3, 8.0):
        f = C.frames_for(need)
        assert f % 17 == 5 and f >= round(need * 24) + 1 and f - 17 < round(need * 24) + 1


def test_prism_prompt(template):
    P, dur, seed = C.build_prompt(template, text="hi", need=4.0, prefix="cf/ep/s01", refs=["cf/ep/a.jpg", "cf/ep/b.jpg"],
                                  loras=[("h3\\x.safetensors", 0.9)], seed=777)
    assert "2" not in P  # turbo LoRA запечена в PRISM
    assert P["1"]["inputs"]["unet_name"] == C.PRISM_UNET
    assert P["19"]["inputs"]["scheduler"] == "beta57" and P["20"]["inputs"]["sampler_name"] == "lcm"
    assert P["800"]["inputs"]["model"] == ["1", 0] and P["3"]["inputs"]["model"] == ["800", 0]
    assert P["19"]["inputs"]["model"] == ["149", 0] and P["22"]["inputs"]["model"] == ["149", 0]
    assert P["118"]["inputs"]["ref_images.ref_image_1"] == ["901", 0]
    assert P["21"]["inputs"]["noise_seed"] == 777 and seed == 777
    assert int(P["13"]["inputs"]["expression"]) == C.frames_for(4.0)
    assert P["116"]["inputs"]["value"] == 5 and abs(dur - C.frames_for(4.0) / 24) < 1e-9


def test_base_audio_noupscale_nosla(template):
    P, dur, _ = C.build_prompt(template, text="x", need=3, prefix="p", model="base", sla=False, upscale=False,
                               audio_file="cf/ep/song.mp3", audio_start=12.5, first="cf/ep/f.png")
    assert P["2"]["inputs"]["lora_name"] == "turbo" and P["3"]["inputs"]["model"] == ["2", 0]
    assert "149" not in P and P["19"]["inputs"]["model"] == ["3", 0]
    assert P["951"]["inputs"]["start_index"] == 12.5 and P["951"]["inputs"]["duration"] == dur
    assert P["22"]["inputs"]["model"] == ["970", 0] and P["23"]["inputs"]["latent_image"] == ["970", 1]
    assert "133" not in P and P["121"]["inputs"]["images"] == ["30", 0]
    assert P["118"]["inputs"]["first_frame"] == ["900", 0]


def test_vertical_upscale_size():
    assert C.upscale_size(1344, 768) == (2560, 1464)
    assert C.upscale_size(768, 1344) == (1464, 2560)


def test_bad_template():
    with pytest.raises(C.TemplateError):
        C.build_prompt({"1": {}}, text="x", need=2, prefix="p")


def test_history_parse():
    h = {"status": {"status_str": "success", "messages": [["execution_start", {"timestamp": 1000}],
                                                          ["execution_success", {"timestamp": 61000}]]},
         "outputs": {"121": {"gifs": [{"filename": "a.mp4", "subfolder": "cf/ep", "type": "output"},
                                      {"filename": "a.png", "subfolder": "", "type": "output"}]}}}
    status, files, secs, err = C.history_result(h)
    assert status == "success" and len(files) == 1 and secs == 60 and err == ""
