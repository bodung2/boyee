"""Playwright로 티스토리 글쓰기 화면을 조작해 글을 발행한다.

티스토리 Open API는 2024년 2월에 종료되어, 네이버와 같이 집 PC에 저장한 로그인 세션(브라우저 프로필)으로
사람처럼 에디터를 조작한다. 본문은 에디터의 HTML 모드에 통째로 넣는다(표·막대그래프 스타일 유지).
화면이 바뀌어 실패하면 `python -m tistory_autopost diagnose`로 화면 구조를 저장해 SELECTORS를 고친다.
"""
from __future__ import annotations

import html
import json
import logging
import os
import re
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import Locator, Page, sync_playwright

from naver_autopost.content import html_to_text
from naver_autopost.publisher import MOD, _launch

from . import style
from .config import TistoryConfig

log = logging.getLogger(__name__)

# 여러 후보를 순서대로 시도한다. 티스토리가 화면을 바꾸면 여기에 새 후보를 추가한다.
SELECTORS = {
    "title": ["#post-title-inp", "textarea[placeholder*='제목']", "input[placeholder*='제목']"],
    "mode_open": ["#editor-mode-layer-btn-open", "button:has-text('기본모드')", "button:has-text('마크다운')"],
    "mode_html": ["#editor-mode-html", "#editor-mode-html-text", "[id*='editor-mode-html']", "text=HTML"],
    "codemirror": [".CodeMirror"],
    "category_open": ["#category-btn", "button:has-text('카테고리')"],
    "category_item": ["#category-list [role='option']", "#category-list .mce-menu-item", "#category-list li",
                      "[class*='category'] [role='option']", "[id*='category'] li", "[class*='category'] li",
                      "[role='listbox'] [role='option']"],
    "tag_input": ["#tagText", "input[placeholder*='태그']"],
    "publish_open": ["#publish-layer-btn", "button:has-text('완료')"],
    "visibility_public": ["#open20", "input[name='basicSet'][value='20']", "label[for='open20']"],
    "publish_confirm": ["#publish-btn", "button:has-text('공개 발행')", "button:has-text('발행')"],
    "attach_open": ["#mceu_0-open", "#mceu_0 button", "button[aria-label*='첨부']", "button:has-text('첨부')",
                    "[id*='attach'] button"],
    "attach_photo": ["#attach-image", "[id*='attach-image']", "[role='menuitem']:has-text('사진')",
                     "li:has-text('사진')", "button:has-text('사진')"],
}


class PublishError(RuntimeError):
    pass


class SessionExpired(PublishError):
    pass


class PublishUncertain(PublishError):
    """발행 버튼을 누른 뒤의 실패. 중복 발행 위험이 있어 재시도하지 않는다."""


def _newpost_url(cfg: TistoryConfig) -> str:
    return f"{cfg.blog_url}/manage/newpost/"


def _on_login_page(url: str) -> bool:
    return "/auth/login" in url or "accounts.kakao.com" in url or "logins.daum.net" in url


# 티스토리 로그인 쿠키(TSSESSION)는 브라우저를 닫으면 사라지는 세션 쿠키라서, 로그인 직후 쿠키를
# 파일로 따로 저장해 두었다가 브라우저를 열 때마다 다시 넣는다. 서버에서 만료됐으면 카카오 자동 로그인
# ('로그인 상태 유지')으로 다시 들어간다.
# - 저장 파일은 '프로필에 없는 쿠키'만 채운다. 카카오는 로그인 유지 쿠키를 쓸 때마다 새 값으로 바꾸는데,
#   예전 파일 값으로 프로필의 새 값을 덮어쓰면 카카오가 옛 값을 거부해 로그인 유지가 풀린다.
# - 로그인된 브라우저를 닫을 때마다(글쓰기·통계 읽기 포함) 쿠키 파일을 새 값으로 바꾼다.
# - 그래도 카카오 로그인 유지 기간이 끝나 비밀번호 화면이 나오면, .env에 KAKAO_LOGIN_ID·KAKAO_LOGIN_PASSWORD가
#   있을 때만 직접 로그인하고, 카카오톡 확인(2단계 인증)을 요구하면 텔레그램으로 알린 뒤 10분까지 기다린다.
KAKAO_LOGIN_BUTTONS = ["a.link_kakao_id", "a:has-text('카카오계정으로 로그인')", "button:has-text('카카오계정으로 로그인')",
                       "a:has-text('카카오 계정으로 로그인')"]


def _state_file(cfg: TistoryConfig) -> Path:
    return cfg.profile_dir / "tistory_cookies.json"


def _open(p, cfg: TistoryConfig, headless: bool):
    ctx = _launch(p, cfg, headless=headless)
    path = _state_file(cfg)
    if path.exists():
        try:
            cookies = json.loads(path.read_text(encoding="utf-8"))
            now = time.time()
            have = {_cookie_key(c) for c in ctx.cookies()}
            # 이미 만료된 쿠키(세션 쿠키는 expires=-1)와 프로필에 이미 있는(더 새) 쿠키는 넣지 않는다.
            ctx.add_cookies([c for c in cookies if _cookie_key(c) not in have
                             and (c.get("expires", -1) in (-1, None) or c["expires"] > now)])
        except Exception as e:  # noqa: BLE001 - 저장 쿠키가 깨져도 프로필 로그인으로 계속한다
            log.warning("저장된 로그인 쿠키를 읽지 못했습니다: %s", e)
    return ctx


def _cookie_key(c: dict) -> tuple:
    return c.get("name"), c.get("domain", "").lstrip("."), c.get("path", "/")


def _close(ctx, cfg: TistoryConfig) -> None:
    """지금 쿠키를 저장한 뒤 브라우저를 닫는다(다음에 열 때 옛 쿠키를 넣지 않게)."""
    try:
        _save_cookies(ctx, cfg)
    except Exception as e:  # noqa: BLE001 - 저장 실패로 발행 결과를 바꾸지 않는다
        log.warning("로그인 쿠키 저장 실패: %s", e)
    ctx.close()


