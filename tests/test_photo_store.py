"""사진 창고(photo_store): 거르기 → 주인 확인 → 유아 정보글에 쓰기."""
import io
import json
import re
import zipfile

import pytest
from PIL import Image

from naver_autopost import generate, photo_store as ps, pipeline, places, profiles
from naver_autopost.config import Config


def photo(seed: int, camera=True, size=(1600, 1200), gps=True) -> bytes:
    """무늬가 서로 다른 사진."""
    import random
    rnd = random.Random(seed)
    small = Image.new("RGB", (9, 8))
    small.putdata([tuple(rnd.randrange(256) for _ in range(3)) for _ in range(72)])
    exif = Image.Exif()
    if camera:
        exif[271] = "Phone Maker"
    exif.get_ifd(0x8769)[36867] = "2026:01:18 10:00:00"
    if gps:
        exif.get_ifd(0x8825).update({1: "N", 2: (37.0, 26.0, 0.0)})
    buf = io.BytesIO()
    small.resize(size, Image.NEAREST).save(buf, "JPEG", exif=exif)
    return buf.getvalue()


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("PHOTO_STORE_DIR", str(tmp_path / "photo_store"))
    monkeypatch.setattr(places, "FaceFinder", lambda models_dir=None: object())
    monkeypatch.setattr(places, "find_faces", lambda img, detector=None: [])
    cfg = Config.load("childhood")
    cfg.data_dir, cfg.history_file = tmp_path / "data", tmp_path / "data" / "published_childhood.json"
    cfg.data_dir.mkdir()
    ps.ensure(ps.root())
    return cfg


@pytest.fixture
def claude(monkeypatch):
    """Claude 대신 답한다. verdicts에 없는 사진은 통과."""
    shown, verdicts = [], {}

    def run(cfg, prompt, log_file, tools=None, permission_mode="", **kw):
        assert permission_mode == "default" and not any("Bash" in t or "Web" in t for t in tools)
        ids = re.findall(r"(photo_[0-9a-f]{10})\.jpg", prompt)
        shown.append(ids)
        rows = [{"id": i, "use": True, "label": "나무 블록/", "desc": "나무 블록", "tags": ["블록"], **verdicts.get("*", {})}
                for i in ids]
        (log_file.parent / "tags.json").write_text(json.dumps({"photos": rows}), encoding="utf-8")
    monkeypatch.setattr(generate, "_run_claude", run)
    return shown, verdicts


def put(name, raw):
    (ps.root() / ps.INBOX / name).write_bytes(raw)


def approve():
    for p in (ps.root() / ps.REVIEW).glob("*.jpg"):
        p.rename(ps.root() / ps.READY / p.name)


def reasons():
    return {e["orig"]: e["reason"] for e in ps._load(ps.root()).values()}


def test_only_childhood_uses_store():
    assert {n for n, p in profiles.PROFILES.items() if p.photo_store} == {"childhood"}


def test_zip_and_files_wait_for_owner_then_become_usable(store, claude):
    put("a.jpg", photo(1))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Photos/b.jpg", photo(2))
        z.writestr("Photos/c.mp4", b"x")
    put("Photos-1.zip", buf.getvalue())
    res = ps.process(store)
    assert (res["new"], res["passed"], res["review"], res["ready"]) == (2, 2, 2, 0)      # 확인 전에는 쓸 수 없다
    assert "2장을 골랐습니다" in ps.summary(res)
    assert not list((ps.root() / ps.INBOX).iterdir())
    assert len(list((ps.root() / ps.ORIGINALS).iterdir())) == 2                          # 원본은 남긴다
    files = list((ps.root() / ps.REVIEW).iterdir())
    assert all(f.name.startswith("나무블록_") for f in files)
    with Image.open(files[0]) as img:
        assert not img.getexif() and max(img.size) == 1600                               # 위치·기기 정보 없음
    approve()
    assert len(ps.available(store)) == 2
    assert ps.summary(ps.process(store)) == ""


