"""역발상·특이 패턴 매매법을 하이퍼리퀴드 코인 200개(상장 폐지·새 상장 포함)로 검증한다.

    python -m perp_bot.lab.contra

규칙(모두 같은 조건):
- 그날 종가에 정한 비중을 다음 날 들고 있는다(미리 알 수 있는 값만). 비용 = 바뀐 비중 × (시장가 0.045% + 거래대금별 미끄러짐),
  펀딩 = 롱이 양수 펀딩을 낸다. 후보 = 30일 하루 평균 거래대금 200만 달러 이상(새 상장 전략만 상장 나이 조건이 다르다).
- 숫자(변형)는 2023~2024년(고르는 기간)에서만 고르고, 2025~2026년(처음 보는 시험)은 고른 숫자 그대로 본다.
- 비중 합: 롱·숏 각각 계좌의 절반(한쪽만이면 전부). 성적은 배율 1 기준(변동성 맞추기 전).
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from . import hl_xs as H

SPLIT = pd.Timestamp("2025-01-01", tz="UTC")
MIN_VOL = 2e6


def _cost_rate(ntl: pd.DataFrame) -> pd.DataFrame:
    s = pd.DataFrame(0.0012, index=ntl.index, columns=ntl.columns)
    s = s.mask(ntl >= 5e6, 0.0006).mask(ntl >= 20e6, 0.0003).mask(ntl >= 100e6, 0.0001)
    return s + H.TAKER


def run(P: dict, W: pd.DataFrame) -> pd.DataFrame:
    """W(날짜 × 코인) = 그날 종가에 정한 비중. 하루 순수익·가격·펀딩·비용·롱·숏."""
    close, fund, ntl = P["close"], P["fund"], P["ntl30"]
    W = W.reindex(index=close.index, columns=close.columns).fillna(0.0)
    W = W.where(close.notna(), 0.0)                       # 자료가 없는 날(폐지 뒤)은 못 든다
    held = W.shift(1).fillna(0.0)
    ret = close.pct_change(fill_method=None).fillna(0.0)
    price = held * ret
    fpay = held * fund.fillna(0.0)
    cost = (W - W.shift(1).fillna(0.0)).abs().shift(1).fillna(0.0) * _cost_rate(ntl.shift(1).fillna(0.0))
    net = price - fpay - cost
    return pd.DataFrame({"net": net.sum(axis=1), "price": price.sum(axis=1), "fund": -fpay.sum(axis=1),
                         "cost": cost.sum(axis=1), "long": net.where(held > 0, 0).sum(axis=1),
                         "short": net.where(held < 0, 0).sum(axis=1), "n": (held != 0).sum(axis=1)})


def ok_mask(P: dict, min_age: int = 30) -> pd.DataFrame:
    return (P["ntl30"] >= MIN_VOL) & (P["age"] >= min_age) & P["close"].notna()


def rank_ls(score: pd.DataFrame, ok: pd.DataFrame, frac: float = 0.2, long_high: bool = True, weekly: bool = True,
            long_only: bool = False, short_only: bool = False, min_n: int = 10) -> pd.DataFrame:
    """점수 높은(long_high) 쪽 롱·반대쪽 숏, 매주 월요일(또는 매일) 정하고 그동안 유지."""
    sc = score.where(ok)
    days = sc.index[sc.index.dayofweek == 0] if weekly else sc.index
    rows = {}
    for t in days:
        r = sc.loc[t].dropna()
        w = pd.Series(0.0, index=sc.columns)
        if len(r) >= min_n:
            k = max(1, int(len(r) * frac))
            o = r.sort_values(ascending=not long_high)
            top, bot = o.index[:k], o.index[-k:]
            if not short_only:
                w[top] = (1.0 if long_only else 0.5) / k
            if not long_only:
                w[bot] = -(1.0 if short_only else 0.5) / k
        rows[t] = w
    W = pd.DataFrame(rows).T
    return W.reindex(score.index).ffill().fillna(0.0) if weekly else W


def event(sig: pd.DataFrame, hold: int, side: float, max_coins: int = 10) -> pd.DataFrame:
    """sig 참인 날 종가에 들어가 hold일 들고 나온다(겹치면 한 번만). 동시에 최대 max_coins개, 같은 몫."""
    on = sig.fillna(False).astype(bool)
    held = on.copy()
    for i in range(1, hold):
        held = held | on.shift(i, fill_value=False)
    n = held.sum(axis=1).clip(lower=max_coins)
    return held.astype(float).div(n, axis=0) * side


# ---------------------------------------------------------------- 매매법
def new_listing_short(P, days=30, wait=1):
    """새로 상장한 코인 숏: 상장 wait일 뒤부터 days일까지 숏(같은 몫, 최대 10개). 거래대금 조건은 30일 평균 대신 7일 평균."""
    close, age = P["close"], P["age"]
    vol7 = P["ntl1"].rolling(7, min_periods=1).mean().shift(0)
    sig = (age >= wait) & (age < days) & close.notna() & (vol7.fillna(0) >= MIN_VOL)
    n = sig.sum(axis=1).clip(lower=10)
    return -sig.astype(float).div(n, axis=0)


def lottery(P, look=30, frac=0.2):
    """'로또' 코인 피하기: 지난 look일 가장 크게 뛴 하루(최대 일간 수익)가 큰 코인 숏, 작은 코인 롱."""
    mx = P["close"].pct_change(fill_method=None).rolling(look, min_periods=look // 2).max()
    return rank_ls(mx, ok_mask(P), frac, long_high=False)


def low_vol(P, look=30, frac=0.2):
    """저변동성 이상현상: 흔들림 작은 코인 롱, 큰 코인 숏."""
    v = P["close"].pct_change(fill_method=None).rolling(look, min_periods=look // 2).std()
    return rank_ls(v, ok_mask(P), frac, long_high=False)


def long_reversal(P, look=180, frac=0.2):
    """긴 기간 역발상: 지난 look일 가장 많이 빠진 코인 롱, 가장 많이 오른 코인 숏."""
    r = P["close"].pct_change(look, fill_method=None)
    return rank_ls(r, ok_mask(P, min_age=look), frac, long_high=False)


def capitulation(P, drop=-0.30, fz=-0.0005, hold=7):
    """항복 매수: 7일에 drop 이상 빠지고, 그날 펀딩 합이 fz 이하(숏 쏠림)면 롱 hold일."""
    r7 = P["close"].pct_change(7, fill_method=None)
    sig = (r7 <= drop) & (P["fund"] <= fz) & ok_mask(P)
    return event(sig, hold, +1.0)


def euphoria_short(P, rise=0.50, fz=0.001, hold=7):
    """과열 숏: 7일에 rise 이상 오르고 그날 펀딩 합이 fz 이상(롱 쏠림)이면 숏 hold일."""
    r7 = P["close"].pct_change(7, fill_method=None)
    sig = (r7 >= rise) & (P["fund"] >= fz) & ok_mask(P)
    return event(sig, hold, -1.0)


def volume_climax(P, mult=5.0, up=0.15, hold=5):
    """거래량 절정 반전: 하루 거래대금이 30일 평균의 mult배 이상이고 그날 up 이상 올랐으면 숏 hold일."""
    ntl1 = P["ntl1"]
    r1 = P["close"].pct_change(fill_method=None)
    sig = (ntl1 >= mult * P["ntl30"].shift(1)) & (r1 >= up) & ok_mask(P)
    return event(sig, hold, -1.0)


def btc_crash_alts(P, drop=-0.05, hold=3, top=10):
    """BTC 급락 다음 날 큰 알트 사기: BTC가 하루 drop 이상 빠지면 거래대금 상위 top개 알트를 hold일 롱."""
    btc = P["close"]["BTC"].pct_change(fill_method=None)
    ok = ok_mask(P)
    big = P["ntl30"].where(ok).rank(axis=1, ascending=False) <= top + 1
    big = big & (P["close"].columns != "BTC")
    sig = big.mul((btc <= drop).values, axis=0)
    return event(sig, hold, +1.0, max_coins=top)


def weekend_btc(P, weekend=True):
    """주말 효과: BTC를 주말(토·일)에만(또는 평일에만) 롱."""
    idx = P["close"].index
    nxt = (idx + pd.Timedelta(days=1)).dayofweek          # 비중은 다음 날 들고 있으므로 다음 날 요일로
    on = np.isin(nxt, [5, 6]) if weekend else ~np.isin(nxt, [5, 6])
    W = pd.DataFrame(0.0, index=idx, columns=P["close"].columns)
    W["BTC"] = on.astype(float)
    return W


def month_turn_btc(P, days=3):
    """월말·월초 효과: 매달 마지막 날부터 days일 동안만 BTC 롱."""
    idx = P["close"].index
    nxt = idx + pd.Timedelta(days=1)
    on = (nxt.day <= days - 1) | (nxt.is_month_end)
    W = pd.DataFrame(0.0, index=idx, columns=P["close"].columns)
    W["BTC"] = np.asarray(on, dtype=float)
    return W


STRATS = {
    "new_listing_short": ("새로 상장한 코인 숏", new_listing_short, [{"days": 14}, {"days": 30}, {"days": 60}]),
    "lottery": ("'로또' 코인 숏(최대 일간 급등 큰 코인 숏·작은 코인 롱)", lottery, [{"look": 14}, {"look": 30}, {"look": 60}]),
    "low_vol": ("저변동성 코인 롱·고변동성 숏", low_vol, [{"look": 14}, {"look": 30}, {"look": 90}]),
    "long_reversal": ("긴 기간 역발상(많이 빠진 코인 롱·많이 오른 코인 숏)", long_reversal, [{"look": 90}, {"look": 180}, {"look": 365}]),
    "capitulation": ("항복 매수(7일 급락 + 숏 쏠림 펀딩 → 롱)", capitulation,
                     [{"drop": -0.25}, {"drop": -0.35}, {"drop": -0.25, "fz": -0.002}]),
    "euphoria_short": ("과열 숏(7일 급등 + 롱 쏠림 펀딩 → 숏)", euphoria_short,
                       [{"rise": 0.4}, {"rise": 0.6}, {"rise": 0.4, "fz": 0.003}]),
    "volume_climax": ("거래량 절정 반전(거래대금 폭증 + 급등 → 숏)", volume_climax,
                      [{"mult": 4.0}, {"mult": 6.0}, {"mult": 4.0, "up": 0.25}]),
    "btc_crash_alts": ("BTC 급락 다음 날 큰 알트 롱", btc_crash_alts, [{"drop": -0.04}, {"drop": -0.06}, {"drop": -0.04, "hold": 7}]),
    "weekend_btc": ("BTC 주말만 롱(달력 효과)", weekend_btc, [{"weekend": True}, {"weekend": False}]),
    "month_turn_btc": ("BTC 월말·월초만 롱(달력 효과)", month_turn_btc, [{"days": 3}, {"days": 5}]),
}


def load() -> dict:
    data = H.load()
    P = H.panel(data)
    P["ntl1"] = pd.DataFrame({c: df["close"] * df["volume"] for c, df in data.items()}).sort_index()
    return P


def stats(r: pd.Series) -> dict:
    r = r.dropna()
    if len(r) < 60 or r.std() == 0:
        return {"sharpe": float("nan"), "t": float("nan"), "ann": float("nan"), "mdd": float("nan")}
    sh = r.mean() / r.std() * math.sqrt(365)
    eq = (1 + r).cumprod()
    return {"sharpe": round(sh, 2), "t": round(sh * math.sqrt(len(r) / 365), 2), "ann": round(r.mean() * 365, 3),
            "mdd": round(float((eq / eq.cummax() - 1).min()), 3)}


def evaluate(P: dict, keys=None) -> list[dict]:
    out = []
    start = P["close"].index[0] + pd.Timedelta(days=60)
    for key, (name, fn, grid) in STRATS.items():
        if keys and key not in keys:
            continue
        runs = []
        for p in grid:
            d = run(P, fn(P, **p))
            d = d[d.index >= start]
            runs.append((p, d, stats(d["net"][d.index < SPLIT]), stats(d["net"][d.index >= SPLIT])))
        best = max(runs, key=lambda x: -9 if math.isnan(x[2]["sharpe"]) else x[2]["sharpe"])
        p, d, is_, oos = best
        o = d[d.index >= SPLIT]
        out.append({"key": key, "name": name, "chosen": p, "is": is_, "oos": oos,
                    "oos_all_variants": [r[3]["sharpe"] for r in runs],
                    "oos_parts": {k: round(float(o[k].mean() * 365), 3) for k in ("price", "fund", "cost", "long", "short")},
                    "oos_years": {int(y): round(float(v), 3) for y, v in o["net"].groupby(o.index.year).sum().items()},
                    "avg_n": round(float(d["n"].mean()), 1)})
    return out


def main() -> None:
    P = load()
    for r in evaluate(P):
        print(f"\n{r['name']} [{r['key']}] 고른 숫자 {r['chosen']} · 평균 보유 {r['avg_n']}개")
        print(f"  고르는 기간 2023~2024: {r['is']}")
        print(f"  처음 보는 시험 2025~2026: {r['oos']} · 연도 {r['oos_years']}")
        print(f"  시험 기간 변형별 샤프 {r['oos_all_variants']} · 1년 기준 가격/펀딩/비용/롱/숏 {r['oos_parts']}")


if __name__ == "__main__":
    main()
