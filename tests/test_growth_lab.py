"""성장 실험실: 통계 매칭·점수·판정·오늘의 방향·화풍 실험·주간 리뷰 적용·텔레그램 답장을 확인한다."""
import json
import urllib.parse
from datetime import date, timedelta

import pytest

from growth_lab import brief, demand, diagnose, features, metrics, rank, review, scoring, stats, store, styles
from growth_lab.config import LabConfig
from naver_autopost import history
from tistory_autopost import inbox


@pytest.fixture
def cfg(tmp_path):
    return LabConfig(
        blogs=["invest", "tistory"], data_dir=tmp_path / "data" / "lab", history_dir=tmp_path / "data",
        output_dir=tmp_path / "output" / "lab", diagnostics_dir=tmp_path / "diag", log_dir=tmp_path / "logs",
        probe_posts=3, explore_share=0.3, promising_ratio=1.5, dead_ratio=0.5, min_baseline_posts=3,
        health_min_views=20, rank_max_queries=10, push_report=False)


def day(n: int) -> str:
    return (date(2026, 10, 1) + timedelta(days=n)).isoformat()


def url(i: int) -> str:
    return f"https://blog.naver.com/myblog/22400000{i:04d}"


# ---------------------------------------------------------------- 꼬리표

def test_title_type_and_features():
    assert features.title_type("연봉 5천, 실수령액 얼마일까?") == "실수령형"
    assert features.title_type("순자산 3억, 상위 몇 %일까?") == "위치형"
    assert features.title_type("PowerShell '-File' 오류 해결") == "오류형"
    assert features.title_type("그냥 제목") == "기타"
    f = features.post_features({"title": "청약 가점, 몇 점이면 될까?", "lane": "B", "image_style_id": "watercolor",
                                "body_html": "<p>첫 문단입니다.</p><h2>a</h2><table></table><p>[[IMAGE:illust_a]]</p>"
                                             "<h2>자주 묻는 질문</h2>", "tags": ["a", "b"]})
    assert f["title_type"] == "기준형" and f["tables"] == 1 and f["h2"] == 2 and f["faq"] and f["images"] == 1
    assert f["image_style"] == "watercolor" and f["title_question"]
    assert features.history_fields({"lab_topic": " 청약 ", "lab_mode": "탐색", "title": "x"})["lab_topic"] == "청약"


# ---------------------------------------------------------------- 통계 화면 매칭

def test_match_posts_from_json_and_text():
    posts = [{"url": url(1), "title": "연봉 5천, 실수령액 얼마일까?"},
             {"url": url(2), "title": "청약 가점, 몇 점이면 될까?"},
             {"url": url(3), "title": "국민연금 수령액, 평균은 얼마일까?"}]
    cap = stats.Capture(
        responses=[{"url": "https://x/api/rank", "json": {"result": {"list": [
            {"logNo": 224000000001, "title": "연봉 5천, 실수령액 얼마일까?", "cv": 120, "commentCount": 3, "rank": 1},
            {"logNo": "224000000002", "title": "청약 가점", "viewCount": "1,050"}]}}},
                   {"url": "https://x/api/daily", "json": [{"title": "연봉 5천, 실수령액 얼마일까?", "pv": 15}]}],
        pages=[{"url": "https://x/stat", "text": "1\n국민연금 수령액, 평균은 얼마일까?\n2026.10.02\n87\n"}])
    got = stats.match_posts(cap, posts)
    assert got[stats.post_key(url(1))]["views"] == 120            # 기간(15)보다 큰 누적 값을 쓴다
    assert got[stats.post_key(url(2))]["views"] == 1050           # 글 번호로 찾고, 문자열 숫자도 읽는다
    assert got[stats.post_key(url(3))]["views"] == 87             # 화면 글자: 순위·날짜를 건너뛴다


def test_loose_json_and_id_tokens():
    assert stats._loose_json('cb({"a": 1});') == {"a": 1}
    assert stats._loose_json(")]}',\n[1, 2]") == [1, 2]
    assert stats._loose_json("<html>") is None
    assert "224000000001" in stats.id_tokens("https://blog.naver.com/a/224000000001")
    assert "123" in stats.id_tokens("https://eskimo.tistory.com/123")


# ---------------------------------------------------------------- 점수·판정

def _entries(specs):
    """specs: [(topic, published_day, mode)]"""
    return [{"date": day(d), "title": f"글{i}", "url": url(i), "source": "autopost", "lab_topic": t, "lab_mode": m,
             "lab": {"image_style": "base"}}
            for i, (t, d, m) in enumerate(specs)]


def _rows(entries, views_by_index, measured_on):
    """measured_on 날짜에 각 글의 누적 조회수를 기록한 지표 한 줄."""
    return {"date": measured_on, "posts": {stats.post_key(e["url"]): {"views": views_by_index[i]}
                                           for i, e in enumerate(entries) if i in views_by_index}}


def test_judge_statuses(cfg):
    entries = _entries([("A", 0, "탐색"), ("A", 1, "시험 계속"), ("A", 2, "시험 계속"),
                        ("B", 0, "탐색"), ("B", 1, "시험 계속"), ("B", 2, "시험 계속"),
                        ("C", 0, "기본"), ("C", 1, "기본"), ("C", 2, "기본")])
    # 각 글이 7일째 되는 날 기록이 있게 만든다
    rows = [_rows(entries, {i: v for i, v in enumerate([300, 280, 320, 20, 10, 15, 100, 90, 110]) if entries[i]["date"] == day(d)},
                  day(d + 7)) for d in range(3)]
    table = scoring.post_table("invest", entries, rows, day(20), {})
    verdicts, channel = scoring.judge(table, cfg, gain=500)
    by = {v["topic"]: v for v in verdicts}
    assert channel == "정상"
    assert by["A"]["status"] == "promising" and by["B"]["status"] == "dead" and by["C"]["status"] == "neutral"
    # 채널 점검(조회 증가가 거의 없음)이면 무덤 대신 보류
    verdicts, channel = scoring.judge(table, cfg, gain=3)
    assert {v["topic"]: v for v in verdicts}["B"]["status"] == "hold" and "채널 점검" in channel
    # 검색 상위 10위 입질이 있으면 무덤에 넣지 않는다
    for p in table:
        if p["topic"] == "B":
            p["best_rank"] = 4
    verdicts, _ = scoring.judge(table, cfg, gain=500)
    assert {v["topic"]: v for v in verdicts}["B"]["status"] == "neutral"


def test_judge_needs_data(cfg):
    verdicts, channel = scoring.judge([], cfg, gain=None)
    assert verdicts == [] and "데이터 부족" in channel


def test_views_at_age_and_health():
    s = [(date(2026, 10, 3), 10), (date(2026, 10, 8), 50), (date(2026, 10, 9), 55)]
    assert scoring.views_at_age(s, date(2026, 10, 1), 7) == 50
    assert scoring.views_at_age(s, date(2026, 10, 1), 30) is None
    rows = [{"date": "2026-10-01", "posts": {"a": {"views": 10}}}, {"date": "2026-10-20", "posts": {"a": {"views": 40}, "b": {"views": 5}}}]
    assert scoring.health(rows, "2026-10-20") == 35