def test_local_screen_never_sends_bad_photos_to_claude(store, claude, monkeypatch):
    shown, _ = claude
    put("캡처.jpg", photo(1, camera=False))
    put("작음.jpg", photo(2, size=(640, 480)))
    put("원본.jpg", photo(3))
    put("원본_또.jpg", photo(3, gps=False))             # 내용이 같은 다른 파일
    exif = Image.Exif()
    exif[271] = "Phone"
    Image.new("RGB", (1600, 1200), (90, 90, 90)).save(ps.root() / ps.INBOX / "흐림.jpg", exif=exif)
    assert ps.process(store)["passed"] == 1
    assert sum(map(len, shown)) == 1
    got = reasons()
    assert "화면 캡처" in got["캡처.jpg"] and "작음" in got["작음.jpg"] and "흐림" in got["흐림.jpg"]
    monkeypatch.setattr(places, "find_faces", lambda img, detector=None: [(1, 1, 9, 9)])
    put("얼굴.jpg", photo(9))
    assert ps.process(store)["passed"] == 0
    assert sum(map(len, shown)) == 1                     # 얼굴 사진은 보내지 않는다
    assert reasons()["얼굴.jpg"] == "얼굴이 보임"
    assert "얼굴.jpg" in (ps.root() / ps.REJECTED).read_text(encoding="utf-8-sig")


def test_no_face_finder_means_nothing_moves(store, claude, monkeypatch):
    def boom(models_dir=None):
        raise places.PhotoError("없음")
    monkeypatch.setattr(places, "FaceFinder", boom)
    put("a.jpg", photo(1))
    with pytest.raises(places.PhotoError):
        ps.process(store)
    assert (ps.root() / ps.INBOX / "a.jpg").exists() and not claude[0]


def test_broken_file_stays_and_others_continue(store, claude):
    put("0깨짐.jpg", b"not a photo")
    put("b.jpg", photo(2))
    assert ps.process(store)["passed"] == 1
    assert [p.name for p in (ps.root() / ps.INBOX).iterdir()] == ["0깨짐.jpg"]


def test_claude_failure_keeps_photos_waiting(store, monkeypatch):
    def fail(*a, **k):
        raise RuntimeError("한도")
    monkeypatch.setattr(generate, "_run_claude", fail)
    put("a.jpg", photo(1))
    with pytest.raises(RuntimeError):
        ps.process(store)
    assert [e["status"] for e in ps._load(ps.root()).values()] == ["wait"]


@pytest.mark.parametrize("use", [False, "true", None])
def test_only_clear_yes_passes(store, claude, use):
    claude[1]["*"] = {"use": use, "reason": "이름표"}
    put("a.jpg", photo(1))
    res = ps.process(store)
    assert res["passed"] == 0 and res["review"] == 0 and reasons()["a.jpg"] == "이름표"


def test_raw_or_edited_photo_in_ready_folder_is_ignored(store, claude):
    put("a.jpg", photo(1))
    ps.process(store)
    (ps.root() / ps.READY / "직접넣음.jpg").write_bytes(photo(5))
    f = next((ps.root() / ps.REVIEW).glob("*.jpg"))
    (ps.root() / ps.READY / f.name).write_bytes(f.read_bytes() + b"x")
    assert ps.available(store) == []


