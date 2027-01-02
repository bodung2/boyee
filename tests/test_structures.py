"""유아 블로그 글 구조 4가지: 최근 글을 보고 쓸 수 있는 구조를 정하고, 모양·제목 틀을 확인한다."""
import json

import pytest

from naver_autopost import content, generate, history, pipeline, profiles, se_markup, structures
from naver_autopost.config import Config
from tests.sample_post import make_post

TODAY = "2027-01-20"
H = "<h2>{}</h2><p>" + "설명 문장입니다. " * 60 + "</p>"
TAIL = '<p>[[IMAGE:card]]</p><div data-block="oneline"><p>한 줄 결론</p></div>'
OL = "<ol><li>답 하나</li><li>둘</li><li>셋</li></ol>"
TABLE = '<table border="1"><tr><th>나이</th></tr><tr><td>0세</td></tr></table>'
BODIES = {
    "answer": OL + "<p>도입</p>" + "".join(H.format(h) for h in ("나이별 기준", "교실에서는", "예외")) + TABLE + TAIL,
    "worry": "<p>단추 하나에 5분이 걸려요.</p>" + "".join(H.format(h) for h in ("왜 그럴까요?", "볼 장면", "이번 주")) + TAIL,
    "flow": "<p>아홉 시 전 교문 앞.</p>" + "".join(H.format(h) for h in ("8시 50분 | 교실", "12시 | 급식", "1시 | 하교")) + TAIL,
    "myth": "<p>\"빠를수록 좋다\"는 말.</p>" + "".join(H.format(h) for h in ("왜 믿게 됐을까", "자료는", "집에서는")) + TAIL,
}
ALL = list(structures.LABELS)


def _post(sid, **kw):
    return content.normalize(make_post(
        structure=sid, body_html=BODIES[sid], title="유치원 수업일수는 180일, 방학 돌봄은 따로 신청",
        thumbnail={"chip": "유아", "main_lines": ["수업일수", "180일"], "sub": ""}, **kw))


def _hist(*sids, title="질문일까? | 기준 정리"):
    """최근 것부터 적는다."""
    return [{"date": f"2027-01-{19 - i:02d}", "title": title, "source": "autopost", "url": f"https://blog.naver.com/k/{i}",
             "lane": "C", **({"structure": s} if s else {})} for i, s in enumerate(sids)]


def test_allowed_blocks_third_in_a_row_and_overuse():
    assert structures.allowed([], TODAY) == ALL
    assert structures.allowed(_hist(None, None, None), TODAY) == ALL                     # 예전 틀 글은 세지 않는다
    assert "answer" not in structures.allowed(_hist("answer", "answer"), TODAY)
    assert "answer" in structures.allowed(_hist("answer", "flow"), TODAY)
    assert "answer" not in structures.allowed(_hist("flow", "answer", "myth", "answer", "worry", "answer"), TODAY)
    assert len(structures.allowed(_hist("flow", "answer") * 1 + _hist("flow", "answer", "flow", "answer"), TODAY)) >= 2
    assert structures.allowed([{**e, "source": "rss"} for e in _hist("answer", "answer")], TODAY) == ALL


@pytest.mark.parametrize("sid", ALL)
def test_each_structure_passes_and_renders(sid):
    post = _post(sid)
    assert structures.check_shape(post, ALL) == []
    assert content.validate(post, profiles.get("childhood")) == []
    doc = json.dumps([s[1] for s in se_markup.to_segments(post["body_html"])], ensure_ascii=False)
    assert ("3줄 핵심 요약" in doc) == (sid == "answer")          # 요약 상자는 바로답형에만 생긴다


def test_shape_problems_are_named():
    def errs(sid, body, ok=ALL):
        return " ".join(structures.check_shape({"structure": sid, "body_html": body}, ok))
    assert "structure가 없거나" in errs(None, BODIES["worry"])
    assert "오늘은 쓸 수 없습니다" in errs("answer", BODIES["answer"], ["worry", "flow"])
    assert "목록을 두지 않습니다" in errs("worry", BODIES["answer"])
    assert "3줄 요약" in errs("answer", BODIES["worry"]) and "표가 1개 이상" in errs("answer", BODIES["worry"])
    assert "번호를 붙이지" in errs("flow", BODIES["flow"].replace("8시 50분", "1. 등교"))
    assert "큰 그림" in errs("myth", BODIES["myth"].replace("자료는", "🧭 큰 그림"))


