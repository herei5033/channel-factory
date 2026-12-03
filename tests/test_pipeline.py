"""Сквозной прогон: эпизод → имитация ComfyUI → проверка → сборка → Shorts → обложки."""
import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app import media
from app.config import Settings
from app.engine import Engine
from app.workspace import atomic_write_json
from tests.conftest import make_template
from tests.fake_comfy import FakeComfy


def make_ref(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    media.run(["-y", "-f", "lavfi", "-i", "color=c=red:s=64x64", "-frames:v", "1", str(path)])


def setup_ws(tmp_path, port, episode_extra=None):
    ws = tmp_path / "ws"
    s = Settings(workspace=str(ws), comfy_url=f"http://127.0.0.1:{port}", comfy_root=str(tmp_path / "comfy"),
                 comfy_start_bat="", render_window={"mode": "always"})
    eng = Engine(s)
    atomic_write_json(ws / "templates" / "h3_fast_api.json", make_template())
    ep = {
        "id": "ep001", "title": "Тестовая серия", "ready_to_render": True,
        "shots": [
            {"id": "s01", "text": "a", "need": 2.0, "refs": ["Z1.jpg"]},
            {"id": "s02", "text": "b", "need": 1.5, "first": "shot:s01", "trim": [0.2, 1.2]},
        ],
        "shorts": [{"name": "gag1", "start": 0.5, "end": 2.0}],
        "metadata": {"title": "Серия 1", "description": "описание", "tags": ["тест"]},
    }
    ep.update(episode_extra or {})
    make_ref(ws / "episodes" / "ep001" / "refs" / "Z1.jpg")
    atomic_write_json(ws / "episodes" / "ep001" / "episode.json", ep)
    return eng


def run_until(eng, pred, timeout=120):
    t0 = time.time()
    while time.time() - t0 < timeout:
        eng.tick()
        if pred():
            return True
        time.sleep(0.3)
    return False


def test_full_pipeline(tmp_path, appdata):
    fc = FakeComfy(tmp_path / "comfy_out", port=8899)
    fc.start()
    try:
        eng = setup_ws(tmp_path, 8899)
        run_until(eng, lambda: eng.ws.load_status("ep001").state in ("ready", "error"))
        for _ in range(100):  # сборка идёт в отдельном потоке
            if eng.ws.load_status("ep001").state in ("ready", "error"):
                break
            eng.tick(); time.sleep(0.3)
        st = eng.ws.load_status("ep001")
        assert st.state == "ready", (st.error, st.log)
        # реф попал в input ComfyUI, второй шот получил первый кадр из последнего кадра первого
        assert (tmp_path / "comfy" / "input" / "cf_ep001_Z1.jpg").exists()
        assert (tmp_path / "comfy" / "input" / "cf_ep001__last_s01.png").exists()
        out = eng.ws.episode_dir("ep001") / st.output
        info = media.probe(out)
        assert (info.width, info.height) == (2560, 1440)
        assert abs(info.duration - (56 / 24 + 1.0)) < 0.15  # s01 целиком + s02 обрезан до 1 с
        sh = media.probe(eng.ws.episode_dir("ep001") / st.shorts["gag1"])
        assert (sh.width, sh.height) == (1080, 1920) and abs(sh.duration - 1.5) < 0.15
        assert len(st.thumbnails) == 3 and st.chosen_thumbnail == st.thumbnails[0]
        assert all(s.sheet for s in st.shots.values())
        assert eng.ws.read_state("calibration")["n"] == 2
    finally:
        fc.stop()


def test_flags_and_review(tmp_path, appdata):
    fc = FakeComfy(tmp_path / "comfy_out", port=8898, freeze=True)  # серый статичный кадр → фриз
    fc.start()
    try:
        eng = setup_ws(tmp_path, 8898, {"shots": [{"id": "s01", "text": "a", "need": 2.0, "refs": ["Z1.jpg"]}],
                                        "shorts": []})
        assert run_until(eng, lambda: eng.ws.load_status("ep001").state == "review")
        st = eng.ws.load_status("ep001")
        assert st.shots["s01"].state == "flagged" and any("фриз" in f for f in st.shots["s01"].flags)
        # Claude решает: перегенерировать с новым текстом
        atomic_write_json(eng.ws.episode_dir("ep001") / "review.json",
                          {"decisions": [{"shot": "s01", "action": "regen", "text": "новый промпт"}]})
        assert run_until(eng, lambda: eng.ws.load_status("ep001").shots["s01"].attempts == 2
                         and eng.ws.load_status("ep001").state == "review")
        assert eng.ws.load_episode("ep001").shots[0].text == "новый промпт"
        assert (eng.ws.episode_dir("ep001") / "review_done_01.json").exists()
        # теперь принимаем как есть и собираем
        atomic_write_json(eng.ws.episode_dir("ep001") / "review.json", {"decisions": [], "assemble": True})
        run_until(eng, lambda: eng.ws.load_status("ep001").state == "ready", timeout=60)
        assert eng.ws.load_status("ep001").state == "ready"
    finally:
        fc.stop()


def test_web(tmp_path, appdata):
    from app.web import create_app

    s = Settings(workspace=str(tmp_path / "ws"), comfy_url="http://127.0.0.1:1", comfy_start_bat="")
    eng = Engine(s)
    atomic_write_json(eng.ws.path("ideas", "proposed", "i1.json"), {"id": "i1", "title": "Идея"})
    (eng.ws.path("secret.txt")).write_text("x")
    c = TestClient(create_app(eng))
    assert c.get("/api/state").status_code == 401
    assert c.get("/").status_code == 200
    assert c.post("/api/setup", json={"password": "короткий"[:5]}).status_code == 400
    assert c.post("/api/setup", json={"password": "очень-секретно"}).status_code == 200
    assert c.post("/api/setup", json={"password": "другой-пароль"}).status_code == 403
    c.post("/api/logout")
    assert c.post("/api/login", json={"password": "неверно"}).status_code == 401
    assert c.post("/api/login", json={"password": "очень-секретно"}).status_code == 200
    st = c.get("/api/state").json()
    assert st["ideas"]["proposed"][0]["title"] == "Идея" and st["template_ok"] is False
    assert c.post("/api/ideas/i1/decide", json={"approve": True, "comment": "го"}).status_code == 200
    assert eng.ws.path("ideas", "approved", "i1.json").exists()
    # шаблон проверяется при загрузке
    bad = c.post("/api/template", files={"file": ("t.json", b'{"1": {}}')})
    assert bad.status_code == 400
    good = c.post("/api/template", files={"file": ("t.json", json.dumps(make_template()).encode())})
    assert good.status_code == 200
    # выход из папки эпизода закрыт
    (eng.ws.episode_dir("ep9")).mkdir(parents=True)
    atomic_write_json(eng.ws.episode_dir("ep9") / "episode.json", {"id": "ep9", "title": "t", "shots": []})
    assert c.get("/files/ep9/../../secret.txt").status_code == 404
    assert c.get("/files/ep9/episode.json").status_code == 200
