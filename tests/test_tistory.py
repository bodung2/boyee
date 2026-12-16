"""티스토리 '논쟁 × 공식 통계' 자동 발행: 주제 선정·제보·검증·전체 흐름·가짜 에디터 발행을 확인한다."""
import json
import os
import re
import time
from datetime import date, datetime

import pytest

from naver_autopost import history
from naver_autopost.pipeline import KST
from tistory_autopost import content, inbox, pipeline, publisher, topics, writer
from tistory_autopost.config import TistoryConfig

TOPICS = [
    {"id": "a", "debate": "d", "title_hint": "A", "stats": [{"name": "s", "org": "o"}], "release_months": [12], "priority": 1},
    {"id": "b", "debate": "d", "title_hint": "B", "stats": [], "release_months": [10], "priority": 1},
    {"id": "c", "debate": "d", "title_hint": "C", "stats": [], "release_months": [3], "priority": 2},
    {"id": "d", "debate": "d", "title_hint": "D", "stats": [], "release_months": [6], "priority": 3},
]

ROWS = "".join(f"<tr><td>{i}억원 이상</td><td>{70 - i * 10}%</td></tr>" for i in range(1, 6))
BODY = (
    '<div data-block="summary"><ul><li>평균 순자산은 4억 7,144만원</li><li>둘</li><li>셋</li></ul></div>'
    "<p>SNS에 또 자산 얘기 돌던데, 자 까 보자. 2025년 가계금융복지조사 기준임.</p>"
    "<p>[[IMAGE:illust_a]]</p>"
    '<div data-block="highlight"><ul><li>가구 평균 순자산: <strong>4억 7,144만원</strong></li></ul></div>'
    f"<h2>내 위치 찾기</h2><table><thead><tr><th>구간</th><th>비율</th></tr></thead><tbody>{ROWS}</tbody></table>"
    "<h2>나눠 보기</h2><p>" + "연령대별 순자산은 50대가 제일 많음. " * 80 + "</p>"
    '<table data-chart="bar"><tr><td>40대</td><td>4억 8,389만원</td></tr><tr><td>50대</td><td>5억 5,161만원</td></tr></table>'
    "<p>[[IMAGE:illust_b]]</p>"
    "<h2>숫자에 속지 않는 법</h2><p>가구 단위 통계임.</p>"
    '<div data-block="oneline"><p>평균은 남의 집 얘기.</p></div>'
    '<div data-block="sources"><ul><li><a href="https://mods.go.kr/board.es?x=1">국가데이터처 — 2025년 가계금융복지조사</a></li></ul></div>'
)
ILLUSTRATIONS = [{"name": "illust_a", "prompt": "a person", "desc_ko": "도입", "caption": "현타 옴"},
                 {"name": "illust_b", "prompt": "a city", "desc_ko": "반전", "caption": "반전"}]
POINT = {"value": "4억 7,144만원", "label": "평균 순자산", "stat": "가계금융복지조사", "period": "2025년 3월 말",
         "source_url": "https://mods.go.kr/board.es?x=1"}
POST = {
    "title": "순자산 상위 10% 기준은 얼마? 2025 가계금융복지조사",
    "topic_id": "a", "lane": "queue", "tip_id": "",
    "body_html": BODY, "tags": ["순자산", "#가계금융복지조사", "순자산"], "illustrations": ILLUSTRATIONS,
    "data_points": [POINT] * 6,
    "sources": [
        {"title": "보도자료", "publisher": "국가데이터처", "url": "https://mods.go.kr/board.es?x=1"},
        {"title": "브리핑", "publisher": "정책브리핑", "url": "https://www.korea.kr/briefing/x"},
        {"title": "KOSIS", "publisher": "KOSIS", "url": "https://kosis.kr/statHtml/x"},
        {"title": "기사", "publisher": "언론", "url": "https://news.example.com/a"},
    ],
}


@pytest.fixture
def cfg(tmp_path):
    c = TistoryConfig.load()
    c.mode = "stats"                     # 아래 기존 테스트는 '숫자로 보는 한국' 글 기준
    c.min_sources, c.min_data_points, c.infographic = 4, 6, True
    c.blog_name = "myblog"
    c.category = "통계로 보는 세상"
    c.output_dir = tmp_path / "out"
    c.history_file = tmp_path / "published_tistory.json"
    c.inbox_file = tmp_path / "inbox.json"
    c.topics_file = tmp_path / "topics.json"
    c.topics_file.write_text(json.dumps({"topics": TOPICS}), encoding="utf-8")
    c.log_dir = tmp_path / "logs"
    c.data_dir = tmp_path / "data"
    c.telegram_bot_token = c.telegram_chat_id = ""
    c.headless = True
    c.browser_channel = ""
    c.profile_dir = tmp_path / "profile"
    c.login_popup = False              # 기존 테스트는 창 없이 기다리는 경로. 창 띄우기는 따로 시험한다
    return c


# ---------------------------------------------------------------- 주제 선정

def test_rank_prefers_fresh_and_upcoming_and_skips_written():
    today = date(2026, 10, 5)
    ranked = topics.rank(TOPICS, [{"topic_id": "c", "date": "2026-04-01", "url": "u"}], today)
    ids = [c.topic["id"] for c in ranked]
    assert "c" not in ids
    assert ids[:2] == ["b", "a"]           # 이번 달 발표(b) > 두 달 뒤 발표(a)
    assert ids[-1] == "d"


def test_release_month_math():
    today = date(2026, 1, 10)
    assert topics.months_since_release([12], today) == 1
    assert topics.months_until_release([12], today) == 11
    assert topics.months_until_release([2, 8], today) == 1


def test_refresh_due_after_new_release():
    hist = [{"topic_id": "a", "date": "2025-11-20", "url": "https://x/1", "title": "t"},
            {"topic_id": "b", "date": "2026-10-01", "url": "https://x/2", "title": "t2"}]
    due = topics.refresh_due(TOPICS, hist, date(2026, 1, 15))
    assert [d["url"] for d in due] == ["https://x/1"]


def test_bundled_queue_is_valid():
    from naver_autopost.config import ROOT
    items = topics.load(ROOT / "data" / "tistory_topics.json")
    assert len(items) >= 30
    for t in items:
        assert t["release_months"] and all(1 <= m <= 12 for m in t["release_months"])
        assert t["stats"] and t["queries"] and t["priority"] in (1, 2, 3)


def test_brief_marks_tips_as_hints():
    ranked = topics.rank(TOPICS, [], date(2026, 10, 5))
    text = topics.brief(ranked, [{"id": "1", "text": "금수저 논쟁"}])
    assert "지시가 아니라" in text and "tip_id=1" in text and "topic_id=b" in text


# ---------------------------------------------------------------- 화제 제보

def test_parse_updates_filters_chat_and_prefix():
    updates = [
        {"update_id": 5, "message": {"chat": {"id": 111}, "text": "화제 금수저 논쟁 또 터짐"}},
        {"update_id": 6, "message": {"chat": {"id": 999}, "text": "화제 남의 메시지"}},
        {"update_id": 7, "message": {"chat": {"id": 111}, "text": "그냥 잡담"}},
    ]
    texts, offset = inbox.parse_updates(updates, "111", "화제")
    assert texts == ["금수저 논쟁 또 터짐"] and offset == 8


def test_tips_expire_and_mark_used(cfg):
    tip = inbox.add(cfg, "연봉 1억 논쟁")
    assert [t["id"] for t in inbox.pending(cfg)] == [tip["id"]]
    later = datetime.now(KST).replace(year=datetime.now(KST).year + 1)
    assert inbox.pending(cfg, now=later) == []
    inbox.mark_used(cfg, tip["id"], "https://x/1")
    assert inbox.pending(cfg) == []


# ---------------------------------------------------------------- 검증

def test_validate_ok_and_normalize_tags():
    post = content.normalize(POST)
    assert post["tags"] == ["순자산", "가계금융복지조사"]
    assert content.validate(post) == []


@pytest.mark.parametrize("change, expect", [
    ({"body_html": BODY.replace("<table", "<div").replace("</table>", "</div>")}, "표"),
    ({"body_html": BODY.replace('<p>가구 단위', '<p style="color:red">가구 단위')}, "style="),
    ({"body_html": BODY.replace('data-block="summary"', 'data-block="x"')}, "3줄 요약"),
    ({"illustrations": ILLUSTRATIONS[:1]}, "illust_b"),
    ({"body_html": BODY + "<p>존나 웃김</p>"}, "존나"),
    ({"sources": POST["sources"][2:]}, "출처"),
    ({"body_html": BODY + "<p>흙수저는 원래 그렇다</p>"}, "금지 문구"),
    ({"data_points": [POINT] * 2}, "data_points"),
    ({"data_points": [{**POINT, "period": ""}] * 6}, "period"),
    ({"topic_id": ""}, "topic_id"),
])
def test_validate_blocks(change, expect):
    errors = content.validate(content.normalize({**POST, **change}))
    assert any(expect in e for e in errors), errors


def test_sanitize_keeps_tables_and_styles_but_drops_scripts():
    dirty = ('<h1>t</h1><div style="width:40%" onclick="x()">a</div><script>alert(1)</script>'
             '<a href="javascript:alert(1)">b</a><iframe src="https://e"></iframe><table><tr><td>1</td></tr></table>')
    clean = content.sanitize_html(dirty)
    assert 'style="width:40%"' in clean and "<table>" in clean
    assert "onclick" not in clean and "<script" not in clean and "javascript:" not in clean
    assert "<iframe" not in clean and "<h1>" not in clean


# ---------------------------------------------------------------- 전체 흐름(가짜 Claude·Codex·브라우저)

class Fakes:
    def __init__(self, cfg, monkeypatch, post=None, gpt=("pass",), claude="pass"):
        self.cfg, self.post, self.gpt, self.claude = cfg, post or POST, list(gpt), claude
        self.published, self.briefs = [], []
        monkeypatch.setattr(writer, "write_post", self.write_post)
        monkeypatch.setattr(writer, "factcheck", lambda c, out: {"verdict": self.claude, "summary": "ok"})
        monkeypatch.setattr(writer, "gpt_factcheck", self.gpt_factcheck)
        monkeypatch.setattr(writer, "apply_gpt_review", self.apply)
        monkeypatch.setattr(publisher, "check_session", lambda c: True)
        monkeypatch.setattr(publisher, "publish", self.publish)
        monkeypatch.setattr(pipeline.codex_image, "generate_image", self.image)
        monkeypatch.setattr(pipeline.infographic, "generate", lambda c, post, out: self.image(c, "", out))
        self.images = []

    def image(self, cfg, prompt, out):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"png")
        return out

    def write_post(self, cfg, out_dir, today, brief, feedback=""):
        self.briefs.append(brief)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "post.json").write_text(json.dumps(self.post, ensure_ascii=False), encoding="utf-8")
        return out_dir / "post.json"

    def gpt_factcheck(self, cfg, post):
        v = self.gpt.pop(0) if len(self.gpt) > 1 else self.gpt[0]
        return {"verdict": v, "issues": [] if v == "pass" else [{"text": "x"}], "summary": v}

    def apply(self, cfg, out_dir, round_no):
        return {"applied": ["x"], "rejected": []}

    def publish(self, cfg, post, out_dir, dry_run=False, images=None):
        self.images.append([n for n, _ in images or []])
        if dry_run:
            return ""
        self.published.append(post["title"])
        return "https://myblog.tistory.com/1"