def test_tistory_topic_mapping(tmp_path):
    (tmp_path / "tistory_fix_topics.json").write_text(json.dumps({"topics": [{"id": "ps-x", "tool": "PowerShell"}]}), encoding="utf-8")
    (tmp_path / "tistory_topics.json").write_text(json.dumps({"topics": [{"id": "asset"}]}), encoding="utf-8")
    maps = scoring.topic_maps(tmp_path)
    assert scoring.topic_of("tistory", {"source": "autopost", "topic_id": "ps-x"}, maps) == "PowerShell 오류"
    assert scoring.topic_of("tistory", {"source": "autopost", "topic_id": "asset"}, maps) == scoring.STATS_BUCKET
    assert scoring.topic_of("tistory", {"source": "rss"}, maps) == scoring.OWN


# ---------------------------------------------------------------- 오늘의 방향

def test_plan_modes(cfg):
    led = store.empty_ledger()
    # 탐색으로 1편 쓴 주제는 시험 글 3편을 채울 때까지 이어 쓴다
    entries = _entries([("새 주제", 0, "탐색")])
    p = brief.plan("invest", cfg, led, entries)
    assert p["mode"] == "시험 계속" and p["topic"] == "새 주제" and p["done"] == 1
    # 이어 쓰지 못하고 다른 주제 글이 3편 나오면 시험을 접는다
    stale = _entries([("새 주제", 0, "탐색"), ("Y", 1, "기본"), ("Y", 2, "기본"), ("Y", 3, "기본")])
    assert brief.plan("invest", cfg, led, stale)["mode"] != "시험 계속"
    # 시험이 끝났고 유망 주제가 없으면: 10편 중 앞 3편은 탐색, 나머지는 기본
    entries = _entries([("X", i, "기본") for i in range(3)])
    assert brief.plan("invest", cfg, led, entries)["mode"] == "기본"
    entries = _entries([("X", i, "기본") for i in range(10)])
    assert brief.plan("invest", cfg, led, entries)["mode"] == "탐색"
    led["topics"]["X"] = {"status": "promising", "ratio": 1.8, "keywords": ["연봉 실수령액 표"]}
    entries = _entries([("X", i, "기본") for i in range(5)])
    assert brief.plan("invest", cfg, led, entries) == {"mode": "집중", "topic": "", "exploit": ["X"]}


def test_brief_text_and_graveyard_block(cfg):
    led = store.empty_ledger()
    led["graveyard"].append({"name": "코인 투자자 수", "reason": "시험 글 3편 점수 0.2"})
    led["explore_queue"].append({"name": "청약 가점", "keywords": ["청약 가점 계산"], "demand": 1.4, "why": "가을 청약"})
    store.save_ledger(cfg, "invest", led)
    history.save(cfg.history_file("invest"), _entries([("X", i, "기본") for i in range(10)]))
    store.save_learned(cfg, "invest", "# 플레이북\n- 표를 앞에 둔 글이 잘 됐다", "2026-10-20")
    assert "오늘 차례: 기본" in brief.for_blog("invest", "2026-10-20", cfg=cfg)     # 조회수를 아직 못 읽으면 탐색 보류
    store.append_metrics(cfg, "invest", {"date": "2026-10-19", "posts": {}, "matched": 4})
    text = brief.for_blog("invest", "2026-10-20", cfg=cfg)
    assert "오늘 차례: 탐색" in text and "청약 가점" in text and "코인 투자자 수" in text
    assert "IMAGE_STYLE_ID=base" in text and styles.STYLES["invest"]["base"] in text
    assert "표를 앞에 둔 글" in text and '"lab_topic"' in text
    assert "무덤" in brief.check_post("invest", {"lab_topic": "코인 투자자수 통계"}, cfg)
    assert brief.check_post("invest", {"lab_topic": "연봉 실수령액"}, cfg) == ""
    off = LabConfig(**{**cfg.__dict__, "blogs": []})
    assert brief.for_blog("invest", "2026-10-20", cfg=off) == ""


def test_queue_order_drops_graveyard_and_boosts_hot(cfg):
    from tistory_autopost.topics import Candidate
    (cfg.history_dir).mkdir(parents=True, exist_ok=True)
    (cfg.history_dir / "tistory_fix_topics.json").write_text(json.dumps({"topics": [
        {"id": "a", "tool": "Git"}, {"id": "b", "tool": "Python"}, {"id": "c", "tool": "Excel"}]}), encoding="utf-8")
    led = store.empty_ledger()
    led["graveyard"].append({"name": "Excel 오류", "reason": "x"})
    led["topics"]["Python 오류"] = {"status": "promising"}
    store.save_ledger(cfg, "tistory", led)
    ranked = [Candidate({"id": "a"}, 30, "p"), Candidate({"id": "b"}, 20, "p"), Candidate({"id": "c"}, 40, "p")]
    out = brief.queue_order("tistory", ranked, cfg)
    assert [c.topic["id"] for c in out] == ["b", "a"]


# ---------------------------------------------------------------- 화풍 실험

def test_style_experiment_cycle():
    led = store.empty_ledger()
    exp = styles.start("invest", led, "2026-10-01")
    assert exp["arms"] == ["base", "watercolor"] and exp["post_until"] == "2026-10-14"
    seq = [styles.arm_for(led, day(i)) for i in range(4)]
    assert set(seq) == {"base", "watercolor"} and seq[0] != seq[1]
    assert styles.arm_for(led, day(2), slot=1) != styles.arm_for(led, day(2), slot=2)   # 하루 두 편이면 서로 다르게
    assert styles.arm_for(led, "2026-10-30") == "base"       # 기간 밖은 채택된 화풍
    assert styles.decide({"base": {"n": 5, "ratio": 1.0}, "watercolor": {"n": 5, "ratio": 1.3}}, ["base", "watercolor"])[0] == "watercolor"
    assert styles.decide({"base": {"n": 5, "ratio": 1.0}, "watercolor": {"n": 5, "ratio": 1.1}}, ["base", "watercolor"])[0] == "base"
    assert styles.decide({"base": {"n": 2, "ratio": 1.0}, "watercolor": {"n": 5, "ratio": 3}}, ["base", "watercolor"])[0] is None
    led["experiments_done"].append({"var": "image_style", "arms": ["base", "watercolor"]})
    led["experiment"] = None
    assert styles.next_challenger("invest", led) == "isometric"


# ---------------------------------------------------------------- 주간 리뷰