def test_attach_copies_chosen_and_drops_the_rest(store, claude, tmp_path):
    for i in range(4):
        put(f"{i}.jpg", photo(i + 1))
    ps.process(store)
    approve()
    out = tmp_path / "out"
    assert ps.prepare_for_post(store, out) == 4
    assert "photo_candidates.json" in ps.candidates_line(out)
    names = [p["name"] for p in ps.available(store)]
    post = {"body_html": "".join(f"<p>문단</p><p>[[IMAGE:{n}]]</p>" for n in [*names[:3], "photo_ffffffffff", "card"]),
            "photos": [{"name": n, "alt": "블록"} for n in [*names, "photo_ffffffffff"]] + ["이상한 값"]}
    ps.attach(post, out)
    assert [p["name"] for p in post["photos"]] == names[:2]                  # 최대 2장
    assert re.findall(r"IMAGE:(\w+)", post["body_html"]) == [*names[:2], "card"]
    assert all((out / f"{n}.jpg").exists() for n in names[:2])
    before = json.dumps(post)
    ps.attach(post, out)
    assert json.dumps(post) == before
    store.history_file.write_text(json.dumps([{"photos_used": names[:2]}]), encoding="utf-8")
    assert [p["name"] for p in ps.available(store)] == names[2:]             # 쓴 사진은 다시 주지 않는다
    ps.block({names[2]: "bad: 사생활 - 이름표"})
    assert [p["name"] for p in ps.available(store)] == names[3:]


def test_post_without_store_is_unchanged(store, tmp_path):
    assert ps.prepare_for_post(store, tmp_path / "out") == 0
    assert "(없음)" in ps.candidates_line(tmp_path / "out")
    post = {"body_html": "<p>글</p><p>[[IMAGE:illust_a]]</p>"}
    ps.attach(post, tmp_path)
    assert post == {"body_html": "<p>글</p><p>[[IMAGE:illust_a]]</p>"}


def _attempt(cfg, tmp_path, monkeypatch, verdict="ok"):
    """글쓰기·그림·검수만 가짜로 두고 글 한 편을 끝까지 만든다."""
    from tests.test_childhood_pipeline import child_post
    drawn = []
    post = child_post()
    cfg.skip_gpt_check = True
    cfg.infographic = False

    def write(c, out_dir, today, feedback=""):
        names = [p["name"] for p in json.loads((out_dir / "photo_candidates.json").read_text(encoding="utf-8"))["photos"]]
        post["photos"] = [{"name": names[0], "alt": "나무 블록"}]
        post["body_html"] = post["body_html"].replace("<p>[[IMAGE:card]]</p>", f"<p>[[IMAGE:{names[0]}]]</p><p>[[IMAGE:card]]</p>", 1)
        (out_dir / "post.json").write_text(json.dumps(post, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(generate, "write_post", write)
    monkeypatch.setattr(generate, "repair_post", lambda c, o, e: pytest.fail(str(e)))
    monkeypatch.setattr(pipeline, "_make_illustrations",
                        lambda c, p, o: drawn.extend(i["name"] for i in p["illustrations"]))
    monkeypatch.setattr(generate, "factcheck", lambda c, o: {
        "verdict": "pass", "images": {p["name"]: verdict for p in json.loads((o / "post.json").read_text())["photos"]}})
    monkeypatch.setattr(pipeline, "_gpt_factcheck", lambda c, p, o: pipeline._load_post(p))
    monkeypatch.setattr(pipeline.notify, "send", lambda c, t: None)
    out = tmp_path / "day"
    out.mkdir()
    return pipeline._attempt(cfg, "2027-01-20", out, ""), drawn, out


def test_photo_replaces_one_ai_picture_end_to_end(store, claude, tmp_path, monkeypatch):
    put("a.jpg", photo(1))
    ps.process(store)
    approve()
    post, drawn, out = _attempt(store, tmp_path, monkeypatch)
    name = post["photos"][0]["name"]
    assert f"[[IMAGE:{name}]]" in post["body_html"] and (out / f"{name}.jpg").exists()
    assert len(drawn) <= store.illustration_count - 1
    assert "1장" in pipeline._photo_note(store, post)


def test_privacy_finding_drops_photo_for_good(store, claude, tmp_path, monkeypatch):
    put("a.jpg", photo(1))
    ps.process(store)
    approve()
    post, _, _ = _attempt(store, tmp_path, monkeypatch, "bad: 사생활 - 이름표가 보임")
    assert not post.get("photos") and "photo_" not in post["body_html"]
    assert ps.available(store) == []