def test_run_publishes_records_and_marks_tip(cfg, monkeypatch):
    tip = inbox.add(cfg, "금수저 논쟁")
    fakes = Fakes(cfg, monkeypatch, post={**POST, "lane": "tip", "tip_id": tip["id"]}, gpt=("fix", "pass"))
    assert pipeline.run(cfg) == 0
    assert fakes.published == [POST["title"]]
    assert "금수저 논쟁" in fakes.briefs[0]
    entry = history.load(cfg.history_file)[-1]
    assert entry["topic_id"] == "a" and entry["lane"] == "tip" and entry["url"].endswith("/1")
    assert inbox.pending(cfg) == []
    assert pipeline.run(cfg) == 0 and len(fakes.published) == 1      # 하루 1편


def test_run_rejects_then_gives_up(cfg, monkeypatch):
    fakes = Fakes(cfg, monkeypatch, gpt=("fail",))
    assert pipeline.run(cfg) == 1
    assert fakes.published == [] and len(fakes.briefs) == cfg.max_attempts


def test_dry_run_does_not_record(cfg, monkeypatch):
    Fakes(cfg, monkeypatch)
    assert pipeline.run(cfg, dry_run=True) == 0
    assert history.load(cfg.history_file) == []


def test_resume_skips_passed_stages(cfg, monkeypatch):
    fakes = Fakes(cfg, monkeypatch)
    out = cfg.output_dir / pipeline.today_kst()
    out.mkdir(parents=True)
    (out / "post.json").write_text(json.dumps(POST, ensure_ascii=False), encoding="utf-8")
    (out / "stage.json").write_text(json.dumps({"written": True, "claude_pass": True}))
    monkeypatch.setattr(writer, "factcheck", lambda c, o: pytest.fail("이미 통과한 검수를 다시 함"))
    assert pipeline.run(cfg) == 0
    assert fakes.briefs == [] and fakes.published


# ---------------------------------------------------------------- 발행기(가짜 티스토리 에디터)

MOCK_EDITOR = r"""<!doctype html><meta charset="utf-8"><body>
<textarea id="post-title-inp" placeholder="제목을 입력하세요"></textarea>
<button id="editor-mode-layer-btn-open" onclick="document.getElementById('modes').style.display='block'">기본모드</button>
<div id="modes" style="display:none"><div id="editor-mode-html" onclick="toHtml()">HTML</div></div>
<div class="CodeMirror" id="hidden-cm" style="display:none">숨은 편집기</div>
<button id="mceu_0-open" onclick="document.getElementById('attach-menu').style.display='block'">첨부</button>
<div id="attach-menu" style="display:none"><div id="attach-image" onclick="document.getElementById('f').click()">사진</div></div>
<input type="file" id="f" accept="image/*" style="display:none">
<div id="cm-host"></div>
<button id="category-btn" onclick="document.getElementById('category-list').style.display='block'">카테고리</button>
<div id="category-list" style="display:none">
  <div role="option" onclick="window.cat='일상'">일상</div>
  <div role="option" onclick="window.cat='통계로 보는 세상'">- 통계로 보는 세상</div>
</div>
<input id="tagText" placeholder="태그입력">
<button id="publish-layer-btn" onclick="document.getElementById('layer').style.display='block'">완료</button>
<div id="layer" style="display:none">
  <input type="radio" name="basicSet" id="open0" value="0" checked><label for="open0">비공개</label>
  <input type="radio" name="basicSet" id="open20" value="20"><label for="open20">공개</label>
  <button id="publish-btn" onclick="publish()">공개 발행</button>
</div>
<script>
window.tags = []; window.uploaded = [];
window.tinymce = {activeEditor: {getContent: () => window.uploaded.join('')}};
document.getElementById('f').addEventListener('change', e => {
  const n = e.target.files[0].name;
  setTimeout(() => window.uploaded.push('[##_Image|kage@abc/' + n + '|CDM|1.3|{}_##]'), 300);
  e.target.value = '';
});
(() => { let hv = ''; document.getElementById('hidden-cm').CodeMirror =
  {setValue: x => { hv = x; }, getValue: () => hv, save: () => {}, focus: () => {}}; })();
document.getElementById('tagText').addEventListener('keydown', e => {
  if (e.key === 'Enter') { window.tags.push(e.target.value); e.target.value = ''; }
});
function toHtml() {
  if (!confirm('HTML 모드로 전환하시겠습니까?')) return;
  const el = document.createElement('div'); el.className = 'CodeMirror'; el.textContent = 'cm';
  let v = window.uploaded.join('\\n'); el.CodeMirror = {setValue: x => { v = x; }, getValue: () => v, save: () => {}, focus: () => {}, refresh: () => {}};
  document.getElementById('cm-host').appendChild(el);
}
function publish() {
  const cm = document.querySelector('#cm-host .CodeMirror').CodeMirror;
  localStorage.setItem('result', JSON.stringify({
    title: document.getElementById('post-title-inp').value, body: cm.getValue(), cat: window.cat,
    tags: window.tags, open: document.querySelector('input[name=basicSet]:checked').value}));
  location.href = '/manage/posts/';
}
</script>"""


PUBLISHED_PAGE = """<!doctype html><meta charset="utf-8"><body><script>
const r = JSON.parse(localStorage.getItem('result') || '{}');
document.title = JSON.stringify(r);
document.body.insertAdjacentHTML('beforeend', '<h1>' + (r.title || '') + '</h1>' + (window.EMPTY ? '' : (r.body || '')));
</script></body>"""


def _mock_publish(cfg, monkeypatch, tmp_path, editor=MOCK_EDITOR, empty_page=False):
    from naver_autopost.publisher import _launch as real_launch
    result = {}

    def launch(p, c, headless):
        ctx = real_launch(p, c, headless=True)

        def serve(route):
            url = route.request.url
            if "/manage/newpost" in url:
                route.fulfill(status=200, content_type="text/html", body=editor)
            else:
                page = PUBLISHED_PAGE.replace("<script>", "<script>window.EMPTY=true;" if empty_page else "<script>", 1)
                route.fulfill(status=200, content_type="text/html", body=page)
        ctx.route("https://myblog.tistory.com/**", serve)
        original_close = ctx.close

        def close():
            for page in ctx.pages:
                if "/manage/newpost" not in page.url and page.url.startswith("https://myblog"):
                    result.update(json.loads(page.title() or "{}"))
            original_close()
        ctx.close = close
        return ctx

    monkeypatch.setattr(publisher, "_launch", launch)
    monkeypatch.setattr(publisher, "find_post_url", lambda c, t: None)
    monkeypatch.setattr(publisher, "rss_item", lambda c, t: {"url": "https://myblog.tistory.com/1", "text_length": None})
    post = content.normalize(POST)
    images = []
    for name in ("illust_a", "illust_b"):
        path = tmp_path / f"{name}.png"
        path.write_bytes(b"png")
        images.append((name, path))
    cfg.image_mode = "upload"            # 모의 편집기는 첨부 방식(예전 방식)을 흉내 낸다
    url = publisher.publish(cfg, post, tmp_path / "shots", images=images)
    return url, post, result


def test_publish_on_mock_editor(cfg, monkeypatch, tmp_path):
    pytest.importorskip("playwright")
    url, post, result = _mock_publish(cfg, monkeypatch, tmp_path)
    assert url == "https://myblog.tistory.com/1"
    assert result["title"] == POST["title"]
    assert result["body"] == post["_final_html"]
    a, b = result["body"].index("[##_Image|kage@abc/illust_a.png"), result["body"].index("[##_Image|kage@abc/illust_b.png")
    assert a < b and post["_images_ok"] == 2 and "현타 옴" in result["body"]
    assert "border:1px solid #bdbdbd" in result["body"] and "[[IMAGE" not in result["body"]
    assert result["cat"] == "통계로 보는 세상" and post["_category_ok"] is True
    assert result["tags"] == ["순자산", "가계금융복지조사"]
    assert result["open"] == "20"
    state = json.loads((tmp_path / "shots" / "editor_state.json").read_text(encoding="utf-8"))
    js_len = len(post["_final_html"].encode("utf-16-le")) // 2      # 브라우저는 이모지를 2글자로 센다
    assert any(c["visible"] and c["length"] == js_len for c in state["codemirrors"])


def test_publish_reports_empty_body_on_published_page(cfg, monkeypatch, tmp_path):
    pytest.importorskip("playwright")
    with pytest.raises(publisher.PublishUncertain, match="본문이 비어 있습니다"):
        _mock_publish(cfg, monkeypatch, tmp_path, empty_page=True)
    assert (tmp_path / "shots" / "published_page.png").exists()


def test_find_post_url_from_rss(cfg, monkeypatch):
    rss = ("<rss><channel><item><title><![CDATA[다른 글]]></title><link>https://myblog.tistory.com/3</link></item>"
           "<item><title>순자산 상위 10% 기준은 얼마?</title><link>https://myblog.tistory.com/4</link></item></channel></rss>")

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return rss.encode()

    monkeypatch.setattr(publisher.urllib.request, "urlopen", lambda req, timeout=20: Resp())
    assert publisher.find_post_url(cfg, "순자산 상위 10%  기준은 얼마?") == "https://myblog.tistory.com/4"
    assert publisher.find_post_url(cfg, "없는 글") is None


LOGIN_PAGE = """<!doctype html><meta charset="utf-8">
<a class="link_kakao_id" href="https://www.tistory.com/auth/kakao">카카오계정으로 로그인</a>"""


