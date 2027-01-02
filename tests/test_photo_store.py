"""사진 창고: 처리·설명이 끝난 사진만, 한 번만, 유아 블로그에서만 쓴다."""
import json
import os
import random
import re
import time

import pytest
from PIL import Image

from naver_autopost import content, generate, photo_store as ps, pipeline, places, profiles
from naver_autopost.config import Config
from tests.test_childhood_formats import BODY, CARD, post

GPS = 0x8825


def photo(path, seed, size=(640, 480)):
    path.parent.mkdir(parents=True, exist_ok=True)
    rnd = random.Random(seed)
    small = Image.new("RGB", (9, 8))
    small.putdata([(rnd.randrange(256),) * 3 for _ in range(72)])
    exif = Image.Exif()
    exif[271] = "Phone"
    exif.get_ifd(GPS)[1] = "N"
    small.resize(size, Image.BICUBIC).save(path, "JPEG", exif=exif, quality=95)
    os.utime(path, (time.time() - 3600 + seed,) * 2)


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("PHOTO_STORE", str(tmp_path / "사진창고"))
    monkeypatch.setattr(ps, "SETTLE_SEC", -1)
    monkeypatch.setattr(places, "FaceFinder", lambda d=None: object())
    monkeypatch.setattr(places, "find_faces", lambda img, det=None: [])
    c = Config.load("childhood")
    c.data_dir, c.output_dir = tmp_path / "data", tmp_path / "out"
    c.data_dir.mkdir()
    c.history_file = c.data_dir / "published_childhood.json"
    c.seen = []

    def claude(cfg, prompt, log_file, light=False, tools=None, **kw):
        rows = json.loads(re.search(r"\[\n.*?\n\]", prompt, re.S).group(0))
        c.seen.append([r["hint"] for r in rows])
        out = [{"id": r["id"], "ok": "이름표" not in r["hint"], "desc": r["hint"] + " 사진", "tags": ["물건"],
                "cover": "대표" in r["hint"], "why": "사생활"} for r in rows if "무응답" not in r["hint"]]
        (c.data_dir / "photo_store" / "describe.json").write_text(json.dumps({"photos": out}), encoding="utf-8")
    monkeypatch.setattr(generate, "_run_claude", claude)
    return c


def stock(cfg, *names):
    for n in names:
        photo(ps.root() / f"{n}.jpg", sum(map(ord, n)))
    return {r["hint"]: r["id"] for r in ps.available(cfg, ps.refresh(cfg))}


def test_only_checked_photos_are_usable_and_originals_stay(cfg):
    ids = stock(cfg, "입학/필통", "이름표", "무응답", "_빼기/비밀")
    assert set(ids) == {"입학/필통"}
    with Image.open(cfg.data_dir / "photo_store" / f"{ids['입학/필통']}.jpg") as im:
        assert len(im.getexif()) == 0 and not im.getexif().get_ifd(GPS)          # 위치 정보 없음
    assert (ps.root() / "이름표.jpg").exists() and (ps.root() / "_안내.txt").exists()
    assert not any("비밀" in h for batch in cfg.seen for h in batch)
    cfg.seen.clear()
    ps.refresh(cfg)
    assert cfg.seen == [["무응답"]]                                              # 답을 못 받은 것만 다시 본다


def test_no_face_tool_means_no_photo(cfg, monkeypatch):
    def broken(d=None):
        raise places.PhotoError("OpenCV 없음")
    monkeypatch.setattr(places, "FaceFinder", broken)
    photo(ps.root() / "a.jpg", 1)
    with pytest.raises(places.PhotoError):
        ps.refresh(cfg)
    assert ps.available(cfg) == []


def test_used_or_near_identical_photo_is_not_offered_again_on_any_blog(cfg):
    ids = stock(cfg, "필통", "가방")
    with Image.open(ps.root() / "필통.jpg") as im:
        im.resize((600, 450)).save(ps.root() / "필통2.jpg", quality=80)           # 연달아 찍은 같은 사진
    assert len(ps.available(cfg, ps.refresh(cfg))) == 3
    (cfg.data_dir / "published_edu.json").write_text(json.dumps([{"store_photos": [ids["필통"]]}]), encoding="utf-8")
    assert [r["id"] for r in ps.available(cfg)] == [ids["가방"]]
    (cfg.data_dir / "published_edu.json").write_text("[]", encoding="utf-8")      # 글을 지우고 이력에서 빼면 다시 쓸 수 있다
    assert len(ps.available(cfg)) == 3
    (cfg.data_dir / "published_edu.json").write_text("{깨짐", encoding="utf-8")    # 모르면 쓰지 않는다
    with pytest.raises(RuntimeError):
        ps.available(cfg)


