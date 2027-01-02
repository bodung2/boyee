"""이미지 비교 실험: 공식 자료 화면(shot) vs AI 그림(ai) — 교육 블로그 두 글이 날마다 갈래를 바꿔 쓴다."""
import json

import pytest

from naver_autopost import content, profiles, source_shot
from tests.sample_post import make_post


@pytest.fixture(autouse=True)
def _window(monkeypatch):
    monkeypatch.setenv("IMAGE_EXPERIMENT", "on")
    monkeypatch.setenv("IMAGE_EXPERIMENT_START", "2027-01-03")
    monkeypatch.setenv("IMAGE_EXPERIMENT_DAYS", "28")


def _post():
    post = make_post()
    post["body_html"] = ("<ol><li>a</li><li>b</li><li>c</li></ol><p>[[IMAGE:illust_a]]</p>"
                         "<h2>1. 큰 그림</h2><p>교원 연가는 재직 기간에 따라 21일까지입니다.</p><p>[[IMAGE:illust_b]]</p>"
                         "<p>[[IMAGE:card]]</p>")
    post["illustrations"] = [{"name": "illust_a", "prompt": "x"}, {"name": "illust_b", "prompt": "y"}]
    post["sources"] = [
        {"title": "국가공무원 복무규정", "publisher": "국가법령정보센터", "url": "https://www.law.go.kr/a", "primary": True},
        {"title": "안내 자료", "publisher": "교육청", "url": "https://x.go.kr/f.pdf", "primary": True},
        {"title": "기사", "publisher": "신문", "url": "https://news.example/1", "primary": False},
    ]
    post["claims"] = [
        {"text": "교원 연가는 재직 기간에 따라 21일까지입니다.", "source_url": "https://www.law.go.kr/a",
         "quote": "재직기간 6년 이상 21일"},
        {"text": "교원 연가는 재직 기간에 따라 21일까지입니다.", "source_url": "https://x.go.kr/f.pdf", "quote": "pdf"},
        {"text": "교원 연가는 재직 기간에 따라 21일까지입니다.", "source_url": "https://news.example/1", "quote": "기사"},
        {"text": "팩트체크에서 지워진 문장입니다.", "source_url": "https://www.law.go.kr/a", "quote": "지워짐"},
    ]
    return post


def test_two_edu_posts_take_different_arms_each_day_and_swap_next_day():
    a1, b1 = source_shot.arm_for("edu", "2027-01-05"), source_shot.arm_for("edu_series", "2027-01-05")
    a2, b2 = source_shot.arm_for("edu", "2027-01-06"), source_shot.arm_for("edu_series", "2027-01-06")
    assert {a1, b1} == {"shot", "ai"} and (a2, b2) == (b1, a1)
    assert source_shot.arm_for("edu", "2027-01-02") is None            # 시작 전
    assert source_shot.arm_for("edu", "2027-01-31") is None            # 28일 지나면 끝
    assert source_shot.arm_for("childhood", "2027-01-05") is None      # 교육 블로그만


def test_experiment_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("IMAGE_EXPERIMENT", "off")
    assert source_shot.arm_for("edu", "2027-01-05") is None


def test_candidates_only_primary_web_pages_with_surviving_claims():
    cands = source_shot.candidates(content.normalize(_post()))
    assert [c["url"] for c in cands] == ["https://www.law.go.kr/a"]     # PDF·비1차 출처는 빼고
    assert cands[0]["quotes"] == ["재직기간 6년 이상 21일"]             # 본문에서 지워진 사실의 발췌도 뺀다


def _shot_day():
    return next(d for d in ("2027-01-05", "2027-01-06") if source_shot.arm_for("edu", d) == "shot")


def test_shot_arm_replaces_second_illustration_with_captioned_screen(tmp_path):
    post, day = content.normalize(_post()), _shot_day()

    def fake(url, quotes, out):
        out.write_bytes(b"png")
        return True
    assert source_shot.apply("edu", post, tmp_path, day, shoot=fake) is None
    body = post["body_html"]
    assert "[[IMAGE:illust_b]]" not in body and "[[IMAGE:illust_a]]" in body
    assert "[[IMAGE:source_shot]]" in body and "국가법령정보센터 「국가공무원 복무규정」 원문 화면" in body
    assert post["image_arm"] == "shot" and source_shot.image_path(post, tmp_path)
    assert not [e for e in content.validate(post, profiles.get("edu")) if "이미지 표시" in e]
    # 이어서 실행해도 두 번 넣지 않는다
    source_shot.apply("edu", post, tmp_path, day, shoot=lambda *a: pytest.fail("다시 찍으면 안 됨"))
    assert post["body_html"].count("[[IMAGE:source_shot]]") == 1