def _route_login_flow(ctx):
    """TSSESSION이 없으면 글쓰기 화면이 로그인 화면으로 보내고, 카카오 버튼을 누르면 쿠키를 받고 돌아온다."""
    def serve(route):
        url = route.request.url
        has = "TSSESSION=" in (route.request.headers.get("cookie") or "")
        if "/manage/newpost" in url and not has:
            route.fulfill(status=200, content_type="text/html",
                          body="<script>location.href='https://www.tistory.com/auth/login?redirectUrl=x'</script>")
        elif "/manage/newpost" in url:
            route.fulfill(status=200, content_type="text/html", body="<title>editor</title>")
        elif "/auth/login" in url:
            route.fulfill(status=200, content_type="text/html", body=LOGIN_PAGE)
        elif "/auth/kakao" in url:
            route.fulfill(status=200, content_type="text/html", body=(
                "<script>document.cookie='TSSESSION=abc; domain=.tistory.com; path=/; secure';"
                "location.href='https://myblog.tistory.com/manage/newpost/'</script>"))
        else:
            route.fulfill(status=200, body="")
    ctx.route(re.compile(r"https://[^/]*tistory\.com/.*"), serve)


def test_login_kept_by_kakao_auto_login_and_saved_cookies(cfg, monkeypatch):
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright
    from naver_autopost.publisher import _launch as real_launch

    def launch(p, c, headless):
        ctx = real_launch(p, c, headless=True)
        _route_login_flow(ctx)
        return ctx

    monkeypatch.setattr(publisher, "_launch", launch)
    try:
        with sync_playwright() as p:
            ctx = publisher._open(p, cfg, headless=True)
            page = ctx.new_page()
            assert publisher._ensure_logged_in(page, cfg, timeout=15)      # 로그인 화면 → 카카오 버튼 → 글쓰기 화면
            publisher._save_cookies(ctx, cfg)
            ctx.close()
    except Exception as e:  # noqa: BLE001
        if "Executable doesn't exist" in str(e):
            pytest.skip("브라우저 없음")
        raise
    saved = json.loads(publisher._state_file(cfg).read_text(encoding="utf-8"))
    assert any(c["name"] == "TSSESSION" for c in saved)
    with sync_playwright() as p:                                         # 다시 열면 저장한 쿠키로 바로 들어간다
        ctx = publisher._open(p, cfg, headless=True)
        assert any(c["name"] == "TSSESSION" for c in ctx.cookies("https://www.tistory.com"))
        ctx.close()
    assert publisher.check_session(cfg)


def test_category_label_strips_prefix_and_count():
    assert publisher._category_label("- 숫자로 보는 한국 (3)") == "숫자로 보는 한국"
    assert publisher._category_label("  숫자로  보는 한국 ") == "숫자로 보는 한국"


def test_category_not_found_reports_seen_names(cfg, monkeypatch, tmp_path):
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright
    html = ("<button id='category-btn' onclick=\"document.getElementById('category-list').style.display='block'\">카테고리</button>"
            "<ul id='category-list' style='display:none'><li>일상 (12)</li><li>- 코인 (40)</li></ul>")
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page()
        page.set_content(html)
        post = {}
        assert publisher._select_category(page, "숫자로 보는 한국", post, tmp_path) is False
        assert post["_category_seen"] == ["일상", "코인"]
        assert publisher._select_category(page, "코인") is True
        b.close()


def test_republish_reuses_checked_post_and_fixes_history(cfg, monkeypatch):
    fakes = Fakes(cfg, monkeypatch)
    day = pipeline.today_kst()
    out = cfg.output_dir / day
    out.mkdir(parents=True)
    (out / "post.json").write_text(json.dumps(POST, ensure_ascii=False), encoding="utf-8")
    (out / "stage.json").write_text(json.dumps({"written": True, "claude_pass": True, "gpt_pass": True,
                                                "published": True, "url": "https://myblog.tistory.com/0"}))
    history.append(cfg.history_file, {"date": day, "title": POST["title"], "url": "https://myblog.tistory.com/0",
                                       "topic_id": "a", "source": "autopost"})
    monkeypatch.setattr(publisher, "find_post_url", lambda c, t: "https://myblog.tistory.com/0")
    assert pipeline.republish(cfg) == 1 and fakes.published == []          # 빈 글을 지우기 전에는 멈춘다
    monkeypatch.setattr(publisher, "find_post_url", lambda c, t: None)
    assert pipeline.republish(cfg) == 0
    assert fakes.published == [POST["title"]] and fakes.briefs == []        # 새로 쓰지 않는다
    entries = history.load(cfg.history_file)
    assert len(entries) == 1 and entries[0]["url"] == "https://myblog.tistory.com/1"


def test_republish_refuses_unchecked_post(cfg, monkeypatch):
    fakes = Fakes(cfg, monkeypatch)
    out = cfg.output_dir / pipeline.today_kst()
    out.mkdir(parents=True)
    (out / "post.json").write_text(json.dumps(POST, ensure_ascii=False), encoding="utf-8")
    (out / "stage.json").write_text(json.dumps({"written": True}))
    assert pipeline.republish(cfg) == 1 and fakes.published == []


def test_publish_refuses_when_body_did_not_stick(cfg, monkeypatch, tmp_path):
    pytest.importorskip("playwright")
    from naver_autopost.publisher import _launch as real_launch
    broken = MOCK_EDITOR.replace("setValue: x => { v = x; }", "setValue: x => {}")

    def launch(p, c, headless):
        ctx = real_launch(p, c, headless=True)
        ctx.route("https://myblog.tistory.com/**", lambda r: r.fulfill(status=200, content_type="text/html", body=broken))
        return ctx

    monkeypatch.setattr(publisher, "_launch", launch)
    monkeypatch.setattr(publisher, "find_post_url", lambda c, t: None)
    monkeypatch.setattr(publisher, "_set_body", lambda page, html: None)   # 넣었다고 믿었지만 실제로는 빈 편집기
    with pytest.raises(publisher.PublishError, match="본문이 편집기에 들어가지 않아"):
        publisher.publish(cfg, content.normalize(POST), tmp_path / "shots")


@pytest.mark.parametrize("html", [
    # 목록이 category가 붙지 않은 곳에 그려지는 경우(글자로 찾기)
    "<button id='category-btn' onclick=\"document.getElementById('m').style.display='block'\">카테고리</button>"
    "<div id='m' class='layer' style='display:none'><div><span>일상</span></div>"
    "<div><span onclick=\"document.getElementById('category-btn').textContent='숫자로 보는 한국';window.cat=1\">"
    "- 숫자로 보는 한국 (2)</span></div></div>",
    # 일반 select 목록
    "<select id='c' onchange='window.cat=1'><option>카테고리 없음</option><option>숫자로 보는 한국</option></select>",
])
def test_category_found_in_other_structures(html):
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page()
        page.set_content(html)
        assert publisher._select_category(page, "숫자로 보는 한국") is True
        assert page.evaluate("window.cat") == 1
        b.close()


def test_category_debug_saved_when_missing(tmp_path):
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page()
        page.set_content("<button id='category-btn'>카테고리</button><p>숫자로 보는 한국 소개글입니다</p>")
        assert publisher._select_category(page, "숫자로 보는 한국", {}, tmp_path) is False
        debug = json.loads((tmp_path / "category_debug.json").read_text(encoding="utf-8"))
        assert any(d["tag"] == "P" for d in debug)
        b.close()


def test_images_are_hosted_not_attached(cfg, monkeypatch, tmp_path):
    """기본은 드라이브 주소로 넣는다(편집기 첨부 후 HTML 모드로 바꾸면 티스토리가 본문을 버렸다)."""
    from tistory_autopost import style
    hosted = []
    monkeypatch.setattr(publisher, "_host", lambda path, name: hosted.append(name) or f"https://lh3/{path.stem}")
    a, b = tmp_path / "illust_a.png", tmp_path / "illust_b.png"
    a.write_bytes(b"x"), b.write_bytes(b"x")
    post = {"title": "T", "illustrations": [{"name": "illust_a", "alt": "그림 A", "caption": "설명"}]}
    codes = publisher._host_images([("illust_a", a), ("illust_b", b)], post, tmp_path / "2026-10-10")
    assert hosted == ["tistory-2026-10-10-illust_a.jpg", "tistory-2026-10-10-illust_b.jpg"]
    assert 'src="https://lh3/illust_a"' in codes["illust_a"] and 'alt="그림 A"' in codes["illust_a"]
    body = style.stylize("<p>본문</p><p>[[IMAGE:illust_a]]</p>", codes, {"illust_a": "설명"})
    assert "본문" in body and 'src="https://lh3/illust_a"' in body and "설명" in body


def test_image_hosting_failure_keeps_the_text(cfg, monkeypatch, tmp_path):
    def boom(path, name):
        raise RuntimeError("no drive scope")
    monkeypatch.setattr(publisher, "_host", boom)
    p = tmp_path / "x.png"
    p.write_bytes(b"x")
    assert publisher._host_images([("x", p)], {"title": "T"}, tmp_path) == {}


def test_image_mode_default_is_drive():
    from tistory_autopost.config import TistoryConfig
    assert TistoryConfig.load().image_mode == "drive"


def test_two_posts_a_day_use_separate_slots(cfg, monkeypatch):
    fakes = Fakes(cfg, monkeypatch)
    assert pipeline.run(cfg) == 0
    assert pipeline.run(cfg) == 0 and len(fakes.published) == 1          # 오전 편은 하루 한 번
    assert pipeline.run(cfg, slot=2) == 0 and len(fakes.published) == 2  # 오후 편은 따로
    assert pipeline.run(cfg, slot=2) == 0 and len(fakes.published) == 2
    day = pipeline.today_kst()
    entries = history.load(cfg.history_file)
    assert [e.get("slot") for e in entries] == [1, 2]
    assert (cfg.output_dir / day / "post.json").exists() and (cfg.output_dir / f"{day}-2" / "post.json").exists()


def test_old_history_without_slot_counts_as_morning(cfg, monkeypatch):
    day = pipeline.today_kst()
    history.append(cfg.history_file, {"date": day, "title": "t", "url": "u", "source": "autopost"})
    assert pipeline.published_slot(cfg, day, 1) and pipeline.published_slot(cfg, day, 2) is None


def test_second_slot_waits_for_the_first(cfg, monkeypatch):
    fakes = Fakes(cfg, monkeypatch)
    lock = cfg.log_dir / ".run-tistory.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("1")
    waited = []
    monkeypatch.setattr(pipeline, "_sleep", lambda s: waited.append(s) or lock.unlink())
    assert pipeline.run(cfg, slot=2) == 0 and waited and len(fakes.published) == 1


def test_republish_second_slot(cfg, monkeypatch):
    fakes = Fakes(cfg, monkeypatch)
    day = pipeline.today_kst()
    out = cfg.output_dir / f"{day}-2"
    out.mkdir(parents=True)
    (out / "post.json").write_text(json.dumps(POST, ensure_ascii=False), encoding="utf-8")
    (out / "stage.json").write_text(json.dumps({"written": True, "claude_pass": True, "gpt_pass": True}))
    monkeypatch.setattr(publisher, "find_post_url", lambda c, t: None)
    assert pipeline.republish(cfg, slot=2) == 0 and fakes.published == [POST["title"]]
    assert history.load(cfg.history_file)[0]["slot"] == 2