def test_deleting_original_withdraws_photo(cfg):
    ids = stock(cfg, "필통")
    (ps.root() / "필통.jpg").unlink()
    assert ps.available(cfg, ps.refresh(cfg)) == []
    assert not (cfg.data_dir / "photo_store" / f"{ids['필통']}.jpg").exists()


def run_attempt(cfg, monkeypatch, written, verdict):
    monkeypatch.setattr(generate, "write_post", lambda c, o, t, f="": (o / "post.json").write_text(
        json.dumps(written(json.loads((o / "photo_store.json").read_text(encoding="utf-8"))["photos"]), ensure_ascii=False),
        encoding="utf-8"))

    def factcheck(c, o):
        return {"verdict": "pass", "images": verdict}
    monkeypatch.setattr(generate, "factcheck", factcheck)
    monkeypatch.setattr(pipeline, "_make_illustrations", lambda *a: None)
    cfg.gpt_factcheck = False
    out = cfg.output_dir / "2027-01-20"
    return pipeline._attempt(cfg, "2027-01-20", out, ""), out


def with_photos(*ids, **kw):
    marks = "".join(f"<p>[[IMAGE:{n}]]</p>" for n, _ in zip(ps.NAMES, ids))
    p = post("F2", BODY["F2"].replace("<h2>집에서는</h2>", marks + "<h2>집에서는</h2>"))
    p.update(photos=[{"name": n, "id": i} for n, i in zip(ps.NAMES, ids)],
             illustrations=[{"name": "illust_a", "prompt": "x"}, {"name": "illust_b", "prompt": "y"}], **kw)
    return p


def test_photo_reaches_the_post_without_card_and_with_one_ai_image(cfg, monkeypatch):
    ids = stock(cfg, "대표필통", "가방")
    got, out = run_attempt(cfg, monkeypatch, lambda offered: with_photos(ids["대표필통"], "P없는번호", cover_photo="photo_a"),
                           {"photo_a": "ok"})
    assert "[[IMAGE:photo_a]]" in got["body_html"] and "photo_b" not in got["body_html"]      # 창고에 없는 번호는 뺀다
    assert CARD not in got["body_html"] and len(got["illustrations"]) == 1
    used = {}
    monkeypatch.setattr(pipeline.images, "make_thumbnail_scene", lambda t, scene, o, tone: used.update(scene=scene.name) or o)
    monkeypatch.setattr(pipeline.images, "make_card", lambda c, o, tone=None: o)
    imgs = pipeline.render_images(cfg, got, out)
    assert imgs["photo_a"].exists() and used["scene"] == "photo_a.jpg" and "card" not in imgs


@pytest.mark.parametrize("why,left", [("bad: 사생활 - 이름이 보임", 0), ("bad: 주제와 다름 - 가방", 1)])
def test_photo_dropped_in_review_does_not_cost_the_post(cfg, monkeypatch, why, left):
    ids = stock(cfg, "필통")
    got, out = run_attempt(cfg, monkeypatch, lambda offered: with_photos(ids["필통"]), {"photo_a": why})
    assert got["photos"] == [] and "photo_a" not in got["body_html"] and not (out / "photo_a.jpg").exists()
    assert len(ps.available(cfg)) == left                     # 사생활 문제만 창고에서도 뺀다


def test_cover_needs_a_cover_photo_and_two_picks_must_differ(cfg, tmp_path):
    ids = stock(cfg, "필통")
    out = tmp_path / "o"
    ps.offer(cfg, out)
    p = with_photos(ids["필통"], ids["필통"], cover_photo="photo_a")
    assert ps.apply(cfg, p, out) == {"photo_b"} and "cover_photo" not in p


def test_broken_store_still_writes_post(cfg, monkeypatch):
    def boom(*a):
        raise places.PhotoError("x")
    monkeypatch.setattr(ps, "offer", boom)
    seen = {}

    def write(c, o, t, f=""):
        seen["line"] = generate._persona_lines(c, out_dir=o)
        raise generate.NoPostError("여기까지")
    monkeypatch.setattr(generate, "write_post", write)
    (cfg.output_dir / "d").mkdir(parents=True)
    with pytest.raises(pipeline.Rejected):
        pipeline._attempt(cfg, "2027-01-20", cfg.output_dir / "d", "")
    assert "PHOTO_STORE_FILE=(없음)" in seen["line"]


def test_only_childhood_uses_the_store():
    on = [n for n, p in profiles.PROFILES.items() if p.photo_store]
    assert on == ["childhood"]                                # 투자·시황 블로그는 절대 켜지 않는다
    assert "PHOTO_STORE_FILE" not in generate._persona_lines(Config.load("invest"), out_dir=content and __import__("pathlib").Path("."))


def test_note_counts_and_asks_for_more(cfg):
    ids = stock(cfg, "필통", "가방")
    text = ps.note(cfg, {"photos": [{"id": ids["필통"]}]})
    assert "1장 사용, 1장 남음" in text and "더 넣어" in text
