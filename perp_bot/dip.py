"""전략6·7의 '폭락 되돌림' 몫(검증: docs/STRATEGY_FINDINGS.md 5-15·5-16, 규칙 A 고수익형).

BTC가 24시간 4% 넘게 빠진 때, 변동성이 크고 많이 밀린 코인을 다음 1시간 봉 시작에 사서 +20%에 팔거나 72시간 뒤 정리한다.
- 신호(1시간 봉 마감): RSI14 < 30, 최근 168시간 1시간 수익 표준편차 ≥ 2.29%, BTC 24시간 수익 < −4%,
  7일 평균 거래대금 하루 100만 달러 이상(하이퍼리퀴드). 많이 빠진 것(24시간 수익 ÷ 변동성)부터.
- 돈: 전략 가치의 50%(DIP_W)를 10칸으로 나눠 한 칸 5%. 같은 코인은 한 칸만. 손절 없음(계좌·전략 손절선은 그대로 작동).
- 전략5의 목표(core)와 되돌림 몫(slot)을 한 장부에서 더해 '한 코인 = 한 목표'로 주문한다. 같은 코인을 전략5가 숏이면 상쇄된다.
  정리할 때 목표는 늘 '전략5가 마지막으로 정한 수량'이라 되돌림 몫 때문에 반대 포지션이 생기지 않는다.
- 관리자(control.py)가 1분마다 익절·시간 정리를 보고, 매시 정각 뒤 WINDOW분 안에 신호를 한 번 찾는다. 이때를 놓치면 그 시간은 건너뛴다.

전략7은 여기에 원화 상장 숏 몫(listing.py)이 더 얹힌다: 되돌림을 얹기 전 목표 = listing.base().

장부: bk["core"][코인] = 전략5 목표 수량, bk["dip"][코인] = {qty, entry, at, until} (주문 결과를 기다리는 동안은 want·base도).
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from . import listing

log = logging.getLogger(__name__)

KEYS = ("d15_dip", "d15_dip_list", "d15_dip_list_chain")              # 이 몫을 얹는 전략
DIP_W, SLOTS = 0.5, 10           # 전략 가치 대비 최대 비중, 칸 수
RSI_MAX, VOL_MIN, BTC_MAX, LIQ_MIN = 30.0, 0.0229, -0.04, 1e6
TP, HOLD_H = 0.20, 72
WINDOW = 20                      # 정각 뒤 몇 분까지 진입하나(검증은 정각 시가 진입, 1시간 늦으면 거래당 이익이 약 1/4 줄었다)
BARS_DAYS = 13                   # RSI·168시간 변동성에 충분한 1시간 봉
PAST = Path(__file__).with_name("lab") / "dip_daily.csv"


def past_daily() -> pd.Series:
    """규칙 A 고수익형의 하루 수익(10칸 꽉 차면 1배, 바이낸스 가격, 비용·펀딩 뺀 값). 화면 성적용."""
    s = pd.read_csv(PAST, index_col=0).iloc[:, 0]
    s.index = pd.to_datetime(s.index, utc=True)
    return s


def with_dip(ret: pd.Series) -> pd.Series:
    """전략5 하루 수익 + 되돌림 몫. 되돌림 기록이 있는 날까지만."""
    if not len(ret):
        return ret
    d = past_daily()
    ret = ret[ret.index <= d.index[-1]]
    return ret + DIP_W * d.reindex(ret.index).fillna(0.0)


# ---------------------------------------------------------------- 신호
def feature(df: pd.DataFrame) -> dict | None:
    """마지막(마감된) 봉에서 아는 값. lab/mine.py의 features와 같은 식."""
    df = df.reindex(pd.date_range(df.index[0], df.index[-1], freq="h"))
    c = df["close"].ffill()
    r = c.pct_change(fill_method=None)
    if len(c) < 169:
        return None
    sd = float(r.iloc[-168:].std())
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]
    dn = (-d.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]
    r24 = float(c.iloc[-1] / c.iloc[-25] - 1)
    liq = float((df["volume"].fillna(0) * c).iloc[-168:].mean() * 24)
    return {"rsi": float(100 * up / (up + dn)) if up + dn > 0 else 50.0, "sd": sd, "r24": r24, "liq": liq,
            "score": r24 / (sd * np.sqrt(24)) if sd > 0 else 0.0}


def hit(x: dict | None) -> bool:
    return bool(x) and x["rsi"] < RSI_MAX and x["sd"] >= VOL_MIN and x["liq"] >= LIQ_MIN


def scan(t: datetime, bars=None, market=None, pause: float = 1.2) -> dict:
    """지금 시각(정시) 직전에 마감된 봉으로 신호를 찾는다. BTC 조건이 안 맞으면 다른 코인은 받지 않는다."""
    from . import hl
    hour = t.replace(minute=0, second=0, microsecond=0)
    last = pd.Timestamp(hour) - pd.Timedelta(hours=1)
    bars = bars or (lambda c: hl.candles(c, "1h", days=BARS_DAYS))
    b = bars("BTC")
    if not len(b) or b.index[-1] != last:
        raise RuntimeError("BTC 1시간 봉이 아직 오지 않음")
    btc = feature(b)["r24"]
    out = {"hour": hour.isoformat(), "btc24": round(btc, 4), "coins": [], "seen": 0, "bad": 0}
    if btc >= BTC_MAX:
        return out
    rows = (market or _market)()
    for name in rows:                                  # 하루 많이 빠진 것부터(신호가 난 코인은 모두 하루 수익이 마이너스였다)
        try:
            df = bars(name)
        except Exception as e:  # noqa: BLE001
            log.warning("%s 1시간 봉 실패: %s", name, e)
            df = []
        if not len(df) or df.index[-1] != last:
            out["bad"] += 1
        else:
            out["seen"] += 1
            x = feature(df)
            if hit(x):
                out["coins"].append({"coin": name, **{k: round(v, 5) for k, v in x.items()}})
        time.sleep(pause)
    out["coins"].sort(key=lambda x: x["score"])
    return out


def _market() -> list[str]:
    """볼 만한 코인: 상장 중, 하루 거래대금이 기준의 절반 이상, 24시간 하락 중. 많이 빠진 순서."""
    from . import hl
    meta, ctxs = hl._post({"type": "metaAndAssetCtxs"})
    got = []
    for a, x in zip(meta["universe"], ctxs):
        px, prev = float(x.get("markPx") or 0), float(x.get("prevDayPx") or 0)
        if a.get("isDelisted") or not px or not prev or float(x.get("dayNtlVlm") or 0) < LIQ_MIN / 2 or px >= prev:
            continue
        got.append((px / prev - 1, a["name"]))
    return [n for _, n in sorted(got)]


# ---------------------------------------------------------------- 장부
def _books(st: dict):
    for k in KEYS:
        bk = (st.get("book") or {}).get(k)
        if bk is not None and k in st.get("cfg", {}):
            yield k, bk


def slots(bk: dict) -> dict[str, dict]:
    return bk.setdefault("dip", {})


def need(st: dict, t: datetime, mode: str = "run") -> bool:
    """이번 정시 신호를 아직 안 봤고 진입할 수 있는 때인가."""
    if t.minute >= WINDOW or mode == "pause" or st.get("killed") or st.get("flatten") or st.get("stopped"):
        return False
    hour = t.replace(minute=0, second=0, microsecond=0).isoformat()
    return any(not bk.get("off") and bk.get("dip_hour") != hour for _, bk in _books(st))


def sync(st: dict) -> None:
    """주문 결과가 장부에 반영된 뒤, 되돌림 몫을 실제로 산 만큼으로 맞춘다."""
    from . import live
    for _, bk in _books(st):
        if st.get("flatten") or st.get("killed") or bk.get("off"):
            bk["dip"] = {}
            continue
        if st.get("settle"):
            continue
        for c, s in list(slots(bk).items()):
            if "want" not in s:
                continue
            got = float(((bk.get("hold") or {}).get(c) or {}).get("qty", 0.0)) - s.pop("base")
            s["qty"] = max(0.0, min(got, s.pop("want")))
            if s["qty"] * s["entry"] < 1.0:                     # 사지 못함(거절·최소 주문 미만)
                slots(bk).pop(c)
                live.note(st, f"[폭락 되돌림] {c} 사지 못해 건너뜀")


def step(st: dict, b, ctl: dict, mids: dict, sig: dict | None, t: datetime) -> list[str]:
    """1분마다: 익절·72시간 정리, (정시 신호가 있으면) 새로 사기. 반환: 한 일."""
    from . import live
    sync(st)
    done = []
    for k, bk in _books(st):
        if bk.get("off") or st.get("killed") or live.blocked(st):
            continue
        out = {}
        for c, s in slots(bk).items():
            m = mids.get(c)
            if m and m >= s["entry"] * (1 + TP):
                out[c] = "익절"
            elif m and t >= datetime.fromisoformat(s["until"]):
                out[c] = "72시간 정리"
        if out:
            text = ", ".join(f"{c} {w}({mids[c] / slots(bk)[c]['entry'] - 1:+.1%})" for c, w in out.items())
            if live.rebalance(st, b, ctl, only={"key": k, "qty": {c: listing.base(bk, c) for c in out},
                                                "text": "[폭락 되돌림] 정리: " + text}) is not None:
                for c in out:
                    slots(bk).pop(c, None)
                done.append(text)
            if live.blocked(st):
                continue
        hour = (sig or {}).get("hour")
        if not hour or bk.get("dip_hour") == hour or not need(st, t, ctl.get("mode", "run")) \
                or hour != t.replace(minute=0, second=0, microsecond=0).isoformat():
            continue
        new = _pick(st, b, k, bk, ctl, mids, sig, t)
        if new:
            for c, s in new.items():
                slots(bk)[c] = s
            text = ", ".join(new)
            ok = live.rebalance(st, b, ctl, only={"key": k, "qty": {c: listing.base(bk, c) + s["want"] for c, s in new.items()},
                                                  "text": f"[폭락 되돌림] BTC 24시간 {sig['btc24']:+.1%} — 사기: {text}"})
            if ok is None:                                     # 주문 전 확인에서 막힘: 다음 분에 다시(WINDOW 안에서만)
                for c in new:
                    slots(bk).pop(c, None)
                continue
            sync(st)
            done.append("사기 " + text)
        bk["dip_hour"] = hour
    return done


def _pick(st, b, k, bk, ctl, mids, sig, t) -> dict[str, dict]:
    from . import live
    free = SLOTS - len(slots(bk))
    usd = DIP_W / SLOTS * max(bk["val"], 0.0) * float(ctl.get("risk", 1.0)) * live.cap_scale(st)
    cap = st["cfg"][k].get("coin_cap")
    ok = b.tradable()
    names = [x["coin"] for x in sig["coins"] if x["coin"] not in slots(bk) and x["coin"] not in (bk.get("cut") or {})
             and x["coin"] in ok and mids.get(x["coin"])]
    if not names or free <= 0:
        return {}
    if usd < live.MIN_ORDER * 1.02:
        live.note(st, f"[폭락 되돌림] 신호 {len(names)}개지만 한 칸이 {usd:.1f}달러라 최소 주문({live.MIN_ORDER:.0f}달러)에 못 미쳐 사지 않음")
        return {}
    eq = b.equity()
    gross = sum(abs(q) * mids.get(c, 0.0) for c, q in b.positions().items())
    out = {}
    for c in names[:free]:
        core = listing.base(bk, c)
        x = usd if cap is None else min(usd, max(0.0, cap - core * mids[c]))
        if x < live.MIN_ORDER or gross + x > live.HARD_LEV * eq:
            continue
        gross += x
        out[c] = {"qty": 0.0, "want": x / mids[c], "base": float(((bk.get("hold") or {}).get(c) or {}).get("qty", 0.0)),
                  "entry": mids[c], "at": t.isoformat(timespec="seconds"),
                  "until": (t.replace(minute=0, second=0, microsecond=0) + timedelta(hours=HOLD_H)).isoformat()}
    return out


def rows(bk: dict, mids: dict) -> list[dict]:
    """화면용."""
    return [{"coin": c, "usd": round(s["qty"] * mids.get(c, s["entry"]), 2), "entry": s["entry"], "tp": s["entry"] * (1 + TP),
             "pnl_pct": round(mids[c] / s["entry"] - 1, 4) if mids.get(c) else None, "until": s["until"]}
            for c, s in (bk.get("dip") or {}).items()]