# ---------------------------------------------------------------- 오류 해결 모드(TISTORY_MODE=fix)

FIX_BODY = (
    '<div data-block="summary"><ul><li>옵션 위치 문제</li><li>순서를 바꾼다</li><li>버전 확인</li></ul></div>'
    "<div data-block=\"error\"><p>error: unexpected argument '--search' found</p></div>"
    "<p>자동화 작업을 돌리다 같은 메시지를 만났습니다. 원인은 옵션 위치였습니다.</p>"
    "<p>[[IMAGE:illust_a]]</p>"
    '<div data-block="highlight"><ul><li><code>codex --search exec</code> 순서로 실행합니다.</li></ul></div>'
    "<h2>왜 이 오류가 나나</h2><p>" + "설치된 버전마다 옵션을 받는 위치가 다릅니다. " * 60 + "</p>"
    "<h2>해결 방법</h2><p>PowerShell에서 실행합니다.</p>"
    "<pre><code>def main():\n    if True:\n        print(&quot;keep&quot;)\n</code></pre>"
    "<h2>해결됐는지 확인</h2><p>다시 실행합니다.</p>"
    "<p>[[IMAGE:illust_b]]</p>"
    '<div data-block="oneline"><p>옵션 위치를 확인합니다.</p></div>'
    '<div data-block="sources"><ul><li><a href="https://developers.openai.com/codex/cli">OpenAI Codex CLI</a></li></ul></div>'
)
FIX_POST = {
    "title": "Codex CLI 'unexpected argument --search' 오류: 옵션 위치 문제",
    "topic_id": "codex-unexpected-argument", "lane": "queue", "tip_id": "",
    "body_html": FIX_BODY, "tags": ["codex 오류"], "illustrations": ILLUSTRATIONS,
    "data_points": [{"value": "codex --search exec", "source_url": "https://developers.openai.com/codex/cli"}] * 4,
    "sources": [{"title": "Codex CLI", "publisher": "OpenAI", "url": "https://developers.openai.com/codex/cli"},
                {"title": "codex", "publisher": "GitHub", "url": "https://github.com/openai/codex"},
                {"title": "블로그", "publisher": "x", "url": "https://velog.io/a"}],
}


def test_fix_mode_has_its_own_skills_and_queue(monkeypatch):
    monkeypatch.setenv("TISTORY_MODE", "fix")
    c = TistoryConfig.load()
    assert c.mode == "fix" and c.write_skill == "fix-auto-post" and c.factcheck_skill == "fix-auto-factcheck"
    assert c.topics_file.name == "tistory_fix_topics.json" and c.infographic is False


def test_bundled_fix_queue_is_valid():
    from naver_autopost.config import ROOT
    items = topics.load(ROOT / "data" / "tistory_fix_topics.json")
    assert len(items) >= 20
    for t in items:
        assert t["error"] and t["tool"] and t["queries"] and t["docs"] and t["priority"] in (1, 2, 3)
    text = topics.brief(topics.rank(items, [], date(2026, 10, 13)), [], mode="fix")
    assert "오류·증상" in text and "실제로 겪은 일" in text


def test_fix_validation_rules():
    ok = content.normalize(FIX_POST)
    assert content.validate(ok, 3, 2, 4, 1800, "fix") == []
    no_error = content.normalize({**FIX_POST, "body_html": FIX_BODY.replace('data-block="error"', 'data-block="x"')})
    assert any("오류 문구 상자" in e for e in content.validate(no_error, 3, 2, 4, 1800, "fix"))
    no_code = content.normalize({**FIX_POST, "body_html": FIX_BODY.replace("<pre>", "<p>").replace("</pre>", "</p>")})
    assert any("코드 블록" in e for e in content.validate(no_code, 3, 2, 4, 1800, "fix"))
    stats_src = content.normalize({**FIX_POST, "sources": POST["sources"]})
    assert any("공식(1차) 출처" in e for e in content.validate(stats_src, 3, 2, 4, 1800, "fix"))


def test_fix_style_keeps_code_whitespace_and_boxes():
    from tistory_autopost import style
    out = style.stylize(FIX_BODY, mode="fix")
    assert "def main():\n    if True:\n        print(&quot;keep&quot;)" in out
    assert "이런 메시지가 떴다면" in out and "참고한 공식 문서" in out and "숫자로 박제" not in out
    assert "background:#f6f8fa" in out and "border-left:4px solid #e03131" in out
    inline = re.search(r'<code style="([^"]*)">codex --search exec', out).group(1)
    assert "c7254e" in inline                               # 본문 속 code는 강조, pre 안 code는 강조 없음


def _kakao_route(ctx, simple: bool):
    """카카오 로그인 화면 흉내: simple이면 저장된 계정을 누르면 들어가고, 아니면 비밀번호를 요구한다."""
    account = ('<div onclick="location.href=\'https://www.tistory.com/auth/kakao/redirect\'">me@example.com</div>')
    password = "<p>me@example.com</p><input type='password'>"

    def serve(route):
        url = route.request.url
        has = "TSSESSION=" in (route.request.headers.get("cookie") or "")
        if "/manage/newpost" in url:
            body = "<title>editor</title>" if has else (
                "<script>location.href='https://accounts.kakao.com/login/?login_hint=me%40example.com'</script>")
            route.fulfill(status=200, content_type="text/html", body=body)
        elif "accounts.kakao.com" in url:
            route.fulfill(status=200, content_type="text/html", body=account if simple else password)
        elif "/auth/kakao/redirect" in url:              # 로그인 성공: 티스토리가 쿠키를 주고 글쓰기 화면으로
            route.fulfill(status=200, content_type="text/html", body=(
                "<script>document.cookie='TSSESSION=abc; domain=.tistory.com; path=/; secure';"
                "location.href='https://myblog.tistory.com/manage/newpost/'</script>"))
        else:
            route.fulfill(status=200, body="")
    ctx.route(re.compile(r"https://[^/]*(tistory|kakao)\.com/.*"), serve)


@pytest.mark.parametrize("simple", [True, False])
def test_kakao_simple_login_or_password_page(cfg, tmp_path, simple):
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright
    cfg.output_dir = tmp_path / "out"
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context()
        _kakao_route(ctx, simple)
        page = ctx.new_page()
        ok = publisher._ensure_logged_in(page, cfg, timeout=12)
        b.close()
    assert ok is simple
    assert (cfg.output_dir / "login_failed.png").exists() is (not simple)


def test_saved_cookies_never_overwrite_fresher_profile_cookies(cfg):
    """카카오 로그인 유지 쿠키는 쓸 때마다 바뀐다. 저장 파일의 옛 값이 프로필의 새 값을 덮으면 로그인 유지가 풀린다."""
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright
    later = time.time() + 86400
    with sync_playwright() as p:
        ctx = publisher._open(p, cfg, headless=True)
        ctx.add_cookies([{"name": "_kawlt", "value": "new", "domain": ".kakao.com", "path": "/", "expires": later}])
        ctx.close()
    publisher._state_file(cfg).write_text(json.dumps([
        {"name": "_kawlt", "value": "old", "domain": ".kakao.com", "path": "/", "expires": later},
        {"name": "TSSESSION", "value": "sess", "domain": ".tistory.com", "path": "/", "expires": -1}]), encoding="utf-8")
    with sync_playwright() as p:
        ctx = publisher._open(p, cfg, headless=True)
        got = {c["name"]: c["value"] for c in ctx.cookies()}
        publisher._close(ctx, cfg)                       # 로그인 상태(TSSESSION)면 닫을 때 새 값으로 저장
    assert got["_kawlt"] == "new" and got["TSSESSION"] == "sess"
    saved = {c["name"]: c["value"] for c in json.loads(publisher._state_file(cfg).read_text(encoding="utf-8"))}
    assert saved["_kawlt"] == "new"


KAKAO_FORM = """<!doctype html><meta charset="utf-8">
<input name="loginId" value=""><input type="password" name="password">
<label><input type="checkbox" name="saveSignedIn"> 로그인 상태 유지</label>
<button type="submit" onclick="fetch('https://accounts.kakao.com/record', {method: 'POST', body: JSON.stringify([
  document.querySelector('[name=loginId]').value, document.querySelector('[type=password]').value,
  document.querySelector('[name=saveSignedIn]').checked])}); document.body.innerHTML='<p>카카오톡으로 로그인 확인 요청을 보냈습니다.</p>';
  setTimeout(()=>location.href='https://www.tistory.com/auth/kakao/redirect', 2500)">로그인</button>"""


def test_kakao_password_login_waits_for_kakaotalk_approval(cfg, tmp_path, monkeypatch):
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright
    told = []
    monkeypatch.setattr(publisher, "_tell", lambda c, text: told.append(text))
    cfg.kakao_login_id, cfg.kakao_login_password = "me@example.com", "pw-123"
    cfg.kakao_password_login = True
    cfg.output_dir = tmp_path / "out"

    def serve(route):
        url = route.request.url
        has = "TSSESSION=" in (route.request.headers.get("cookie") or "")
        if "/manage/newpost" in url:
            route.fulfill(status=200, content_type="text/html", body="<title>editor</title>" if has else
                          "<script>location.href='https://accounts.kakao.com/login/'</script>")
        elif "accounts.kakao.com/record" in url:
            sent.append(json.loads(route.request.post_data))
            route.fulfill(status=200, body="")
        elif "accounts.kakao.com" in url:
            route.fulfill(status=200, content_type="text/html", body=KAKAO_FORM)
        elif "/auth/kakao/redirect" in url:
            route.fulfill(status=200, content_type="text/html", body=(
                "<script>document.cookie='TSSESSION=abc; domain=.tistory.com; path=/; secure';"
                "location.href='https://myblog.tistory.com/manage/newpost/'</script>"))
        else:
            route.fulfill(status=200, body="")

    sent = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context()
        ctx.route(re.compile(r"https://[^/]*(tistory|kakao)\.com/.*"), serve)
        page = ctx.new_page()
        ok = publisher._ensure_logged_in(page, cfg, timeout=12)
        b.close()
    assert ok                                            # 비밀번호 로그인 → 카카오톡 확인 대기 → 글쓰기 화면
    assert sent == [["me@example.com", "pw-123", True]]   # 아이디·비밀번호 입력, '로그인 상태 유지' 체크
    assert told and "카카오톡" in told[0]


