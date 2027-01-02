"""최근에 쓴 글과 사실상 같은 주제인지 본다(발행 전 코드 검사).

2026-11~12월 유아 블로그에서 같은 주제를 3~4주 만에 다시 쓴 일이 네 번 있었고(건강검진 8차·입학 전 예방접종·
3세 무상교육·입학연기), 다시 쓴 글은 대부분 덜 읽혔다. 글쓰기 스킬에도 규칙이 있지만 한 번 더 코드로 막는다.

주제 한 줄 + 제목을 낱말 조각(한글 두 글자씩, 숫자·영문은 통째로)으로 나누고, 이력 전체에서 흔한 조각
('누리과정', '부모 번역', '입학 전' 같은)은 가볍게, 드문 조각('건강검진', '66~71개월')은 무겁게 센다(TF-IDF).
그래서 '누리과정 사회관계 영역'과 '누리과정 예술경험 영역'처럼 틀만 같은 연재 글은 다른 주제로 본다.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from datetime import date, timedelta

THRESHOLD = 0.40   # 실제 중복 0.44~0.89, 틀만 같은 연재 글 최대 0.32(유아 블로그 11~12월 글로 맞춤)
_WORD = re.compile(r"[가-힣]+|[A-Za-z]+|\d+(?:[~∼]\d+)?")


def _tokens(text: str) -> list[str]:
    out = []
    for w in _WORD.findall(text or ""):
        if re.match(r"[가-힣]", w):
            out += [w[i:i + 2] for i in range(len(w) - 1)] or [w]
        else:
            out.append(w.lower())
    return out


def _text(e: dict) -> str:
    return f"{e.get('topic', '')} {e.get('title', '')}"


def _vector(tokens: list[str], idf: dict[str, float]) -> dict[str, float]:
    tf = Counter(tokens)
    vec = {t: c * idf.get(t, 0.0) for t, c in tf.items()}
    norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
    return {t: v / norm for t, v in vec.items()}


def _idf(docs: list[list[str]]) -> dict[str, float]:
    df = Counter(t for d in docs for t in set(d))
    n = len(docs)
    return {t: math.log((1 + n) / (1 + c)) + 1.0 for t, c in df.items()}


def similarity_table(post: dict, entries: list[dict]) -> list[tuple[float, dict]]:
    """post와 각 이력 글의 유사도(0~1), 높은 순."""
    docs = [_tokens(_text(e)) for e in entries]
    mine = _tokens(_text(post))
    idf = _idf(docs + [mine])
    # 이력의 절반 이상에 나오는 조각(틀 문구)은 아예 세지 않는다
    common = {t for t, c in Counter(t for d in docs for t in set(d)).items() if len(docs) >= 6 and c >= len(docs) / 2}
    for t in common:
        idf[t] = 0.0
    a = _vector(mine, idf)
    scored = []
    for e, d in zip(entries, docs):
        b = _vector(d, idf)
        scored.append((sum(v * b.get(t, 0.0) for t, v in a.items()), e))
    return sorted(scored, key=lambda s: -s[0])


def recent_duplicate(post: dict, entries: list[dict], today: str, days: int,
                     threshold: float = THRESHOLD) -> tuple[float, dict] | None:
    """최근 days일 안에 자동 발행한 글 중 사실상 같은 주제가 있으면 (유사도, 그 글). 없으면 None.
    유사도 기준의 흔한 조각은 이력 전체(오래된 글 포함)로 센다."""
    autos = [e for e in entries if e.get("source") == "autopost" and (e.get("topic") or e.get("title"))]
    if not autos:
        return None
    start = (date.fromisoformat(today) - timedelta(days=days)).isoformat()
    for score, e in similarity_table(post, autos):
        if score < threshold:
            break
        if start <= str(e.get("date", "")) < today:
            return score, e
    return None
