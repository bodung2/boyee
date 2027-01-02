"""글 형식(F1~F4): 독자의 질문에 맞춰 고르는 글 뼈대. 쓰는 법은 childhood-auto-post 스킬 3절에 있다.

F1 절차 정리(맨 앞 3줄 요약) / F2 질문 하나 깊게 / F3 표로 한눈에 / F4 장면으로 읽기
여기서는 기계로 확인할 수 있는 것만 본다: 형식 이름, 맨 앞 목록, 표 위치, 챕터 수. 긴 문단은 코드가 나눈다.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

FORMATS = ("F1", "F2", "F3", "F4")
LEGACY = "F1"                     # 형식을 기록하기 전(2027-01-02까지) 글은 모두 3줄 요약 + 번호 챕터였다
NO_CARD = ("F1", "F3")            # 맨 앞 3줄 요약·핵심 표가 이미 요약이라 요약 카드를 또 넣지 않는다
MAX_PARA_CHARS = 160              # 휴대폰에서 7~8줄. 이보다 긴 문단은 문장 경계에서 나눈다

LABELS = {"F1": "절차 정리", "F2": "질문 하나 깊게", "F3": "표로 한눈에", "F4": "장면으로 읽기"}
MAX_IN_ROW = 2                    # 같은 형식은 연달아 2편까지
TITLE_LOOKBACK = 3

_QUESTION_TITLE = re.compile(r"\?\s*[|/]")
_SUMMARY_END = re.compile(r"정리\s*$")
_LIST = re.compile(r"<(?:ol|ul)\b", re.I)
_H2 = re.compile(r"<h2\b", re.I)
_TABLE = re.compile(r"<table\b", re.I)
_CARD = re.compile(r"(?:<p>\s*)?\[\[IMAGE:card\]\](?:\s*</p>)?")
_P = re.compile(r"<p>(.*?)</p>", re.S)
# 문장 끝: 한글·닫는 괄호·따옴표 뒤의 마침표류 + 공백. 숫자 뒤 점(2026. 3. 1.)에서는 나누지 않는다.
_SENTENCE = re.compile(r"(?<=[가-힣)\]\"'”’][.!?])\s+")


def uses_card(post: dict) -> bool:
    return post.get("format") not in NO_CARD and not post.get("photo_post")     # 실제 사진이 든 글은 카드 대신 사진


def recent(entries: list[dict], today: str, count: int = 7) -> list[tuple[str, str]]:
    """최근 자동 글의 (날짜, 형식), 최근 것부터. 형식 기록이 없는 옛 글은 F1로 본다."""
    autos = [e for e in entries if e.get("source") == "autopost" and str(e.get("date", "")) < today]
    autos.sort(key=lambda e: str(e.get("date", "")), reverse=True)
    return [(str(e["date"]), e.get("format") or LEGACY) for e in autos[:count]]


def repeats(post: dict, entries: list[dict], today: str) -> list[str]:
    """최근 글과 틀이 또 같은지: 같은 형식 3편 연속, 제목 꼴 반복. 한 번 고치게 할 뿐 이것 때문에 글을 버리지는 않는다.
    (2026-09-29~2027-01-01 자동 글 70편 중 69편의 제목이 '질문? | 부연' 꼴이었다)"""
    autos = [e for e in entries if e.get("source") == "autopost" and str(e.get("date", "")) < today]
    autos.sort(key=lambda e: str(e.get("date", "")), reverse=True)
    out, fmt = [], post.get("format")
    last = [e.get("format") for e in autos[:MAX_IN_ROW]]       # 형식 기록이 없는 옛 글은 세지 않는다
    if last == [fmt] * MAX_IN_ROW:
        out.append(f"{fmt}({LABELS.get(fmt, '')})을 {MAX_IN_ROW}편 연달아 썼습니다. 내용은 그대로 두고 두 번째로 잘 맞는 형식의 뼈대로 "
                   "다시 짜고 format도 고치세요")
    title = str(post.get("title") or "")
    recent_titles = [str(e.get("title") or "") for e in autos[:TITLE_LOOKBACK]]
    if len(recent_titles) == TITLE_LOOKBACK and all(_QUESTION_TITLE.search(t) for t in [title, *recent_titles]):
        out.append(f"최근 {TITLE_LOOKBACK}편의 제목이 모두 '질문? | 부연' 꼴입니다. 글 형식에 맞는 다른 제목 꼴로 바꾸세요")
    if _SUMMARY_END.search(title) and any(_SUMMARY_END.search(t) for t in recent_titles):
        out.append(f"최근 {TITLE_LOOKBACK}편에 이어 제목이 또 '정리'로 끝납니다. 독자가 얻는 것을 구체적으로 쓰세요")
    return ["글 틀 반복: " + e for e in out]


def infer(post: dict) -> str:
    """글쓴이가 format을 빠뜨렸을 때: 맨 앞 목록이면 F1, 아니면 F2."""
    return "F1" if re.match(r"\s*<(?:ol|ul)\b", post.get("body_html", ""), re.I) else "F2"


def drop_card(post: dict) -> bool:
    """요약 카드를 쓰지 않는 형식이면 본문의 카드 자리를 지운다."""
    if uses_card(post):
        return False
    body = _CARD.sub("", post["body_html"])
    changed, post["body_html"] = body != post["body_html"], body
    return changed


def problems(post: dict) -> list[str]:
    """형식에 맞지 않는 뼈대. 글쓴이에게 그대로 돌려줘 고치게 한다."""
    fmt, body = post.get("format"), post.get("body_html", "")
    if fmt not in FORMATS:
        return [f"format이 없거나 잘못됐습니다({fmt!r}). F1·F2·F3·F4 중 글의 실제 뼈대에 맞는 것을 적으세요"]
    out = []
    heads = [m.start() for m in _H2.finditer(body)]
    if len(heads) < 2:
        out.append(f"챕터 제목(<h2>)이 {len(heads)}개입니다(모든 형식에서 2개 이상)")
    first = heads[0] if heads else len(body)
    opening_list = bool(re.match(r"\s*<ol\b", body, re.I))
    lists_before = len(_LIST.findall(body[:first]))
    if fmt == "F1":
        if not opening_list:
            out.append("F1은 글 맨 앞을 3줄 요약 <ol>로 시작해야 합니다")
        if lists_before > 1:
            out.append("첫 <h2> 앞에는 맨 앞 3줄 요약 말고 다른 목록을 두지 마세요")
    elif lists_before:
        out.append(f"{fmt}에서는 첫 <h2> 앞에 목록을 두지 마세요('3줄 핵심 요약' 상자로 바뀝니다). 문장으로 풀거나 첫 <h2> 뒤로 옮기세요")
    if fmt == "F3":
        table = _TABLE.search(body)
        if not table or (len(heads) >= 2 and table.start() > heads[1]):
            out.append("F3은 핵심 표(<table>)를 둘째 <h2>보다 앞에 두어야 합니다")
    return out


def _balanced(piece: str) -> bool:
    return all(len(re.findall(rf"<{t}\b", piece, re.I)) == len(re.findall(rf"</{t}>", piece, re.I))
               for t in ("strong", "b", "em", "a", "span"))


def split_long_paragraphs(body_html: str, limit: int = MAX_PARA_CHARS) -> tuple[str, int]:
    """limit자를 넘는 <p>를 문장 경계에서 나눈다. 글자는 바꾸지 않는다. (본문, 나눈 문단 수)"""
    count = 0

    def length(html: str) -> int:
        return len(re.sub(r"<[^>]+>", "", html))

    def fix(m: re.Match) -> str:
        nonlocal count
        inner = m.group(1)
        if length(inner) <= limit or "[[IMAGE:" in inner or re.match(r"\s*(?:<strong>)?\s*(?:📚\s*)?(?:출처|참고 자료)", inner):
            return m.group(0)
        chunks, cur = [], ""
        for sentence in _SENTENCE.split(inner):
            joined = f"{cur} {sentence}".strip()
            if cur and length(joined) > limit and _balanced(cur):
                chunks.append(cur)
                cur = sentence
            else:
                cur = joined
        # 마지막에 아주 짧은 한 문장만 떨어져 나오면 앞 문단에 붙인다
        if chunks and length(cur) < 25:
            chunks[-1] += " " + cur
        else:
            chunks.append(cur)
        if len(chunks) < 2:
            return m.group(0)
        count += 1
        return "".join(f"<p>{c}</p>" for c in chunks)
    return _P.sub(fix, body_html), count


_FIRST_PERSON = re.compile(r"(?:^|\s)(?:저는|저도|제가|저라면|저희|제 생각)")


def voice_of(post: dict) -> dict:
    """앞 글과 여는 말·판단 말투·맺는 말이 겹치지 않게 보여 줄 것만 뽑는다."""
    from .content import html_to_text
    body = post.get("body_html", "")
    head = body[:m.start()] if (m := _H2.search(body)) else body
    oneline = re.search(r'data-block="oneline"[^>]*>(.*?)</div>', body, re.S)
    return {
        "title": post.get("title", ""), "format": post.get("format") or LEGACY,
        "opening": [t for p in _P.findall(head) if (t := html_to_text(p)) and "[[IMAGE" not in t][:2],
        "headings": [html_to_text(h) for h in re.findall(r"<h2\b[^>]*>(.*?)</h2>", body, re.S)],
        "first_person": [s for p in _P.findall(body) for s in _SENTENCE.split(html_to_text(p)) if _FIRST_PERSON.search(s)][:6],
        "oneline": html_to_text(oneline.group(1)) if oneline else "",
    }


def write_recent_voice(output_dir: Path, dates: list[str], out_dir: Path, count: int = 4) -> Path | None:
    """최근 글(날짜 폴더에 남은 post.json) count편의 말투를 recent_voice.json으로 둔다. 없으면 None."""
    rows = []
    for d in dates[:count]:
        try:
            rows.append({"date": d, **voice_of(json.loads((output_dir / d / "post.json").read_text(encoding="utf-8")))})
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    if not rows:
        return None
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "recent_voice.json"
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    return path