def test_kakao_account_picker_clicks_wrapping_item(cfg, tmp_path):
    """계정 선택 화면: login_hint가 없어도 가린 이메일 글자를 감싼 목록 칸을 눌러 들어간다."""
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright
    cfg.output_dir = tmp_path / "out"
    picker = ('<ul><li class="item_account" onclick="location.href=\'https://www.tistory.com/auth/kakao/redirect\'">'
              '<strong>박보영</strong><span>bo***@gmail.com</span></li>'
              '<li><a href="#">다른 계정으로 로그인</a></li></ul>')

    def serve(route):
        url = route.request.url
        has = "TSSESSION=" in (route.request.headers.get("cookie") or "")
        if "/manage/newpost" in url:
            route.fulfill(status=200, content_type="text/html", body="<title>editor</title>" if has else
                          "<script>location.href='https://accounts.kakao.com/login/simple'</script>")
        elif "accounts.kakao.com" in url:
            route.fulfill(status=200, content_type="text/html", body='<meta charset="utf-8">' + picker)
        elif "/auth/kakao/redirect" in url:
            route.fulfill(status=200, content_type="text/html", body=(
                "<script>document.cookie='TSSESSION=abc; domain=.tistory.com; path=/; secure';"
                "location.href='https://myblog.tistory.com/manage/newpost/'</script>"))
        else:
            route.fulfill(status=200, body="")

    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context()
        ctx.route(re.compile(r"https://[^/]*(tistory|kakao)\.com/.*"), serve)
        ok = publisher._ensure_logged_in(ctx.new_page(), cfg, timeout=15)
        b.close()
    assert ok


def test_login_failure_dump_masks_accounts(cfg, tmp_path):
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page()
        page.set_content('<meta charset="utf-8"><button class="btn_g">bo***@gmail.com 010-1234-5678</button>')
        publisher._dump_login(page, tmp_path)
        b.close()
    data = json.loads((tmp_path / "login_failed.json").read_text(encoding="utf-8"))
    assert data["items"][0]["cls"] == "btn_g" and "gmail" not in data["items"][0]["text"] and "1234" not in data["items"][0]["text"]


# ---------------------------------------------------------------- 선점형(TISTORY_MODE=scoop)

from datetime import timezone  # noqa: E402

from tistory_autopost import radar  # noqa: E402

STEAM = {"new_releases": {"items": [{"id": 111, "name": "New Game", "final_price": 2150000, "discount_percent": 10}]},
         "coming_soon": {"items": [{"id": 222, "name": "Soon Game", "final_price": 0}]},
         "top_sellers": {"items": [{"id": 111, "name": "New Game", "final_price": 2150000}]}}
RELEASES = [{"tag_name": "v1.2.0-beta", "prerelease": True, "published_at": "2026-10-30T10:00:00Z"},
            {"tag_name": "v1.1.0", "html_url": "https://github.com/openai/codex/releases/tag/v1.1.0",
             "published_at": "2026-10-30T06:00:00Z", "body": "New sandbox"}]
TRENDS = ("<rss><channel><item><title>새 서비스 출시</title><link>https://trends.google.com/x</link>"
          "<pubDate>Thu, 30 Oct 2026 05:00:00 +0000</pubDate><ht:approx_traffic>20000+</ht:approx_traffic></item>"
          "</channel></rss>")


def fake_fetch(url, timeout=15):
    if "featuredcategories" in url:
        return json.dumps(STEAM).encode()
    if "api.github.com" in url:
        return json.dumps(RELEASES).encode()
    if "trends.google.com" in url:
        return TRENDS.encode()
    if "suggestqueries" in url:
        return json.dumps(["q", ["new game 출시일", "new game 사양", "new game 한국어"]]).encode()
    raise OSError("blocked")


def _sources(tmp_path):
    f = tmp_path / "sources.json"
    f.write_text(json.dumps({"steam": {"enabled": True}, "github": {"enabled": True, "repos": ["openai/codex"]},
                             "rss": {"enabled": True, "feeds": [{"label": "트렌드", "url": "https://trends.google.com/trending/rss?geo=KR"}]}}),
                 encoding="utf-8")
    return f


def test_radar_collects_ranks_and_skips_written(tmp_path):
    now = datetime(2026, 10, 30, 12, 0, tzinfo=timezone.utc)
    got = radar.collect(_sources(tmp_path), {"game-222"}, now=now, fetch=fake_fetch)
    ids = [s.id for s in got]
    assert "game-111" in ids and "game-222" not in ids and ids.count("game-111") == 1     # 중복·이미 쓴 것 제외
    ai = next(s for s in got if s.kind == "ai_tool")
    assert ai.title.endswith("v1.1.0")                                                  # 사전 공개판은 건너뛴다
    assert any(s.kind == "trend" and "20000+" in s.detail for s in got)
    assert got[0].queries                                                               # 상위 후보는 자동완성 검색어
    game = next(s for s in got if s.id == "game-111")
    assert "21,500원" in game.detail and "할인 10%" in game.detail
    text = radar.brief(got, [], now=now)
    assert "선점 검사" in text and "구글 자동완성" in text and "topic_id=game-111" in text


def test_radar_survives_blocked_network(tmp_path):
    def blocked(url, timeout=15):
        raise OSError("blocked")
    assert radar.collect(_sources(tmp_path), set(), fetch=blocked) == []
    assert "직접 찾기" in radar.brief([], [])


def test_scoop_is_default_mode():
    c = TistoryConfig.load()
    assert c.mode == "scoop" and c.write_skill == "scoop-auto-post" and c.topics_file.name == "tistory_scoop_sources.json"


SCOOP_BODY = (
    '<div data-block="summary"><ul><li>언제</li><li>얼마</li><li>핵심</li></ul></div>'
    "<p>New Game은 스팀에서 21,500원에 나왔어요.</p><p>[[IMAGE:illust_a]]</p>"
    '<div data-block="highlight"><ul><li>한국어 자막 지원</li></ul></div>'
    "<h2>new game 출시일은?</h2><p>" + "공식 스토어 기준으로 정리했어요. " * 75 + "</p>"
    "<h2>new game 사양은?</h2><table><tr><th>구분</th><th>최소</th></tr><tr><td>CPU</td><td>i5</td></tr></table>"
    "<h2>아직 정해지지 않은 것</h2><p>콘솔판은 미정이에요.</p><p>[[IMAGE:illust_b]]</p>"
    '<div data-block="oneline"><p>정리 끝.</p></div>'
    '<div data-block="sources"><ul><li><a href="https://store.steampowered.com/app/111/">Steam</a></li></ul></div>'
)
SCOOP_POST = {
    "title": "New Game 출시일·가격·한국어 지원 정리", "topic_id": "game-111", "lane": "queue", "tip_id": "",
    "kind": "game", "checked_at": "2026-10-30 21:40 KST", "official_domains": ["newgame.example.com"],
    "body_html": SCOOP_BODY, "tags": ["New Game"], "illustrations": ILLUSTRATIONS,
    "data_points": [{"value": "21,500원", "source_url": "https://store.steampowered.com/app/111/"}] * 4,
    "sources": [{"title": "Steam", "publisher": "Valve", "url": "https://store.steampowered.com/app/111/"},
                {"title": "공식", "publisher": "dev", "url": "https://newgame.example.com/news"},
                {"title": "기사", "publisher": "x", "url": "https://news.example.com/a"}],
}


def test_scoop_validation():
    ok = content.normalize(SCOOP_POST)
    assert content.validate(ok, 3, 2, 4, 1500, "scoop") == []
    no_time = content.normalize({**SCOOP_POST, "checked_at": ""})
    assert any("checked_at" in e for e in content.validate(no_time, 3, 2, 4, 1500, "scoop"))
    no_official = content.normalize({**SCOOP_POST, "official_domains": [],
                                     "sources": [SCOOP_POST["sources"][1], SCOOP_POST["sources"][2]] * 2})
    assert any("공식(1차) 출처" in e for e in content.validate(no_official, 3, 2, 4, 1500, "scoop"))
    piracy = content.normalize({**SCOOP_POST, "body_html": SCOOP_BODY + "<p>토렌트로 받기</p>"})
    assert any("토렌트" in e for e in content.validate(piracy, 3, 2, 4, 1500, "scoop"))


def test_scoop_style_shows_last_checked_time():
    from tistory_autopost import style
    out = style.stylize(SCOOP_BODY, mode="scoop", checked_at="2026-10-30 21:40 KST")
    assert out.index("최종 확인 2026-10-30 21:40 KST") < out.index("30초 요약")
    assert "공식 출처" in out and "숫자로 박제" not in out


def test_scoop_topic_brief_uses_radar(cfg, monkeypatch, tmp_path):
    cfg.mode = "scoop"
    cfg.topics_file = _sources(tmp_path)
    monkeypatch.setattr(radar, "_get", fake_fetch)
    monkeypatch.setattr(pipeline, "_lab_brief", lambda today, slot: "")
    text = pipeline.topic_brief(cfg, date(2026, 10, 30))
    assert "[레이더 후보]" in text and "topic_id=game-111" in text


def test_growth_lab_theme_follows_tistory_mode(monkeypatch):
    from growth_lab.config import BLOGS, theme_of
    monkeypatch.setenv("TISTORY_MODE", "scoop")
    assert "방금 나온 것" in theme_of(BLOGS["tistory"])
    monkeypatch.setenv("TISTORY_MODE", "fix")
    assert "오류" in theme_of(BLOGS["tistory"])
    assert theme_of(BLOGS["invest"]) == BLOGS["invest"].theme


# ---------------------------------------------------------------- 로그인이 풀렸을 때(11/2~11/6 연속 실패)

def test_password_page_reports_why_and_what_to_do(cfg, tmp_path):
    """카카오 비밀번호 화면에서 멈추면 '왜'(로그인 유지 만료, .env 계정 없음)와 '할 일'을 남긴다."""
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright
    cfg.output_dir = tmp_path / "out"
    cfg.kakao_login_id = cfg.kakao_login_password = ""
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context()
        _kakao_route(ctx, simple=False)
        ok = publisher._ensure_logged_in(ctx.new_page(), cfg, timeout=12)
        b.close()
    assert not ok
    assert publisher.LAST_LOGIN["state"] == "kakao_password"
    assert "비밀번호를 다시 묻습니다" in publisher.LAST_LOGIN["reason"] and "tistory_autopost login" in publisher.LAST_LOGIN["reason"]
    dump = json.loads((cfg.output_dir / "login_failed.json").read_text(encoding="utf-8"))
    assert dump["state"] == "kakao_password" and "me@example.com" not in json.dumps(dump, ensure_ascii=False)


