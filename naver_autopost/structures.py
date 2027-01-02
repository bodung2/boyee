"""유아 블로그 글 구조 4가지: 독자가 무엇을 알고 싶어 왔는지에 따라 전개를 바꾼다(2027-01-02 블로그 주인 결정).

왜: 2026-09-29~2027-01-01 자동 글 70편이 모두 같은 뼈대(3줄 요약 → 큰 그림 → 번호 챕터 → 내 생각)였고,
제목도 69편이 '질문? | 부연' 꼴이었다. 구조별 쓰는 법은 글쓰기 스킬(childhood-auto-post 3절)에 있다.

이 모듈이 하는 일
- allowed(): 최근 글을 보고 오늘 쓸 수 있는 구조를 정한다(같은 구조 3편 연속, 최근 6편 중 4편째를 막는다).
- check(): 글이 고른 구조의 모양을 지켰는지, 제목 틀이 최근 글과 또 같은지 기계적으로 본다.
- 어긋나면 한 번 고치게 하고, 그래도 안 되면 발행은 한다(구조 때문에 그날 글을 버리지 않는다).
"""
from __future__ import annotations

import re

from .content import html_to_text

LABELS = {"answer": "바로답형", "worry": "걱정 상담형", "flow": "순서 따라가기형", "myth": "통념 확인형"}
MIXED = "mixed"             # 고쳐도 모양이 안 맞은 글: 구조별 비교에서 뺀다
PREFIX = "글 구조: "
MAX_IN_ROW, WINDOW, MAX_IN_WINDOW = 2, 6, 3
TITLE_LOOKBACK = 3
MIN_H2, MAX_H2 = 3, 6

_H2 = re.compile(r"<h2\b[^>]*>(.*?)</h2>", re.I | re.S)
_LIST = re.compile(r"<(?:ol|ul)\b", re.I)
_QUESTION_TITLE = re.compile(r"\?\s*[|/]")
_SUMMARY_END = re.compile(r"정리\s*$")


def _recent_autoposts(entries: list[dict], today: str) -> list[dict]:
    """오늘 전에 자동 발행한 글, 최근 것부터."""
    autos = [e for e in entries if e.get("source") == "autopost" and str(e.get("date", ""))[:10] < today]
    return sorted(autos, key=lambda e: str(e.get("date", "")), reverse=True)


def allowed(entries: list[dict], today: str) -> list[str]:
    used = [e.get("structure") for e in _recent_autoposts(entries, today)[:WINDOW]]
    blocked = {s for s in LABELS if used.count(s) >= MAX_IN_WINDOW}
    last = used[:MAX_IN_ROW]
    if len(last) == MAX_IN_ROW and len(set(last)) == 1:
        blocked.add(last[0])
    return [s for s in LABELS if s not in blocked]


def check_shape(post: dict, ok: list[str]) -> list[str]:
    sid = post.get("structure")
    names = ", ".join(f"{s}({LABELS[s]})" for s in ok)
    if sid not in LABELS:
        return [f"{PREFIX}post.json의 structure가 없거나 잘못됐습니다({sid}). {names} 중 하나로 쓰고 그 구조대로 전개하세요"]
    if sid not in ok:
        return [f"{PREFIX}{LABELS[sid]}은 최근에 많이 써서 오늘은 쓸 수 없습니다. {names} 중 하나로 전개를 다시 짜세요"]
    body = post.get("body_html", "")
    heads = [html_to_text(h).strip() for h in _H2.findall(body)]
    first = re.search(r"<h2\b", body, re.I)
    intro = body[:first.start()] if first else body
    errors = []
    if not MIN_H2 <= len(heads) <= MAX_H2:
        errors.append(f"챕터(<h2>)는 {MIN_H2}~{MAX_H2}개여야 합니다(현재 {len(heads)}개)")
    if any("큰 그림" in h for h in heads):
        errors.append("'큰 그림' 챕터는 이제 쓰지 않습니다. 독자가 물은 것부터 답하세요")
    if sid == "answer":
        if not re.match(r"\s*<ol\b", body, re.I):
            errors.append("바로답형은 맨 앞을 3줄 요약(<ol>)으로 시작합니다")
        if "<table" not in body.lower():
            errors.append("바로답형에는 숫자·기준을 모은 표가 1개 이상 있어야 합니다")
    else:
        if _LIST.search(intro):
            errors.append(f"{LABELS[sid]}은 첫 챕터 앞에 목록을 두지 않습니다(3줄 요약 상자로 바뀝니다). 문장으로 시작하세요")
        if any(re.match(r"\d+\s*[.)]", h) for h in heads):
            errors.append(f"{LABELS[sid]}은 챕터 제목에 1. 2. 3. 번호를 붙이지 않습니다")
    return [PREFIX + e for e in errors]


def check_title(post: dict, entries: list[dict], today: str) -> list[str]:
    title = str(post.get("title") or "")
    recent = [str(e.get("title") or "") for e in _recent_autoposts(entries, today)[:TITLE_LOOKBACK]]
    errors = []
    if len(recent) == TITLE_LOOKBACK and _QUESTION_TITLE.search(title) and all(map(_QUESTION_TITLE.search, recent)):
        errors.append(f"최근 {TITLE_LOOKBACK}편 제목이 모두 '질문? | 부연' 꼴입니다. 고른 구조의 제목 꼴로 바꾸세요(thumbnail은 그대로 둬도 됩니다)")
    if _SUMMARY_END.search(title) and any(map(_SUMMARY_END.search, recent)):
        errors.append(f"제목이 최근 {TITLE_LOOKBACK}편에 이어 또 '정리'로 끝납니다. 독자가 얻는 것을 구체적으로 쓰세요")
    return [PREFIX + e for e in errors]


def prompt_lines(entries: list[dict], today: str) -> str:
    ok = allowed(entries, today)
    recent = [f"{str(e.get('date', ''))[5:10]} {LABELS.get(e.get('structure'), '예전 틀')}"
              for e in _recent_autoposts(entries, today)[:WINDOW]]
    return (f"STRUCTURES_ALLOWED={','.join(ok)}\n"
            f"RECENT_STRUCTURES={' / '.join(recent) or '(없음)'}\n")
