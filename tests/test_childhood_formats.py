"""유아 글 형식(F1~F4): 뼈대 검사, 카드 자리, 긴 문단 나누기, 최근 형식 알려 주기."""
import json

import pytest

from naver_autopost import content, formats, generate, pipeline, profiles, se_markup
from naver_autopost.config import Config
from tests.sample_post import make_post

CHILD = profiles.get("childhood")
FILL = "<p>" + "기준을 설명하는 문장입니다. " * 60 + "</p>"
TABLE = '<table border="1"><tr><th>연령</th><th>기준</th></tr><tr><td>0세</td><td>3명</td></tr></table>'
CARD = "<p>[[IMAGE:card]]</p>"
END = '<div data-block="oneline"><p>기억할 것 하나.</p></div>'
BODY = {
    "F1": "<ol><li>누가</li><li>언제</li><li>놓치면</li></ol><p>도입</p><h2>먼저 할 일</h2>" + FILL + "<h2>그다음</h2>" + FILL + END,
    "F2": "<p>순간</p><p>답</p><h2>왜 그럴까요?</h2>" + FILL + CARD + "<h2>집에서는</h2>" + FILL + "<ul><li>하나</li></ul>" + END,
    "F3": "<p>답은 3명입니다.</p><h2>몇 명일까요?</h2>" + TABLE + FILL + "<h2>읽는 법</h2>" + FILL
          + "<h3>보조교사는?</h3><p>답</p><ul><li>확인</li></ul>" + END,
    "F4": "<p>장면</p><p>답</p><h2>왜 그럴까요?</h2>" + FILL + CARD + "<h2>그래서</h2>" + FILL + END,
}


def post(fmt, body=None):
    return content.normalize(make_post(
        format=fmt, body_html=body or BODY[fmt],
        thumbnail={"chip": "x", "main_lines": ["몇 명을", "볼까?"], "sub": "s"}))


@pytest.mark.parametrize("fmt", formats.FORMATS)
def test_each_format_passes_and_only_f1_gets_summary_box(fmt):
    p = post(fmt)
    assert content.validate(p, CHILD) == []
    parts = json.dumps([v for k, v in se_markup.to_segments(p["body_html"]) if k == "se"], ensure_ascii=False)
    assert ("3줄 핵심 요약" in parts) == (fmt == "F1")


@pytest.mark.parametrize("fmt,body,why", [
    ("F2", "<p>도입</p><ul><li>a</li></ul>" + BODY["F2"], "요약' 상자"),
    ("F4", BODY["F1"], "요약' 상자"),
    ("F1", BODY["F1"].replace("<ol>", "<p>x</p><ol>", 1), "맨 앞"),
    ("F3", "<p>답</p>" + TABLE + FILL + FILL + "<h3>질문</h3><p>답</p><ul><li>a</li></ul>", "0개"),   # h2 없는 표 글
    ("F3", BODY["F2"].replace(CARD, ""), "핵심 표"),
    ("F9", BODY["F2"], "format"),
])
def test_wrong_skeleton_is_reported(fmt, body, why):
    assert any(why in e for e in content.validate(post(fmt, body), CHILD))


def test_format_does_not_discard_post_after_factcheck():
    bad = post("F2", "<p>도입</p><ul><li>a</li></ul>" + BODY["F2"])
    assert content.validate(bad, CHILD, after_factcheck=True) == []


def test_load_fixed_places_card_by_format_and_infers_missing_format(tmp_path):
    f = tmp_path / "post.json"
    for fmt in formats.FORMATS:
        p = make_post(format=fmt, body_html=BODY[fmt].replace(CARD, "") + (CARD if fmt in formats.NO_CARD else ""))
        f.write_text(json.dumps(p, ensure_ascii=False), encoding="utf-8")
        got = pipeline._load_fixed(f, True, True)["body_html"]
        assert got.count("[[IMAGE:card]]") == (0 if fmt in formats.NO_CARD else 1), fmt
    for fmt in ("F1", "F2"):
        f.write_text(json.dumps(make_post(body_html=BODY[fmt]), ensure_ascii=False), encoding="utf-8")
        assert pipeline._load_fixed(f, True, True)["format"] == fmt


def test_long_paragraph_is_split_at_sentences_without_changing_text():
    s = ("법정 기준은 0세 3명입니다(영유아보육법 시행규칙, 2026. 3. 1. 시행). 실제 평균은 <strong>2.8명</strong>으로 더 낮습니다. "
         "지역마다 지원 사업이 있어 반 인원이 다를 수 있습니다. ") * 2
    body = f"<h2>제목</h2><p>{s.strip()}</p><p>짧은 문단.</p>"
    out, n = formats.split_long_paragraphs(body)
    assert n == 1 and "2026. 3. 1. 시행" in out

    def flat(x):
        return "".join(content.html_to_text(x).split())
    assert flat(out) == flat(body)
    assert all(len(content.html_to_text(x)) <= formats.MAX_PARA_CHARS + 25 for x in formats._P.findall(out))
    assert formats.split_long_paragraphs(out)[1] == 0


def test_recent_formats_are_given_to_the_writer(tmp_path, monkeypatch):
    cfg = Config.load("childhood")
    cfg.data_dir, cfg.history_file = tmp_path, tmp_path / "published_childhood.json"
    cfg.history_file.write_text(json.dumps([
        {"date": "2026-12-31", "source": "autopost"}, {"date": "2027-01-01", "source": "sync"},
        {"date": "2027-01-02", "source": "autopost", "format": "F3"}]), encoding="utf-8")
    assert formats.recent(json.loads(cfg.history_file.read_text()), "2027-01-03") == [("2027-01-02", "F3"), ("2026-12-31", "F1")]
    assert "RECENT_FORMATS=" in generate._persona_lines(cfg, out_dir=tmp_path)
    assert "RECENT_FORMATS" not in generate._persona_lines(Config.load("edu"), out_dir=tmp_path)


def test_short_complete_post_is_not_rejected():
    short = BODY["F2"].replace(FILL, "<p>" + "기준을 설명하는 문장입니다. " * 45 + "</p>")
    p = post("F2", short)
    n = len(content.html_to_text(content.IMAGE_MARKER.sub("", p["body_html"])))
    assert 1200 <= n < 1500                                          # 시험에서 나온 CCTV 글(1,436자)과 같은 길이
    assert content.validate(p, CHILD) == []
    assert content.validate(p, CHILD, after_factcheck=True) == []
    assert any("짧습니다" in e for e in content.validate(make_post(body_html=short), profiles.get("edu"), after_factcheck=True))


def test_recent_voice_shows_what_to_avoid(tmp_path):
    (tmp_path / "2027-01-02").mkdir()
    body = BODY["F2"].replace("<p>답</p>", "<p>답</p><p>기준은 3명이에요. 저는 보조교사부터 보겠습니다.</p>", 1)
    (tmp_path / "2027-01-02" / "post.json").write_text(json.dumps(post("F2", body), ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "new"
    out.mkdir()
    f = formats.write_recent_voice(tmp_path, ["2027-01-02", "2027-01-01"], out)
    row, = json.loads(f.read_text(encoding="utf-8"))
    assert row["opening"] == ["순간", "답"] and row["first_person"] == ["저는 보조교사부터 보겠습니다."]
    assert row["headings"][0] == "왜 그럴까요?" and row["oneline"] == "기억할 것 하나."
    assert formats.write_recent_voice(tmp_path, ["2026-01-01"], out) is None