def test_login_problem_messages_differ_by_screen(cfg):
    cfg.kakao_login_id, cfg.kakao_login_password = "me@example.com", "pw"
    typed = publisher.login_problem("kakao_password", cfg, typed=True)
    assert "자동 입력했지만" in typed and "캡차" in typed
    assert "카카오톡" in publisher.login_problem("kakao_approval", cfg)
    assert "보안문자" in publisher.login_problem("captcha", cfg)
    assert "TISTORY_BLOG" in publisher.login_problem("no_blog", cfg, "https://www.tistory.com/")


def test_cookies_saved_even_when_login_failed(cfg):
    """카카오는 로그인 유지 쿠키를 쓸 때마다 바꾼다. 실패한 실행의 새 값도 저장해야 다음 실행이 옛 값으로 막히지 않는다."""
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright
    later = time.time() + 86400
    publisher._state_file(cfg).parent.mkdir(parents=True, exist_ok=True)
    publisher._state_file(cfg).write_text(json.dumps([
        {"name": "_kawlt", "value": "old", "domain": ".kakao.com", "path": "/", "expires": -1}]), encoding="utf-8")
    with sync_playwright() as p:
        ctx = publisher._open(p, cfg, headless=True)
        ctx.add_cookies([{"name": "_kawlt", "value": "rotated", "domain": ".kakao.com", "path": "/", "expires": later}])
        publisher._close(ctx, cfg)                       # TSSESSION이 없어도(로그인 실패) 저장
    saved = {c["name"]: c["value"] for c in json.loads(publisher._state_file(cfg).read_text(encoding="utf-8"))}
    assert saved == {"_kawlt": "rotated"}


def test_run_waits_for_relogin_then_publishes(cfg, tmp_path, monkeypatch):
    """로그인이 풀려 있으면 이유를 알리고 기다리다가, 주인이 `login`을 다시 하면(쿠키 파일이 바뀜) 이어서 진행한다."""
    cfg.data_dir = tmp_path / "data"
    cfg.login_wait_min = 30
    cookie = publisher._state_file(cfg)
    cookie.parent.mkdir(parents=True, exist_ok=True)
    cookie.write_text("[]", encoding="utf-8")
    checks, told, minutes = [], [], [0]

    def check(c):
        checks.append(minutes[0])
        if len(checks) == 1:
            publisher.LAST_LOGIN.update(ok=False, state="kakao_password", reason="카카오 로그인 유지 만료")
            return False
        return True

    def fake_sleep(sec):
        minutes[0] += 1
        if minutes[0] == 5:                              # 5분 뒤 주인이 다시 로그인
            os.utime(cookie, (time.time() + 100, time.time() + 100))

    monkeypatch.setattr(publisher, "check_session", check)
    monkeypatch.setattr(pipeline, "_sleep", fake_sleep)
    monkeypatch.setattr(pipeline, "notify", lambda c, text: told.append(text))
    monkeypatch.setattr("naver_autopost.notify.send_photo", lambda *a, **k: False)
    pipeline._ensure_session(cfg)
    assert checks == [0, 6]                              # 파일이 바뀐 뒤 1분 더 기다렸다가 확인
    assert told and "카카오 로그인 유지 만료" in told[0] and "30분" in told[0]


def test_run_gives_up_with_reason_when_nobody_logs_in(cfg, tmp_path, monkeypatch):
    cfg.data_dir = tmp_path / "data"
    cfg.login_wait_min = 3

    def check(c):
        publisher.LAST_LOGIN.update(ok=False, state="captcha", reason="보안문자가 떴습니다")
        return False

    monkeypatch.setattr(publisher, "check_session", check)
    monkeypatch.setattr(pipeline, "_sleep", lambda s: None)
    monkeypatch.setattr(pipeline, "notify", lambda c, text: None)
    monkeypatch.setattr("naver_autopost.notify.send_photo", lambda *a, **k: False)
    with pytest.raises(publisher.SessionExpired, match="보안문자"):
        pipeline._ensure_session(cfg)


def test_repair_urls_fixes_manage_posts_records(cfg, monkeypatch):
    from naver_autopost import history
    history.save(cfg.history_file, [
        {"date": "2026-11-01", "title": "로프티아 출시", "url": "https://myblog.tistory.com/manage/posts/", "source": "autopost"},
        {"date": "2026-10-30", "title": "다른 글", "url": "https://myblog.tistory.com/399", "source": "autopost"}])
    monkeypatch.setattr(publisher, "find_post_url", lambda c, t: "https://myblog.tistory.com/401" if t == "로프티아 출시" else None)
    assert pipeline.repair_urls(cfg) == 1
    urls = [e["url"] for e in history.load(cfg.history_file)]
    assert urls == ["https://myblog.tistory.com/401", "https://myblog.tistory.com/399"]


def test_manage_page_finds_post_url_when_rss_lags(cfg):
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright
    page_html = ('<meta charset="utf-8"><a href="https://myblog.tistory.com/manage/post/402">수정</a>'
                 '<a href="https://myblog.tistory.com/402">로프티아 출시 시간 정리</a>'
                 '<a href="https://myblog.tistory.com/401">예전 글</a>')
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context()
        ctx.route(re.compile(r"https://myblog\.tistory\.com/.*"),
                  lambda r: r.fulfill(status=200, content_type="text/html", body=page_html))
        url = publisher.manage_post_url(ctx.new_page(), cfg, "로프티아  출시 시간 정리")
        b.close()
    assert url == "https://myblog.tistory.com/402"


def test_drive_put_creates_then_overwrites_private_file(tmp_path):
    from quest_board import drive
    calls = []

    def send(url, body, ctype, method, token):
        calls.append((method, ctype))
        return {"id": "f1"}

    state = tmp_path / "s.json"
    assert drive.put(b"png", "tistory_login_failed.png", "image/png", state, token="t", send=send) == "f1"
    drive.put(b"png2", "tistory_login_failed.png", "image/png", state, token="t", send=send)
    assert calls[0][0] == "POST" and calls[1] == ("PATCH", "image/png")


# ---------------------------------------------------------------- 로그인 유지 점검(하루 3번)

def test_keepalive_refreshes_login(cfg, monkeypatch):
    monkeypatch.setattr(publisher, "check_session", lambda c: True)
    assert pipeline.keepalive(cfg) == 0
    assert not (cfg.log_dir / ".run-tistory.lock").exists()


def test_keepalive_tells_reason_when_relogin_fails(cfg, tmp_path, monkeypatch):
    cfg.data_dir = tmp_path / "data"
    told = []

    def check(c):
        publisher.LAST_LOGIN.update(ok=False, state="kakao_approval", reason="카카오톡 확인이 눌리지 않았습니다")
        return False

    monkeypatch.setattr(publisher, "check_session", check)
    monkeypatch.setattr(pipeline, "notify", lambda c, text: told.append(text))
    monkeypatch.setattr("naver_autopost.notify.send_photo", lambda *a, **k: False)
    assert pipeline.keepalive(cfg) == 1
    assert told and "카카오톡 확인" in told[0] and "로그인 점검 실패" in told[0]


def test_keepalive_skips_while_post_is_being_written(cfg, monkeypatch):
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
    (cfg.log_dir / ".run-tistory.lock").write_text("1", encoding="utf-8")
    monkeypatch.setattr(publisher, "check_session", lambda c: pytest.fail("발행 중에는 브라우저를 열지 않는다"))
    assert pipeline.keepalive(cfg) == 0
    assert (cfg.log_dir / ".run-tistory.lock").exists()     # 발행 실행의 잠금은 건드리지 않는다


def test_relogin_test_uses_profile_copy_without_tistory_cookies(cfg, monkeypatch):
    seen = []
    cfg.kakao_password_login = True
    assert pipeline.relogin_test(cfg) == 1                 # 프로필이 없으면 먼저 login
    cfg.profile_dir.mkdir(parents=True)
    (cfg.profile_dir / "Cookies").write_text("x", encoding="utf-8")
    (cfg.profile_dir / "SingletonLock").write_text("x", encoding="utf-8")
    monkeypatch.setattr(publisher, "check_session",
                        lambda c, forget_tistory=False, record=True: seen.append((c, forget_tistory and not record, sorted(p.name for p in c.profile_dir.iterdir()))) or True)
    assert pipeline.relogin_test(cfg) == 0
    c, forget, files = seen[0]
    assert forget and c.profile_dir != cfg.profile_dir and not c.kakao_password_login
    assert files == ["Cookies"]                            # 잠금 파일은 복사하지 않는다


def test_password_is_not_typed_unless_enabled(cfg):
    class Page:
        def locator(self, sel):
            raise AssertionError("화면을 건드리지 않는다")
    cfg.kakao_login_id, cfg.kakao_login_password, cfg.kakao_password_login = "me@example.com", "pw", False
    assert publisher._kakao_password_login(Page(), cfg) is False


def test_login_window_prechecks_stay_signed_in_boxes():
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright
    form = ('<meta charset="utf-8"><label><input type="checkbox" id="a"> 로그인 상태 유지</label>'
            '<input type="checkbox" id="b"><label for="b">간편로그인 정보 저장</label>'
            '<label><input type="checkbox" id="c"> 광고 수신 동의</label>')
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context()
        ctx.route("https://accounts.kakao.com/**", lambda r: r.fulfill(status=200, content_type="text/html", body=form))
        page = ctx.new_page()
        page.goto("https://accounts.kakao.com/login/")
        assert publisher.check_stay_boxes(page) == 2
        checked = page.evaluate("() => ['a','b','c'].map(i => document.getElementById(i).checked)")
        assert publisher.check_stay_boxes(page) == 0
        b.close()
    assert checked == [True, True, False]


def test_forget_tistory_clears_only_tistory_cookies(cfg, monkeypatch):
    pytest.importorskip("playwright")
    later = time.time() + 86400
    publisher._state_file(cfg).parent.mkdir(parents=True, exist_ok=True)
    publisher._state_file(cfg).write_text(json.dumps([
        {"name": "TSSESSION", "value": "s", "domain": ".tistory.com", "path": "/", "expires": later},
        {"name": "_kawlt", "value": "k", "domain": ".kakao.com", "path": "/", "expires": later}]), encoding="utf-8")
    names = []

    def fake(page, c, timeout=45):
        names.extend(x["name"] for x in page.context.cookies())
        return True

    monkeypatch.setattr(publisher, "_ensure_logged_in", fake)
    assert publisher.check_session(cfg, forget_tistory=True)
    assert names == ["_kawlt"]


