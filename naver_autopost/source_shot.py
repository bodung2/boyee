"""이미지 비교 실험: 본문 AI 그림 1장을 '공식 자료 화면'으로 바꾼 글과 AI 그림만 쓴 글의 조회수를 비교한다.

2027-01-02 블로그 주인 결정: 사이트에 사람 냄새가 너무 없다는 고민 → 교육 블로그 두 글(매일 글 edu, 교직 꿀팁 edu_series)에서
4주 동안 날마다 한 편은 'shot'(공식 자료 화면), 한 편은 'ai'(지금처럼 AI 그림)로 나눠 발행한다.
- 같은 날 두 글이 서로 다른 갈래를 쓰고 다음 날 바뀌므로, 날짜·글 종류 차이가 한쪽에 쏠리지 않는다.
- 'shot' 글: 팩트체크를 통과한 사실(claims)의 1차 출처 웹페이지를 머리 없는 크롬으로 열어, 그 사실 문장이 있는 곳을
  화면에 담고 노란 형광펜처럼 표시한 뒤, 두 번째 AI 그림(illust_b) 자리에 넣고 출처 줄을 붙인다.
  첫 그림(illust_a)은 썸네일 배경이라 그대로 둔다. 찍지 못하면 AI 그림 그대로 발행한다(그 글은 'ai'로 기록).
- 발행 이력에 image_arm(shot|ai)을 남기고, 분석 자료(lab_export_edu.md)의 '이미지 실험' 표가 7일·14일 조회수를 비교한다.
끄기: .env에 IMAGE_EXPERIMENT=off. 기간은 IMAGE_EXPERIMENT_START / IMAGE_EXPERIMENT_DAYS로 바꾼다.
"""
from __future__ import annotations

import logging
import os
import re
from datetime import date, timedelta
from pathlib import Path

from . import content

log = logging.getLogger(__name__)

NAME = "source_shot"
MARKER = f"<p>[[IMAGE:{NAME}]]</p>"
REPLACED = "illust_b"                       # 이 그림 자리를 공식 자료 화면으로 바꾼다
PROFILES = {"edu": 0, "edu_series": 1}      # 같은 날 두 글이 서로 다른 갈래를 쓰게 하는 순번
DEFAULT_START = "2027-01-03"
DEFAULT_DAYS = 28
VIEWPORT = {"width": 1200, "height": 760}
SKIP_EXT = (".pdf", ".hwp", ".hwpx", ".xlsx", ".xls", ".zip", ".doc", ".docx")
MAX_TRIES = 3


def _env(name: str, default: str) -> str:
    return (os.environ.get(name) or default).strip()


def window() -> tuple[date, date] | None:
    """실험 기간(시작일, 마지막 날). 꺼져 있으면 None."""
    if _env("IMAGE_EXPERIMENT", "on").lower() in ("0", "off", "false", "no"):
        return None
    try:
        start = date.fromisoformat(_env("IMAGE_EXPERIMENT_START", DEFAULT_START))
        days = int(_env("IMAGE_EXPERIMENT_DAYS", str(DEFAULT_DAYS)))
    except ValueError:
        return None
    return start, start + timedelta(days=days - 1)


def arm_for(profile: str, today: str) -> str | None:
    """오늘 이 글의 갈래: 'shot' | 'ai'. 실험 대상·기간이 아니면 None."""
    win = window()
    if profile not in PROFILES or not win:
        return None
    day = date.fromisoformat(today)
    if not (win[0] <= day <= win[1]):
        return None
    return ("ai", "shot")[(day.toordinal() + PROFILES[profile]) % 2]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def snippets(quote: str) -> list[str]:
    """원문 발췌에서 화면에서 찾을 짧은 조각들(긴 문장은 줄바꿈·태그 때문에 통째로는 잘 안 찾아진다)."""
    q = _norm(quote)
    parts = [p.strip() for p in re.split(r"[.。!?\n]|(?<=다)\s", q) if len(p.strip()) >= 8]
    out = []
    for p in parts or [q]:
        s = p[:22].strip()
        if len(s) >= 8 and s not in out:
            out.append(s)
    return out[:4]


def candidates(post: dict) -> list[dict]:
    """찍어 볼 출처: 최종 본문에 남은 사실의 1차 출처 웹페이지. 본문에 남은 사실이 많은 출처부터."""
    body = _norm(content.html_to_text(post.get("body_html", "")))
    primary = {s.get("url"): s for s in post.get("sources") or [] if s.get("primary") and s.get("url")}
    found: dict[str, dict] = {}
    for c in post.get("claims") or []:
        url, quote, text = c.get("source_url", ""), c.get("quote", ""), _norm(c.get("text", ""))
        if url not in primary or not quote or not text or text[:20] not in body:
            continue
        if urllib_path(url).lower().endswith(SKIP_EXT):
            continue
        f = found.setdefault(url, {"url": url, "source": primary[url], "quotes": []})
        f["quotes"].append(quote)
    return sorted(found.values(), key=lambda f: -len(f["quotes"]))


def urllib_path(url: str) -> str:
    from urllib.parse import urlparse
    return urlparse(url).path


def caption(source: dict, today: str) -> str:
    who = _norm(source.get("publisher") or "")
    title = _norm(source.get("title") or "")
    d = date.fromisoformat(today)
    what = f"{who} 「{title}」" if who and title else (who or f"「{title}」")
    return f"▲ {what} 원문 화면({d.year}.{d.month}.{d.day}. 캡처, 노란 표시는 글쓴이)"