def test_title_pattern_repeats():
    old = _hist(None, None, None)
    assert len(structures.check_title({"title": "하교는 몇 시일까? | 일과 정리"}, old, TODAY)) == 2
    assert structures.check_title({"title": "초등 1학년 하루 일과, 등교부터 늘봄까지"}, old, TODAY) == []
    assert structures.check_title({"title": "하교는 몇 시일까? | 4교시인 날"}, _hist(None, None, title="그냥 제목"), TODAY) == []


def _cfg(tmp_path):
    cfg = Config.load("childhood")
    cfg.data_dir, cfg.history_file = tmp_path, tmp_path / "published_childhood.json"
    return cfg


def _run_fix(tmp_path, monkeypatch, post, repaired):
    path = tmp_path / "post.json"
    path.write_text(json.dumps(post, ensure_ascii=False), encoding="utf-8")
    calls = []

    def repair(cfg, out_dir, errors):
        calls.append(errors)
        path.write_text(json.dumps(repaired, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(generate, "repair_post", repair)
    out = pipeline._fix_structure(_cfg(tmp_path), tmp_path, path, TODAY)
    assert json.loads(path.read_text(encoding="utf-8"))["structure"] == out["structure"]
    return out, calls


def test_good_post_is_not_repaired(tmp_path, monkeypatch):
    out, calls = _run_fix(tmp_path, monkeypatch, _post("flow"), None)
    assert out["structure"] == "flow" and not calls


def test_wrong_shape_is_repaired_once(tmp_path, monkeypatch):
    bad = {**_post("worry"), "body_html": BODIES["answer"]}
    out, calls = _run_fix(tmp_path, monkeypatch, bad, _post("worry"))
    assert out["structure"] == "worry" and len(calls) == 1 and all(e.startswith(structures.PREFIX) for e in calls[0])


def test_shape_never_costs_the_days_post(tmp_path, monkeypatch):
    bad = {**_post("worry"), "body_html": BODIES["answer"]}
    out, _ = _run_fix(tmp_path, monkeypatch, bad, bad)                       # 고쳐도 그대로 → 발행하되 비교에서 뺀다
    assert out["structure"] == structures.MIXED
    out, _ = _run_fix(tmp_path, monkeypatch, bad, {**bad, "sources": []})    # 고치다 망가짐 → 고치기 전 글
    assert out["sources"] and out["structure"] == structures.MIXED


def test_prompt_gets_structures_only_for_childhood(tmp_path):
    cfg = _cfg(tmp_path)
    history.append(cfg.history_file, _hist("answer")[0])
    lines = generate._structure_lines(cfg, TODAY)
    assert "STRUCTURES_ALLOWED=answer,worry,flow,myth" in lines and "01-19 바로답형" in lines
    assert generate._structure_lines(Config.load("edu"), TODAY) == ""


def test_export_compares_within_lane():
    from growth_lab.export import _structure_table
    old = [{"date": "2026-12-20", "lane": lane, "source": "autopost", "url": f"https://blog.naver.com/k/{lane}"} for lane in "BC"]
    new = [{"date": "2027-01-05", "lane": "C", "structure": "answer", "url": "https://blog.naver.com/k/1", "source": "autopost"},
           {"date": "2027-01-06", "lane": "B", "structure": "worry", "url": "https://blog.naver.com/k/2", "source": "autopost"}]
    from growth_lab.stats import post_key
    views = dict(zip([post_key(e["url"]) for e in old + new], (4, 40, 40, 12)))
    table = "\n".join(_structure_table(old + new, {k: {"v1": v} for k, v in views.items()}))
    assert "| 바로답형 | 1 | C | 40 (1편) | 1.0배 (1편) |" in table       # 조회수는 많아도 C 갈래 평소만큼
    assert "| 걱정 상담형 | 1 | B | 12 (1편) | 3.0배 (1편) |" in table    # 조회수는 적어도 B 갈래의 3배
    assert _structure_table(old, {}) == []
