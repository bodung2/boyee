"""미국 S&P500 200일선 2배 전략(직접 운용용 알림판, 주문 없음).

검증(docs/STRATEGY_FINDINGS.md 3-4): S&P500이 200일선 위면 2배(예: 미국 상장 SSO), 아래면 현금.
1962~·1987~·2007~ 세 시대 모두 수익은 그냥 보유 이상, 낙폭은 보유 이하였다.

- 봇 관리자(control.py)가 1분마다 부르지만, 야후 일봉은 6시간에 한 번만 받는다(실패하면 30분 뒤 다시).
- 결과는 data/perp/us200.json에 저장하고 bot_status.json의 "us200"으로 웹앱 🧪 실험실 카드에 보인다.
- 신호가 바뀐 날 한 번 텔레그램으로 알린다. 매매는 사람이 직접 한다(이 모듈은 주문하지 않는다).
"""
from __future__ import annotations

import json
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

PATH = Path(__file__).resolve().parent.parent / "data" / "perp" / "us200.json"
URL = "https://query1.finance.yahoo.com/v8/finance/chart/%5EGSPC?range=2y&interval=1d"
EVERY, RETRY = 6 * 3600, 1800
MA, LEV, FEE = 200, 2, 0.009        # 200일선, 2배, 연 보수(합성 계산용)
# 검증 성적(3-4절, 연수익·낙폭). 화면 표에 그대로 쓴다.
BACKTEST = [
    {"period": "1962~1986", "hold": [0.082, -0.45], "lev": [0.133, -0.27]},
    {"period": "1987~2006", "hold": [0.126, -0.46], "lev": [0.158, -0.49]},
    {"period": "2007~2026", "hold": [0.119, -0.55], "lev": [0.137, -0.39]},
]


def _fetch() -> list[tuple[str, float]]:
    req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        j = json.loads(r.read())["chart"]["result"][0]
    out: dict[str, float] = {}
    for t, c in zip(j["timestamp"], j["indicators"]["quote"][0]["close"]):
        if c:
            out[datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")] = float(c)
    days = sorted(out)
    # 장중에 받은 오늘 봉은 아직 종가가 아니다 → 미국 장이 끝난 뒤(UTC 21시 이후)에만 마지막 봉을 쓴다
    meta_end = j.get("meta", {}).get("currentTradingPeriod", {}).get("regular", {}).get("end")
    if days and meta_end and time.time() < meta_end and days[-1] == datetime.fromtimestamp(meta_end, timezone.utc).strftime("%Y-%m-%d"):
        days = days[:-1]
    return [(d, out[d]) for d in days]


def compute(px: list[tuple[str, float]]) -> dict:
    """px: (날짜, 종가) 오래된 순. 마지막 종가 기준 상태와 최근 1년 기록."""
    closes = [c for _, c in px]
    if len(closes) < MA + 2:
        raise ValueError("자료가 200일보다 짧습니다")
    ma = [None] * len(closes)
    s = sum(closes[:MA])
    for i in range(MA - 1, len(closes)):
        if i >= MA:
            s += closes[i] - closes[i - MA]
        ma[i] = s / MA
    up = [ma[i] is not None and closes[i] > ma[i] for i in range(len(closes))]
    last = len(closes) - 1
    since = last
    while since > 0 and ma[since - 1] is not None and up[since - 1] == up[last]:
        since -= 1
    start = max(MA, last - 251)
    # 최근 1년: 전날 종가 신호로 그날 수익(합성 2배, 현금 금리·매매 비용 0으로 단순화)
    strat = hold = 1.0
    flips = []
    for i in range(start, last + 1):
        r = closes[i] / closes[i - 1] - 1
        hold *= 1 + r
        if up[i - 1]:
            strat *= 1 + LEV * r - FEE / 252
        if up[i] != up[i - 1]:
            flips.append({"date": px[i][0], "to": "hold" if up[i] else "cash"})
    return {
        "date": px[last][0], "close": round(closes[last], 2), "ma": round(ma[last], 2),
        "gap": round(closes[last] / ma[last] - 1, 4), "state": "hold" if up[last] else "cash",
        "since": px[since][0], "flips_1y": len(flips), "flips": flips[-6:],
        "ret_1y": {"strategy": round(strat - 1, 4), "sp500": round(hold - 1, 4)},
        "curve": [[px[i][0], round(closes[i] / ma[i] - 1, 4)] for i in range(start, last + 1)],
        "backtest": BACKTEST, "lev": LEV, "ticker": "SSO",
    }


def _load() -> dict:
    try:
        return json.loads(PATH.read_text())
    except (OSError, ValueError):
        return {}


def summary(notify=None, now: float | None = None, fetch=None) -> dict | None:
    """저장된 요약을 돌려주고, 오래됐으면 새로 받는다. 신호가 바뀌면 notify(text)를 한 번 부른다."""
    now = time.time() if now is None else now
    old = _load()
    fresh = old.get("data") and now - old.get("fetched", 0) < EVERY
    if fresh or ("tried" in old and now - old["tried"] < RETRY):
        return old.get("data")
    old["tried"] = now
    try:
        data = compute((fetch or _fetch)())
    except Exception as e:  # noqa: BLE001  (네트워크·야후 형식 문제: 지난 값 유지)
        old["error"] = str(e)[:200]
        _save(old)
        return old.get("data")
    prev = (old.get("data") or {}).get("state")
    if prev and prev != data["state"] and notify:
        if data["state"] == "hold":
            msg = (f"🇺🇸 S&P500이 200일선 위로 올라왔어요({data['date']} 종가 {data['close']:,.0f}, 200일선 {data['ma']:,.0f}). "
                   f"규칙: 다음 미국 장 마감 무렵 {data['ticker']}(2배) 매수.")
        else:
            msg = (f"🇺🇸 S&P500이 200일선 아래로 내려갔어요({data['date']} 종가 {data['close']:,.0f}, 200일선 {data['ma']:,.0f}). "
                   f"규칙: 다음 미국 장 마감 무렵 {data['ticker']} 매도 → 현금.")
        try:
            notify(msg)
        except Exception:  # noqa: BLE001
            pass
    data["updated"] = datetime.fromtimestamp(now, timezone.utc).isoformat()
    _save({"fetched": now, "tried": now, "data": data})
    return data


def _save(d: dict) -> None:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False))
    tmp.replace(PATH)