def test_failed_shot_keeps_ai_image_and_records_ai(tmp_path):
    post, day = content.normalize(_post()), _shot_day()
    note = source_shot.apply("edu", post, tmp_path, day, shoot=lambda *a: False)
    assert "[[IMAGE:illust_b]]" in post["body_html"] and post["image_arm"] == "ai" and note


def test_ai_arm_changes_nothing(tmp_path):
    post = content.normalize(_post())
    day = next(d for d in ("2027-01-05", "2027-01-06") if source_shot.arm_for("edu", d) == "ai")
    before = post["body_html"]
    source_shot.apply("edu", post, tmp_path, day, shoot=lambda *a: pytest.fail("ai 갈래는 찍지 않음"))
    assert post["body_html"] == before and post["image_arm"] == "ai"


def test_capture_finds_quote_and_highlights(tmp_path):
    pytest.importorskip("playwright")
    page = tmp_path / "law.html"
    page.write_text("<html><body style='font-size:18px'>" + "<p>앞부분 문단입니다.</p>" * 60
                    + "<p id='t'>제15조(연가일수) 재직기간 6년 이상 21일</p>" + "<p>뒷부분</p>" * 40
                    + "</body></html>", encoding="utf-8")
    out = tmp_path / "shot.png"
    try:
        ok = source_shot.capture(page.as_uri(), ["재직기간 6년 이상 21일"], out, timeout_ms=15_000)
    except Exception as e:  # noqa: BLE001 - 브라우저가 없는 환경
        pytest.skip(f"브라우저 없음: {e}")
    assert ok and out.exists()
    from PIL import Image
    img = Image.open(out).convert("RGB")
    assert img.size == (source_shot.VIEWPORT["width"], source_shot.VIEWPORT["height"])
    yellowish = sum(1 for x in range(0, img.width, 8) for y in range(0, img.height, 8)
                    if (lambda p: p[0] > 230 and p[1] > 200 and p[2] < 210)(img.getpixel((x, y))))
    assert yellowish > 20                                             # 노란 표시가 들어갔다
    assert not source_shot.capture(page.as_uri(), ["이 페이지에 없는 문장입니다"], tmp_path / "no.png",
                                   timeout_ms=15_000)


def test_export_compares_arms_across_edu_and_tips(tmp_path, monkeypatch):
    from growth_lab import export, store
    from growth_lab.config import LabConfig
    cfg = LabConfig.load() if hasattr(LabConfig, "load") else None
    if cfg is None:
        pytest.skip("LabConfig.load 없음")
    cfg.history_dir = tmp_path
    cfg.output_dir = tmp_path / "out"
    monkeypatch.setattr(cfg, "history_file", lambda blog: tmp_path / "published_edu.json", raising=False)
    (tmp_path / "published_edu.json").write_text(json.dumps([
        {"date": "2027-01-05", "title": "매일 글", "url": "https://blog.naver.com/flw3148/1", "source": "autopost",
         "image_arm": "shot"}], ensure_ascii=False), encoding="utf-8")
    (tmp_path / "published_edu_series.json").write_text(json.dumps([
        {"date": "2027-01-05", "title": "교직 꿀팁", "url": "https://blog.naver.com/flw3148/2", "source": "autopost",
         "image_arm": "ai"}], ensure_ascii=False), encoding="utf-8")
    days = [f"2027-01-{d:02d}" for d in range(5, 20)]
    daily = {"fetched": days, "posts": {"https://blog.naver.com/flw3148/1": {d: 3 for d in days},
                                        "https://blog.naver.com/flw3148/2": {d: 5 for d in days}}}
    monkeypatch.setattr(store, "load_daily", lambda c, b: daily)
    monkeypatch.setattr(store, "load_metrics", lambda c, b: [])
    text = export.build("edu", cfg, "2027-01-20")
    assert "## 이미지 실험" in text
    assert "| ai | 1 |" in text and "| shot | 1 |" in text