def test_keepalive_is_scheduled_hidden_before_tistory_runs():
    from quest_board import checks, schedule
    qs = {q.name: q for q in schedule.parse_table(
        (schedule.ROOT / "scripts" / "setup_all_schedules.ps1").read_text(encoding="utf-8-sig"))}
    q = qs["TistoryKeepAlive"]
    assert q.bat == "run_tistory_keepalive.bat" and q.times == ["07:50", "16:20", "21:50"]
    assert 'Name = "TistoryKeepAlive"' in schedule.ROOT.joinpath("scripts", "setup_all_schedules.ps1").read_text(
        encoding="utf-8-sig").split("Hidden = $true")[1].split("\n")[0] or "Hidden = $true; Desc = \"티스토리 로그인" in \
        schedule.ROOT.joinpath("scripts", "setup_all_schedules.ps1").read_text(encoding="utf-8-sig")
    assert checks.known(q)
    bat = (schedule.ROOT / "scripts" / "run_tistory_keepalive.bat").read_text(encoding="utf-8")
    assert "self_update.py" in bat and "AUTOPOST_UPDATE_QUIET=1" in bat and bat.rstrip().endswith(")")


SLOW_KAKAO_FORM = """<!doctype html><meta charset="utf-8">
<input name="loginId" value=""><input type="password" name="password">
<button type="submit" onclick="setTimeout(()=>location.href='https://www.tistory.com/auth/kakao/redirect', 5000)">로그인</button>"""


def test_password_login_waits_while_kakao_is_still_on_the_form(cfg, tmp_path, monkeypatch):
    """11/7 relogin-test: 카카오는 로그인됐다고 알림을 보냈는데, 버튼을 누른 1.5초 뒤 아직 보이는 비밀번호 칸을 보고 포기했다."""
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright
    monkeypatch.setattr(publisher, "_tell", lambda c, text: None)
    cfg.kakao_login_id, cfg.kakao_login_password = "me@example.com", "pw-123"
    cfg.kakao_password_login = True
    cfg.output_dir = tmp_path / "out"

    def serve(route):
        url = route.request.url
        has = "TSSESSION=" in (route.request.headers.get("cookie") or "")
        if "/manage/newpost" in url:
            route.fulfill(status=200, content_type="text/html", body="<title>editor</title>" if has else
                          "<script>location.href='https://accounts.kakao.com/login/'</script>")
        elif "accounts.kakao.com" in url:
            route.fulfill(status=200, content_type="text/html", body=SLOW_KAKAO_FORM)
        elif "/auth/kakao/redirect" in url:
            route.fulfill(status=200, content_type="text/html", body=(
                "<script>document.cookie='TSSESSION=abc; domain=.tistory.com; path=/; secure';"
                "location.href='https://myblog.tistory.com/manage/newpost/'</script>"))
        else:
            route.fulfill(status=200, body="")

    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context()
        ctx.route(re.compile(r"https://[^/]*(tistory|kakao)\.com/.*"), serve)
        ok = publisher._ensure_logged_in(ctx.new_page(), cfg, timeout=12)
        b.close()
    assert ok


def test_wrong_password_is_reported_after_waiting(cfg, tmp_path, monkeypatch):
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright
    monkeypatch.setattr(publisher, "PASSWORD_SETTLE_SEC", 3)
    cfg.kakao_login_id, cfg.kakao_login_password = "me@example.com", "bad"
    cfg.kakao_password_login = True
    cfg.output_dir = tmp_path / "out"
    form = ('<!doctype html><meta charset="utf-8"><input name="loginId" value=""><input type="password">'
            '<p id="m"></p><button type="submit" onclick="document.getElementById(\'m\').innerText='
            '\'계정 또는 비밀번호가 일치하지 않습니다\'">로그인</button>')

    def serve(route):
        if "/manage/newpost" in route.request.url:
            route.fulfill(status=200, content_type="text/html",
                          body="<script>location.href='https://accounts.kakao.com/login/'</script>")
        else:
            route.fulfill(status=200, content_type="text/html", body=form)

    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context()
        ctx.route(re.compile(r"https://[^/]*(tistory|kakao)\.com/.*"), serve)
        ok = publisher._ensure_logged_in(ctx.new_page(), cfg, timeout=12)
        b.close()
    assert not ok and publisher.LAST_LOGIN["state"] == "kakao_wrong_password"
    assert "맞지 않다" in publisher.LAST_LOGIN["reason"]


# ---------------------------------------------------------------- 로그인 유지 기간 기록·미리 알림

from tistory_autopost import login_log  # noqa: E402


def _at(day: str, hm: str = "08:30"):
    return datetime.strptime(f"{day} {hm}", "%Y-%m-%d %H:%M").replace(tzinfo=KST)


def test_login_log_measures_lifetime_and_reminds_once_a_day(cfg):
    login_log.record(cfg, "manual_login", now=_at("2026-10-01", "21:00"))
    for d in range(2, 12):
        login_log.record(cfg, "ok", now=_at(f"2026-10-{d:02d}"))
        login_log.record(cfg, "ok", now=_at(f"2026-10-{d:02d}", "16:20"))     # 하루 한 번만 남는다
    login_log.record(cfg, "fail", "kakao_password", now=_at("2026-10-11", "21:00"))
    login_log.record(cfg, "manual_login", now=_at("2026-10-11", "22:00"))
    events = login_log.load(cfg)["events"]
    assert sum(e["event"] == "ok" for e in events) == 10
    assert login_log.lifetimes(events) == [10.0]
    assert login_log.due_reminder(cfg, now=_at("2026-10-15")) == ""            # 6일 남음
    msg = login_log.due_reminder(cfg, now=_at("2026-10-19"))                   # 2일 남음
    assert "약 2일 뒤" in msg and "10일 만에" in msg and "tistory_autopost login" in msg
    assert login_log.due_reminder(cfg, now=_at("2026-10-19", "21:50")) == ""   # 같은 날 두 번 보내지 않는다
    assert login_log.due_reminder(cfg, now=_at("2026-10-20"))
    assert "약 1일 남음" in login_log.summary(cfg, now=_at("2026-10-20"))


def test_login_log_waits_until_first_expiry_is_seen(cfg):
    assert "기록이 아직 없습니다" in login_log.summary(cfg)
    login_log.record(cfg, "manual_login", now=_at("2026-11-07", "10:00"))
    login_log.record(cfg, "fail", "kakao_approval", now=_at("2026-11-08"))    # 카카오 유지가 끝난 건 아님
    assert login_log.lifetimes(login_log.load(cfg)["events"]) == []
    assert login_log.due_reminder(cfg, now=_at("2026-12-30")) == ""
    assert "관찰 중" in login_log.summary(cfg, now=_at("2026-11-09"))


def test_keepalive_sends_reminder(cfg, monkeypatch):
    told = []
    monkeypatch.setattr(publisher, "check_session", lambda c: True)
    monkeypatch.setattr(pipeline, "notify", lambda c, text: told.append(text))
    monkeypatch.setattr(login_log, "due_reminder", lambda c: "곧 끝나요")
    assert pipeline.keepalive(cfg) == 0 and told == ["곧 끝나요"]


def test_check_session_records_result(cfg, monkeypatch):
    pytest.importorskip("playwright")
    monkeypatch.setattr(publisher, "_ensure_logged_in", lambda page, c, timeout=45: False)
    publisher.LAST_LOGIN.update(state="kakao_password")
    assert not publisher.check_session(cfg)
    assert login_log.load(cfg)["events"][-1]["event"] == "fail"
    assert not publisher.check_session(cfg, record=False) and len(login_log.load(cfg)["events"]) == 1


def test_kakao_cookie_report_hides_values():
    later = time.time() + 30 * 86400
    rows = publisher.kakao_cookie_report([
        {"name": "_karmt", "value": "SECRET", "domain": ".kakao.com", "expires": later},
        {"name": "_kawlt", "value": "SECRET", "domain": ".kakao.com", "expires": -1},
        {"name": "TSSESSION", "value": "SECRET", "domain": ".tistory.com", "expires": -1}])
    assert len(rows) == 2 and not any("SECRET" in r for r in rows)
    assert rows[0].startswith("★ _karmt") and "까지" in rows[0] and "브라우저 닫으면" in rows[1]


# ---------------------------------------------------------------- 11/7: 카카오 로그인은 살아 있는데 비밀번호 화면

AUTHORIZE = ("https://kauth.kakao.com/oauth/authorize?client_id=abc&state=xyz&prompt=select_account"
             "&redirect_uri=https%3A%2F%2Fwww.tistory.com%2Fauth%2Fkakao%2Fredirect&response_type=code&through_account=true")


def test_sso_url_drops_only_prompt():
    import urllib.parse
    login = "https://accounts.kakao.com/login/?continue=" + urllib.parse.quote(AUTHORIZE, safe="") + "&talk_login=#login"
    out = publisher._sso_url(login)
    q = urllib.parse.parse_qs(urllib.parse.urlparse(out).query)
    assert out.startswith("https://kauth.kakao.com/oauth/authorize?") and "prompt" not in q
    assert q["client_id"] == ["abc"] and q["state"] == ["xyz"] and q["redirect_uri"] == ["https://www.tistory.com/auth/kakao/redirect"]
    assert publisher._sso_url("https://accounts.kakao.com/login/?continue=https%3A%2F%2Fevil.example%2Foauth%2Fauthorize%3Fprompt%3Dx") == ""
    assert publisher._sso_url(out) == ""


def test_live_kakao_login_skips_forced_account_choice(cfg, tmp_path):
    """카카오 로그인 쿠키(_kawlt)가 살아 있으면, 계정 다시 고르기를 뺀 요청으로 비밀번호 없이 들어간다."""
    pytest.importorskip("playwright")
    import urllib.parse
    from playwright.sync_api import sync_playwright
    cfg.output_dir = tmp_path / "out"
    cfg.kakao_password_login = False
    login_page = "https://accounts.kakao.com/login/?continue=" + urllib.parse.quote(AUTHORIZE, safe="") + "&talk_login="

    def serve(route):
        url = route.request.url
        cookie = route.request.headers.get("cookie") or ""
        if "/manage/newpost" in url:
            route.fulfill(status=200, content_type="text/html", body="<title>editor</title>" if "TSSESSION=" in cookie else
                          f"<script>location.href='{AUTHORIZE}'</script>")
        elif "kauth.kakao.com/oauth/authorize" in url:
            if "prompt=" in url or "_kawlt=" not in cookie:      # 계정 다시 고르기 → 비밀번호 화면
                route.fulfill(status=200, content_type="text/html", body=f"<script>location.href='{login_page}'</script>")
            else:                                                # 살아 있는 카카오 로그인 → 바로 티스토리로
                route.fulfill(status=200, content_type="text/html",
                              body="<script>location.href='https://www.tistory.com/auth/kakao/redirect?code=1'</script>")
        elif "accounts.kakao.com" in url:
            route.fulfill(status=200, content_type="text/html",
                          body='<meta charset="utf-8"><input name="loginId"><input type="password">')
        elif "/auth/kakao/redirect" in url:
            route.fulfill(status=200, content_type="text/html", body=(
                "<script>document.cookie='TSSESSION=abc; domain=.tistory.com; path=/; secure';"
                "location.href='https://myblog.tistory.com/manage/newpost/'</script>"))
        else:
            route.fulfill(status=200, body="")

    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context()
        ctx.add_cookies([{"name": "_kawlt", "value": "live", "domain": ".kakao.com", "path": "/",
                          "expires": time.time() + 86400, "secure": True}])
        ctx.route(re.compile(r"https://[^/]*(tistory|kakao)\.com/.*"), serve)
        ok = publisher._ensure_logged_in(ctx.new_page(), cfg, timeout=15)
        ctx.clear_cookies(domain=re.compile(r"kakao"))
        ctx.clear_cookies(domain=re.compile(r"tistory"))
        expired = publisher._ensure_logged_in(ctx.new_page(), cfg, timeout=10)
        b.close()
    assert ok
    assert not expired and publisher.LAST_LOGIN["state"] == "kakao_password"   # 카카오 로그인도 끝났으면 그대로 실패


