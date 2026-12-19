"""코인 고르기 매매(펀딩 낮은 코인 롱·높은 코인 숏, 상대 강도)를 하이퍼리퀴드 자료로 다시 검증한다(모의투자 전 1단계).

바이낸스 검증(perp_bot/lab, fd_xs)에서 고른 숫자를 그대로 쓴다: 최근 3일 평균 펀딩으로 줄 세워
가장 낮은 20%는 롱, 가장 높은 20%는 숏(같은 금액), 매주 월요일(UTC 0시 = 한국 오전 9시) 다시 맞춤.
하이퍼리퀴드 자료에는 숫자를 맞추지 않았으므로 전 기간이 '처음 보는 시험'이다.

실제 계좌처럼 돌린다:
- 코인 후보 = 그 시점까지 30일 하루 평균 거래대금이 기준 이상이고 상장 30일이 지난 코인(상장 폐지된 코인 포함).
- 비용 = 수수료(시장가 0.045%, 지정가 0.015%) + 미끄러짐(거래대금이 작을수록 크게). 펀딩은 1시간마다 실제 값.
- 600달러 계좌, 주문 하나가 10달러보다 작으면 그 조정은 건너뛴다(하이퍼리퀴드 최소 주문).
- 배율 = 지난 90일 흔들림으로 연 30%에 맞추되 3배까지(바이낸스 검증의 '같은 위험' 비교와 같은 방식, 미리 알 수 있는 값만).
- 상장 폐지되면 마지막 종가로 정리한다.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import data as D

log = logging.getLogger(__name__)

CANDLES = D.ROOT / "hl" / "candles" / "all_1d.pkl"
TAKER, MAKER = 0.00045, 0.00015
MIN_ORDER = 10.0


@dataclass
class Params:
    look: int = 3            # 펀딩 평균 기간(일)
    frac: float = 0.2        # 위·아래 몇 %
    min_vol: float = 2e6     # 30일 하루 평균 거래대금 하한(달러)
    min_age: int = 30        # 상장 뒤 며칠부터
    fee: float = TAKER
    target_vol: float = 0.30
    max_lev: float = 3.0
    start_equity: float = 600.0
    coin_cap: float = 1.0    # 한 코인 비중 상한(한쪽 금액 대비 배수, 1 = 균등과 같음)
    short_stop: float | None = None  # 숏 코인이 주중 이만큼 오르면 그 주는 정리(예: 0.5 = +50%)
    signal: str = "funding"  # funding = 펀딩 낮은 코인 롱(fd_xs) · mom = 지난 look일 많이 오른 코인 롱(xs_mom)
    label: str = "기본"
    extra: dict = field(default_factory=dict)


def slip(ntl: float) -> float:
    """30일 하루 평균 거래대금에 따른 미끄러짐(한쪽)."""
    if ntl >= 100e6:
        return 0.0001
    if ntl >= 20e6:
        return 0.0003
    if ntl >= 5e6:
        return 0.0006
    return 0.0012


def load(refresh_candles: bool = False) -> dict[str, pd.DataFrame]:
    """일봉(close, volume, ntl30)과 하루 펀딩 합(fund)을 코인별 표로."""
    cand = pd.read_pickle(CANDLES)
    out = {}
    for c, df in cand.items():
        p = D.ROOT / "hl" / f"{c}_funding.pkl"
        if not p.exists():
            continue
        f = D.hl_funding(c, refresh=False)
        if not len(f):
            continue
        df = df.copy()
        df.index = df.index.floor("D")
        df = df[df.index < pd.Timestamp.now(tz="UTC").floor("D")]  # 아직 안 끝난 오늘 봉은 뺀다
        day = f.resample("D").sum(min_count=1)
        df["fund"] = day.reindex(df.index).fillna(0.0)
        df["ntl30"] = (df["close"] * df["volume"]).rolling(30, min_periods=20).mean()
        df["age"] = np.arange(len(df))
        out[c] = df
    return out


def panel(data: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    keys = ["close", "fund", "ntl30", "age"]
    return {k: pd.DataFrame({c: df[k] for c, df in data.items()}).sort_index() for k in keys}


def targets(P: dict[str, pd.DataFrame], p: Params) -> pd.DataFrame:
    """월요일마다 정한 목표 비중(롱 +, 숏 −, 한쪽 합 0.5). 그날 시가(=전날 종가)에 들어간다고 본다."""
    close, fund, ntl, age = P["close"], P["fund"], P["ntl30"], P["age"]
    if p.signal == "mom":   # 오른 코인이 롱이 되도록 부호를 뒤집어 '낮은 값 = 롱' 규칙을 같이 쓴다
        sig = -close.pct_change(p.look, fill_method=None).shift(1)       # 그 전날 종가까지의 수익
    else:
        sig = fund.rolling(p.look, min_periods=p.look).mean().shift(1)  # 그 전날까지의 펀딩
    ok = (ntl.shift(1) >= p.min_vol) & (age.shift(1) >= p.min_age) & close.shift(1).notna() & close.notna()
    W = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    mondays = close.index[close.index.dayofweek == 0]
    for t in mondays:
        s = sig.loc[t][ok.loc[t]].dropna()
        if len(s) < 10:
            continue
        k = max(1, int(len(s) * p.frac))
        r = s.rank(method="first")
        lo, hi = r[r <= k].index, r[r > len(s) - k].index
        W.loc[t, lo] = 0.5 / len(lo)
        W.loc[t, hi] = -0.5 / len(hi)
    W = W.loc[mondays]
    W = W.loc[(W != 0).any(axis=1)]
    return W


def _unlevered(P, W: pd.DataFrame, p: Params) -> pd.Series:
    """배율 1에서 주간 다시 맞춤의 하루 수익(비용·펀딩 포함). 배율을 정하는 데만 쓴다."""
    close, fund = P["close"], P["fund"]
    ret = close.pct_change(fill_method=None).fillna(0.0)
    held = W.reindex(close.index).ffill().fillna(0.0)
    cost = W.diff().abs().fillna(W.abs()).reindex(close.index).fillna(0.0) * (p.fee + 0.0005)
    r = (held * ret).sum(axis=1) - (held * fund).sum(axis=1) - cost.sum(axis=1)
    return r[r.index >= W.index[0]]


def simulate(P, p: Params) -> dict:
    """달러 단위 시뮬레이션. 코인 수량을 들고 가고, 월요일에 목표로 다시 맞춘다."""
    close, fund, ntl = P["close"], P["fund"], P["ntl30"]
    W = targets(P, p)
    if W.empty:
        return {}
    if p.coin_cap < 1.0:  # 균등보다 작게 상한을 둘 일은 없으므로 1이면 아무것도 안 한다
        W = W.clip(lower=-p.coin_cap, upper=p.coin_cap)
    un = _unlevered(P, W, p)
    vol = un.rolling(90, min_periods=30).std().shift(1) * math.sqrt(365)
    lev = (p.target_vol / vol).clip(upper=p.max_lev).fillna(1.0)

    days = close.index[close.index >= W.index[0]]
    eq = p.start_equity
    qty: dict[str, float] = {}          # 코인 수량(+ 롱, − 숏)
    entry_px: dict[str, float] = {}
    rows, trades = [], []
    last_px = close.ffill()
    for t in days:
        px = close.loc[t]
        # 1) 상장 폐지·자료 끝: 마지막 종가로 정리
        for c in list(qty):
            if pd.isna(px.get(c)):
                lp = last_px.loc[t, c]
                eq -= abs(qty[c] * lp) * (p.fee + slip(0))
                trades.append((t, c, "폐지 정리", -qty[c] * lp))
                del qty[c]
        # 2) 월요일 다시 맞춤(전날 종가 = 이날 시가로 체결)
        if t in W.index:
            prev = close.shift(1).loc[t]
            L = float(lev.get(t, 1.0))
            tgt = W.loc[t] * eq * L
            for c in set(tgt[tgt != 0].index) | set(qty):
                pp = prev.get(c)
                if pd.isna(pp) or pp <= 0:
                    continue
                want = float(tgt.get(c, 0.0))
                have = qty.get(c, 0.0) * pp
                d = want - have
                if abs(d) < MIN_ORDER and want != 0:
                    continue
                if want == 0 and have == 0:
                    continue
                cst = abs(d) * (p.fee + slip(float(ntl.shift(1).loc[t].get(c, 0) or 0)))
                eq -= cst
                trades.append((t, c, "맞춤", d))
                nq = want / pp
                if abs(nq) < 1e-12:
                    qty.pop(c, None)
                    entry_px.pop(c, None)
                else:
                    if c not in qty or np.sign(qty[c]) != np.sign(nq):
                        entry_px[c] = pp
                    qty[c] = nq
        # 3) 하루 손익: 가격 + 펀딩(롱이 양수 펀딩을 낸다)
        prev = close.shift(1).loc[t]
        pnl = fpnl = 0.0
        lp_, sp_ = 0.0, 0.0
        for c, q in list(qty.items()):
            a, b = prev.get(c), px.get(c)
            if pd.isna(a) or pd.isna(b):
                continue
            g = q * (b - a)
            f = -q * a * float(fund.loc[t].get(c, 0.0) or 0.0)
            pnl += g
            fpnl += f
            if q > 0:
                lp_ += g + f
            else:
                sp_ += g + f
            # 숏 급등 정리(선택)
            if p.short_stop and q < 0 and b >= entry_px.get(c, a) * (1 + p.short_stop):
                eq -= abs(q * b) * (p.fee + slip(0))
                trades.append((t, c, "숏 손절", -q * b))
                del qty[c]
        eq += pnl + fpnl
        gross = sum(abs(q * px.get(c)) for c, q in qty.items() if not pd.isna(px.get(c)))
        rows.append({"t": t, "equity": eq, "price": pnl, "funding": fpnl, "long": lp_, "short": sp_,
                     "gross_lev": gross / eq if eq > 0 else np.nan, "n": len(qty)})
        if eq <= 0:
            break
    df = pd.DataFrame(rows).set_index("t")
    return {"daily": df, "trades": trades, "weights": W, "lev": lev}


def stats(df: pd.DataFrame) -> dict:
    eq = df["equity"]
    r = eq.pct_change().fillna(eq.iloc[0] / 600 - 1)
    yrs = len(r) / 365
    sh = r.mean() / r.std() * math.sqrt(365) if r.std() > 0 else float("nan")
    return {"sharpe": round(sh, 2), "t": round(sh * math.sqrt(yrs), 2), "cagr": round((eq.iloc[-1] / 600) ** (1 / yrs) - 1, 3),
            "mdd": round(float((eq / eq.cummax() - 1).min()), 3), "final": round(float(eq.iloc[-1]), 1), "years": round(yrs, 2)}


def report(res: dict) -> dict:
    df = res["daily"]
    tr = pd.DataFrame(res["trades"], columns=["t", "coin", "why", "usd"])
    by_year = df["equity"].resample("YE").last()
    start = pd.concat([pd.Series([600.0], index=[df.index[0]]), by_year]).shift(1).iloc[1:]
    yr = (by_year / start.values - 1).round(3)
    out = stats(df)
    out.update({
        "years_ret": {str(k.year): float(v) for k, v in yr.items()},
        "price_usd": round(df["price"].sum(), 1), "funding_usd": round(df["funding"].sum(), 1),
        "long_usd": round(df["long"].sum(), 1), "short_usd": round(df["short"].sum(), 1),
        "cost_usd": round(float(600 + df["price"].sum() + df["funding"].sum() - df["equity"].iloc[-1]), 1),
        "avg_coins": round(df["n"].mean(), 1), "avg_lev": round(df["gross_lev"].mean(), 2),
        "trades": len(tr), "skipped_small": None,
        "worst_week": round(float(df["equity"].resample("W-SUN").last().pct_change().min()), 3),
    })
    return out
