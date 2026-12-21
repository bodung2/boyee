"""전략 실험실의 매매법 목록. 결과를 보기 전에 규칙과 시험할 숫자(변형)를 모두 여기 고정하고, 전부 보고한다.

새 매매법이나 변형을 더할 때는 since(등록일)를 그날로 적는다. 등록일 뒤의 성적은 '등록 뒤 성적'으로 따로
보여 준다(그날 이후 데이터는 규칙을 고를 때 쓰지 않았으므로 가장 정직한 성적).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

import numpy as np
import pandas as pd

from . import data as D
from . import ind
from .engine import Result, bracket, run_trades, run_weights

REG0 = "2026-12-10"     # 첫 등록일


# ---------------------------------------------------------------- 데이터 묶음
class Ctx:
    """한 번 받은 데이터는 여러 전략이 같이 쓴다."""

    def __init__(self, refresh: bool = True):
        self.refresh = refresh
        self._bars: dict = {}
        self._fund: dict = {}
        self._spot: dict = {}
        self._hlf: dict = {}

    def universe(self, u) -> tuple:
        return {"broad": D.BROAD, "majors": D.MAJORS, "bot": ("BTC", "ETH", "SOL"), "btc": ("BTC",),
                "carry": CARRY}.get(u, u) if isinstance(u, str) else tuple(u)

    def bars(self, tf: str, u) -> dict[str, pd.DataFrame]:
        out = {}
        for s in self.universe(u):
            key = (tf, s)
            if key not in self._bars:
                try:
                    df = D.klines(s, tf, refresh=self.refresh)
                except Exception:  # noqa: BLE001
                    df = pd.DataFrame()
                self._bars[key] = df
            df = self._bars[key]
            if len(df) >= 200:
                out[s] = df
        return out

    def fund(self, u) -> dict[str, pd.Series]:
        out = {}
        for s in self.universe(u):
            if s not in self._fund:
                try:
                    self._fund[s] = D.funding(s, refresh=self.refresh)
                except Exception:  # noqa: BLE001
                    self._fund[s] = pd.Series(dtype=float)
            if len(self._fund[s]):
                out[s] = self._fund[s]
        return out

    def hl_fund(self, u) -> dict[str, pd.Series]:
        out = {}
        for s in self.universe(u):
            if s not in self._hlf:
                self._hlf[s] = D.hl_funding(s, refresh=self.refresh)
            if len(self._hlf[s]):
                out[s] = self._hlf[s]
        return out

    def spot(self, tf: str, u) -> dict[str, pd.DataFrame]:
        out = {}
        for s in self.universe(u):
            key = (tf, s)
            if key not in self._spot:
                try:
                    self._spot[key] = D.klines(s, tf, "spot", refresh=self.refresh)
                except Exception:  # noqa: BLE001
                    self._spot[key] = pd.DataFrame()
            if len(self._spot[key]) >= 200:
                out[s] = self._spot[key]
        return out


CARRY = ("BTC", "ETH", "SOL", "XRP", "DOGE", "BNB", "ADA", "LINK", "LTC", "AVAX")


# ---------------------------------------------------------------- 도우미
def ew(data: dict[str, pd.DataFrame], sig: dict[str, pd.Series], gross: float = 1.0) -> dict[str, pd.Series]:
    """코인마다 같은 몫(계좌 ÷ 그때 거래 가능한 코인 수)에 신호(−1~+1)를 곱한 비중."""
    if not sig:
        return {}
    avail = pd.concat({k: data[k]["close"] for k in sig}, axis=1).notna()
    n = avail.sum(axis=1).clip(lower=1)
    S = pd.concat(sig, axis=1).reindex(avail.index).fillna(0.0)
    W = S.div(n, axis=0) * gross
    return {k: W[k].reindex(data[k].index).fillna(0.0) for k in sig}


def day_end_hold(idx: pd.DatetimeIndex) -> np.ndarray:
    """i봉 종가 신호 → i+1봉에 들어가 그날(UTC) 마지막 봉에 나오면 몇 봉인가. 마지막 봉 신호는 0."""
    day = idx.floor("D")
    s = pd.Series(np.arange(len(idx)), index=idx)
    last = s.groupby(day).transform("max").values
    return (last - np.arange(len(idx))).astype(int)


def first_per_day(sig: pd.Series) -> pd.Series:
    s = sig.fillna(False).astype(bool)
    return s & (s.astype(int).groupby(s.index.floor("D")).cumsum() == 1)


def weekly(data: dict[str, pd.DataFrame], score: dict[str, pd.Series], frac: float = 0.2, long_short: bool = True,
           highest_long: bool = True, min_coins: int = 8, gate: pd.Series | None = None) -> dict[str, pd.Series]:
    """매주 월요일(UTC) 종가에 점수로 줄 세워 위 frac은 롱, 아래 frac은 숏(highest_long=False면 반대).
    롱·숏 각각 계좌의 절반(롱만이면 전부). gate가 거짓인 날은 롱을 비운다."""
    sc = pd.concat(score, axis=1)
    sc = sc[sc.index.dayofweek == 0]
    rows = {}
    for t, r in sc.iterrows():
        r = r.dropna()
        if len(r) < min_coins:
            rows[t] = pd.Series(0.0, index=sc.columns)
            continue
        k = max(1, int(round(len(r) * frac)))
        order = r.sort_values(ascending=not highest_long)
        top, bot = order.index[:k], order.index[-k:]
        w = pd.Series(0.0, index=sc.columns)
        ok = True if gate is None else bool(gate.reindex([t]).fillna(False).iloc[0])
        if long_short:
            if ok:
                w[top] = 0.5 / k
            w[bot] = -0.5 / k
        elif ok:
            w[top] = 1.0 / k
        rows[t] = w
    W = pd.DataFrame(rows).T.sort_index()
    out = {}
    for k in score:
        idx = data[k].index
        out[k] = W[k].reindex(idx.union(W.index)).ffill().reindex(idx).fillna(0.0) if k in W else pd.Series(0.0, idx)
    return out


def daily_funding(f: pd.Series, idx: pd.DatetimeIndex) -> pd.Series:
    return f.groupby(f.index.floor("D")).sum().reindex(idx).fillna(0.0)


def trades_from(fn: Callable[[pd.DataFrame], tuple], data: dict[str, pd.DataFrame]) -> dict[str, list]:
    out = {}
    for k, df in data.items():
        args = fn(df)
        out[k] = bracket(df, *args)
    return out


# ================================================================= 1. 추세 추종
def tr_tsmom(ctx, n):
    data = ctx.bars("1d", "broad")
    sig = {k: np.sign(df["close"] / df["close"].shift(n) - 1).fillna(0.0) for k, df in data.items()}
    return run_weights(data, ew(data, sig), ctx.fund("broad"))


def tr_ma(ctx, f, s):
    data = ctx.bars("1d", "broad")
    sig = {k: np.sign(ind.ema(df["close"], f) - ind.ema(df["close"], s)).fillna(0.0) for k, df in data.items()}
    return run_weights(data, ew(data, sig), ctx.fund("broad"))


def tr_donchian(ctx, n):
    data = ctx.bars("1d", "broad")
    sig = {}
    for k, df in data.items():
        c = df["close"]
        hi, lo = df["high"].rolling(n).max().shift(1), df["low"].rolling(n).min().shift(1)
        xhi, xlo = df["high"].rolling(n // 2).max().shift(1), df["low"].rolling(n // 2).min().shift(1)
        sig[k] = pd.Series(ind.state(ind.b(c > hi), ind.b(c < xlo), ind.b(c < lo), ind.b(c > xhi)), index=df.index)
    return run_weights(data, ew(data, sig), ctx.fund("broad"))


def tr_bot(ctx, th, tf="4h"):
    from ..config import BotConfig
    from ..strategy import indicators
    c = BotConfig()
    data = ctx.bars(tf, "majors")
    sig = {}
    for k, df in data.items():
        x = indicators(df, c)
        sig[k] = pd.Series(ind.state(ind.b((x["x"] > th) & (x["close"] > x["ema"])), ind.b(x["x"] < 0),
                                     ind.b((x["x"] < -th) & (x["close"] < x["ema"])), ind.b(x["x"] > 0)), index=df.index)
    return run_weights(data, ew(data, sig), ctx.fund("majors"))


# ================================================================= 2. 역추세
def mr_rsi2(ctx, th):
    data = ctx.bars("1d", "broad")
    sig = {}
    for k, df in data.items():
        c = df["close"]
        r2, s200, s5 = ind.rsi(c, 2), ind.sma(c, 200), ind.sma(c, 5)
        sig[k] = pd.Series(ind.state(ind.b((r2 < th) & (c > s200)), ind.b(c > s5),
                                     ind.b((r2 > 100 - th) & (c < s200)), ind.b(c < s5)), index=df.index)
    return run_weights(data, ew(data, sig), ctx.fund("broad"))


def mr_bb(ctx, k, tf="4h"):
    data = ctx.bars(tf, "broad")
    sig = {}
    for s, df in data.items():
        c = df["close"]
        m, sd = ind.sma(c, 20), c.rolling(20).std()
        sig[s] = pd.Series(ind.state(ind.b(c < m - k * sd), ind.b(c >= m), ind.b(c > m + k * sd), ind.b(c <= m)),
                           index=df.index)
    return run_weights(data, ew(data, sig), ctx.fund("broad"))


def mr_crash(ctx, k, hold=3):
    data = ctx.bars("1d", "broad")
    sig = {}
    for s, df in data.items():
        r = df["close"].pct_change()
        z = r / r.rolling(20).std().shift(1)
        raw = pd.Series(np.where(z < -k, 1.0, np.where(z > k, -1.0, 0.0)), index=df.index)
        sig[s] = ind.hold_for(raw, hold)
    return run_weights(data, ew(data, sig), ctx.fund("broad"))


def mr_xsrev(ctx, look):
    data = ctx.bars("1d", "broad")
    score = {k: df["close"].pct_change(look) for k, df in data.items()}
    return run_weights(data, weekly(data, score, highest_long=False), ctx.fund("broad"))


def mr_z1h(ctx, z):
    data = ctx.bars("1h", "broad")
    sig = {}
    for s, df in data.items():
        c = df["close"]
        m, sd = ind.sma(c, 48), c.rolling(48).std()
        sig[s] = pd.Series(ind.state(ind.b(c < m - z * sd), ind.b(c >= m), ind.b(c > m + z * sd), ind.b(c <= m),
                                     max_hold=48), index=df.index)
    return run_weights(data, ew(data, sig), ctx.fund("broad"))


# ================================================================= 3. 스윙(며칠~몇 주)
def _pullback_cond(df, th):
    c = df["close"]
    x, e50, r3 = ind.trend_x(c), ind.ema(c, 50), ind.rsi(c, 3)
    return c, x, e50, r3, (x > 0.5) & (c > e50) & (r3 < th), (x < -0.5) & (c < e50) & (r3 > 100 - th)


def sw_pullback(ctx, th):
    data = ctx.bars("1d", "broad")
    sig = {}
    for k, df in data.items():
        c, x, e50, r3, el, es = _pullback_cond(df, th)
        sig[k] = pd.Series(ind.state(ind.b(el), ind.b(r3 > 70), ind.b(es), ind.b(r3 < 30), max_hold=10), index=df.index)
    return run_weights(data, ew(data, sig), ctx.fund("broad"))


def sw_ndown(ctx, n):
    data = ctx.bars("1d", "broad")
    sig = {}
    for k, df in data.items():
        c = df["close"]
        d = c.diff()
        downs = (d < 0).astype(int).rolling(n).sum() == n
        ups = (d > 0).astype(int).rolling(n).sum() == n
        s100, s5 = ind.sma(c, 100), ind.sma(c, 5)
        sig[k] = pd.Series(ind.state(ind.b(downs & (c > s100)), ind.b(c > s5), ind.b(ups & (c < s100)), ind.b(c < s5),
                                     max_hold=10), index=df.index)
    return run_weights(data, ew(data, sig), ctx.fund("broad"))


def sw_bracket(ctx, rr):
    data = ctx.bars("1d", "broad")

    def f(df):
        c, x, e50, r3, el, es = _pullback_cond(df, 20)
        a = ind.atr(df)
        side = np.where(ind.b(el), 1, np.where(ind.b(es), -1, 0))
        stop = (c - side * 2 * a).values
        tgt = (c + side * rr * 2 * a).values
        return side != 0, side, stop, tgt, 15
    return run_trades(data, trades_from(f, data), ctx.fund("broad"))


def sw_weekly_trend(ctx, n):
    """주봉 추세 방향으로만, 일봉 n일 신고가(신저가)에서 진입. 주봉 추세가 꺾이면 정리."""
    data = ctx.bars("1d", "broad")
    sig = {}
    for k, df in data.items():
        c = df["close"]
        wk = c.resample("W-SUN").last()
        wtrend = np.sign(wk - wk.ewm(span=10, adjust=False, min_periods=10).mean())
        wt = wtrend.shift(1).reindex(c.index.union(wk.index)).ffill().reindex(c.index)   # 지난주까지 확정된 주봉
        hi, lo = df["high"].rolling(n).max().shift(1), df["low"].rolling(n).min().shift(1)
        sig[k] = pd.Series(ind.state(ind.b((wt > 0) & (c > hi)), ind.b(wt <= 0), ind.b((wt < 0) & (c < lo)),
                                     ind.b(wt >= 0)), index=df.index)
    return run_weights(data, ew(data, sig), ctx.fund("broad"))


# ================================================================= 4. 데이트레이딩(그날 안에 정리)
def dt_orb(ctx, hours):
    data = ctx.bars("15m", "majors")

    def f(df):
        idx = df.index
        day = idx.floor("D")
        in_rng = (idx - day) < pd.Timedelta(hours=hours)
        hi = df["high"].where(in_rng).groupby(day).transform("max")
        lo = df["low"].where(in_rng).groupby(day).transform("min")
        c = df["close"]
        after = ~in_rng
        up, dn = after & (c > hi), after & (c < lo)
        first = first_per_day(up | dn)
        side = np.where(ind.b(first & up), 1, np.where(ind.b(first & dn), -1, 0))
        mid = ((hi + lo) / 2).values
        hold = day_end_hold(idx)
        return (side != 0) & (hold > 0), side, mid, np.full(len(df), np.nan), hold
    return run_trades(data, trades_from(f, data), ctx.fund("majors"))


def dt_prevday(ctx, stop_atr):
    data = ctx.bars("1h", "majors")

    def f(df):
        idx = df.index
        day = idx.floor("D")
        d = df.resample("D").agg({"high": "max", "low": "min"})
        pdh = d["high"].shift(1).reindex(day).values
        pdl = d["low"].shift(1).reindex(day).values
        c = df["close"].values
        a = ind.atr(df, 24).values
        up, dn = c > pdh, c < pdl
        first = first_per_day(pd.Series(up | dn, index=idx)).values
        side = np.where(first & up, 1, np.where(first & dn, -1, 0))
        stop = c - side * stop_atr * a
        hold = day_end_hold(idx)
        return (side != 0) & (hold > 0), side, stop, np.full(len(df), np.nan), hold
    return run_trades(data, trades_from(f, data), ctx.fund("majors"))


SESSIONS = {"asia": (0, 8), "europe": (8, 13), "us": (13, 21), "late": (21, 24)}
SESSION_NAME = {"asia": "아시아(한국 9~17시)", "europe": "유럽(17~22시)", "us": "미국(22~06시)", "late": "미국 마감 뒤(06~09시)"}


def dt_session(ctx, session):
    """그 시간대에만 들고 있는다. 롱·숏 방향은 고르는 기간(~2023) 평균 수익의 부호로 정한다."""
    from .engine import SPLIT
    data = ctx.bars("1h", "majors")
    a, z = SESSIONS[session]
    rets, inside = [], {}
    for k, df in data.items():
        nxt = (df.index + pd.Timedelta(hours=1)).hour     # 다음 봉(들고 있을 봉)의 시각
        inside[k] = (nxt >= a) & (nxt < z)
        r = df["close"].pct_change().shift(-1)
        sel = inside[k] & (df.index < SPLIT)
        rets.append(r[sel])
    d = 1.0 if pd.concat(rets).mean() >= 0 else -1.0
    sig = {k: pd.Series(np.where(inside[k], d, 0.0), index=df.index) for k, df in data.items()}
    return run_weights(data, ew(data, sig), ctx.fund("majors"))


def dt_vwap(ctx, k):
    data = ctx.bars("15m", "majors")

    def f(df):
        idx = df.index
        day = idx.floor("D")
        tp = (df["high"] + df["low"] + df["close"]) / 3
        v = df["volume"]
        vwap = (tp * v).groupby(day).cumsum() / v.groupby(day).cumsum()
        dc = df["close"].resample("D").last()
        sd = dc.pct_change(fill_method=None).rolling(20).std().shift(1).reindex(day).values
        nth = pd.Series(1, index=idx).groupby(day).cumsum().values
        frac = nth / 96
        band = vwap.values * k * sd * np.sqrt(frac)
        c = df["close"].values
        lo_, hi_ = vwap.values - band, vwap.values + band
        side = np.where(c < lo_, 1, np.where(c > hi_, -1, 0))
        tgt = vwap.values
        stop = c - side * 1.5 * np.abs(tgt - c)
        hold = day_end_hold(idx)
        return (side != 0) & (hold > 0) & ~np.isnan(sd), side, stop, tgt, hold
    return run_trades(data, trades_from(f, data), ctx.fund("majors"))


# ================================================================= 5. 단타(스캘핑, 5분 봉)
def sc_bb(ctx, k):
    data = ctx.bars("5m", "majors")

    def f(df):
        c = df["close"]
        m, sd = ind.sma(c, 20), c.rolling(20).std()
        side = np.where(ind.b(c < m - k * sd), 1, np.where(ind.b(c > m + k * sd), -1, 0))
        tgt = m.values
        stop = (c - (m - c)).values
        return side != 0, side, stop, tgt, 12
    return run_trades(data, trades_from(f, data), ctx.fund("majors"))


def sc_break(ctx, look):
    data = ctx.bars("5m", "majors")

    def f(df):
        c = df["close"]
        hi, lo = df["high"].rolling(look).max().shift(1), df["low"].rolling(look).min().shift(1)
        vol_ok = df["volume"] > 2 * df["volume"].rolling(288).mean().shift(1)
        a = ind.atr(df)
        side = np.where(ind.b((c > hi) & vol_ok), 1, np.where(ind.b((c < lo) & vol_ok), -1, 0))
        return side != 0, side, (c - side * a).values, (c + side * 1.5 * a).values, 12
    return run_trades(data, trades_from(f, data), ctx.fund("majors"))


def sc_flow(ctx, th, follow):
    data = ctx.bars("5m", "majors")
    sig = {}
    for k, df in data.items():
        v3 = df["volume"].rolling(3).sum()
        tbr = df["taker_buy_volume"].rolling(3).sum() / v3
        spike = v3 > 1.5 * 3 * df["volume"].rolling(288).mean().shift(3)
        raw = pd.Series(np.where(ind.b((tbr > th) & spike), 1.0, np.where(ind.b((tbr < 1 - th) & spike), -1.0, 0.0)),
                        index=df.index) * (1 if follow else -1)
        sig[k] = ind.hold_for(raw, 3)
    return run_weights(data, ew(data, sig), ctx.fund("majors"))


def sc_spike(ctx, k):
    data = ctx.bars("5m", "majors")
    sig = {}
    for s, df in data.items():
        r = df["close"].pct_change()
        z = r / r.rolling(288).std().shift(1)
        raw = pd.Series(np.where(z > k, -1.0, np.where(z < -k, 1.0, 0.0)), index=df.index)
        sig[s] = ind.hold_for(raw, 6)
    return run_weights(data, ew(data, sig), ctx.fund("majors"))


# ================================================================= 6. 패턴 매매
def pt_fractal(ctx, tf, filt):
    data = ctx.bars(tf, "broad")
    sig = {}
    for k, df in data.items():
        c = df["close"]
        up, dn = ind.fractals(df)
        cross_up = (c > up) & (c.shift(1) <= up.shift(1))
        cross_dn = (c < dn) & (c.shift(1) >= dn.shift(1))
        raw = pd.Series(np.where(ind.b(cross_up), 1.0, np.where(ind.b(cross_dn), -1.0, np.nan)), index=df.index).ffill()
        if filt:
            e = ind.ema(c, 200)
            raw = raw.where(((raw > 0) & (c > e)) | ((raw < 0) & (c < e)), 0.0)
        sig[k] = raw.fillna(0.0)
    return run_weights(data, ew(data, sig), ctx.fund("broad"))


def pt_alligator(ctx, tf):
    data = ctx.bars(tf, "broad")
    sig = {}
    for k, df in data.items():
        c = df["close"]
        med = (df["high"] + df["low"]) / 2
        jaw, teeth, lips = ind.smma(med, 13).shift(8), ind.smma(med, 8).shift(5), ind.smma(med, 5).shift(3)
        up, dn = ind.fractals(df)
        el = (lips > teeth) & (teeth > jaw) & (c > up)
        es = (lips < teeth) & (teeth < jaw) & (c < dn)
        sig[k] = pd.Series(ind.state(ind.b(el), ind.b(c < teeth), ind.b(es), ind.b(c > teeth)), index=df.index)
    return run_weights(data, ew(data, sig), ctx.fund("broad"))


def pt_inside(ctx, rr):
    data = ctx.bars("1d", "broad")

    def f(df):
        h, lo, c = df["high"], df["low"], df["close"]
        inside = (h < h.shift(1)) & (lo > lo.shift(1))
        mh, ml = h.shift(1).where(inside), lo.shift(1).where(inside)      # 어미 봉
        mh, ml = mh.shift(1), ml.shift(1)                                    # 다음 봉에서 돌파 확인
        up, dn = c > mh, c < ml
        side = np.where(ind.b(up), 1, np.where(ind.b(dn), -1, 0))
        stop = np.where(side > 0, ml, mh)
        risk = np.abs(c.values - stop)
        tgt = c.values + side * rr * risk
        return side != 0, side, stop, tgt, 10
    return run_trades(data, trades_from(f, data), ctx.fund("broad"))


def pt_engulf(ctx, hold):
    data = ctx.bars("1d", "broad")
    sig = {}
    for k, df in data.items():
        o, c = df["open"], df["close"]
        bull = (c.shift(1) < o.shift(1)) & (c > o) & (c >= o.shift(1)) & (o <= c.shift(1)) & (c.shift(1) < c.shift(6))
        bear = (c.shift(1) > o.shift(1)) & (c < o) & (c <= o.shift(1)) & (o >= c.shift(1)) & (c.shift(1) > c.shift(6))
        raw = pd.Series(np.where(ind.b(bull), 1.0, np.where(ind.b(bear), -1.0, 0.0)), index=df.index)
        sig[k] = ind.hold_for(raw, hold)
    return run_weights(data, ew(data, sig), ctx.fund("broad"))


def pt_pinbar(ctx, tf):
    data = ctx.bars(tf, "broad")

    def f(df):
        o, h, lo, c = df["open"], df["high"], df["low"], df["close"]
        body = (c - o).abs()
        rng = (h - lo).replace(0, np.nan)
        lower = np.minimum(o, c) - lo
        upper = h - np.maximum(o, c)
        bull = (lower >= 2 * body) & (lower >= 0.6 * rng) & (lo <= lo.rolling(20).min())
        bear = (upper >= 2 * body) & (upper >= 0.6 * rng) & (h >= h.rolling(20).max())
        side = np.where(ind.b(bull), 1, np.where(ind.b(bear), -1, 0))
        stop = np.where(side > 0, lo, h).astype(float)
        return side != 0, side, stop, np.full(len(df), np.nan), 5
    return run_trades(data, trades_from(f, data), ctx.fund("broad"))


def pt_nr7(ctx, tf):
    data = ctx.bars(tf, "broad")

    def f(df):
        h, lo, c = df["high"], df["low"], df["close"]
        rng = h - lo
        nr7 = (rng == rng.rolling(7).min()).shift(1, fill_value=False).astype(bool)
        mh, ml = h.shift(1), lo.shift(1)
        side = np.where(ind.b(nr7 & (c > mh)), 1, np.where(ind.b(nr7 & (c < ml)), -1, 0))
        stop = np.where(side > 0, ml, mh).astype(float)
        return side != 0, side, stop, np.full(len(df), np.nan), 5
    return run_trades(data, trades_from(f, data), ctx.fund("broad"))


# ================================================================= 7. 펀딩비 매매
def fd_carry(ctx, th, venue="binance"):
    """현물 롱 + 무기한 숏(가격이 움직여도 손익이 거의 0)으로 펀딩만 받는다.
    코인마다 계좌의 (2/3 ÷ 코인 수)를 고정으로 쓴다(현물 몫 + 숏 증거금). 최근 7일 펀딩(연환산)이 th를 넘으면 들어가고
    0 아래로 내려가면 나온다(th=None이면 늘 들고 있음). 비용은 현물·선물 두 번."""
    perp = ctx.bars("1d", "carry")
    spot = ctx.spot("1d", "carry")
    fund = ctx.fund("carry") if venue == "binance" else ctx.hl_fund("carry")
    data, w, ret, fneg = {}, {}, {}, {}
    keys = [k for k in perp if k in spot and k in fund]
    slot = (2 / 3) / max(len(keys), 1)
    for k in keys:
        idx = perp[k].index.intersection(spot[k].index)
        idx = idx[idx >= fund[k].index[0].floor("D")]
        p, sp = perp[k].loc[idx], spot[k].loc[idx]
        f7 = daily_funding(fund[k], idx).rolling(7).mean() * 365
        if th is None:
            on = pd.Series(1.0, index=idx)
        else:
            on = pd.Series(ind.state(ind.b(f7 > th), ind.b(f7 < 0)), index=idx)
        data[k] = p
        w[k] = on * slot
        ret[k] = sp["close"].pct_change() - p["close"].pct_change()      # 현물 롱 + 선물 숏(같은 금액)
        fneg[k] = -fund[k]                                                 # 숏이므로 펀딩을 받는다
    return run_weights(data, w, fneg, vol_target=False, cost_legs=2, ret_override=ret)


def fd_contra(ctx, z):
    data = ctx.bars("1d", "broad")
    fund = ctx.fund("broad")
    sig = {}
    for k, df in data.items():
        if k not in fund:
            continue
        f7 = daily_funding(fund[k], df.index).rolling(7).mean()
        zz = (f7 - f7.rolling(180, min_periods=90).mean()) / f7.rolling(180, min_periods=90).std()
        raw = pd.Series(np.where(zz > z, -1.0, np.where(zz < -z, 1.0, 0.0)), index=df.index)
        sig[k] = ind.hold_for(raw, 7)
    data = {k: data[k] for k in sig}
    return run_weights(data, ew(data, sig), fund)


def fd_xs(ctx, look):
    data = ctx.bars("1d", "broad")
    fund = ctx.fund("broad")
    score = {k: daily_funding(fund[k], df.index).rolling(look).mean() for k, df in data.items() if k in fund}
    data = {k: data[k] for k in score}
    return run_weights(data, weekly(data, score, highest_long=False), fund)


# ================================================================= 8. 코인 고르기(상대 강도)
def xs_mom(ctx, look):
    data = ctx.bars("1d", "broad")
    score = {k: df["close"].pct_change(look) for k, df in data.items()}
    return run_weights(data, weekly(data, score), ctx.fund("broad"))


def xs_mom_long(ctx, look):
    data = ctx.bars("1d", "broad")
    score = {k: df["close"].pct_change(look) for k, df in data.items()}
    b = data["BTC"]["close"]
    gate = b > ind.sma(b, 100)
    return run_weights(data, weekly(data, score, long_short=False, gate=gate), ctx.fund("broad"))


# ================================================================= 9. 현물 전용
def sp_trend(ctx, tv):
    """현물(롱만·빚 없이·펀딩 없음)용 전략4: BTC가 100일 평균 위일 때만 전략4의 추세·모멘텀 5개를 최소 분산으로 섞은
    비중에서 롱만 남겨 산다. 아래면 전부 현금. 지난 90일 흔들림으로 연 tv에 맞추되 들고 있는 합계는 계좌의 1배까지."""
    import math
    from .. import multi
    data = ctx.bars("1d", "broad")
    R, W = multi.parts(ctx, keys=list(multi.TREND))
    _, pos, _ = multi._mix_mv(R, W, list(multi.TREND), **multi.MV)
    b = data["BTC"]["close"]
    up = (b > ind.sma(b, 100)).reindex(pos.index).fillna(False).astype(bool)
    L = pos.clip(lower=0.0).where(up, 0.0, axis=0)
    close = pd.DataFrame({k: df["close"] for k, df in data.items()}).reindex(L.index)
    raw = (L.reindex(columns=close.columns).fillna(0.0).shift(1) * close.pct_change(fill_method=None).fillna(0.0)).sum(axis=1)
    v = raw.rolling(90, min_periods=60).std() * math.sqrt(365)
    T = L.mul((tv / v).replace([np.inf, -np.inf], np.nan).fillna(0.0), axis=0)
    T = T.div(T.sum(axis=1).clip(lower=1.0), axis=0)
    w = {k: T[k] for k in T.columns if k in data}
    return run_weights({k: data[k] for k in w}, w, None, vol_target=False)


# ================================================================= 기준(비교용)
def bm_btc(ctx):
    data = ctx.bars("1d", "btc")
    return run_weights(data, {"BTC": pd.Series(1.0, index=data["BTC"].index)}, ctx.fund("btc"))


def bm_ew(ctx):
    data = ctx.bars("1d", "broad")
    return run_weights(data, ew(data, {k: pd.Series(1.0, index=df.index) for k, df in data.items()}), ctx.fund("broad"))


# ================================================================= 목록
@dataclass
class Spec:
    key: str
    family: str
    name: str
    tf: str
    universe: str
    summary: str                      # 한 줄 설명
    rules: list[str]                  # 이렇게 사고판다
    grid: list[dict]                  # 시험한 변형(전부 보고)
    fn: Callable[..., Result]
    ideas: list[str] = field(default_factory=list)    # 디벨롭할 부분
    since: str = REG0
    chart_coin: str | None = "BTC"
    vary: str = ""                    # 변형 이름 만들 때 설명

    def label(self, p: dict) -> str:
        return ", ".join(f"{VAR.get(k, k)} {_fmt(v)}" for k, v in p.items()) or "기본"


VAR = {"n": "기간", "f": "빠른 평균", "s": "느린 평균", "th": "기준", "k": "배수", "tf": "봉", "filt": "200평균 필터",
       "hold": "보유 봉", "look": "보는 기간", "rr": "손익비", "z": "z", "hours": "시가 범위(시간)", "stop_atr": "손절 ATR",
       "session": "시간대", "follow": "따라가기", "venue": "거래소", "tv": "목표 흔들림"}


def _fmt(v):
    if v is None:
        return "늘"
    if isinstance(v, bool):
        return "켬" if v else "끔"
    if v is True:
        return "켬"
    if isinstance(v, str):
        return {"asia": SESSION_NAME["asia"], "europe": SESSION_NAME["europe"], "us": SESSION_NAME["us"],
                "late": SESSION_NAME["late"], "1d": "일봉", "4h": "4시간", "1h": "1시간", "hl": "하이퍼리퀴드",
                "binance": "바이낸스"}.get(v, v)
    return f"{v:g}"


FAMILIES = [
    ("trend", "추세 추종", "오르는 것은 더 오르고 내리는 것은 더 내린다는 쪽에 건다. 며칠~몇 달 들고 간다."),
    ("meanrev", "역추세", "너무 빠지면 되돌아오고, 너무 오르면 밀린다는 쪽에 건다. 보통 짧게 들고 나온다."),
    ("swing", "스윙", "큰 흐름 안에서 며칠~몇 주짜리 움직임을 노린다. 진입 자리를 골라서 들어간다."),
    ("day", "데이트레이딩", "하루(UTC 기준, 한국 오전 9시~다음 날 9시) 안에 사고 그날 안에 정리한다."),
    ("scalp", "단타(스캘핑)", "5분 봉으로 몇 분~1시간짜리 움직임을 노린다. 거래가 많아 비용이 승패를 가른다."),
    ("pattern", "패턴 매매", "프랙탈·캔들 모양처럼 차트에 반복해서 나오는 모양을 보고 들어간다."),
    ("funding", "펀딩비 매매", "무기한 선물의 펀딩비(롱과 숏이 8시간마다 주고받는 돈)를 받거나, 쏠림의 반대로 건다."),
    ("xsec", "코인 고르기", "여러 코인 중 강한(약한) 코인을 골라 담는다. 시장 전체 방향보다 코인 사이 차이를 노린다."),
    ("spot", "현물 전용", "빗썸처럼 사기만 되는 현물 거래소용. 숏·빚 없이 롱과 현금만 오간다."),
]

SPECS: list[Spec] = [
    # 1. 추세 추종
    Spec("tr_tsmom", "trend", "모멘텀(지난 N일 수익 방향)", "1d", "broad",
         "지난 N일 동안 올랐으면 롱, 내렸으면 숏. 가장 단순한 추세 추종.",
         ["매일 종가에 지난 N일 수익률을 본다", "플러스면 롱, 마이너스면 숏(항상 들고 있음)", "코인 40개에 똑같이 나눈다"],
         [{"n": 20}, {"n": 60}, {"n": 120}], tr_tsmom,
         ["롱만 할 때와 비교", "변동성이 큰 코인 비중 줄이기", "여러 기간 신호를 섞기"]),
    Spec("tr_ma", "trend", "이동평균 교차", "1d", "broad",
         "짧은 평균이 긴 평균 위면 롱, 아래면 숏.",
         ["빠른 지수평균 > 느린 지수평균 → 롱", "아래 → 숏", "교차할 때만 바뀐다"],
         [{"f": 10, "s": 50}, {"f": 20, "s": 100}, {"f": 50, "s": 200}], tr_ma,
         ["교차 직후 가짜 신호를 거르는 폭(밴드) 두기", "추세 강도가 약할 때 쉬기"]),
    Spec("tr_donchian", "trend", "채널 돌파(터틀)", "1d", "broad",
         "N일 신고가를 넘으면 롱, 신저가를 깨면 숏. 반대쪽 N/2일 채널을 깨면 정리.",
         ["종가가 지난 N일 최고가 위 → 롱", "지난 N일 최저가 아래 → 숏", "롱은 N/2일 최저가를 깨면, 숏은 N/2일 최고가를 넘으면 정리"],
         [{"n": 20}, {"n": 55}, {"n": 100}], tr_donchian,
         ["ATR 손절 추가", "돌파가 실패하면 빠르게 정리"]),
    Spec("tr_bot", "trend", "지금 선물봇 규칙(4시간 봉)", "4h", "majors",
         "추세 강도(1·2·4주 수익 ÷ 변동성)가 기준을 넘고 200봉 평균 위면 롱, 반대면 숏. 추세 강도가 0을 지나면 정리.",
         ["4시간 봉, BTC·ETH·SOL·XRP·DOGE", "추세 강도 > 기준 그리고 200봉 지수평균 위 → 롱(아래는 숏)", "추세 강도가 0을 지나면 정리",
          "실제 봇은 손절·추적 손절이 더 있다(여기서는 규칙 비교용으로 뺐다)"],
         [{"th": 0.25}, {"th": 0.5}, {"th": 1.0}], tr_bot,
         ["실제 봇처럼 손절·추적 손절을 넣은 버전과 비교", "자금 관리(2% 위험) 넣은 버전"]),
    # 2. 역추세
    Spec("mr_rsi2", "meanrev", "2일 RSI 되돌림(코너스)", "1d", "broad",
         "200일 평균 위에서 2일 RSI가 바닥이면 롱, 5일 평균 위로 올라오면 정리(숏은 반대).",
         ["200일 평균 위 그리고 2일 RSI < 기준 → 롱", "종가가 5일 평균 위 → 정리", "200일 평균 아래 그리고 2일 RSI > 100−기준 → 숏"],
         [{"th": 5}, {"th": 10}, {"th": 20}], mr_rsi2,
         ["손절 없이 버티는 구조라 급락장 대비 필요", "주식에서 유명한 규칙이 코인에서도 통하는지 확인"]),
    Spec("mr_bb", "meanrev", "볼린저 밴드 되돌림(4시간)", "4h", "broad",
         "가격이 20봉 평균에서 k 표준편차 넘게 벗어나면 반대로 들어가 평균에 오면 정리.",
         ["종가 < 평균 − k×표준편차 → 롱", "종가 > 평균 + k×표준편차 → 숏", "평균까지 돌아오면 정리"],
         [{"k": 2.0}, {"k": 2.5}, {"k": 3.0}], mr_bb,
         ["강한 추세장에서는 끄기(추세 필터)", "손절 추가"]),
    Spec("mr_crash", "meanrev", "급락 매수·급등 매도", "1d", "broad",
         "하루에 평소 변동의 k배 넘게 빠지면 3일 롱, 그만큼 오르면 3일 숏.",
         ["오늘 수익 ÷ 지난 20일 변동성 < −k → 3일 롱", "> k → 3일 숏"],
         [{"k": 2.0}, {"k": 3.0}], mr_crash,
         ["시장 전체가 같이 빠진 날과 한 코인만 빠진 날 나누기"]),
    Spec("mr_xsrev", "meanrev", "지난주 많이 빠진 코인 사기", "1d", "broad",
         "매주 지난 N일 가장 많이 빠진 20% 코인을 롱, 가장 많이 오른 20%를 숏(롱·숏 같은 금액).",
         ["매주 월요일 종가에 지난 N일 수익률로 줄 세우기", "아래 20% 롱, 위 20% 숏", "1주 들고 다시"],
         [{"look": 3}, {"look": 7}], mr_xsrev,
         ["거래량이 적은 코인 빼기"], chart_coin=None),
    Spec("mr_z1h", "meanrev", "1시간 봉 z점수 되돌림", "1h", "broad",
         "1시간 봉 가격이 48시간 평균에서 z 표준편차 넘게 벗어나면 반대로, 평균에 오면 정리(최대 48시간).",
         ["종가 < 48봉 평균 − z×표준편차 → 롱", "반대면 숏", "평균에 오거나 48시간이 지나면 정리"],
         [{"z": 2.0}, {"z": 2.5}, {"z": 3.0}], mr_z1h,
         ["지정가 진입으로 비용 줄이기", "큰 코인만"]),
    # 3. 스윙
    Spec("sw_pullback", "swing", "추세 속 눌림목", "1d", "broad",
         "추세가 강한 코인이 3일 RSI로 눌렸을 때 롱(하락 추세는 반등 때 숏). 반등하거나 10일 지나면 정리.",
         ["추세 강도 > 0.5, 50일 평균 위, 3일 RSI < 기준 → 롱", "3일 RSI > 70 또는 10일 → 정리", "하락 추세는 반대로 숏"],
         [{"th": 10}, {"th": 20}, {"th": 30}], sw_pullback,
         ["진입 자리가 드물다 → 코인 수를 늘리기", "손절·익절 고정한 버전(아래)과 비교"]),
    Spec("sw_ndown", "swing", "연속 하락 뒤 매수", "1d", "broad",
         "100일 평균 위(상승 추세)에서 n일 연속 내리면 롱, 5일 평균 위로 오면 정리(하락 추세는 반대).",
         ["100일 평균 위 그리고 n일 연속 하락 마감 → 롱", "5일 평균 위로 오거나 10일 → 정리"],
         [{"n": 2}, {"n": 3}, {"n": 4}], sw_ndown, ["하락폭까지 조건에 넣기"]),
    Spec("sw_bracket", "swing", "눌림목 + 손절·익절 고정", "1d", "broad",
         "눌림목 자리에서 들어가 손절(2 ATR)과 익절(손절 거리 × 손익비)을 미리 걸어 둔다. 최대 15일.",
         ["진입 조건은 눌림목(3일 RSI < 20)과 같다", "손절 = 진입가 ∓ 2×ATR", "익절 = 손절 거리 × 손익비"],
         [{"rr": 1.5}, {"rr": 2.0}, {"rr": 3.0}], sw_bracket, ["추적 손절로 바꾸기"]),
    Spec("sw_weekly", "swing", "주봉 방향 + 일봉 돌파", "1d", "broad",
         "주봉이 상승 추세일 때만 일봉 n일 신고가에서 롱(하락 추세면 신저가에서 숏). 주봉 추세가 꺾이면 정리.",
         ["지난주까지 주봉 종가 > 10주 평균 → 상승 추세", "상승 추세에서 일봉 종가가 n일 최고가 위 → 롱", "주봉 추세가 꺾이면 정리"],
         [{"n": 10}, {"n": 20}], sw_weekly_trend, ["주봉·일봉 두 시간대를 같이 보는 다른 조합"]),
    # 4. 데이트레이딩
    Spec("dt_orb", "day", "시가 범위 돌파", "15m", "majors",
         "하루 첫 N시간(UTC 0시 = 한국 오전 9시부터)의 최고·최저를 정하고, 처음 넘는 쪽으로 들어가 그날 마감에 정리.",
         ["UTC 0시부터 N시간 동안의 고가·저가 = 범위", "그 뒤 15분 봉 종가가 범위 위 → 롱(아래 → 숏), 하루 한 번", "손절 = 범위 가운데", "그날 마감(한국 오전 9시)에 정리"],
         [{"hours": 1}, {"hours": 2}, {"hours": 4}], dt_orb, ["미국장 개장(한국 밤) 기준 범위로 바꾸기"]),
    Spec("dt_prevday", "day", "전날 고가·저가 돌파", "1h", "majors",
         "전날 최고가를 넘으면 롱, 최저가를 깨면 숏(하루 한 번). ATR 손절, 그날 마감에 정리.",
         ["1시간 봉 종가 > 전날 고가 → 롱(< 전날 저가 → 숏)", "손절 = 진입 ∓ ATR 배수", "그날 마감에 정리"],
         [{"stop_atr": 1.0}, {"stop_atr": 2.0}], dt_prevday, []),
    Spec("dt_session", "day", "시간대 효과", "1h", "majors",
         "하루 중 특정 시간대에만 들고 있는다. 롱·숏은 2023년까지 그 시간대 평균이 오르는 쪽이었는지로 정했다.",
         ["매일 같은 시간대에 들어가고 나온다", "방향은 고르는 기간(~2023) 데이터로만 정함"],
         [{"session": "asia"}, {"session": "europe"}, {"session": "us"}, {"session": "late"}], dt_session,
         ["매일 두 번 사고파는 비용이 크다 → 요일까지 고르기는 과적합 위험"]),
    Spec("dt_vwap", "day", "VWAP 되돌림", "15m", "majors",
         "그날 거래량 가중 평균가(VWAP)에서 너무 벗어나면 반대로 들어가 VWAP에서 정리.",
         ["밴드 = VWAP × (1 ± k × 일 변동성 × √지난 시간 비율)", "종가가 밴드 아래 → 롱, 위 → 숏", "VWAP에서 익절, 그날 마감에 정리"],
         [{"k": 1.0}, {"k": 1.5}, {"k": 2.0}], dt_vwap, ["지정가 진입"]),
    # 5. 단타
    Spec("sc_bb", "scalp", "5분 볼린저 되튐", "5m", "majors",
         "5분 봉이 20봉 평균에서 k 표준편차 넘게 벗어나면 반대로 들어가 평균에서 익절. 1시간 안에 정리.",
         ["종가 < 평균 − k×표준편차 → 롱(위는 숏)", "익절 = 평균, 손절 = 같은 거리 반대쪽", "최대 12봉(1시간)"],
         [{"k": 2.0}, {"k": 2.5}, {"k": 3.0}], sc_bb, ["지정가 진입·익절(수수료 0.015%)이 실제로 체결되는지 소액 확인"]),
    Spec("sc_break", "scalp", "5분 거래량 돌파", "5m", "majors",
         "거래량이 평소 두 배 넘게 터지며 최근 고점을 넘으면 따라 들어간다. 1.5 ATR 익절, 1 ATR 손절.",
         ["종가 > 지난 N봉 최고가 그리고 거래량 > 하루 평균의 2배 → 롱(아래로는 숏)", "익절 1.5×ATR, 손절 1×ATR, 최대 1시간"],
         [{"look": 12}, {"look": 36}], sc_break, []),
    Spec("sc_flow", "scalp", "주문 흐름(시장가 매수 쏠림)", "5m", "majors",
         "최근 15분 거래량이 터지면서 시장가 매수 비중이 높으면 따라가거나(추종) 반대로(역발상) 15분 들고 있는다.",
         ["최근 3봉 시장가 매수 비중 > 기준 그리고 거래량 1.5배 → 신호", "추종 = 같은 방향, 역발상 = 반대 방향", "15분 보유"],
         [{"th": 0.6, "follow": True}, {"th": 0.6, "follow": False}, {"th": 0.65, "follow": True},
          {"th": 0.65, "follow": False}], sc_flow, ["호가창(대기 주문) 데이터가 있으면 더 정확"]),
    Spec("sc_spike", "scalp", "5분 급등락 되돌림", "5m", "majors",
         "5분 동안 평소의 k배 넘게 튀면 반대로 30분 들고 있는다.",
         ["5분 수익 ÷ 하루 변동성 > k → 숏, < −k → 롱", "30분(6봉) 보유"],
         [{"k": 3.0}, {"k": 4.0}, {"k": 5.0}], sc_spike, []),
    # 6. 패턴
    Spec("pt_fractal", "pattern", "프랙탈 돌파", "1d", "broad",
         "윌리엄스 프랙탈(앞뒤 2봉보다 높은 고점·낮은 저점)을 넘으면 롱, 깨면 숏. 반대 신호까지 들고 간다.",
         ["프랙탈은 오른쪽 2봉이 지나야 확정된다(늦게 알려짐을 반영)", "종가가 최근 위 프랙탈을 넘으면 롱, 아래 프랙탈을 깨면 숏",
          "필터를 켜면 200봉 평균 위에서는 롱만, 아래에서는 숏만"],
         [{"tf": "1d", "filt": False}, {"tf": "1d", "filt": True}, {"tf": "4h", "filt": False}, {"tf": "4h", "filt": True}],
         pt_fractal, ["프랙탈 크기(2봉 → 5봉) 바꾸기"]),
    Spec("pt_alligator", "pattern", "앨리게이터 + 프랙탈(빌 윌리엄스)", "1d", "broad",
         "세 평균선(앨리게이터)이 정배열이고 프랙탈을 넘으면 롱, 가운데 선(이빨)을 깨면 정리.",
         ["입술(5) > 이빨(8) > 턱(13) 그리고 종가 > 위 프랙탈 → 롱", "종가 < 이빨 → 정리", "숏은 반대"],
         [{"tf": "1d"}, {"tf": "4h"}], pt_alligator, []),
    Spec("pt_inside", "pattern", "인사이드 바 돌파", "1d", "broad",
         "전날 범위 안에 갇힌 봉(인사이드 바) 다음, 어미 봉 고가를 넘으면 롱(저가를 깨면 숏). 손절 = 어미 봉 반대쪽.",
         ["인사이드 바 = 고가·저가가 모두 전날 범위 안", "다음 봉 종가가 어미 봉 고가 위 → 롱", "익절 = 손절 거리 × 손익비, 최대 10일"],
         [{"rr": 1.5}, {"rr": 2.0}, {"rr": 3.0}], pt_inside, []),
    Spec("pt_engulf", "pattern", "장악형 캔들 반전", "1d", "broad",
         "며칠 내린 뒤 전날 음봉을 통째로 감싸는 양봉이 나오면 롱(반대면 숏), 정해진 날만큼 보유.",
         ["5일 전보다 내린 상태에서 상승 장악형 → 롱", "하락 장악형 → 숏", "n일 보유"],
         [{"hold": 3}, {"hold": 5}, {"hold": 10}], pt_engulf, []),
    Spec("pt_pinbar", "pattern", "핀바(망치형) 반전", "1d", "broad",
         "20봉 신저가에서 아래 꼬리가 긴 봉(망치형)이 나오면 롱, 손절은 그 봉 저가. 5봉 보유(반대도).",
         ["아래 꼬리 ≥ 몸통 2배, 범위의 60% 이상, 20봉 최저가 → 롱", "손절 = 그 봉 저가, 5봉 뒤 정리"],
         [{"tf": "1d"}, {"tf": "4h"}], pt_pinbar, []),
    Spec("pt_nr7", "pattern", "NR7(7봉 중 가장 좁은 봉) 돌파", "1d", "broad",
         "7봉 중 범위가 가장 좁은 봉(에너지가 모인 자리) 다음 봉이 그 고가를 넘으면 롱, 저가를 깨면 숏.",
         ["NR7 다음 봉 종가가 NR7 고가 위 → 롱(저가 아래 → 숏)", "손절 = NR7 반대쪽, 5봉 보유"],
         [{"tf": "1d"}, {"tf": "4h"}], pt_nr7, []),
    # 7. 펀딩비
    Spec("fd_carry", "funding", "현물·선물 차익(펀딩 받기)", "1d", "carry",
         "현물을 사고 같은 금액의 무기한 선물을 팔아 가격 위험을 없애고, 펀딩비만 받는다. 펀딩이 높을 때만.",
         ["최근 7일 펀딩(연환산)이 기준을 넘으면 들어가고 0 아래로 가면 나온다('늘'은 조건 없이 계속)",
          "현물 롱 + 무기한 숏 같은 금액(가격이 움직여도 손익이 거의 0)", "코인 10개에 계좌의 2/3를 나눠 고정(나머지는 숏 증거금)",
          "현물·선물 두 번씩 비용"],
         [{"th": None}, {"th": 0.05}, {"th": 0.10}, {"th": 0.20}], fd_carry,
         ["하이퍼리퀴드 현물(BTC·ETH·SOL 등)로 실제 가능한지 확인", "급등 때 숏 증거금 부족(강제 청산) 대비",
          "하이퍼리퀴드와 바이낸스 펀딩 차이 비교"], chart_coin=None),
    Spec("fd_carry_hl", "funding", "현물·선물 차익 — 하이퍼리퀴드 펀딩으로", "1d", "carry",
         "같은 차익을 하이퍼리퀴드 펀딩비(1시간마다 정산)로 계산. 하이퍼리퀴드는 기본 이자(8시간 0.01%)가 붙어 펀딩이 보통 더 높다.",
         ["규칙은 위 '현물·선물 차익'과 같다", "펀딩비만 하이퍼리퀴드 기록(2023-05~)으로 바꿨다", "고르는 기간이 2023년 8개월뿐이라 판정은 짧은 기록 기준"],
         [{"th": None, "venue": "hl"}, {"th": 0.05, "venue": "hl"}, {"th": 0.10, "venue": "hl"}, {"th": 0.20, "venue": "hl"}], fd_carry,
         ["하이퍼리퀴드 현물(UBTC·UETH·USOL 등)의 호가·수수료로 다시 계산", "숏 증거금을 얼마나 남겨야 급등 때 안전한지 계산"],
         chart_coin=None),
    Spec("fd_contra", "funding", "펀딩 쏠림 역발상", "1d", "broad",
         "펀딩비가 평소보다 크게 높으면(롱 과열) 숏, 크게 낮으면(숏 과열) 롱. 7일 보유.",
         ["최근 7일 평균 펀딩의 z점수(지난 180일 대비)", "z > 기준 → 숏, z < −기준 → 롱", "7일 보유"],
         [{"z": 1.5}, {"z": 2.0}, {"z": 2.5}], fd_contra, ["미결제약정(OI) 변화와 같이 보기"]),
    Spec("fd_xs", "funding", "펀딩 낮은 코인 롱 · 높은 코인 숏", "1d", "broad",
         "매주 펀딩비가 가장 낮은 20% 코인은 롱, 가장 높은 20%는 숏. 펀딩 차이를 받으면서 쏠림 반대에 건다.",
         ["매주 월요일 최근 N일 평균 펀딩으로 줄 세우기", "낮은 20% 롱, 높은 20% 숏(같은 금액)"],
         [{"look": 3}, {"look": 7}, {"look": 14}], fd_xs, [], chart_coin=None),
    # 8. 코인 고르기
    Spec("xs_mom", "xsec", "상대 강도(강한 코인 롱 · 약한 코인 숏)", "1d", "broad",
         "매주 지난 N일 가장 많이 오른 20% 롱, 가장 많이 빠진 20% 숏(같은 금액).",
         ["매주 월요일 종가에 N일 수익률로 줄 세우기", "위 20% 롱, 아래 20% 숏", "1주 들고 다시"],
         [{"look": 14}, {"look": 30}, {"look": 90}], xs_mom, [], chart_coin=None),
    Spec("xs_mom_long", "xsec", "상승장에서 강한 코인만 롱", "1d", "broad",
         "BTC가 100일 평균 위일 때만, 지난 N일 가장 강한 20% 코인을 롱. 아니면 쉰다.",
         ["BTC 종가 > 100일 평균일 때만", "매주 N일 수익률 위 20% 코인 롱(같은 금액)"],
         [{"look": 14}, {"look": 30}, {"look": 90}], xs_mom_long, [], chart_coin=None),
    # 9. 현물 전용
    Spec("sp_trend", "spot", "현물 전략4 — 상승장 추세만(빗썸용)", "1d", "broad",
         "BTC가 100일 평균 위일 때만 전략4의 추세·모멘텀 5개가 롱으로 보는 코인을 산다. 아래면 전부 현금. 숏·빚·펀딩 없음.",
         ["BTC 종가 > 100일 평균일 때만 산다(아래면 다음 날 전부 팔고 현금)",
          "산다면: 모멘텀 20일·이동평균 10/50·앨리게이터·30일 강한 코인·14일 상대 강도의 롱 비중을 최소 분산(지난 180일)으로 섞는다",
          "지난 90일 흔들림으로 연 목표 흔들림에 맞추되 들고 있는 합계는 계좌의 1배까지(남는 돈은 현금)",
          "빚을 못 내므로 다른 매매법처럼 '같은 위험'으로 키워 비교하지 않고 실제 비중 그대로 계산한다"],
         [{"tv": 0.3}, {"tv": 0.6}], sp_trend,
         ["빗썸 원화 가격(환율 포함)과 상장된 코인만으로 다시 계산", "빗썸 거래 전용 API로 하루 한 번 맞추는 봇"],
         chart_coin=None, vary="목표 흔들림"),
]

BENCHMARKS = [("bm_btc", "BTC 그냥 들고 있기", bm_btc), ("bm_ew", "코인 40개 똑같이 들고 있기", bm_ew)]