def _save_cookies(ctx, cfg: TistoryConfig) -> None:
    """브라우저의 티스토리·카카오 쿠키를 파일에 저장한다. 로그인에 실패했을 때도 저장한다:
    카카오는 로그인 유지 쿠키를 쓸 때마다 새 값으로 바꾸므로, 실패한 실행이 바꾼 새 값을 버리고
    옛 값을 남기면 다음 실행에서 카카오가 그 옛 값을 거부해 로그인이 영영 풀린다."""
    cookies = [c for c in ctx.cookies() if any(d in c.get("domain", "") for d in ("tistory.com", "kakao.com", "daum.net"))]
    if not cookies:                      # 브라우저가 제대로 열리지 않은 경우: 있던 파일을 지우지 않는다
        return
    path = _state_file(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cookies, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _login_hint(url: str) -> str:
    """카카오 로그인 주소의 login_hint(저장된 계정)를 꺼낸다."""
    import urllib.parse
    return (urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("login_hint") or [""])[0]


# 카카오 '계정 선택'(간편 로그인) 화면의 저장된 계정: 이메일·가린 이메일(ab***@…)·가린 전화번호
_ACCOUNT_TEXT = re.compile(r"[\w.*+-]+@[\w*.-]+|01[0-9][-\s*]*[\d*]{3,4}[-\s*]*[\d*]{4}")
_NOT_ACCOUNT = ("다른", "새로운", "추가", "사용", "관리")
_CLICKABLE = "xpath=ancestor-or-self::*[self::a or self::button or @role='button' or @onclick or self::li][1]"


def _account_candidates(page: Page, cfg: TistoryConfig | None) -> list[Locator]:
    hint = _login_hint(page.url)
    out = [page.get_by_text(t, exact=False) for t in (hint, getattr(cfg, "kakao_login_id", "")) if t]
    out.append(page.get_by_text(_ACCOUNT_TEXT))
    out += [page.locator("button:has-text('계속하기')"), page.locator("a:has-text('계속하기')")]
    return out


def _pick_saved_kakao_account(page: Page, cfg: TistoryConfig | None = None, skip: int = 0) -> bool:
    """카카오 '간편 로그인'(저장된 계정을 한 번 눌러 고르는 화면)이면 그 계정을 누른다.
    계정 글자(이메일 등)를 감싼 누를 수 있는 요소(링크·버튼·목록 칸)를 누르고, 다시 부르면(skip) 다음 후보를 누른다."""
    tried = 0
    for loc in _account_candidates(page, cfg):
        try:
            n = loc.count()
        except Exception:  # noqa: BLE001 - 화면 전환 중
            continue
        for i in range(min(n, 4)):
            item = loc.nth(i)
            try:
                if not item.is_visible() or any(w in (item.inner_text(timeout=1000) or "") for w in _NOT_ACCOUNT):
                    continue
                if tried < skip:
                    tried += 1
                    continue
                target = item.locator(_CLICKABLE)
                (target.first if target.count() else item).click(timeout=4000)
                log.info("카카오 간편 로그인: 저장된 계정 선택")
                return True
            except Exception:  # noqa: BLE001 - 화면 전환 중
                continue
    return False


def _mask(text: str) -> str:
    return re.sub(r"\d", "9", _ACCOUNT_TEXT.sub("<계정>", str(text or "")))


def _dump_login(page: Page, out_dir: Path, info: dict | None = None) -> None:
    """로그인 실패 화면의 누를 수 있는 요소 목록(계정·숫자는 가림) → login_failed.json. 화면이 바뀌면 이걸 보고 고친다."""
    try:
        items = page.evaluate(
            """() => [...document.querySelectorAll('a, button, [role=button], li, input, label')]
                .filter(e => e.offsetParent !== null).slice(0, 80)
                .map(e => ({tag: e.tagName, id: e.id, cls: String(e.className).slice(0, 60),
                            role: e.getAttribute('role'), type: e.getAttribute('type'),
                            text: (e.innerText || e.value || '').trim().slice(0, 40)}))""")
        data = {**(info or {}), "url": page.url.split("?")[0], "title": page.title(),
                "items": [{**i, "text": _mask(i.get("text", ""))} for i in items]}
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "login_failed.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        log.warning("로그인 화면 저장 실패: %s", e)


APPROVAL_WAIT_SEC = 600
KAKAO_ID_INPUTS = ["input[name='loginId']", "input[name='email']", "input[type='email']",
                   "input[autocomplete='username']"]
KAKAO_STAY = ["input[name='saveSignedIn']", "input[name='staySignedIn']", "label:has-text('로그인 상태 유지')",
              "label:has-text('간편로그인 정보 저장')"]
KAKAO_SUBMIT = ["button[type='submit']", "button:has-text('로그인')"]


def _tell(cfg: TistoryConfig, text: str) -> None:
    from naver_autopost.notify import send_text
    send_text(getattr(cfg, "telegram_bot_token", ""), getattr(cfg, "telegram_chat_id", ""), text)


def _first_visible(page: Page, selectors: list[str]) -> Locator | None:
    for sel in selectors:
        loc = page.locator(sel)
        try:
            if loc.count() and loc.first.is_visible():
                return loc.first
        except Exception:  # noqa: BLE001
            continue
    return None


def _kakao_password_login(page: Page, cfg: TistoryConfig) -> bool:
    """카카오 비밀번호 화면에서 .env의 계정으로 로그인한다('로그인 상태 유지' 체크). 값이 없으면 하지 않는다."""
    login_id, password = getattr(cfg, "kakao_login_id", ""), getattr(cfg, "kakao_login_password", "")
    if not password or not getattr(cfg, "kakao_password_login", False):
        return False
    box = _first_visible(page, KAKAO_ID_INPUTS)
    if box is not None and not (box.input_value() or "").strip():
        if not login_id:
            log.warning("카카오 아이디 칸이 비어 있는데 KAKAO_LOGIN_ID가 없습니다")
            return False
        box.press_sequentially(login_id, delay=60)
    pw = _first_visible(page, ["input[type='password']"])
    if pw is None:
        return False
    pw.press_sequentially(password, delay=60)
    stay = _first_visible(page, KAKAO_STAY)
    try:
        if stay is not None and not (stay.get_attribute("type") == "checkbox" and stay.is_checked()):
            stay.click()
    except Exception:  # noqa: BLE001 - 체크박스 모양이 달라도 로그인은 시도한다
        pass
    submit = _first_visible(page, KAKAO_SUBMIT)
    if submit is None:
        pw.press("Enter")
    else:
        submit.click()
    log.info("카카오 비밀번호 로그인 시도(.env의 KAKAO_LOGIN_ID)")
    return True


PASSWORD_SETTLE_SEC = 45
WRONG_PASSWORD_WORDS = ("일치하지 않", "잘못 입력", "다시 확인해", "올바르지 않", "비밀번호를 확인")


def _kakao_wrong_password(page: Page) -> bool:
    text = _body_text(page)
    return any(w in text for w in WRONG_PASSWORD_WORDS)


def _kakao_needs_approval(page: Page) -> bool:
    """카카오톡으로 로그인 확인을 보냈다는 화면(2단계 인증)인가."""
    try:
        text = page.inner_text("body", timeout=2000)
    except Exception:  # noqa: BLE001
        return False
    return "카카오톡" in text and any(w in text for w in ("확인 요청", "인증 요청", "로그인 요청", "알림을 보냈"))


# 마지막 로그인 확인 결과(실패하면 어떤 화면에서 막혔는지). 실패 알림·퀘스트 보드에 그대로 나간다.
LAST_LOGIN: dict = {}
CAPTCHA_WORDS = ("자동입력 방지", "자동 입력 방지", "보안문자", "보안 문자", "보안 인증", "보안인증", "captcha",
                 "로봇이 아닙니다", "그림을 선택", "퍼즐")


def _body_text(page: Page) -> str:
    try:
        return page.inner_text("body", timeout=2000) or ""
    except Exception:  # noqa: BLE001
        return ""


def login_problem(state: str, cfg: TistoryConfig, url: str = "", typed: bool = False) -> str:
    """막힌 화면 → 사람이 읽는 원인과 할 일."""
    fix = ("PC에서 `.venv\\Scripts\\python.exe -m tistory_autopost login`으로 다시 로그인하세요"
           "('로그인 상태 유지'·'간편로그인 정보 저장' 체크).")
    if state == "kakao_wrong_password":
        return ("카카오가 .env의 KAKAO_LOGIN_ID·KAKAO_LOGIN_PASSWORD가 맞지 않다고 합니다. 두 값(아이디는 카카오 계정 이메일 또는 "
                "전화번호)을 확인해 고친 뒤 `relogin-test`로 다시 시험하세요.")
    if state == "kakao_password":
        if typed:
            return ("카카오 비밀번호 화면에서 .env의 계정으로 자동 입력했지만 넘어가지 않았습니다(카카오가 캡차·추가 확인을 띄움). "
                    + fix)
        return ("티스토리 로그인이 끝났고, 카카오가 비밀번호를 다시 묻습니다(이 자동화 브라우저에서는 카카오가 로그인을 "
                "오래 유지해 주지 않습니다 — 11/7 relogin-test --real로 확인). " + fix
                + " 다시 로그인하면 티스토리 로그인이 끝날 때까지 하루 3번 점검이 계속 새로 고칩니다.")
    if state == "kakao_approval":
        return f"카카오가 카카오톡 로그인 확인을 요청했는데 {APPROVAL_WAIT_SEC // 60}분 안에 '확인'이 눌리지 않았습니다. " + fix
    if state == "captcha":
        return "카카오가 보안문자(자동입력 방지)를 띄웠습니다. 자동으로 풀 수 없습니다. " + fix
    if state == "kakao_select":
        return "카카오 계정 선택 화면에서 저장된 계정을 눌러도 넘어가지 않았습니다. " + fix
    if state == "tistory_login":
        return "티스토리 로그인 화면의 '카카오계정으로 로그인' 버튼을 찾지 못했거나 눌러도 넘어가지 않았습니다. " + fix
    if state == "no_blog":
        return (f"로그인은 됐는데 글쓰기 화면이 열리지 않습니다({url}). .env의 TISTORY_BLOG가 "
                "이 카카오 계정의 블로그인지 확인하세요.")
    return f"로그인 화면에서 넘어가지 못했습니다(마지막 주소 {url or '알 수 없음'}). " + fix


def _login_state(page: Page) -> str:
    url = page.url
    if "/manage" in url and not _on_login_page(url):
        return "ok"
    text = _body_text(page)
    if any(w.lower() in text.lower() for w in CAPTCHA_WORDS):
        return "captcha"
    if "accounts.kakao.com" in url or "logins.daum.net" in url:
        if _kakao_needs_approval(page):
            return "kakao_approval"
        pw = page.locator("input[type='password']")
        try:
            if pw.count() and pw.first.is_visible():
                return "kakao_password"
        except Exception:  # noqa: BLE001
            pass
        return "kakao_select"
    if "/auth/login" in url:
        return "tistory_login"
    if "tistory.com" in url:
        return "no_blog"
    return "unknown"


def _sso_url(url: str) -> str:
    """카카오 로그인 화면 주소의 continue(카카오 인증 요청)에서 prompt=select_account만 뺀 주소. 해당 없으면 빈 문자열."""
    import urllib.parse
    inner = (urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("continue") or [""])[0]
    parts = urllib.parse.urlparse(inner)
    if parts.hostname != "kauth.kakao.com" or not parts.path.startswith("/oauth/authorize"):
        return ""
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    if not any(k == "prompt" for k, _ in query):
        return ""
    kept = [(k, v) for k, v in query if k != "prompt"]
    return urllib.parse.urlunparse(parts._replace(query=urllib.parse.urlencode(kept)))


def _simple_login_url(url: str) -> str:
    """카카오 아이디·비밀번호 화면(/login/…#login) → 같은 요청의 간편로그인 화면(/login/simple/…#simpleLogin)."""
    import urllib.parse
    parts = urllib.parse.urlparse(url)
    if parts.hostname != "accounts.kakao.com" or not parts.path.startswith("/login") or "/simple" in parts.path:
        return ""
    return urllib.parse.urlunparse(parts._replace(path="/login/simple/", fragment="simpleLogin"))


def _ensure_logged_in(page: Page, cfg: TistoryConfig, timeout: float = 45) -> bool:
    """글쓰기 화면을 연다. 로그인 화면으로 가면 카카오 자동 로그인 버튼을 누르고,
    카카오 간편 로그인 화면이면 저장된 계정을 골라 기다린다. 실패하면 화면을 login_failed.png로 남긴다."""
    page.goto(_newpost_url(cfg), wait_until="domcontentloaded")
    deadline = time.time() + timeout
    clicked = picked = 0
    typed = told = wrong = False
    sso_tries = simple_tries = 0
    typed_at = 0.0
    while time.time() < deadline:
        page.wait_for_timeout(1500)
        url = page.url
        if "/manage" in url and not _on_login_page(url):
            LAST_LOGIN.clear()
            LAST_LOGIN.update(ok=True)
            return True
        if "/auth/login" in url and clicked < 2:
            for sel in KAKAO_LOGIN_BUTTONS:
                btn = page.locator(sel)
                try:
                    if btn.count() and btn.first.is_visible():
                        log.info("카카오 자동 로그인 시도")
                        btn.first.click()
                        clicked += 1
                        break
                except Exception:  # noqa: BLE001 - 화면 전환 중
                    pass
        elif "accounts.kakao.com" in url:
            # 티스토리는 카카오에 '매번 계정을 다시 고르라'(prompt=select_account)고 요청해서, 카카오 로그인이 살아 있어도
            # 비밀번호 화면이 나온다. 그 옵션만 뺀 같은 요청을 한 번 보내면 살아 있는 카카오 로그인으로 바로 넘어간다.
            sso = _sso_url(url) if sso_tries < 2 else ""
            if sso:
                sso_tries += 1
                log.info("카카오 로그인 유지로 다시 들어가기(계정 다시 고르기 생략)")
                try:
                    page.goto(sso, wait_until="domcontentloaded")
                except Exception as e:  # noqa: BLE001 - 넘어가는 중에 끊겨도 다음 확인에서 본다
                    log.info("카카오 로그인 유지 요청 중 화면 전환: %s", e)
                continue
            # 간편로그인('간편로그인 정보 저장')으로 저장된 계정은 /login/simple/ 화면에 나온다. 비밀번호 화면이면 한 번 가 본다.
            simple = _simple_login_url(url) if simple_tries < 1 else ""
            if simple:
                simple_tries += 1
                log.info("카카오 간편로그인 화면으로 가서 저장된 계정을 찾습니다")
                try:
                    page.goto(simple, wait_until="domcontentloaded")
                except Exception as e:  # noqa: BLE001
                    log.info("간편로그인 화면 전환: %s", e)
                page.wait_for_timeout(1500)
                continue
            password = page.locator("input[type='password']")
            on_password = password.count() and password.first.is_visible()
            # 계정 선택 화면: 눌러도 넘어가지 않으면 다음 후보를 누른다(최대 3번)
            if not on_password and picked < 3 and _pick_saved_kakao_account(page, cfg, skip=picked):
                picked += 1
                page.wait_for_timeout(2500)
                continue
            password = page.locator("input[type='password']")
            if typed and _kakao_needs_approval(page):
                if not told:
                    told = True
                    deadline = max(deadline, time.time() + APPROVAL_WAIT_SEC)
                    _tell(cfg, "[티스토리] 카카오가 로그인 확인을 요청했습니다. 휴대폰 카카오톡 알림에서 "
                               f"'확인'을 눌러 주세요({APPROVAL_WAIT_SEC // 60}분 기다립니다).")
                continue
            if password.count() and password.first.is_visible():
                if not typed and _kakao_password_login(page, cfg):
                    typed, typed_at = True, time.time()
                    deadline = max(deadline, time.time() + 90)
                    continue
                if typed:
                    # 로그인 버튼을 누른 뒤 카카오가 넘어가기까지 몇 초~수십 초 걸린다. 그동안은 비밀번호 칸이 그대로 보인다.
                    if time.time() - typed_at < PASSWORD_SETTLE_SEC:
                        continue
                    wrong = _kakao_wrong_password(page)
                log.warning("카카오 비밀번호 입력 화면입니다(카카오 로그인 유지 기간이 끝남)")
                break
    state = _login_state(page)
    if state == "ok":
        return True
    LAST_LOGIN.update(ok=False, state=state, url=page.url.split("?")[0], when=time.strftime("%Y-%m-%d %H:%M"),
                      reason=login_problem("kakao_wrong_password" if wrong else state, cfg, page.url.split("?")[0], typed))
    if wrong:
        LAST_LOGIN["state"] = "kakao_wrong_password"
    log.warning("로그인 실패[%s]: %s", state, LAST_LOGIN["reason"])
    _shot(page, cfg.output_dir, "login_failed")
    _dump_login(page, cfg.output_dir, LAST_LOGIN)
    return False


_STAY_BOXES = """() => {
    const want = /로그인 상태 유지|간편로그인 정보 저장|간편 로그인 정보 저장/;
    let n = 0;
    for (const box of document.querySelectorAll('input[type=checkbox]')) {
        const label = box.closest('label') || (box.id && document.querySelector(`label[for="${box.id}"]`));
        const text = (label ? label.innerText : '') + ' ' + (box.name || '');
        if ((want.test(text) || /saveSignedIn|staySignedIn/.test(box.name || '')) && !box.checked) {
            (label || box).click(); n++;
        }
    }
    return n; }"""


def check_stay_boxes(page: Page) -> int:
    """카카오 로그인 화면의 '로그인 상태 유지'·'간편로그인 정보 저장' 칸을 체크해 둔다(사람이 로그인할 때 빠뜨리지 않게)."""
    if "kakao.com" not in page.url:
        return 0
    try:
        n = page.evaluate(_STAY_BOXES)
        if n:
            log.info("카카오 로그인 화면: 로그인 유지 칸 %d개를 체크했습니다", n)
        return n
    except Exception:  # noqa: BLE001 - 화면 전환 중
        return 0


def login(cfg: TistoryConfig, wait_minutes: int = 5) -> None:
    """최초 1회: 열린 창에서 카카오 계정으로 직접 로그인하면 세션을 저장한다."""
    with sync_playwright() as p:
        ctx = _open(p, cfg, headless=False)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.on("dialog", lambda d: d.dismiss())
            page.goto("https://www.tistory.com/auth/login")
            print("열린 브라우저에서 티스토리(카카오 계정)에 로그인하세요. '로그인 상태 유지'와 '간편로그인 정보 저장'을 "
                  "꼭 체크하세요(보이면 프로그램이 미리 체크해 둡니다). 캡차가 나오면 직접 풀어 주세요.")
            deadline = time.time() + wait_minutes * 60
            ok = False
            while time.time() < deadline:
                page.wait_for_timeout(3000)
                check_stay_boxes(page)
                if any(c["name"] == "TSSESSION" for c in ctx.cookies("https://www.tistory.com")):
                    ok = True
                    break
            if not ok:
                raise SessionExpired(f"{wait_minutes}분 안에 로그인이 확인되지 않았습니다")
            # 블로그 글쓰기 화면까지 열어 두 도메인의 로그인 쿠키를 모두 만든 뒤 저장한다.
            if not _ensure_logged_in(page, cfg, timeout=60):
                raise SessionExpired(f"로그인은 됐지만 {_newpost_url(cfg)} 글쓰기 화면이 열리지 않습니다. "
                                     ".env의 TISTORY_BLOG가 이 계정의 블로그 주소인지 확인하세요.")
            page.wait_for_timeout(3000)
            _save_cookies(ctx, cfg)
            from . import login_log
            login_log.record(cfg, "manual_login")
        finally:
            ctx.close()
    if not check_session(cfg):
        raise SessionExpired("창을 다시 열자 로그인이 풀렸습니다. 다시 `login`을 실행하고 "
                             "카카오 로그인 화면에서 '로그인 상태 유지'를 체크하세요.")
    print("로그인 확인. 창을 다시 열어도 로그인이 유지됩니다.")


LAST_COOKIES: list[str] = []
LAST_LOGIN_KAKAO: dict = {}
KAKAO_ACCOUNT_PAGE = "https://accounts.kakao.com/weblogin/account/info"


def kakao_logged_in(page: Page) -> bool | None:
    """카카오 계정 페이지가 로그인 화면으로 넘어가지 않으면 카카오 자체 로그인은 살아 있다. 알 수 없으면 None."""
    try:
        page.goto(KAKAO_ACCOUNT_PAGE, wait_until="domcontentloaded")
        page.wait_for_timeout(2500)
        return "/login" not in page.url
    except Exception as e:  # noqa: BLE001
        log.info("카카오 계정 페이지 확인 실패: %s", e)
        return None
# 카카오 로그인 유지 쿠키(이름 앞부분). _karmt: '로그인 상태 유지' 토큰, _kawlt: 로그인 토큰
KAKAO_STAY_COOKIES = ("_karmt", "_kawlt", "_kahai", "_kau")


def kakao_cookie_report(cookies: list[dict]) -> list[str]:
    """카카오 쿠키의 이름·만료일만(값은 빼고) → 로그인 유지가 저장돼 있는지 보는 진단용."""
    out = []
    now = time.time()
    for c in cookies:
        if "kakao.com" not in c.get("domain", ""):
            continue
        exp = c.get("expires", -1)
        when = "브라우저 닫으면 사라짐" if exp in (-1, None) else (
            "이미 만료" if exp < now else time.strftime("%Y-%m-%d까지", time.localtime(exp)))
        mark = "★" if c["name"].startswith(KAKAO_STAY_COOKIES) else " "
        out.append(f"{mark} {c['name']} ({c.get('domain', '')}) {when}")
    return sorted(out)


def check_session(cfg: TistoryConfig, forget_tistory: bool = False, record: bool = True) -> bool:
    """저장된 로그인으로 글쓰기 화면이 열리는지 확인한다(10~90초). 실패 이유는 LAST_LOGIN['reason'].
    forget_tistory: 티스토리 로그인 쿠키를 지우고 시작한다(티스토리 세션이 끝났을 때 카카오로 다시 들어가는지 시험)."""
    LAST_LOGIN.clear()
    with sync_playwright() as p:
        ctx = _open(p, cfg, headless=cfg.headless)
        if forget_tistory:
            LAST_COOKIES[:] = kakao_cookie_report(ctx.cookies())
            ctx.clear_cookies(domain=re.compile(r"(^|\.)tistory\.com$"))
            probe = ctx.pages[0] if ctx.pages else ctx.new_page()
            LAST_LOGIN_KAKAO["logged_in"] = kakao_logged_in(probe)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.on("dialog", lambda d: d.dismiss())
            ok = _ensure_logged_in(page, cfg, timeout=90)
            if not ok:
                log.warning("로그인 확인 실패. 마지막 화면: %s", page.url)
            if record:
                from . import login_log
                login_log.record(cfg, "ok" if ok else "fail", "" if ok else LAST_LOGIN.get("state", ""))
            return ok
        finally:
            _close(ctx, cfg)                     # 성공·실패 모두 새 쿠키를 저장한다


def _find(page: Page, key: str, timeout: float = 10_000) -> Locator:
    deadline = time.time() + timeout / 1000
    while True:
        for sel in SELECTORS[key]:
            loc = page.locator(sel)
            try:
                if loc.count() and loc.first.is_visible():
                    return loc.first
            except Exception:  # noqa: BLE001 - 화면 전환 중이면 다시 찾는다
                pass
        if time.time() > deadline:
            raise PublishError(f"화면에서 '{key}'를 찾지 못했습니다(후보: {SELECTORS[key]})")
        page.wait_for_timeout(300)


def _maybe(page: Page, key: str, timeout: float = 3_000) -> Locator | None:
    try:
        return _find(page, key, timeout)
    except PublishError:
        return None


def _on_dialog(dialog) -> None:
    """'작성 중인 글을 이어서 쓸까요?'는 거절(새로 쓴다), HTML 모드 전환 확인 등은 수락한다."""
    message = dialog.message or ""
    log.info("대화상자: %s", message[:80])
    if "이어서" in message or "저장된 글" in message or "임시저장" in message:
        dialog.dismiss()
    else:
        dialog.accept()


# 글쓰기 화면에는 숨겨진 HTML 편집기(.CodeMirror)가 처음부터 있을 수 있다. 반드시 '보이는' 편집기만 쓴다.
_VISIBLE_CM = """() => [...document.querySelectorAll('.CodeMirror')]
    .find(e => e.CodeMirror && e.offsetParent !== null && e.getBoundingClientRect().height > 0) || null"""

_BODY_LENGTH = """() => {
    const cm = (%s)();
    if (cm) return {mode: 'html', length: cm.CodeMirror.getValue().length};
    const ed = window.tinymce && window.tinymce.activeEditor;
    if (ed) return {mode: 'basic', length: ed.getContent().length};
    return {mode: 'none', length: 0};
}""" % _VISIBLE_CM


def _visible_cm(page: Page) -> bool:
    return bool(page.evaluate(f"() => !!({_VISIBLE_CM})()"))


def _switch_to_html(page: Page) -> None:
    if _visible_cm(page):
        return
    _find(page, "mode_open").click()
    page.wait_for_timeout(500)
    _find(page, "mode_html").click()
    page.wait_for_timeout(800)
    # 브라우저 확인창이 아니라 화면 속 확인 창으로 묻는 경우
    confirm = page.locator("button:visible", has_text=re.compile(r"^\s*확인\s*$"))
    if confirm.count():
        confirm.first.click()
    deadline = time.time() + 10
    while not _visible_cm(page):
        if time.time() > deadline:
            raise PublishError("HTML 모드로 바꾸지 못했습니다(보이는 HTML 편집기가 없음)")
        page.wait_for_timeout(300)
    log.info("HTML 모드로 전환")


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _cm_value(page: Page) -> str:
    return page.evaluate(f"() => {{ const e = ({_VISIBLE_CM})(); return e ? e.CodeMirror.getValue() : ''; }}")


_INDENT_OPTIONS = """([findCm, on]) => {
    const e = (eval(findCm))(); if (!e || !e.CodeMirror.setOption) return null;
    const cm = e.CodeMirror;
    if (on === null) {   // 끄기: 원래 값을 돌려준다
        const saved = {smartIndent: cm.getOption('smartIndent'), electricChars: cm.getOption('electricChars'),
                       autoCloseTags: cm.getOption('autoCloseTags')};
        cm.setOption('smartIndent', false); cm.setOption('electricChars', false); cm.setOption('autoCloseTags', false);
        return saved;
    }
    for (const [k, v] of Object.entries(on)) cm.setOption(k, v);
    return on;
}"""


def _set_body(page: Page, body_html: str) -> None:
    """보이는 HTML 편집기에 사람이 입력하듯 넣는다(편집기 값을 코드로 바꾸면 티스토리가 저장하지 않는다).
    코드 블록(<pre>)의 들여쓰기가 바뀌지 않게, 입력하는 동안 편집기의 자동 들여쓰기·태그 자동 닫기를 끈다."""
    cm = page.locator(".CodeMirror:visible").first
    cm.click()
    saved = page.evaluate(_INDENT_OPTIONS, [_VISIBLE_CM, None])
    try:
        page.keyboard.press(f"{MOD}+A")
        page.keyboard.press("Delete")
        page.keyboard.insert_text(body_html)
        page.wait_for_timeout(800)
        value = _cm_value(page)
        exact = "<pre" in body_html.lower()        # 코드 블록은 공백 하나도 바뀌면 안 된다
        if (value != body_html) if exact else (_squash(value) != _squash(body_html)):
            # 자동 들여쓰기 등으로 내용이 바뀌었으면 값을 바로잡는다(입력 이벤트는 이미 났다).
            log.warning("입력 결과가 원문과 달라 편집기 값을 바로잡습니다(%d자 → %d자)", len(value), len(body_html))
            page.evaluate(
                """([html, findCm]) => { const e = (eval(findCm))(); e.CodeMirror.setValue(html); }""",
                [body_html, _VISIBLE_CM],
            )
            page.keyboard.press(f"{MOD}+End")
            page.keyboard.insert_text(" ")
            page.keyboard.press("Backspace")
    finally:
        if saved:
            page.evaluate(_INDENT_OPTIONS, [_VISIBLE_CM, saved])
    log.info("본문 입력(HTML %d자)", len(_cm_value(page)))


_EDITOR_STATE = """() => {
    const cms = [...document.querySelectorAll('.CodeMirror')].map(e => ({
        visible: e.offsetParent !== null, length: e.CodeMirror ? e.CodeMirror.getValue().length : -1}));
    const ed = window.tinymce && window.tinymce.activeEditor;
    return {url: location.href, codemirrors: cms,
        tinymce: ed ? {id: ed.id, length: ed.getContent().length} : null,
        iframes: [...document.querySelectorAll('iframe')].map(f => f.id || f.name || f.src).slice(0, 10),
        textareas: [...document.querySelectorAll('textarea')].map(t => ({id: t.id, name: t.name, length: t.value.length}))};
}"""


def editor_state(page: Page, out_dir: Path | None = None) -> dict:
    """발행 직전 편집기 상태(문제가 생기면 editor_state.json으로 원인을 본다)."""
    try:
        state = page.evaluate(_EDITOR_STATE)
    except Exception as e:  # noqa: BLE001
        state = {"error": str(e)}
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "editor_state.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return state


def body_length(page: Page) -> dict:
    """지금 화면 편집기에 들어 있는 본문 길이(발행 전 확인용)."""
    return page.evaluate(_BODY_LENGTH)


def _category_label(text: str) -> str:
    """'- 숫자로 보는 한국 (3)' → '숫자로 보는 한국'(하위 카테고리 표시·글 수 제거)."""
    text = re.sub(r"\s+", " ", text or "").strip()
    text = re.sub(r"^[-·ㄴ└\s]+", "", text)
    return re.sub(r"\s*\(\d+\)$", "", text).strip()


_CATEGORY_DEBUG = """(want) => [...document.querySelectorAll('body *')]
    .filter(e => e.children.length <= 3 && (e.innerText || '').trim().replace(/\\s+/g, ' ').includes(want))
    .slice(0, 15).map(e => ({tag: e.tagName, id: e.id, cls: String(e.className).slice(0, 80), role: e.getAttribute('role'),
        visible: e.offsetParent !== null, html: e.outerHTML.slice(0, 400)}))"""


def _pick_category(page: Page, want: str, seen: list[str]) -> bool:
    """열린 화면에서 카테고리 항목을 찾아 누른다. 화면 구조가 달라도 되도록 세 가지 방법을 차례로 쓴다."""
    # 1) 일반 <select> 목록
    selects = page.locator("select")
    for i in range(selects.count()):
        sel = selects.nth(i)
        try:
            if not sel.is_visible():
                continue
            for label in sel.locator("option").all_inner_texts():
                if _category_label(label) == want:
                    sel.select_option(label=label)
                    return True
        except Exception:  # noqa: BLE001
            continue
    # 2) 알려진 목록 구조
    for css in SELECTORS["category_item"]:
        items = page.locator(css)
        for i in range(min(items.count(), 200)):
            item = items.nth(i)
            try:
                if not item.is_visible():
                    continue
                label = _category_label(item.inner_text())
            except Exception:  # noqa: BLE001
                continue
            if label and label not in seen:
                seen.append(label)
            if label == want:
                item.click()
                return True
    # 3) 구조와 상관없이 화면에 보이는 글자로(가장 안쪽 요소를 누른다)
    pattern = re.compile(r"^[-·ㄴ└\s]*" + re.escape(want) + r"(\s*\(\d+\))?\s*$")
    matches = page.get_by_text(pattern)
    for i in reversed(range(min(matches.count(), 20))):
        m = matches.nth(i)
        try:
            if m.is_visible() and m.evaluate("e => !e.closest('#category-btn') && e.tagName !== 'BUTTON'"):
                m.click()
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _select_category(page: Page, name: str, post: dict | None = None, out_dir: Path | None = None) -> bool:
    """카테고리를 고른다. 못 찾으면 화면에 보인 카테고리 이름을 post['_category_seen']에 남기고,
    그 이름이 들어 있는 화면 요소를 category_debug.json에 저장한다(화면 구조 확인용)."""
    if not name:
        return True
    want = _category_label(name)
    opener = _maybe(page, "category_open")
    if opener:
        opener.click()
    seen: list[str] = []
    deadline = time.time() + 5
    while time.time() < deadline:           # 목록이 늦게 뜨는 경우를 기다린다
        page.wait_for_timeout(400)
        if _pick_category(page, want, seen):
            page.wait_for_timeout(500)
            shown = ""
            try:
                shown = _category_label(opener.inner_text()) if opener and opener.is_visible() else ""
            except Exception:  # noqa: BLE001
                pass
            log.info("카테고리 선택: %s%s", name, f" (버튼 표시: {shown})" if shown else "")
            return True
    if out_dir is not None:
        _shot(page, out_dir, "category_not_found")
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "category_debug.json").write_text(
                json.dumps(page.evaluate(_CATEGORY_DEBUG, want), ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:  # noqa: BLE001
            log.warning("카테고리 화면 구조 저장 실패: %s", e)
    page.keyboard.press("Escape")
    log.warning("카테고리 '%s'를 찾지 못했습니다. 화면에 보인 카테고리: %s",
                name, ", ".join(seen[:30]) or "(목록을 읽지 못함)")
    if post is not None:
        post["_category_seen"] = seen[:30]
    return False


def _add_tags(page: Page, tags: list[str]) -> None:
    box = _maybe(page, "tag_input")
    if not box:
        log.warning("태그 입력칸을 찾지 못해 태그 없이 올립니다")
        return
    for tag in tags:
        box.click()
        box.fill(tag)
        box.press("Enter")
        page.wait_for_timeout(150)


def _shot(page: Page, out_dir: Path, name: str) -> None:
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(out_dir / f"{name}.png"), full_page=True)
    except Exception as e:  # noqa: BLE001
        log.warning("스크린샷 실패: %s", e)


def _norm_title(text: str) -> str:
    return re.sub(r"\s+", "", html.unescape(text or ""))


def rss_item(cfg: TistoryConfig, title: str) -> dict | None:
    """블로그 RSS에서 같은 제목의 글을 찾는다. {"url", "text_length"}(발행 확인·중복 발행 방지)."""
    try:
        req = urllib.request.Request(f"{cfg.blog_url}/rss", headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            xml = resp.read().decode("utf-8", errors="replace")
    except Exception as e:  # noqa: BLE001
        log.warning("RSS를 읽지 못했습니다: %s", e)
        return None
    want = _norm_title(title)
    for item in re.findall(r"<item>(.*?)</item>", xml, flags=re.S):
        t = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", item, flags=re.S)
        link = re.search(r"<link>(.*?)</link>", item, flags=re.S)
        if t and link and _norm_title(t.group(1)) == want:
            desc = re.search(r"<description>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</description>", item, flags=re.S)
            text = re.sub(r"<[^>]+>", "", html.unescape(desc.group(1))) if desc else ""
            return {"url": link.group(1).strip(), "text_length": len(text.strip()) if desc else None}
    return None


def find_post_url(cfg: TistoryConfig, title: str) -> str | None:
    item = rss_item(cfg, title)
    return item["url"] if item else None


IMAGE_CODE = re.compile(r"\[##_Image(?:Grid)?\|.*?_##\]", re.S)
_IMG_COUNT = """() => { const ed = window.tinymce && window.tinymce.activeEditor;
    return ed ? (ed.getContent().match(/<img\\b|\\[##_Image/g) || []).length : -1; }"""


def _choose_file(page: Page, path: Path) -> None:
    """첨부 > 사진으로 파일 고르는 창을 열어 그림을 넣는다. 창이 안 뜨면 화면의 파일 입력칸에 바로 넣는다."""
    try:
        with page.expect_file_chooser(timeout=8_000) as chooser:
            _find(page, "attach_open", timeout=5_000).click()
            page.wait_for_timeout(500)
            item = _maybe(page, "attach_photo", timeout=3_000)
            if item:
                item.click()
        chooser.value.set_files(str(path))
        return
    except Exception as e:  # noqa: BLE001 - 아래 방법으로 다시 시도
        log.info("파일 선택 창을 열지 못해 입력칸에 바로 넣습니다: %s", e)
        page.keyboard.press("Escape")
    inputs = page.locator("input[type='file']")
    if not inputs.count():
        raise PublishError("그림을 올릴 파일 입력칸을 찾지 못했습니다")
    target = next((inputs.nth(i) for i in range(inputs.count())
                   if "image" in (inputs.nth(i).get_attribute("accept") or "")), inputs.first)
    target.set_input_files(str(path))


def _upload_images(page: Page, images: list[tuple[str, Path]], out_dir: Path) -> dict[str, str]:
    """기본 모드에서 그림을 차례로 올리고 HTML 모드로 바꿔, 티스토리가 만든 이미지 코드([##_Image|..._##])를
    올린 순서대로 그림 이름에 짝지어 돌려준다. 실패한 그림은 빼고 계속한다."""
    if not images:
        return {}
    uploaded: list[str] = []
    for name, path in images:
        before = page.evaluate(_IMG_COUNT)
        try:
            _choose_file(page, path)
        except Exception as e:  # noqa: BLE001
            log.warning("그림 %s 올리기 실패: %s", name, e)
            continue
        deadline = time.time() + 60
        while time.time() < deadline:
            page.wait_for_timeout(1000)
            now = page.evaluate(_IMG_COUNT)
            if now == -1 or now > before:
                break
        if now == -1:
            page.wait_for_timeout(6000)       # 편집기 내용을 읽을 수 없으면 넉넉히 기다린다
        uploaded.append(name)
        log.info("그림 올림: %s", name)
    _shot(page, out_dir, "images_uploaded")
    _switch_to_html(page)
    codes = IMAGE_CODE.findall(_cm_value(page))
    if not codes:
        codes = re.findall(r"<figure\b.*?</figure>|<img\b[^>]*>", _cm_value(page), flags=re.S | re.I)
    if len(codes) != len(uploaded):
        log.warning("올린 그림 %d장, 편집기에서 찾은 이미지 코드 %d개", len(uploaded), len(codes))
    return dict(zip(uploaded, codes))


def _host(path: Path, name: str) -> str:
    """그림을 구글 드라이브(구글 블로거와 같은 계정·폴더)에 올리고 바로 보이는 주소를 돌려준다."""
    from blogger_autopost import hosting
    from blogger_autopost.config import BloggerConfig
    return hosting.upload(BloggerConfig.load(), path, name)


def _host_images(images: list[tuple[str, Path]], post: dict, out_dir: Path) -> dict[str, str]:
    """그림을 편집기에 첨부하지 않고 드라이브 주소의 <img>로 만든다.
    (기본 모드에서 첨부한 뒤 HTML 모드로 바꿔 본문을 넣으면 티스토리가 그림만 저장하고 글은 버린다)"""
    alts = {i.get("name", ""): i.get("alt") or i.get("caption") or post.get("title", "")
            for i in post.get("illustrations") or []}
    codes: dict[str, str] = {}
    for name, path in images:
        try:
            url = _host(path, f"tistory-{out_dir.name}-{name}.jpg")
        except Exception as e:  # noqa: BLE001 - 그림 하나 때문에 글을 버리지 않는다
            log.warning("그림 %s 올리기 실패(빼고 발행): %s", name, e)
            continue
        codes[name] = (f'<p style="text-align:center"><img src="{html.escape(url)}" '
                       f'alt="{html.escape(alts.get(name, ""))}" style="max-width:100%;height:auto"></p>')
        log.info("그림 올림(드라이브): %s", name)
    return codes


def _fill_editor(cfg: TistoryConfig, page: Page, post: dict, out_dir: Path,
                 images: list[tuple[str, Path]] | None = None) -> Locator:
    """제목·본문·카테고리·태그를 넣고 발행 창에서 '공개'를 고른 뒤, 마지막 발행 버튼을 돌려준다."""
    try:
        if not _ensure_logged_in(page, cfg):
            raise SessionExpired("티스토리 로그인이 풀려 있습니다. `python -m tistory_autopost login`으로 다시 로그인하세요.")
        page.wait_for_timeout(1500)
        _find(page, "title", timeout=20_000)
        if getattr(cfg, "image_mode", "drive") == "upload":
            codes = _upload_images(page, images or [], out_dir)
        else:
            codes = _host_images(images or [], post, out_dir)
        post["_images_ok"] = len(codes)
        _switch_to_html(page)
        captions = {i.get("name", ""): i.get("caption") or "" for i in post.get("illustrations") or []}
        body = style.stylize(post["body_html"], codes, captions, getattr(cfg, "mode", "stats"),
                             str(post.get("checked_at") or "") if getattr(cfg, "mode", "") == "scoop" else "")
        post["_final_html"] = body
        _set_body(page, body)
        title_box = _find(page, "title")
        title_box.click()
        title_box.fill(post["title"])
        post["_category_ok"] = _select_category(page, cfg.category, post, out_dir)
        _add_tags(page, post.get("tags", []))
        _shot(page, out_dir, "editor_filled")

        log.info("편집기 상태: %s", json.dumps(editor_state(page, out_dir), ensure_ascii=False)[:500])
        filled = body_length(page)
        if filled["length"] < min(200, len(body) // 2):
            raise PublishError(f"본문이 편집기에 들어가지 않아 발행하지 않습니다({filled})")
        log.info("발행 전 본문 확인: %s 모드, %d자", filled["mode"], filled["length"])
        _find(page, "publish_open").click()
        page.wait_for_timeout(1200)
        if cfg.category and not post.get("_category_ok"):
            # 일부 화면은 카테고리를 발행 창에서 고른다
            post["_category_ok"] = _select_category(page, cfg.category, post, out_dir)
        public = _maybe(page, "visibility_public", timeout=5_000)
        if public:
            public.click()
        else:
            log.warning("'공개' 선택 버튼을 찾지 못했습니다(블로그 기본 공개 설정으로 발행)")
        _shot(page, out_dir, "publish_layer")
        return _find(page, "publish_confirm")
    except PublishError:
        _shot(page, out_dir, "publish_error")
        raise
    except Exception as e:
        _shot(page, out_dir, "publish_error")
        raise PublishError(str(e)) from e


def _probe(body_html: str) -> str:
    """발행된 글 페이지에서 본문이 보이는지 확인할 문장 조각(공백 제거)."""
    for line in html_to_text(body_html).splitlines():
        line = _squash(line)
        if len(line) >= 20:
            return line[:20]
    return _squash(html_to_text(body_html))[:20]


_MANAGE_LINKS = """(blog) => [...document.querySelectorAll('a[href]')]
    .map(a => ({text: (a.innerText || a.getAttribute('title') || '').trim(), href: a.href}))
    .filter(x => x.text && x.href.startsWith(blog))"""
_POST_URL = re.compile(r"/(\d+|entry/[^/?#]+)/?$")


def manage_post_url(page: Page, cfg: TistoryConfig, title: str) -> str:
    """글 관리 화면(로그인 필요)에서 같은 제목 글의 주소를 찾는다. RSS가 늦게 바뀌거나 비공개 카테고리일 때 쓴다."""
    try:
        page.goto(f"{cfg.blog_url}/manage/posts/", wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        want = _norm_title(title)
        for link in page.evaluate(_MANAGE_LINKS, cfg.blog_url):
            if _norm_title(link["text"]) == want and _POST_URL.search(link["href"].split("?")[0]):
                return link["href"].split("?")[0]
    except Exception as e:  # noqa: BLE001
        log.warning("글 관리 화면에서 주소 찾기 실패: %s", e)
    return ""


def _verify_published(page: Page, cfg: TistoryConfig, post: dict, out_dir: Path) -> str:
    """RSS(늦으면 글 관리 화면)로 글 주소를 찾고, 그 글을 열어 본문 문장이 실제로 보이는지 확인한다."""
    url = ""
    for _ in range(6):                      # RSS 반영까지 잠깐 걸릴 수 있다
        item = rss_item(cfg, post["title"])
        if item:
            url = item["url"]
            break
        page.wait_for_timeout(10_000)
    if not url:
        url = manage_post_url(page, cfg, post["title"])
        if url:
            log.info("RSS에 아직 없어 글 관리 화면에서 주소를 찾았습니다: %s", url)
    if not url:
        log.warning("발행은 했지만 글 주소를 찾지 못했습니다(다음 실행 때 다시 찾습니다)")
        return f"{cfg.blog_url}/manage/posts/"
    page.goto(url, wait_until="domcontentloaded")
    page.wait_for_timeout(2500)
    probe = _probe(post["body_html"])
    if probe and probe not in _squash(page.inner_text("body")):
        _shot(page, out_dir, "published_page")
        raise PublishUncertain(f"글은 올라갔지만 본문이 비어 있습니다(발행된 글에서 본문 문장을 찾지 못함). "
                               f"티스토리에서 이 글을 지우고 editor_state.json을 Claude에게 보여 주세요: {url}")
    log.info("발행된 글에서 본문 확인: %s", url)
    return url


_SCREEN_JS = """() => {
  const vis = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const pick = sel => [...document.querySelectorAll(sel)].filter(vis)
      .map(e => (e.innerText || '').replace(/\\s+/g, ' ').trim()).filter(Boolean);
  return {layers: pick('[role=dialog], [role=alert], .layer, [class*=layer], [class*=toast], [class*=alert], [class*=modal]')
                  .slice(0, 6),
          buttons: pick('button').slice(0, 40)};
}"""


def _watch_network(page: Page) -> dict:
    """발행 버튼을 누른 뒤 티스토리로 보낸 요청·응답과 콘솔 오류를 모은다(12/13부터 '저장중'에서 멈춤, 원인 찾기용)."""
    net: dict = {"requests": [], "console": []}

    def on_request(req):
        if "tistory" in req.url and req.resource_type in ("xhr", "fetch", "document"):
            net["requests"].append({"method": req.method, "url": req.url.split("?")[0], "status": None})

    def on_response(resp):
        url = resp.url.split("?")[0]
        for r in reversed(net["requests"]):
            if r["url"] == url and r["status"] is None:
                r["status"] = resp.status
                if resp.status >= 400 or "post" in url.lower():
                    try:
                        r["body"] = resp.text()[:300]
                    except Exception:  # noqa: BLE001
                        pass
                break

    def on_failed(req):
        for r in reversed(net["requests"]):
            if r["url"] == req.url.split("?")[0] and r["status"] is None:
                r["status"] = f"failed: {req.failure}"
                break

    def on_console(msg):
        if msg.type in ("error", "warning"):
            net["console"].append(msg.text[:200])

    try:
        page.on("request", on_request)
        page.on("response", on_response)
        page.on("requestfailed", on_failed)
        page.on("console", on_console)
    except Exception as e:  # noqa: BLE001
        log.warning("요청 기록을 켜지 못했습니다: %s", e)
    return net


def _net_note(net: dict, out_dir: Path) -> str:
    """모은 요청을 after_publish_network.json에 남기고, 알림용으로 짧게 줄인다."""
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "after_publish_network.json").write_text(json.dumps(net, ensure_ascii=False, indent=2),
                                                           encoding="utf-8")
    except OSError:
        pass
    reqs = net.get("requests") or []
    short = [f"{r['method']} {r['url'].split('tistory.com')[-1][:40]}→{r['status']}" for r in reqs[-6:]]
    errs = (net.get("console") or [])[-2:]
    return (", ".join(short) or "(요청 없음)") + (f" · 콘솔: {' | '.join(errs)[:160]}" if errs else "")


def _screen_note(page: Page, out_dir: Path) -> str:
    """발행 뒤 멈춘 화면에 뜬 창·안내 문구를 짧게 적고 after_publish_screen.json/html로도 남긴다(원인 찾기용)."""
    try:
        info = page.evaluate(_SCREEN_JS)
        info["url"] = page.url
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "after_publish_screen.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
        (out_dir / "after_publish.html").write_text(page.content(), encoding="utf-8")
        layers = " / ".join(info.get("layers") or []) or "(뜬 창 없음)"
        return f"{page.url.split('?')[0].rsplit('/', 2)[-1]} · {layers[:220]}"
    except Exception as e:  # noqa: BLE001
        return f"(화면을 읽지 못함: {e})"


def _published_anyway(page: Page, cfg: TistoryConfig, post: dict, tries: int = 6) -> bool:
    """발행 뒤 화면이 그대로여도 글이 올라갔는지 RSS로 확인한다(1분쯤)."""
    for _ in range(tries):
        if rss_item(cfg, post["title"]):
            return True
        page.wait_for_timeout(10_000)
    return False


def _captcha_seen(net: dict) -> bool:
    """12/31 진단: 발행 버튼 뒤 카카오 캡차 문제(dkaptcha.kakao.com/dkaptcha/quiz)를 받아 '저장중'에서 멈췄다.
    12/13부터의 발행 멈춤 원인. 사람이 풀어야 하는 확인이라 자동으로 넘기지 않는다."""
    return any("dkaptcha/quiz" in str(r.get("url", "")) for r in net.get("requests") or [])


def _wait_for_human(page: Page, cfg: TistoryConfig, post: dict, minutes: int) -> bool:
    """블로그 주인이 PC 화면의 브라우저에서 캡차를 풀고 발행할 때까지 기다린다. 올라가면 True."""
    deadline = time.time() + minutes * 60
    while time.time() < deadline:
        if "/manage/newpost" not in page.url or rss_item(cfg, post["title"]):
            return True
        page.wait_for_timeout(15_000)
    return False


def _save_draft(page: Page) -> bool:
    """발행 창을 닫고 '임시저장'을 누른다(실패해도 티스토리 자동 저장이 남아 있다)."""
    try:
        for name in ("취소", "닫기"):
            btn = page.get_by_role("button", name=name)
            if btn.count() and btn.first.is_visible():
                btn.first.click()
                page.wait_for_timeout(800)
                break
        draft = page.get_by_role("button", name=re.compile("임시저장"))
        if draft.count():
            draft.first.click()
            page.wait_for_timeout(3000)
            return True
    except Exception as e:  # noqa: BLE001
        log.warning("임시저장을 누르지 못했습니다: %s", e)
    return False


def publish(cfg: TistoryConfig, post: dict, out_dir: Path, dry_run: bool = False,
            images: list[tuple[str, Path]] | None = None) -> str:
    """글을 발행하고 주소를 돌려준다. images는 [(그림 이름, 파일)] 순서. dry_run이면 마지막 '공개 발행' 직전에 멈춘다."""
    if not dry_run:
        same = find_post_url(cfg, post["title"])
        if same:
            log.warning("같은 제목의 글이 이미 블로그에 있어 새로 올리지 않습니다: %s", same)
            return same
    with sync_playwright() as p:
        ctx = _open(p, cfg, headless=cfg.headless)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.on("dialog", _on_dialog)
            confirm = _fill_editor(cfg, page, post, out_dir, images)
            if dry_run:
                log.info("테스트 실행: 공개 발행 직전에 멈춥니다. 스크린샷: %s", out_dir)
                page.wait_for_timeout(5000 if cfg.headless else 20_000)
                return ""
            net = _watch_network(page)
            confirm.click()
            try:   # 주소만 바뀌면 된다('load'까지 기다리면 광고·스크립트 때문에 30초를 넘길 때가 있다, 12/13·12/14)
                page.wait_for_url(lambda u: "/manage/newpost" not in u, timeout=60_000, wait_until="commit")
                page.wait_for_timeout(2000)
            except Exception as e:
                _shot(page, out_dir, "after_publish_error")
                if _captcha_seen(net) and not cfg.headless and not _published_anyway(page, cfg, post, tries=1):
                    wait_min = int(os.environ.get("TISTORY_CAPTCHA_WAIT_MIN", "20") or 20)
                    from naver_autopost.notify import send_text
                    send_text(cfg.telegram_bot_token, cfg.telegram_chat_id, f"[티스토리] 발행할 때 카카오 '사람 확인'(캡차)이 떴어요. PC 앞이시면 열려 있는 브라우저에서 "
                                f"풀고 발행을 눌러 주세요. {wait_min}분 기다립니다: {post['title']}")
                    if _wait_for_human(page, cfg, post, wait_min):
                        log.info("사람 확인을 풀어 발행됐습니다")
                        return _verify_published(page, cfg, post, out_dir)
                    _net_note(net, out_dir)
                    saved = _save_draft(page)
                    raise PublishUncertain(
                        "티스토리가 발행할 때 카카오 '사람 확인'(캡차)을 요구해 자동 발행을 못 했습니다. "
                        + ("글은 임시저장해 두었어요" if saved else "글은 티스토리 자동 저장에 남아 있어요")
                        + " → 휴대폰 티스토리 앱이나 PC 티스토리 글쓰기에서 저장된 글을 열어 직접 발행해 주세요.") from e
                if not _published_anyway(page, cfg, post):
                    seen = _screen_note(page, out_dir)
                    calls = _net_note(net, out_dir)
                    raise PublishUncertain(f"발행 버튼을 누른 뒤 확인하지 못했습니다(블로그에서 직접 확인하세요). "
                                           f"요청: {calls} · 화면: {seen} · {str(e)[:80]}") from e
                log.warning("발행 뒤 화면이 넘어가지 않았지만 글은 올라가 있습니다: %s", e)
            return _verify_published(page, cfg, post, out_dir)
        finally:
            _close(ctx, cfg)


def diagnose(cfg: TistoryConfig, out_dir: Path) -> Path:
    """글쓰기 화면의 버튼·입력칸 목록과 스크린샷을 저장한다(화면이 바뀌어 발행이 실패할 때)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        ctx = _open(p, cfg, headless=cfg.headless)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.on("dialog", _on_dialog)
        try:
            _ensure_logged_in(page, cfg)
            page.wait_for_timeout(3000)
            _shot(page, out_dir, "newpost")
            opener = _maybe(page, "category_open")   # 카테고리 목록도 펼쳐서 함께 저장한다
            if opener:
                opener.click()
                page.wait_for_timeout(1500)
                _shot(page, out_dir, "category_open")
            controls = page.evaluate(
                """() => [...document.querySelectorAll('button, input, textarea, select, [role=option], li, .CodeMirror')]
                    .slice(0, 600).map(e => ({tag: e.tagName, id: e.id, cls: String(e.className).slice(0, 80),
                      name: e.getAttribute('name'), type: e.getAttribute('type'),
                      placeholder: e.getAttribute('placeholder'), text: (e.innerText || e.value || '').slice(0, 40)}))"""
            )
            found = {key: [s for s in sels if page.locator(s).count()] for key, sels in SELECTORS.items()}
            report = {"url": page.url, "selectors_found": found, "controls": controls}
            path = out_dir / "newpost_controls.json"
            path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            (out_dir / "newpost.html").write_text(page.content(), encoding="utf-8")
            return path
        finally:
            _close(ctx, cfg)