def _highlight(shot: Path, box: dict, out: Path) -> None:
    from PIL import Image, ImageDraw
    img = Image.open(shot).convert("RGBA")
    pad = 6
    x0, y0 = max(0, box["x"] - pad), max(0, box["y"] - pad)
    x1, y1 = min(img.width, box["x"] + box["width"] + pad), min(img.height, box["y"] + box["height"] + pad)
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    draw.rectangle([x0, y0, x1, y1], fill=(255, 221, 0, 70), outline=(240, 140, 0, 255), width=4)
    Image.alpha_composite(img, layer).convert("RGB").save(out, "PNG")


def capture(url: str, quotes: list[str], out: Path, timeout_ms: int = 45_000) -> bool:
    """출처 페이지에서 발췌 문장이 있는 곳을 화면 가운데 두고 찍어 표시한다. 찾지 못하면 False."""
    from playwright.sync_api import sync_playwright
    from .pagetext import UA
    raw = out.with_name(out.stem + "_raw.png")
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True, channel="chrome")
        except Exception:  # noqa: BLE001 - 크롬이 없으면 Playwright 기본 크로미움
            browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(locale="ko-KR", user_agent=UA, viewport=VIEWPORT, device_scale_factor=1)
            try:
                page.goto(url, wait_until="networkidle", timeout=timeout_ms)
            except Exception:  # noqa: BLE001 - 늦게 끝나는 페이지도 그린 만큼 찍는다
                pass
            page.wait_for_timeout(2000)
            page.keyboard.press("Escape")             # 안내 팝업이 있으면 닫는다
            for quote in quotes:
                for snip in snippets(quote):
                    for frame in page.frames:
                        try:
                            el = frame.get_by_text(snip, exact=False).first
                            if not el.count() or not el.is_visible():
                                continue
                            el.scroll_into_view_if_needed(timeout=5_000)
                            page.mouse.wheel(0, -int(VIEWPORT["height"] * 0.3))   # 문장을 화면 위 1/3쯤에 둔다
                            page.wait_for_timeout(600)
                            box = el.bounding_box()
                        except Exception:  # noqa: BLE001 - 다음 조각·프레임으로
                            continue
                        if not box or box["width"] < 20 or box["y"] < 0 or box["y"] > VIEWPORT["height"] - 20:
                            continue
                        page.screenshot(path=str(raw))
                        _highlight(raw, box, out)
                        raw.unlink(missing_ok=True)
                        return True
            return False
        finally:
            browser.close()


def file_name(post: dict) -> str:
    thumb = str((post.get("image_names") or {}).get("thumbnail") or "")
    stem = thumb.replace("썸네일", "공식자료") if "썸네일" in thumb else (f"{thumb}_공식자료" if thumb else NAME)
    return "".join(ch for ch in stem if ch not in '\\/:*?"<>|').strip() or NAME


def insert(body_html: str, cap: str) -> str:
    """두 번째 AI 그림 자리를 공식 자료 화면 + 출처 줄로 바꾼다. 그 그림이 없으면 요약 카드 뒤(없으면 첫 챕터 앞)."""
    block = f'{MARKER}<p>{cap}</p>'
    old = f"<p>[[IMAGE:{REPLACED}]]</p>"
    if old in body_html:
        return body_html.replace(old, block, 1)
    card = "<p>[[IMAGE:card]]</p>"
    if card in body_html:
        return body_html.replace(card, card + block, 1)
    m = re.search(r"<h2\b", body_html, re.I)
    return body_html[:m.start()] + block + body_html[m.start():] if m else body_html + block


def apply(profile: str, post: dict, out_dir: Path, today: str, shoot=capture) -> str | None:
    """실험 갈래를 정해 post에 적고('image_arm'), shot이면 화면을 찍어 본문에 넣는다. 돌려주는 값은 알림용 한 줄."""
    arm = arm_for(profile, today)
    if arm is None:
        post.pop("image_arm", None)
        return None
    if f"[[IMAGE:{NAME}]]" in post.get("body_html", ""):         # 이어서 실행: 이미 넣었다
        post["image_arm"] = "shot"
        return None
    if arm == "ai":
        post["image_arm"] = "ai"
        return None
    path = out_dir / f"{file_name(post)}.png"
    for cand in candidates(post)[:MAX_TRIES]:
        try:
            ok = shoot(cand["url"], cand["quotes"], path)
        except Exception as e:  # noqa: BLE001 - 찍지 못하면 AI 그림 그대로 발행한다
            log.warning("공식 자료 화면을 찍지 못했습니다(%s): %s", cand["url"], e)
            ok = False
        if ok:
            post["body_html"] = insert(post["body_html"], caption(cand["source"], today))
            post["source_shot"] = {"file": path.name, "url": cand["url"]}
            post["image_arm"] = "shot"
            log.info("이미지 실험(shot): 공식 자료 화면을 넣었습니다 — %s", cand["url"])
            return None
    post["image_arm"] = "ai"
    log.warning("이미지 실험: 찍을 수 있는 공식 자료 화면이 없어 AI 그림 그대로 발행합니다")
    return "⚠️ 이미지 실험: 공식 자료 화면을 찍지 못해 AI 그림으로 올렸습니다"


def image_path(post: dict, out_dir: Path) -> Path | None:
    info = post.get("source_shot") or {}
    path = out_dir / str(info.get("file") or "")
    return path if info.get("file") and path.exists() else None