def _seed_review(cfg):
    entries = _entries([("A", 0, "탐색"), ("A", 1, "시험 계속"), ("A", 2, "시험 계속"),
                        ("B", 0, "탐색"), ("B", 1, "시험 계속"), ("B", 2, "시험 계속")])
    history.save(cfg.history_file("invest"), entries)
    views = [300, 280, 320, 20, 10, 15]
    store.append_metrics(cfg, "invest", {"date": day(0), "posts": {}})
    for d in range(3):
        store.append_metrics(cfg, "invest", _rows(entries, {i: views[i] for i in range(6) if entries[i]["date"] == day(d)}, day(d + 7)))
    # 판정 날: 모든 글 누적 조회(채널 정상)
    store.append_metrics(cfg, "invest", _rows(entries, {i: v * 2 for i, v in enumerate(views)}, day(20)))
    return entries


def test_review_without_claude_updates_ledger(cfg):
    _seed_review(cfg)
    res = review.run("invest", cfg, day(20), use_claude=False, inbox_file=cfg.history_dir / "inbox.json")
    led = store.load_ledger(cfg, "invest")
    assert led["topics"]["A"]["status"] == "promising"
    assert [g["name"] for g in led["graveyard"]] == ["B"]
    assert led["experiment"]["arms"] == ["base", "watercolor"]       # 채널 정상 + 점수 있음 → 화풍 실험 시작
    assert "성장 실험실" in res["report"] and "무덤 1개" in res["report"]
    assert (cfg.output_dir / "invest" / f"review-{day(20)}" / "review_input.json").exists()
    pushed = LabConfig(**{**cfg.__dict__, "push_report": True})
    review.run("invest", pushed, day(21), use_claude=False, inbox_file=cfg.history_dir / "inbox.json", idents=["myblog"])
    weekly = (cfg.diagnostics_dir / "invest" / "weekly.md").read_text(encoding="utf-8")
    assert "주간 보고" in weekly and "myblog" not in weekly and "글0" not in weekly


