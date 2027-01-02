"""경험 메모 창고(persona/경험메모.txt): 블로그 주인의 진짜 경험을 유아 정보글에 골라 쓰기."""
import json
import os
import time
from datetime import datetime

import pytest

from naver_autopost import content, generate, notes, pipeline, profiles
from naver_autopost.config import Config
from tests.sample_post import make_post

MEMO = """# 설명 줄은 읽지 않는다
2027-01-05 둘째가 어린이집 가방을 스스로 싸겠다고 해서 10분 늦었다. 그래도 다음 날은 5분 빨랐다.

2027-01-06 학부모 상담에서 "한글 다 떼고 보내야 하나요?"를 올해도 세 번 넘게 들었다.

짧음

[2027.01.08] 첫째가 줄넘기를 처음으로
두 번 연속 넘었다. 한참 웃었다.
"""


@pytest.fixture
def memo(tmp_path, monkeypatch):
    p = tmp_path / "persona" / "경험메모.txt"
    p.parent.mkdir()
    p.write_text(MEMO, encoding="utf-8")
    monkeypatch.setenv("EXPERIENCE_NOTES_FILE", str(p))
    return p


def test_load_splits_by_blank_lines_and_reads_dates(memo):
    got = notes.load(memo)
    assert [n["date"] for n in got] == ["2027-01-05", "2027-01-06", "2027-01-08"]
    assert got[2]["text"] == "첫째가 줄넘기를 처음으로 두 번 연속 넘었다. 한참 웃었다."   # 여러 줄은 한 메모
    assert all(n["id"].startswith("N") and len(n["id"]) == 7 for n in got)
    assert notes.note_id(got[0]["text"]) == got[0]["id"]                              # 내용이 같으면 번호도 같다


def test_notepad_ansi_file_is_read(memo):
    memo.write_bytes(MEMO.encode("cp949"))
    assert len(notes.load(memo)) == 3


def test_template_is_created_and_counts_as_empty(tmp_path):
    p = notes.ensure_template(tmp_path / "persona" / "경험메모.txt")
    assert p.exists() and "적지 말 것" in p.read_text(encoding="utf-8")
    assert notes.load(p) == []                          # 예시는 모두 '#' 줄이라 글에 쓰이지 않는다
    assert notes.stale(p)


def test_prepare_gives_only_unused_notes_newest_first(memo, tmp_path):
    first = notes.load(memo)[0]["id"]
    hist = tmp_path / "published_childhood.json"
    hist.write_text(json.dumps([{"source": "autopost", "notes_used": [first]}]), encoding="utf-8")
    out = tmp_path / "out"
    path = notes.prepare_for_post(out, [hist], memo)
    given = json.loads(path.read_text(encoding="utf-8"))["notes"]
    assert [n["date"] for n in given] == ["2027-01-08", "2027-01-06"]
    assert notes.clean_used([given[0]["id"], first, "N000000"], out) == [given[0]["id"]]   # 넘긴 메모만 인정


def test_prepare_with_all_used_gives_nothing(memo, tmp_path):
    hist = tmp_path / "h.json"
    hist.write_text(json.dumps([{"source": "autopost", "notes_used": [n["id"] for n in notes.load(memo)]}]),
                    encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    (out / "experience_notes.json").write_text("{}", encoding="utf-8")
    assert notes.prepare_for_post(out, [hist], memo) is None
    assert not (out / "experience_notes.json").exists()


def test_stale_by_file_age(memo):
    assert not notes.stale(memo)
    old = time.time() - 8 * 86400
    os.utime(memo, (old, old))
    assert notes.stale(memo)


def test_prompt_lines_point_at_notes_for_childhood_only(memo, tmp_path):
    out = tmp_path / "out"
    notes.prepare_for_post(out, [], memo)
    child = Config.load("childhood")
    assert "EXPERIENCE_NOTES_FILE=" in generate._persona_lines(child, out_dir=out)
    assert "(없음)" not in generate._persona_lines(child, out_dir=out).split("EXPERIENCE_NOTES_FILE=")[1].splitlines()[0]
    assert "EXPERIENCE_NOTES_FILE=(없음)" in generate._persona_lines(child, out_dir=tmp_path / "empty")
    assert "EXPERIENCE_NOTES_FILE" not in generate._persona_lines(Config.load("edu"), out_dir=out)


def test_reminder_on_monday_when_notes_are_stale(memo, tmp_path):
    cfg = Config.load("childhood")
    old = time.time() - 8 * 86400
    os.utime(memo, (old, old))
    monday, tuesday = datetime(2027, 1, 4, 20, 0), datetime(2027, 1, 5, 20, 0)
    assert "경험 메모가 비어" in pipeline._notes_reminder(cfg, {}, tmp_path, now=monday)
    assert pipeline._notes_reminder(cfg, {}, tmp_path, now=tuesday) == ""
    out = tmp_path / "out"
    notes.prepare_for_post(out, [], memo)
    used = notes.load(memo)[0]["id"]
    assert f"({used})" in pipeline._notes_reminder(cfg, {"notes_used": [used]}, out, now=tuesday)
    assert pipeline._notes_reminder(Config.load("edu"), {}, tmp_path, now=monday) == ""


def test_stock_phrases_block_childhood_post():
    prof = profiles.get("childhood")
    for phrase in ("모든 선택에는 장단점이 있고, 상황을 잘 따져야 합니다.", "오늘은 유치원 기준을 정리해 봅니다."):
        post = make_post(thumbnail={"chip": "x", "main_lines": ["유치원", "기준"], "sub": "s"})
        post["body_html"] += f"<p>{phrase}</p>"
        assert any("금지 표현" in e for e in content.validate(content.normalize(post), prof)), phrase


def test_attempt_prepares_notes_before_writing(memo, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    cfg = Config.load("childhood")
    cfg.output_dir, cfg.data_dir = tmp_path / "out", tmp_path / "data"
    cfg.history_file = cfg.data_dir / "published_childhood.json"
    seen = {}

    def fake_write(c, out_dir, today, feedback=""):
        seen["notes"] = (out_dir / "experience_notes.json").exists()
        raise generate.NoPostError("stop here")
    monkeypatch.setattr(generate, "write_post", fake_write)
    with pytest.raises(pipeline.Rejected):
        pipeline._attempt(cfg, "2027-01-05", cfg.output_dir / "2027-01-05", "")
    assert seen["notes"] is True