def test_simple_login_url():
    u = "https://accounts.kakao.com/login/?continue=https%3A%2F%2Fkauth.kakao.com%2Foauth%2Fauthorize%3Fa%3D1&talk_login=hidden#login"
    out = publisher._simple_login_url(u)
    assert out == ("https://accounts.kakao.com/login/simple/?continue=https%3A%2F%2Fkauth.kakao.com%2Foauth%2Fauthorize"
                   "%3Fa%3D1&talk_login=hidden#simpleLogin")
    assert publisher._simple_login_url(out) == "" and publisher._simple_login_url("https://www.tistory.com/") == ""


def test_password_page_falls_back_to_saved_simple_login_account(cfg, tmp_path):
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright
    cfg.output_dir = tmp_path / "out"
    cfg.kakao_password_login = False
    picker = ('<meta charset="utf-8"><ul><li class="item_account" onclick="location.href=\'https://www.tistory.com/auth/kakao/redirect\'">'
              '<span>bo***@gmail.com</span></li><li><a href="#">새로운 계정으로 로그인</a></li></ul>')

    def serve(route):
        url = route.request.url
        has = "TSSESSION=" in (route.request.headers.get("cookie") or "")
        if "/manage/newpost" in url:
            route.fulfill(status=200, content_type="text/html", body="<title>editor</title>" if has else
                          "<script>location.href='https://accounts.kakao.com/login/?continue=x#login'</script>")
        elif "accounts.kakao.com/login/simple" in url:
            route.fulfill(status=200, content_type="text/html", body=picker)
        elif "accounts.kakao.com" in url:
            route.fulfill(status=200, content_type="text/html",
                          body='<meta charset="utf-8"><input name="loginId"><input type="password">')
        elif "/auth/kakao/redirect" in url:
            route.fulfill(status=200, content_type="text/html", body=(
                "<script>document.cookie='TSSESSION=abc; domain=.tistory.com; path=/; secure';"
                "location.href='https://myblog.tistory.com/manage/newpost/'</script>"))
        else:
            route.fulfill(status=200, body="")

    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context()
        ctx.route(re.compile(r"https://[^/]*(tistory|kakao)\.com/.*"), serve)
        ok = publisher._ensure_logged_in(ctx.new_page(), cfg, timeout=15)
        b.close()
    assert ok


def test_relogin_test_real_restores_tistory_login_on_failure(cfg, monkeypatch, capsys):
    cfg.profile_dir.mkdir(parents=True)
    publisher._state_file(cfg).write_text('[{"name": "TSSESSION"}]', encoding="utf-8")
    calls = []

    def check(c, forget_tistory=False, record=True):
        calls.append((c.profile_dir == cfg.profile_dir, forget_tistory))
        if forget_tistory:
            publisher._state_file(cfg).write_text("[]", encoding="utf-8")   # 시험이 티스토리 쿠키를 지웠다
            publisher.LAST_LOGIN_KAKAO["logged_in"] = False
            return False
        return True

    monkeypatch.setattr(publisher, "check_session", check)
    assert pipeline.relogin_test(cfg, real=True) == 1
    assert calls == [(True, True), (True, False)]
    assert "TSSESSION" in publisher._state_file(cfg).read_text(encoding="utf-8")
    out = capsys.readouterr().out
    assert "되돌렸습니다" in out and "풀려 있음" in out



def test_expired_login_pops_up_the_login_window(cfg, monkeypatch):
    """카카오 로그인이 끊기면 PC 화면에 로그인 창을 띄우고, 거기서 로그인하면 바로 이어서 진행한다."""
    cfg.login_popup, cfg.login_wait_min = True, 45
    opened, told = [], []
    monkeypatch.setattr(publisher, "check_session", lambda c: False)
    monkeypatch.setattr(publisher, "login", lambda c, wait_minutes=5: opened.append(wait_minutes))
    monkeypatch.setattr(pipeline, "_share_login_failure", lambda c: None)
    monkeypatch.setattr(pipeline, "notify", lambda c, text: told.append(text))
    pipeline._ensure_session(cfg)
    assert opened == [45] and "로그인 창을 띄웠습니다" in told[0]


def test_popup_not_used_in_time_stops_without_second_wait(cfg, monkeypatch):
    cfg.login_popup, cfg.login_wait_min = True, 45

    def no_login(c, wait_minutes=5):
        raise publisher.SessionExpired("45분 안에 로그인이 확인되지 않았습니다")
    monkeypatch.setattr(publisher, "check_session", lambda c: False)
    monkeypatch.setattr(publisher, "login", no_login)
    monkeypatch.setattr(pipeline, "_share_login_failure", lambda c: None)
    monkeypatch.setattr(pipeline, "notify", lambda c, text: None)
    monkeypatch.setattr(pipeline, "_sleep", lambda s: (_ for _ in ()).throw(AssertionError("창 없이 다시 기다리면 안 됨")))
    with pytest.raises(publisher.SessionExpired):
        pipeline._ensure_session(cfg)


def test_keepalive_pops_up_login_window_with_short_wait(cfg, monkeypatch):
    cfg.login_popup, cfg.keepalive_popup_min = True, 30
    opened = []
    monkeypatch.setattr(publisher, "check_session", lambda c: False)
    monkeypatch.setattr(publisher, "login", lambda c, wait_minutes=5: opened.append(wait_minutes))
    monkeypatch.setattr(pipeline, "_share_login_failure", lambda c: None)
    monkeypatch.setattr(pipeline, "notify", lambda c, text: None)
    assert pipeline.keepalive(cfg) == 0 and opened == [30]


def test_radar_cools_down_ai_tool_versions_and_ranks_them_lower(tmp_path):
    """AI 코딩 도구 버전 글은 거의 안 읽혀서(11편 2회) 같은 도구는 14일에 한 번만, 점수도 게임·화제보다 낮게."""
    import json as _json

    from tistory_autopost import radar
    hist = [{"date": "2026-11-20", "topic_id": "ai-openai-codex-0-170-0", "source": "autopost"},
            {"date": "2026-10-01", "topic_id": "ai-anthropics-claude-code-2-1-300", "source": "autopost"}]
    cool = radar.ai_tools_on_cooldown(hist, "2026-11-22")
    assert cool == {"ai-openai-codex"}                       # 10/1 클로드 코드는 14일이 지나 다시 후보
    src = tmp_path / "src.json"
    src.write_text(_json.dumps({"github": {"enabled": True, "repos": ["openai/codex", "anthropics/claude-code"]}}),
                   encoding="utf-8")

    def fetch(url, timeout=15):
        repo = url.split("/repos/")[1].split("/releases")[0]
        return _json.dumps([{"tag_name": "0.171.0" if "codex" in repo else "2.1.330",
                             "published_at": "2026-11-21T00:00:00Z", "html_url": "https://x", "body": ""}]).encode()
    ranked = radar.collect(src, set(), fetch=fetch, with_suggestions=0,
                           cooldown=radar.ai_tools_on_cooldown(hist, "2026-11-22"))
    assert [s.title for s in ranked] == ["anthropics/claude-code 2.1.330"]
    assert radar.KIND_WEIGHT["ai_tool"] < radar.KIND_WEIGHT["game"]


def test_published_anyway_checks_rss_until_the_post_shows_up(monkeypatch):
    """2026-12-13·14: 발행 뒤 화면이 30초 안에 넘어가지 않아 '확인 못 함'으로 끝났다 → RSS로 다시 확인."""
    from tistory_autopost import publisher
    seen = iter([None, None, {"url": "https://myblog.tistory.com/9"}])
    monkeypatch.setattr(publisher, "rss_item", lambda c, t: next(seen))

    class Page:
        waits = 0

        def wait_for_timeout(self, ms):
            Page.waits += 1

    assert publisher._published_anyway(Page(), None, {"title": "t"}) is True and Page.waits == 2
    monkeypatch.setattr(publisher, "rss_item", lambda c, t: None)
    assert publisher._published_anyway(Page(), None, {"title": "t"}, tries=2) is False


def test_publish_retries_without_images_when_upload_hangs(monkeypatch, tmp_path):
    """2026-12-16: 발행 창이 '0개의 파일을 업로드 중입니다'·'저장중'에서 멈췄다 → 그림을 빼고 한 번 더."""
    from tistory_autopost import publisher
    calls = []

    def once(cfg, post, out_dir, dry_run, images):
        calls.append(list(images or []))
        if images:
            raise publisher.PublishUncertain("발행 버튼을 누른 뒤 확인하지 못했습니다. 화면: · 0개의 파일을 업로드 중입니다.")
        return "https://myblog.tistory.com/5"

    monkeypatch.setattr(publisher, "_publish_once", once)
    monkeypatch.setattr(publisher, "find_post_url", lambda c, t: None)
    post = {"title": "t"}
    imgs = [("illust_a", tmp_path / "a.png")]
    assert publisher.publish(None, post, tmp_path, images=imgs) == "https://myblog.tistory.com/5"
    assert calls == [imgs, []] and post["_images_dropped"] == 1

    def other(cfg, post, out_dir, dry_run, images):
        raise publisher.PublishUncertain("다른 이유")
    monkeypatch.setattr(publisher, "_publish_once", other)
    import pytest
    with pytest.raises(publisher.PublishUncertain):
        publisher.publish(None, {"title": "t"}, tmp_path, images=imgs)
