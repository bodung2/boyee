"""유아 블로그: 최근 60일 안에 같은 주제를 다시 쓰지 않게 막는 발행 전 검사."""
import json
from pathlib import Path

import pytest

from naver_autopost import dedupe, generate, pipeline
from naver_autopost.config import Config
from tests.sample_post import make_post

ROWS = json.loads((Path(__file__).parent / "data" / "childhood_topics_sample.json").read_text(encoding="utf-8"))
for r in ROWS:
    r["source"] = "autopost"


def _found(row, days=60):
    earlier = [r for r in ROWS if r["date"] < row["date"]]
    return dedupe.recent_duplicate(row, earlier, row["date"], days)


def test_real_repeats_from_nov_dec_are_caught():
    """11~12월에 실제로 다시 쓴 주제들(건강검진 8차·예방접종·3세 무상교육·입학연기)"""
    for row in [r for r in ROWS if r.get("dup_of")]:
        found = _found(row)
        assert found is not None, row["title"]
        assert found[1]["date"] == row["dup_of"], (row["title"], found[1]["title"])


def test_preliminary_gathering_repeat_is_caught():
    row = next(r for r in ROWS if r["date"] == "2026-12-08")        # 예비소집 ← 11/18 취학통지서·예비소집
    assert _found(row)[1]["date"] == "2026-11-18"


def test_series_with_same_frame_is_not_a_duplicate():
    """'누리과정 ○○ 영역 부모 번역'처럼 틀만 같은 연재 글, 그 밖의 글은 막지 않는다"""
    dup_dates = {r["date"] for r in ROWS if r.get("dup_of")} | {"2026-12-08"}
    wrongly = [r["title"] for r in ROWS if r["date"] not in dup_dates and _found(r)]
    assert wrongly == []


def test_old_repeat_outside_window_is_allowed():
    row = next(r for r in ROWS if r["date"] == "2026-12-16")        # 11/21 글과 같은 주제
    assert _found(row, days=20) is None                             # 25일 전 글이라 20일 창 밖


def test_only_autoposts_count():
    row = next(r for r in ROWS if r["date"] == "2026-12-16")
    synced = [dict(r, source="sync") for r in ROWS if r["date"] < row["date"]]
    assert dedupe.recent_duplicate(row, synced, row["date"], 60) is None


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    c = Config.load("childhood")
    c.output_dir = tmp_path / "out"
    c.data_dir = tmp_path / "data"
    c.history_file = c.data_dir / "published_childhood.json"
    c.data_dir.mkdir(parents=True)
    c.history_file.write_text(json.dumps([r for r in ROWS if r["date"] < "2026-12-16"], ensure_ascii=False),
                              encoding="utf-8")
    return c


def test_pipeline_rejects_repeat_and_names_the_old_post(cfg, monkeypatch):
    assert cfg.profile.dedupe_days == 60
    repeat = next(r for r in ROWS if r["date"] == "2026-12-16")
    post = make_post(topic=repeat["topic"], title=repeat["title"])

    def fake_write(c, out_dir, today, feedback=""):
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "post.json").write_text(json.dumps(post, ensure_ascii=False), encoding="utf-8")
        return out_dir / "post.json"
    monkeypatch.setattr(generate, "write_post", fake_write)
    with pytest.raises(pipeline.Rejected, match="2026-11-21") as err:
        pipeline._attempt(cfg, "2026-12-16", cfg.output_dir / "2026-12-16", "")
    assert "다른 주제" in str(err.value)


def test_pipeline_lets_new_topic_through(cfg):
    post = make_post(topic="초등 입학식 날 흐름과 준비물", title="초등 입학식, 몇 시에 가서 무엇을 할까? | 입학식 날 흐름")
    path = cfg.output_dir / "p.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(post, ensure_ascii=False), encoding="utf-8")
    assert pipeline._duplicate_check(cfg, path, "2027-01-05") == ""


def test_other_profiles_do_not_check(cfg, tmp_path):
    edu = Config.load("edu")
    assert edu.profile.dedupe_days == 0
    assert pipeline._duplicate_check(edu, tmp_path / "none.json", "2027-01-05") == ""