def test_review_with_claude_applies_result_and_limits_writes(cfg, monkeypatch):
    from naver_autopost import generate
    _seed_review(cfg)
    seen = {}

    def fake(c, prompt, log_file, light=False, tools=None, permission_mode="acceptEdits"):
        seen.update(prompt=prompt, tools=tools, mode=permission_mode)
        out = log_file.parent / "review.json"
        out.write_text(json.dumps({"funnel": {"stage": "수요", "evidence": "순위 3위인데 조회 적음"},
                                   "report": "다음 주는 A 주제 집중"}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(generate, "_run_claude", fake)
    res = review.run("invest", cfg, day(20), inbox_file=cfg.history_dir / "inbox.json")
    assert seen["mode"] == "default" and "/growth-lab-review" in seen["prompt"]
    assert not any(t.startswith("Bash") for t in seen["tools"]) and any(t.startswith("Write(") for t in seen["tools"])
    assert "막힌 곳: 수요" in res["report"] and "A 주제 집중" in res["report"]


def test_review_retries_once_when_claude_did_not_save(cfg, monkeypatch):
    from naver_autopost import generate
    _seed_review(cfg)
    calls = []

    def fake(c, prompt, log_file, light=False, tools=None, permission_mode="acceptEdits"):
        calls.append(tools)
        if len(calls) == 2:
            (log_file.parent / "review.json").write_text(
                json.dumps({"funnel": {"stage": "수요", "evidence": "e"}, "report": "r"}, ensure_ascii=False),
                encoding="utf-8")
    monkeypatch.setattr(generate, "_run_claude", fake)
    res = review.run("invest", cfg, day(20), inbox_file=cfg.history_dir / "inbox.json")
    assert len(calls) == 2 and "막힌 곳: 수요" in res["report"]


def test_apply_review_result(cfg):
    led = store.empty_ledger()
    led["topics"]["A"] = {"status": "promising", "keywords": ["기존"]}
    led["graveyard"].append({"name": "코인 투자자 수", "reason": "x"})
    led["proposals"].append({"id": 1, "text": "제목에 숫자 조건을 넣는다", "status": "rejected"})
    led["next_proposal_id"] = 2
    result = {
        "topic_keywords": {"A": ["연봉 실수령액 표"], "없는 주제": ["x"]},
        "explore_candidates": [{"name": "청약 가점", "keywords": ["청약 가점 계산"], "why": "w"},
                               {"name": "코인 투자자수", "keywords": ["코인"]},
                               {"name": "아무도 안 찾는 주제", "keywords": ["zzz"]}],
        "learned_md": "# 투자 플레이북\n## 통한 것\n- 표를 첫 화면에 둔 글(3편)이 중간값의 1.8배\n## 안 통한 것\n- 뉴스형 제목(2편, 가설)",
        "proposals": [{"text": "제목에 숫자 조건을 넣는다", "evidence": "e"}, {"text": "발행을 저녁 8시로", "evidence": "e"}],
    }
    fake = lambda body, cid, sec: {"results": [  # noqa: E731
        {"title": "__anchor__", "data": [{"ratio": 50}] * 3},
        {"title": "청약 가점", "data": [{"ratio": 70}] * 3},
        {"title": "아무도 안 찾는 주제", "data": [{"ratio": 1}] * 3}]}
    cfg2 = LabConfig(**{**cfg.__dict__, "naver_search_id": "id", "naver_search_secret": "sec"})
    notes = review.apply_review("invest", cfg2, led, result, "2026-10-20", demand_post=fake)
    assert led["topics"]["A"]["keywords"][:2] == ["연봉 실수령액 표", "기존"]
    assert [c["name"] for c in led["explore_queue"]] == ["청약 가점"] and led["explore_queue"][0]["demand"] == 1.4
    assert any("수요가 거의 없는" in n for n in notes)
    assert [p["text"] for p in led["proposals"] if p["status"] == "pending"] == ["발행을 저녁 8시로"]
    assert "표를 첫 화면" in store.load_learned(cfg2, "invest")


def test_approved_rule_survives_learned_rewrite(cfg):
    store.save_learned(cfg, "invest", "# v1", "2026-10-01")
    store.add_approved_rule(cfg, "invest", "도입에서 결론 숫자를 먼저 쓴다", "2026-10-02")
    store.save_learned(cfg, "invest", "# v2\n- 새로 배운 것", "2026-10-09")
    text = store.load_learned(cfg, "invest")
    assert "# v2" in text and "도입에서 결론 숫자를 먼저 쓴다" in text and "# v1" not in text
    assert (cfg.data_dir / "backup" / "learned_invest_2026-10-09.md").exists()


def test_telegram_commands_flow(cfg):
    updates = [{"update_id": 5, "message": {"chat": {"id": 1}, "text": "승인 투1"}},
               {"update_id": 6, "message": {"chat": {"id": 1}, "text": "화제 연봉 논쟁"}},
               {"update_id": 7, "message": {"chat": {"id": 2}, "text": "승인 투2"}}]
    assert inbox.parse_updates(updates, "1", "화제")[0] == ["연봉 논쟁"]
    cmds = inbox.parse_commands(updates, "1")
    assert cmds == [{"verb": "승인", "prefix": "투", "id": 1, "update_id": 5}]
    box = cfg.history_dir / "inbox.json"
    box.parent.mkdir(parents=True, exist_ok=True)
    box.write_text(json.dumps({"offset": 8, "tips": [], "commands": [{**cmds[0], "done": ""}]}), encoding="utf-8")
    led = store.empty_ledger()
    led["proposals"].append({"id": 1, "text": "표를 첫 화면에 둔다", "status": "pending"})
    notes = review.handle_commands("invest", cfg, led, "2026-10-20", box)
    assert led["proposals"][0]["status"] == "approved" and notes
    assert "표를 첫 화면에 둔다" in store.approved_rules(store.load_learned(cfg, "invest"))
    assert inbox.pending_commands(box) == []


# ---------------------------------------------------------------- 수집·순위·수요

def test_search_rank_and_check():
    items = {"items": [{"link": "https://blog.naver.com/other/1"}, {"link": "https://blog.naver.com/myblog/224000000001?x"}]}
    fetch = lambda u, h: json.dumps(items)  # noqa: E731
    got = rank.search_rank("연봉 실수령액", url(1), "naver", "id", "sec", fetch)
    assert got == {"query": "연봉 실수령액", "blog": 2}
    entries = [{"date": "2026-10-10", "url": url(1), "tags": ["연봉실수령액"]},
               {"date": "2026-01-01", "url": url(2), "tags": ["오래된글"]}]
    out = rank.check(entries, "naver", "id", "sec", "2026-10-20", fetch=fetch)
    assert list(out) == [stats.post_key(url(1))]
    page = '<a href="https://blog.naver.com/other/224000000777">x</a><a href="https://blog.naver.com/myblog/224000000001">y</a>'
    naps = []
    out = rank.check(entries, "naver", "", "", "2026-10-20", fetch=lambda u: page, sleep=naps.append)
    assert out == {stats.post_key(url(1)): {"query": "연봉실수령액", "blog": 2}} and naps == []   # 키 없이: 검색 결과 화면


def test_ordered_posts_from_search_pages():
    naver = ('<a href="https://blog.naver.com/PostView.naver?blogId=aaa&amp;logNo=224000000111">1</a>'
             '<a href="https://m.blog.naver.com/bbb/224000000222">2</a>'
             '<a href="https://blog.naver.com/aaa/224000000111">중복</a>'
             '<a href="https://blog.naver.com/myblog/224000000001?ref=x">3</a>')
    assert [i["link"] for i in rank.ordered_posts(naver)] == [
        "https://blog.naver.com/aaa/224000000111", "https://blog.naver.com/bbb/224000000222",
        "https://blog.naver.com/myblog/224000000001"]
    assert rank.page_rank("q", url(1), "naver", fetch=lambda u: naver) == {"query": "q", "blog": 3}
    daum = ('<a href="https://other.tistory.com/55">a</a><a href="https://brunch.co.kr/@x/9">b</a>'
            '<a href="https://eskimo.tistory.com/m/123">c</a>')
    seen = []
    got = rank.page_rank("오류", "https://eskimo.tistory.com/123", "tistory", fetch=lambda u: seen.append(u) or daum)
    assert got == {"query": "오류", "daum": 3} and "search.daum.net" in seen[0] and "w=blog" in seen[0]
    with pytest.raises(RuntimeError):
        rank.page_rank("q", url(1), "naver", fetch=lambda u: "<html>로봇 확인</html>")


def test_page_rank_stops_after_repeated_failures():
    entries = [{"date": "2026-10-1" + str(i), "url": url(i), "tags": [f"t{i}"]} for i in range(6)]
    calls = []

    def boom(u):
        calls.append(u)
        raise OSError("blocked")
    assert rank.check(entries, "naver", "", "", "2026-10-20", fetch=boom, sleep=lambda s: None) == {}
    assert len(calls) == 3                                    # 연달아 3번 막히면 그날은 멈춘다


def test_demand_compare_errors():
    assert "_error" in demand.compare({"a": ["b"]}, "anchor", "", "")
    fake = lambda body, cid, sec: {"results": [{"title": "__anchor__", "data": [{"ratio": 20}]},  # noqa: E731
                                               {"title": "a", "data": [{"ratio": 40}]}]}
    assert demand.compare({"a": ["b"]}, "anchor", "id", "sec", date(2026, 10, 20), fake) == {"a": 2.0}


def test_collect_writes_one_row_per_day(cfg):
    history.save(cfg.history_file("invest"), [{"date": "2026-10-15", "title": "연봉 5천, 실수령액 얼마일까?",
                                               "url": url(1), "tags": ["연봉실수령액"], "source": "autopost"}])
    cap = stats.Capture(responses=[{"url": "u", "json": [{"logNo": "224000000001", "cv": 999}]}],   # 화면 숫자는 안 씀
                        daily={"2026-10-19": [{"logNo": "224000000001", "cv": 40}], "2026-10-20": [{"logNo": "224000000001", "cv": 2}]})
    fetch = lambda u, h: json.dumps({"items": [{"link": url(1)}]})  # noqa: E731
    cfg2 = LabConfig(**{**cfg.__dict__, "naver_search_id": "id", "naver_search_secret": "sec"})
    for _ in range(2):
        snap = metrics.collect("invest", cfg2, "2026-10-20", capture_fn=lambda: cap, rank_fetch=fetch)
    rows = store.load_metrics(cfg2, "invest")
    assert len(rows) == 1 and snap["matched"] == 1
    assert rows[0]["posts"][stats.post_key(url(1))] == {"views": 42, "src": "daily", "rank": {"blog": 1}, "query": "연봉실수령액"}
    no_daily = metrics.collect("invest", cfg2, "2026-10-21", capture_fn=lambda: stats.Capture(
        responses=[{"url": "u", "json": [{"logNo": "224000000001", "cv": 999}]}]), rank_fetch=fetch)
    assert "views" not in no_daily["posts"][stats.post_key(url(1))] and any("날짜별" in e for e in no_daily["errors"])


def test_diagnose_shape_hides_values():
    s = diagnose.shape({"result": {"list": [{"title": "비밀 제목", "cv": 3}], "2026-10-01": 5},
                        "byKeyword": {"연봉 실수령액": 12}})
    dumped = json.dumps(s, ensure_ascii=False)
    assert "비밀" not in dumped and "연봉" not in dumped and "2026" not in dumped
    assert s["result"]["__map__"] == 2
    assert diagnose._path_only("https://admin.blog.naver.com/myblog/stat/224000000001/%EC%97%B0", "myblog") \
        == "https://admin.blog.naver.com/<BLOG>/stat/<N>/<x>"


# ---------------------------------------------------------------- 글쓰기 연결

def test_writer_prompt_gets_lab_brief(monkeypatch, tmp_path):
    from naver_autopost import generate
    from naver_autopost.config import Config
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LAB_BLOGS", "invest")
    seen = {}

    def fake(c, prompt, log_file, light=False, **kw):
        seen["p"] = prompt
        (tmp_path / "out" / "post.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(generate, "_run_claude", fake)
    generate.write_post(Config.load("invest"), tmp_path / "out", "2026-10-20")
    assert "[성장 실험실 안내]" in seen["p"] and "IMAGE_STYLE_ID=" in seen["p"]
    generate.write_post(Config.load("edu"), tmp_path / "out", "2026-10-20")
    assert "[성장 실험실 안내]" not in seen["p"]


# ---------------------------------------------------------------- 네이버 일별 글 조회수(열 모양 표)

def _rank_json(rows):
    """네이버 조회수 순위 응답 모양: rows가 열(column)별 목록."""
    cols = {"date": [], "cv": [], "rank": [], "title": [], "uri": [], "createDate": []}
    for i, (title, uri, cv) in enumerate(rows, 1):
        for k, v in zip(cols, ["2026-10-24", cv, i, title, uri, "2026-10-20"]):
            cols[k].append(v)
    return {"statusCode": 200, "message": "ok", "result": {"statDataList": [{"dataId": "x", "data": {
        "columnInfo": list(cols), "rows": cols}, "utime": "t"}]}}


def test_columnar_rows_are_matched():
    posts = [{"url": url(1), "title": "연봉 5천, 실수령액 얼마일까?"}, {"url": url(2), "title": "청약 가점, 몇 점이면 될까?"}]
    cap = stats.Capture(responses=[{"url": "https://blog.stat.naver.com/api/blog/rank/cvContentPc",
                                    "json": _rank_json([("연봉 5천, 실수령액 얼마일까?", "/myblog/224000000001", 37),
                                                        ("다른 글", "/myblog/224000000099", 5)])}])
    got = stats.match_posts(cap, posts)
    assert got[stats.post_key(url(1))]["views"] == 37 and stats.post_key(url(2)) not in got


class _Resp:
    def __init__(self, data):
        self.data = data

    def text(self):
        return json.dumps(self.data, ensure_ascii=False)


class _Ctx:
    """ctx.request.get만 흉내: startDate별로 다른 조회수를 돌려준다."""
    def __init__(self, by_day):
        self.by_day, self.urls = by_day, []
        self.request = self

    def get(self, u, headers=None):
        self.urls.append(u)
        day = dict(urllib.parse.parse_qsl(u.split("?", 1)[1]))["startDate"]
        return _Resp(_rank_json(self.by_day.get(day, [])))


def test_fetch_daily_replays_page_request_per_day():
    seen = {"url": "https://blog.stat.naver.com/api/blog/rank/cvContentPc",
            "query": "timeDimension=DATE&startDate=2026-10-25&exclude=&_=1", "json": {}}
    cap = stats.Capture(responses=[seen])
    ctx = _Ctx({"2026-10-23": [("연봉 5천, 실수령액 얼마일까?", "/myblog/224000000001", 10)],
                "2026-10-24": [("연봉 5천, 실수령액 얼마일까?", "/myblog/224000000001", 4)]})
    stats.fetch_daily(ctx, cap, ["2026-10-23", "2026-10-24"])
    assert sorted(cap.daily) == ["2026-10-23", "2026-10-24"]
    assert all("timeDimension=DATE" in u and "exclude=" in u for u in ctx.urls)
    views = stats.daily_views(cap, [{"url": url(1), "title": "연봉 5천, 실수령액 얼마일까?"}])
    assert views == {stats.post_key(url(1)): {"2026-10-23": 10, "2026-10-24": 4}}
    # 화면 요청이 없으면 이유를 남기고 아무것도 받지 않는다
    empty = stats.Capture()
    stats.fetch_daily(ctx, empty, ["2026-10-23"])
    assert not empty.daily and empty.errors


def test_daily_merge_and_scoring(cfg):
    k = stats.post_key(url(1))
    store.merge_daily(cfg, "invest", {k: {day(0): 5, day(1): 7}}, [day(0), day(1)])
    data = store.merge_daily(cfg, "invest", {}, [day(1)])          # 다시 받은 날 순위에 없으면 0으로 본다
    assert data["posts"][k] == {day(0): 5} and day(1) in data["fetched"]
    store.merge_daily(cfg, "invest", {k: {d: 10 for d in [day(i) for i in range(2, 9)]}}, [day(i) for i in range(2, 9)])
    daily = store.load_daily(cfg, "invest")
    entry = {"date": day(0), "title": "t", "url": url(1), "source": "autopost", "lab_topic": "A"}
    table = scoring.post_table("invest", [entry], [], day(20), {}, daily)
    assert table[0]["v1"] == 5 + 0 + 10 * 6 and table[0]["v2"] is None   # 14일째까지 받은 날이 모자라면 판정 안 함
    assert table[0]["views_now"] == 75
    assert scoring.health_daily(daily, day(9)) == 75 - 0 and scoring.health_daily({"fetched": [], "posts": {}}, day(9)) is None


def test_collect_uses_daily_sum_as_views(cfg):
    history.save(cfg.history_file("invest"), [{"date": "2026-10-20", "title": "연봉 5천, 실수령액 얼마일까?",
                                               "url": url(1), "source": "autopost"}])
    cap = stats.Capture(responses=[{"url": "https://blog.stat.naver.com/api/blog/rank/cvContentPc",
                                    "json": _rank_json([("연봉 5천, 실수령액 얼마일까?", "/myblog/224000000001", 3)])}],
                        daily={"2026-10-23": _rank_json([("연봉 5천, 실수령액 얼마일까?", "/myblog/224000000001", 8)]),
                               "2026-10-24": _rank_json([("연봉 5천, 실수령액 얼마일까?", "/myblog/224000000001", 6)])})
    snap = metrics.collect("invest", cfg, "2026-10-25", capture_fn=lambda: cap, rank_fetch=lambda u: "")
    assert snap["posts"][stats.post_key(url(1))]["views"] == 14 and snap["posts"][stats.post_key(url(1))]["src"] == "daily"
    assert metrics.days_to_fetch(cfg, "invest", "2026-10-25")[-2:] == ["2026-10-24", "2026-10-25"]
    assert "2026-10-23" not in metrics.days_to_fetch(cfg, "invest", "2026-10-25")
    assert len(metrics.days_to_fetch(cfg, "invest", "2026-10-25")) == metrics.DAILY_BACKFILL_DAYS - 1


def test_diagnose_query_shape():
    assert diagnose._query_shape("timeDimension=DATE&startDate=2026-10-25&exclude=&_=17") == {
        "timeDimension": "DATE", "startDate": "9999-99-99", "exclude": "", "_": "99"}


# ---------------------------------------------------------------- 텔레그램 없이 결정하기

def test_repo_decisions_apply_once_with_edited_text(cfg):
    led = store.empty_ledger()
    led["proposals"] += [{"id": 1, "text": "도입에 결론 숫자", "status": "pending"},
                         {"id": 2, "text": "발행 시각 20시", "status": "pending"}]
    cfg.history_dir.mkdir(parents=True, exist_ok=True)
    (cfg.history_dir / review.DECISIONS_FILE).write_text(json.dumps({"decisions": [
        {"blog": "invest", "id": 1, "verb": "승인", "text": "도입 첫 문장에 결론 숫자를 쓴다"},
        {"blog": "invest", "id": 2, "verb": "거절"},
        {"blog": "tistory", "id": 1, "verb": "승인"}]}, ensure_ascii=False), encoding="utf-8")
    notes = review.apply_repo_decisions("invest", cfg, led, "2026-10-26")
    assert len(notes) == 2 and [p["status"] for p in led["proposals"]] == ["approved", "rejected"]
    assert "도입 첫 문장에 결론 숫자를 쓴다" in store.approved_rules(store.load_learned(cfg, "invest"))
    assert review.apply_repo_decisions("invest", cfg, led, "2026-10-27") == []        # 같은 결정은 한 번만


def test_weekly_report_hides_titles_urls_and_ids(cfg):
    led = store.empty_ledger()
    led["proposals"].append({"id": 3, "text": "「연봉 5천, 실수령액 얼마일까?」처럼 조건을 앞에", "status": "pending",
                             "evidence": "https://blog.naver.com/secretid/224000000001 조회 3배"})
    led["graveyard"].append({"name": "코인 투자자 수", "reason": "점수 0.3"})
    verdicts = [{"topic": "연봉 실수령액", "status": "promising", "ratio": 1.8, "evaluated": 3, "posts": 3, "best_rank": 4}]
    out = review.write_weekly("invest", cfg, led, verdicts, "정상", {"report": "secretid 블로그 요약"}, "2026-10-25",
                              ["연봉 5천, 실수령액 얼마일까?"], ["secretid"])
    text = out.read_text(encoding="utf-8")
    assert "연봉 5천, 실수령액 얼마일까?" not in text and "secretid" not in text and "blog.naver.com" not in text
    assert "**투3**" in text and "연봉 실수령액 | 유망 | 1.8" in text and "코인 투자자 수" in text


def test_cli_approve(cfg, monkeypatch, capsys):
    from growth_lab import __main__ as cli
    led = store.empty_ledger()
    led["proposals"].append({"id": 5, "text": "표를 첫 화면에", "status": "pending"})
    store.save_ledger(cfg, "tistory", led)
    assert cli._decide(cfg, "티5", "승인", "", "2026-10-26") == 0
    assert store.load_ledger(cfg, "tistory")["proposals"][0]["status"] == "approved"
    assert cli._decide(cfg, "티5", "승인", "", "2026-10-26") == 1          # 이미 정한 제안
    assert cli._decide(cfg, "5", "승인", "", "2026-10-26") == 1            # 블로그 글자 없음


# ---------------------------------------------------------------- 묶기·보고·진단 보강

def test_prelab_invest_posts_group_by_lane():
    assert scoring.topic_of("invest", {"source": "autopost", "lane": "b", "topic": "청약 가점 계산"}, {}) == "(실험 전) 부동산"
    assert scoring.topic_of("invest", {"source": "autopost", "lane": "B", "lab_topic": "청약 가점"}, {}) == "청약 가점"


def test_stale_testing_topics_are_pruned():
    led = store.empty_ledger()
    led["topics"] = {"옛 글 하나": {"status": "testing"}, "키워드 있는 주제": {"status": "testing", "keywords": ["k"]}}
    review.apply_verdicts(led, [{"topic": "(실험 전) 부동산", "status": "testing", "ratio": 1.0, "evaluated": 1,
                                 "posts": 4, "best_rank": None}], "2026-10-26")
    assert set(led["topics"]) == {"키워드 있는 주제", "(실험 전) 부동산"}


def test_weekly_lists_notes_scrubbed(cfg):
    out = review.write_weekly("invest", cfg, store.empty_ledger(), [], "정상", {}, "2026-10-26", ["연봉 5천, 실수령액 얼마일까?"],
                              ["secretid"], ["⚠️ 진단·리서치 실패: 연봉 5천, 실수령액 얼마일까? 를 읽다 멈춤 (secretid)"])
    text = out.read_text(encoding="utf-8")
    assert "이번 주 알림" in text and "진단·리서치 실패" in text and "secretid" not in text and "실수령액 얼마일까" not in text


def test_last_words_from_claude_log(tmp_path):
    log_file = tmp_path / "claude_review.log"
    log_file.write_text(json.dumps({"result": "Write 권한이 없어 저장하지 못했습니다"}, ensure_ascii=False)
                        + "\n--- stderr ---\n", encoding="utf-8")
    assert "Write 권한" in review._last_words(log_file)
    assert review._last_words(tmp_path / "none.log") == "(기록 없음)"


def test_search_page_shape_and_debug_file(tmp_path):
    page = ('<title>연봉 – 다음 검색</title><a href="https://search.daum.net/redirect?u=abc123">x</a>'
            '<script>var d={"url":"https://eskimo.tistory.com/77"}</script>')
    with pytest.raises(RuntimeError):
        rank.page_rank("q", "https://eskimo.tistory.com/77", "tistory", fetch=lambda u: "<html></html>", debug_dir=tmp_path)
    assert (tmp_path / "search_tistory.html").exists()
    shape = rank.page_shape(page, ["eskimo"])
    assert shape["anchors"] == 1 and shape["tistory_mentions"] == 1
    assert shape["href_shapes"][0][0].startswith("https://*.daum.net/redirect?u=abc999")
    assert "eskimo" not in json.dumps(shape) and "연봉" not in json.dumps(shape, ensure_ascii=False)


def test_ui_only_masks_names():
    assert diagnose._ui_only("박보영 <계정> 계속하기") == "xxx <계정> 계속하기"
    assert diagnose._ui_only("다른 계정으로 로그인") == "다른 계정으로 로그인"


def test_tistory_daily_top_entries():
    """티스토리 인기글 응답({status, data: {result: [{entryId, title, count, permalink}]}})을 날짜별로 다시 받는다."""
    seen = {"url": "https://myblog.tistory.com/manage/v2/statistics/blog/topEntry",
            "query": "metric=pv&startDate=2026-10-26&granularity=day", "json": {}}
    cap = stats.Capture(responses=[seen])

    def entries(n):
        return {"status": "ok", "data": {"timestamp": "t", "result": [   # 앞 글의 조회수(123)가 우리 글 번호와 같아도 헷갈리지 않게
            {"entryId": 9, "title": "다른 글", "comment": 1, "count": 123, "permalink": "https://myblog.tistory.com/9"},
            {"entryId": 123, "title": "PowerShell 오류 해결", "comment": 5, "count": n, "permalink": "https://myblog.tistory.com/123"}]}}

    class Ctx:
        def __init__(self):
            self.request, self.urls = self, []

        def get(self, u, headers=None):
            self.urls.append(u)
            return _Resp(entries(7 if "2026-10-24" in u else 3))
    ctx = Ctx()
    stats.fetch_daily(ctx, cap, ["2026-10-24", "2026-10-25"], spec=stats.TISTORY_DAILY)
    assert sorted(cap.daily) == ["2026-10-24", "2026-10-25"] and all("granularity=day" in u for u in ctx.urls)
    assert all("_=" not in u for u in ctx.urls)                 # 화면 요청에 없던 매개변수는 붙이지 않는다
    views = stats.daily_views(cap, [{"url": "https://myblog.tistory.com/123", "title": "PowerShell 오류 해결"}])
    assert views == {"https://myblog.tistory.com/123": {"2026-10-24": 7, "2026-10-25": 3}}   # 댓글 수(comment)는 안 씀


def test_daum_rank_goes_through_a_browser(monkeypatch):
    """다음은 일반 요청에 빈 스크립트만 준다 → 키 없이 티스토리 순위는 브라우저 fetcher로 읽는다."""
    import contextlib
    used = []

    @contextlib.contextmanager
    def fake_fetcher(platform):
        used.append(platform)
        yield lambda u: '<a href="https://x.tistory.com/5">a</a><a href="https://eskimo.tistory.com/123">b</a>'
    monkeypatch.setattr(rank, "page_fetcher", fake_fetcher)
    entries = [{"date": "2026-10-25", "url": "https://eskimo.tistory.com/123", "tags": ["오류"]}]
    got = rank.check(entries, "tistory", "", "", "2026-10-26", sleep=lambda s: None)
    assert used == ["tistory"] and got == {"https://eskimo.tistory.com/123": {"query": "오류", "daum": 2}}


def test_page_fetcher_renders_with_a_real_browser():
    pytest.importorskip("playwright")
    try:
        with rank.page_fetcher("tistory") as get:
            page = get("data:text/html,<script>document.write('<a href=\"https://x.tistory.com/5\">a</a>')</script>")
    except Exception as e:  # noqa: BLE001
        if "Executable doesn't exist" in str(e):
            pytest.skip("브라우저 없음")
        raise
    assert [i["link"] for i in rank.ordered_posts(page)] == ["https://x.tistory.com/5"]   # 스크립트가 그린 링크도 읽는다


# ---------------------------------------------------------------- 하루 상태 보고(텔레그램 없이 대화창으로)

def test_every_alert_is_recorded(tmp_path, monkeypatch):
    from naver_autopost import notify
    box = tmp_path / "box.jsonl"
    monkeypatch.setenv("AUTOPOST_ALERTS_FILE", str(box))
    notify.send_text("", "", "[티스토리 자동발행 실패] 로그인이 풀려 있습니다")
    rows = [json.loads(x) for x in box.read_text(encoding="utf-8").splitlines()]
    assert rows[0]["text"].startswith("[티스토리 자동발행 실패]") and len(rows[0]["at"]) == 16


def test_daily_status_page(tmp_path):
    from datetime import datetime
    from growth_lab import daily_status
    data = tmp_path / "data"
    data.mkdir()
    history.save(data / "published_invest.json", [
        {"date": "2026-11-10", "title": "비밀 제목", "url": "https://blog.naver.com/secretid/1", "source": "autopost"},
        {"date": "2026-11-08", "title": "t", "url": "https://blog.naver.com/secretid/2", "source": "autopost"}])
    history.save(data / "published_tistory.json", [
        {"date": "2026-11-09", "title": "t", "url": "https://x.tistory.com/1", "source": "autopost"}])
    (data / "tistory_login_log.json").write_text(json.dumps({"events": [
        {"at": "2026-11-01 20:00", "event": "manual_login"},
        {"at": "2026-11-10 21:50", "event": "fail", "state": "kakao_password"}]}), encoding="utf-8")
    (data / "alerts.jsonl").write_text("\n".join(json.dumps(a, ensure_ascii=False) for a in [
        {"at": "2026-11-10 07:31", "text": "[돈·생활 숫자 자동발행 완료] 비밀 제목\nhttps://blog.naver.com/secretid/1"},
        {"at": "2026-11-10 08:31", "text": "[티스토리 자동발행 실패] secretid 로그인이 풀려 있습니다 https://x.tistory.com/manage"},
        {"at": "2026-11-09 08:31", "text": "[티스토리 자동발행 실패] 어제 일"}]), encoding="utf-8")
    out = daily_status.write(data, tmp_path / "status" / "daily.md", ["secretid"], now=datetime(2026, 11, 10, 22, 31))
    text = out.read_text(encoding="utf-8")
    assert "| 네이버 투자 | ✅ 1편 | 2026-11-10 |" in text and "| 티스토리 | 0편 | 2026-11-09 |" in text
    assert "마지막 점검 2026-11-10 21:50 → 실패(kakao_password)" in text
    assert "08:31 [티스토리 자동발행 실패] <BLOG> 로그인이 풀려 있습니다 (주소)" in text
    assert "비밀 제목" not in text and "secretid" not in text and "어제 일" not in text   # 성공 알림·제목·아이디·어제 것은 안 싣는다


def test_watch_blogs_collect_only_without_touching_lab_blogs(monkeypatch):
    """교육·유아는 LAB_BLOGS(.env)를 고치지 않아도 조회수만 모은다. 글쓰기 안내는 켜지지 않는다."""
    from growth_lab import config as lab_config
    monkeypatch.setattr(lab_config, "_load_dotenv", lambda *_: None)
    monkeypatch.setenv("LAB_BLOGS", "invest,tistory")
    monkeypatch.delenv("LAB_WATCH_BLOGS", raising=False)
    monkeypatch.delenv("LAB_AUTO_DECIDE", raising=False)
    c = LabConfig.load()
    assert c.blogs == ["invest", "tistory", "edu", "childhood"] and c.watch_only == ["edu", "childhood"]
    assert c.auto_decide == ["invest", "tistory"]
    assert not lab_config.enabled("edu") and lab_config.enabled("invest")
    monkeypatch.setenv("LAB_WATCH_BLOGS", "")
    assert LabConfig.load().blogs == ["invest", "tistory"]


def test_auto_decide_approves_and_retires_only_after_trial(cfg):
    auto = LabConfig(**{**cfg.__dict__, "auto_decide": ["invest"]})
    store.add_approved_rule(auto, "invest", "제목 앞에 조건형 검색어", "2026-11-01")
    store.add_approved_rule(auto, "invest", "소제목에 유입 검색어", "2026-11-20")
    led = store.empty_ledger()
    led["proposals"].append({"id": 4, "text": "도입 첫 문장에 결론 숫자", "status": "pending"})
    result = {"retire_rules": [{"rule": "제목 앞에 조건형 검색어", "why": "적용 뒤 점수 1.0→0.8"},
                               {"rule": "소제목에 유입 검색어", "why": "아직 1주"}]}
    notes = review.auto_decide("invest", auto, led, result, "2026-11-22")
    rules = store.approved_rules(store.load_learned(auto, "invest"))
    assert led["proposals"][0]["status"] == "approved" and led["proposals"][0]["auto"]
    assert "도입 첫 문장에 결론 숫자" in rules and "소제목에 유입 검색어" in rules
    assert "제목 앞에 조건형 검색어" not in rules and led["retired_rules"][0]["why"].startswith("적용 뒤")
    assert any("보류" in n for n in notes)
    # 거둔 규칙은 다음 주에 다시 제안해도 받지 않는다
    review.apply_review("invest", auto, led, {"proposals": [{"text": "제목 앞에 조건형 검색어"}]}, "2026-11-29")
    assert not [p for p in led["proposals"] if p["status"] == "pending"]


def test_weekly_report_lists_auto_applied_changes(cfg):
    auto = LabConfig(**{**cfg.__dict__, "auto_decide": ["invest"]})
    led = store.empty_ledger()
    led["proposals"].append({"id": 5, "text": "표를 첫 화면에", "status": "approved", "auto": True, "decided": "2026-11-22"})
    text = review.write_weekly("invest", auto, led, [], "정상", {}, "2026-11-22", [], []).read_text(encoding="utf-8")
    assert "자동 적용한 변경" in text and "**투5** 표를 첫 화면에" in text


def test_export_builds_per_post_and_lane_tables_and_uploads(cfg):
    from growth_lab import export
    cfg.history_dir.mkdir(parents=True, exist_ok=True)
    entries = [{"date": day(i), "title": f"교육 글 {i}", "url": url(i), "lane": "AB"[i % 2], "category": "교육 정책",
                "topic": f"주제{i}", "source": "autopost"} for i in range(4)]
    (cfg.history_dir / "published_edu.json").write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
    store.merge_daily(cfg, "edu", {stats_key(url(i)): {day(i + d): i for d in range(16)} for i in range(4)},
                      [day(i) for i in range(25)])
    sent = {}
    path = export.run("edu", cfg, day(25), upload=lambda data, name, mime, state: sent.update(name=name, text=data.decode()))
    text = path.read_text(encoding="utf-8")
    assert sent["name"] == "lab_export_edu.md" and sent["text"] == text
    assert "## 갈래별 요약" in text and "| A | 2 |" in text and "교육 글 3" in text


def stats_key(u: str) -> str:
    from growth_lab.stats import post_key
    return post_key(u)


def test_export_reads_the_newest_capture_not_the_diagnose_folder(cfg):
    """폴더 이름순이면 'diagnose-…'가 날짜 폴더보다 뒤라 옛 진단 자료를 읽었다 → 만든 시각 순으로 고른다."""
    import os
    from growth_lab import export
    cfg.history_dir.mkdir(parents=True, exist_ok=True)
    (cfg.history_dir / "published_invest.json").write_text("[]", encoding="utf-8")
    for name, when, mark in (("diagnose-2026-10-25", 1_000, "OLD"), ("2026-11-22", 2_000, "NEW")):
        d = cfg.output_dir / "invest" / name
        d.mkdir(parents=True)
        f = d / "capture.json"
        f.write_text(json.dumps({"responses": [{"url": "https://x/referer/total", "json": {"m": mark}}]}), encoding="utf-8")
        os.utime(f, (when, when))
    text = export.build("invest", cfg, "2026-11-22")
    assert "NEW" in text and "OLD" not in text


def test_cooling_caps_same_topic_at_two_posts_a_week(cfg):
    """같은 주제는 7일에 2편까지: 3편째는 안내에서 빼고, 써 오면 다시 쓰게 한다(사교육비 8연속 방지)."""
    cfg.history_dir.mkdir(parents=True, exist_ok=True)
    entries = [{"date": f"2026-11-{d}", "title": f"글{d}", "url": url(d), "lab_topic": "사교육비", "lab_mode": "집중",
                "source": "autopost"} for d in (20, 21)]
    (cfg.history_dir / "published_invest.json").write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
    led = store.empty_ledger()
    led["topics"]["사교육비"] = {"status": "promising", "ratio": 2.9}
    store.save_ledger(cfg, "invest", led)
    assert brief.cooling("invest", cfg, entries, "2026-11-22") == {"사교육비": 2}
    assert brief.cooling("invest", cfg, entries, "2026-11-28") == {}            # 7일이 지나면 다시 쓸 수 있다
    text = brief._brief("invest", "2026-11-22", 1, cfg)
    assert "쉬는 주제" in text and "사교육비(2편)" in text and "- 사교육비 | 점수" not in text   # 유망 목록에서도 빠짐
    assert "최근 7일" in brief.check_post("invest", {"lab_topic": "사교육비"}, cfg, "2026-11-22")
    assert brief.check_post("invest", {"lab_topic": "직렬별 봉급표"}, cfg, "2026-11-22") == ""


def test_demand_by_autocomplete_without_api_key():
    from growth_lab import demand

    def fetch(u, timeout=8):
        q = u.split("q=")[1].split("&")[0]
        if "naver" in u:
            items = [[["공무원 봉급표 2027"], ["공무원 봉급표 9급"], ["다른 말"]]] if "%EA%B3%B5" in q else [[]]
            return json.dumps({"items": items}).encode()
        return json.dumps(["x", ["공무원 봉급표 7급"] if "%EA%B3%B5" in q else []]).encode()
    assert demand.suggest_score(["공무원 봉급표"], fetch) == 0.3
    assert demand.suggest_score(["아무도안치는말"], fetch) == 0.0
    assert demand.suggest_score(["공무원 봉급표"], lambda u, timeout=8: (_ for _ in ()).throw(OSError("x"))) is None


def test_collect_also_fills_same_blog_series(cfg):
    """시황 글은 투자 블로그 통계(날짜별 조회수 순위)에서 함께 뽑아 daily_market.json에 따로 쌓는다."""
    history.save(cfg.history_file("invest"), [{"date": "2026-10-20", "title": "연봉 5천, 실수령액 얼마일까?",
                                               "url": url(1), "source": "autopost"}])
    # 발행 목록 동기화로 들어온 투자 블로그 전체 글(blog-list)은 시황으로 세지 않는다
    history.save(cfg.history_dir / "published_market.json", [
        {"date": "2026-10-23", "title": "10월 23일 시황 | 코스피", "url": url(2), "source": "autopost"},
        {"date": "", "title": "연봉 5천, 실수령액 얼마일까?", "url": url(1), "source": "blog-list"}])
    store.merge_daily(cfg, "market", {stats.post_key(url(1)): {"2026-10-01": 9}}, ["2026-10-01"])   # 예전에 잘못 쌓인 값
    rows = [("연봉 5천, 실수령액 얼마일까?", "/myblog/224000000001", 8), ("10월 23일 시황 | 코스피", "/myblog/224000000002", 4)]
    cap = stats.Capture(daily={"2026-10-23": _rank_json(rows), "2026-10-24": _rank_json(rows[1:])})
    metrics.collect("invest", cfg, "2026-10-25", capture_fn=lambda: cap, rank_fetch=lambda u: "")
    market = store.load_daily(cfg, "market")
    assert market["posts"][stats.post_key(url(2))] == {"2026-10-23": 4, "2026-10-24": 4}
    assert stats.post_key(url(2)) not in store.load_daily(cfg, "invest")["posts"]
    assert stats.post_key(url(1)) not in market["posts"]
    assert sorted(market["fetched"]) == ["2026-10-01", "2026-10-23", "2026-10-24"]
