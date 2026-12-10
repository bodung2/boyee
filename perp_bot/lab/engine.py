"""전략 실험실 계산 엔진. 모든 전략을 같은 규칙으로 계산해 서로 비교할 수 있게 한다.

두 가지 방식:
- 비중형(run_weights): 전략이 봉마다 코인별 보유 비중(−1~+1, 계좌 대비)을 정한다. 그 봉 종가에 정하고
  다음 봉 동안 들고 있는다(24시간 시장이라 종가 ≈ 다음 봉 시가). 비중이 바뀐 만큼 비용을 낸다.
- 거래형(run_trades): 진입·손절·익절·최대 보유 시간이 있는 거래 목록(손절과 익절이 같은 봉에 닿으면 손절 먼저).

공통 비용(하이퍼리퀴드 기본 등급 기준, 한 번 사거나 팔 때마다):
- 수수료 0.045%(시장가) + 미끄러짐(BTC·ETH 0.01%, 큰 알트 0.02%, 나머지 0.05%)
- 펀딩비: 롱은 양(+)의 펀딩을 내고 숏은 받는다(바이낸스 기록, 8시간마다).
- '지정가로 다 체결된다면(낙관)' 비교: 수수료 0.015%, 미끄러짐 0.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

TAKER = 0.00045
MAKER = 0.00015
SPLIT = pd.Timestamp("2024-01-01", tz="UTC")     # ~2023 = 고르는 기간(IS), 2024~ = 평가 기간(OOS)
TARGET_VOL = 0.30                                  # 비교용: 연 변동성 30%에 맞춘 성적(레버리지 상한 10배)
MAX_LEV = 10.0


def slip(sym: str) -> float:
    if sym in ("BTC", "ETH"):
        return 0.0001
    if sym in ("SOL", "XRP", "DOGE", "BNB"):
        return 0.0002
    return 0.0005


def side_cost(sym: str) -> float:
    return TAKER + slip(sym)


def maker_ratio(sym: str) -> float:
    return MAKER / side_cost(sym)


# ---------------------------------------------------------------- 결과 묶음
@dataclass
class Result:
    """일별(UTC) 묶음. contrib = 코인별 일간 손익(계좌 대비), 나머지는 포트폴리오 합계."""
    gross: pd.Series                  # 비용·펀딩 전
    cost: pd.Series                   # 시장가 기준 비용(양수)
    maker_cost: pd.Series             # 지정가 가정 비용
    funding: pd.Series                # 낸 펀딩(양수 = 냄, 음수 = 받음)
    contrib: pd.DataFrame             # 코인별 순손익
    long_pnl: pd.Series
    short_pnl: pd.Series
    exposure: pd.Series               # 일평균 총 노출(비중 절댓값 합)
    trades: pd.DataFrame = field(default_factory=pd.DataFrame)   # entry, exit, coin, side, ret, bars
    sample: dict | None = None        # 화면용 매매 예시(가격·진입·정리 표시)
    vol_target: bool = True           # 변동성 맞춤 비교를 할지(시장 중립 캐리처럼 변동성이 너무 작으면 끔)

    def net(self, cost_mult: float = 1.0, maker: bool = False) -> pd.Series:
        c = self.maker_cost if maker else self.cost
        return self.gross - cost_mult * c - self.funding


def _daily(s: pd.Series | pd.DataFrame):
    return s.groupby(s.index.floor("D")).sum()


def _funding_per_bar(idx: pd.DatetimeIndex, f: pd.Series | None) -> np.ndarray:
    out = np.zeros(len(idx))
    if f is None or not len(f) or not len(idx):
        return out
    f = f[(f.index >= idx[0]) & (f.index <= idx[-1] + (idx[-1] - idx[-2] if len(idx) > 1 else pd.Timedelta(0)))]
    pos = np.searchsorted(idx.values, f.index.values, side="right") - 1
    ok = pos >= 0
    np.add.at(out, pos[ok], f.values[ok])
    return out


def run_weights(data: dict[str, pd.DataFrame], w: dict[str, pd.Series], fund: dict[str, pd.Series] | None = None,
                vol_target: bool = True, cost_legs: float = 1.0, ret_override: dict[str, pd.Series] | None = None
                ) -> Result:
    """w[coin] = 그 봉 종가에 정한 계좌 대비 비중(다음 봉 수익에 적용). cost_legs: 현물+선물처럼 다리가 둘이면 2.
    ret_override: 가격 수익 대신 쓸 봉 수익(캐리처럼 현물·선물을 같이 들 때 등)."""
    gross, cost, mcost, fnd, contrib, lp, sp, expo = {}, {}, {}, {}, {}, {}, {}, {}
    trades = []
    for k, df in data.items():
        if k not in w:
            continue
        ww = w[k].reindex(df.index).fillna(0.0).astype(float)
        held = ww.shift(1).fillna(0.0)
        r = ret_override[k].reindex(df.index).fillna(0.0) if ret_override and k in ret_override \
            else df["close"].pct_change().fillna(0.0)
        g = held * r
        turn = ww.diff().abs().fillna(ww.abs()).shift(1).fillna(0.0)
        c = turn * side_cost(k) * cost_legs
        mc = c * maker_ratio(k)
        fb = pd.Series(_funding_per_bar(df.index, (fund or {}).get(k)), index=df.index) * held
        net = g - c - fb
        gross[k], cost[k], mcost[k], fnd[k], contrib[k] = g, c, mc, fb, net
        lp[k] = net.where(held > 0, 0.0)
        sp[k] = net.where(held < 0, 0.0)
        expo[k] = held.abs()
        trades.append(_runs(k, held, net))
    if not gross:
        empty = pd.Series(dtype=float)
        return Result(empty, empty, empty, empty, pd.DataFrame(), empty, empty, empty, vol_target=vol_target)

    def tot(d):
        return _daily(pd.concat(d, axis=1).fillna(0.0).sum(axis=1))

    cb = pd.concat(contrib, axis=1).fillna(0.0)
    ex = pd.concat(expo, axis=1).fillna(0.0).sum(axis=1)
    ex_d = ex.groupby(ex.index.floor("D")).mean()
    tr = pd.concat([t for t in trades if len(t)], ignore_index=True) if any(len(t) for t in trades) else pd.DataFrame()
    return Result(tot(gross), tot(cost), tot(mcost), tot(fnd), _daily(cb), tot(lp), tot(sp), ex_d, tr,
                  vol_target=vol_target)


def _runs(coin: str, held: pd.Series, net: pd.Series) -> pd.DataFrame:
    """비중이 0이 아니고 같은 방향인 구간 = 거래 하나."""
    sgn = np.sign(held.values)
    if not (sgn != 0).any():
        return pd.DataFrame()
    change = np.r_[True, sgn[1:] != sgn[:-1]]
    rid = np.cumsum(change)
    df = pd.DataFrame({"rid": rid, "sgn": sgn, "net": net.values, "t": held.index})
    df = df[df["sgn"] != 0]
    g = df.groupby("rid")
    out = pd.DataFrame({"entry": g["t"].first(), "exit": g["t"].last(), "side": g["sgn"].first(),
                        "ret": g["net"].sum(), "bars": g.size()})
    out["coin"] = coin
    return out.reset_index(drop=True)


# ---------------------------------------------------------------- 거래형
def bracket(df: pd.DataFrame, entry: np.ndarray, side: np.ndarray, stop: np.ndarray, target: np.ndarray,
            max_hold: np.ndarray | int, exit_sig: np.ndarray | None = None) -> list[tuple]:
    """entry[i] 참이면 i봉 종가에 신호 → i+1봉 시가에 진입. stop/target = 가격(없으면 nan).
    손절·익절은 봉 안 고가·저가로 확인(같은 봉에 둘 다 닿으면 손절 먼저, 시가가 이미 넘었으면 시가로).
    exit_sig[j] 참이면 j봉 종가에 정리. max_hold 봉이 지나면 그 봉 종가에 정리.
    반환: (진입 봉, 정리 봉, 방향, 진입가, 정리가, 이유)"""
    o, h, lo, c = (df[k].values for k in ("open", "high", "low", "close"))
    n = len(c)
    mh = np.broadcast_to(np.asarray(max_hold), (n,))
    out = []
    idx = np.flatnonzero(entry[:-1])
    p = 0
    while p < len(idx):
        i = idx[p]
        e = i + 1
        s = side[i]
        px = o[e]
        st, tg, hold = stop[i], target[i], int(mh[i])
        if hold < 1:
            p += 1
            continue
        last = min(e + hold - 1, n - 1)
        seg = slice(e, last + 1)
        if s > 0:
            hit_s = lo[seg] <= st if not np.isnan(st) else np.zeros(last - e + 1, bool)
            hit_t = h[seg] >= tg if not np.isnan(tg) else np.zeros(last - e + 1, bool)
        else:
            hit_s = h[seg] >= st if not np.isnan(st) else np.zeros(last - e + 1, bool)
            hit_t = lo[seg] <= tg if not np.isnan(tg) else np.zeros(last - e + 1, bool)
        hit_x = exit_sig[seg] if exit_sig is not None else np.zeros(last - e + 1, bool)
        js = np.argmax(hit_s) if hit_s.any() else 10**9
        jt = np.argmax(hit_t) if hit_t.any() else 10**9
        jx = np.argmax(hit_x) if hit_x.any() else 10**9
        j = min(js, jt, jx, last - e)
        k = e + j
        if j == js:
            xp, why = (min(o[k], st) if s > 0 else max(o[k], st)), "손절"
        elif j == jt:
            xp, why = (max(o[k], tg) if s > 0 else min(o[k], tg)), "익절"
        elif j == jx:
            xp, why = c[k], "정리 신호"
        else:
            xp, why = c[k], "시간 종료"
        out.append((e, k, int(s), float(px), float(xp), why))
        p = np.searchsorted(idx, k, side="left")     # 정리한 봉 종가의 신호부터 다시 본다
    return out


def run_trades(data: dict[str, pd.DataFrame], trades: dict[str, list[tuple]], fund: dict[str, pd.Series] | None = None,
               weight: float | None = None) -> Result:
    """거래 하나 = 코인 몫(계좌/코인 수)을 전부 건다. 손익은 정리한 날에 반영."""
    n = max(len(trades), 1)
    wt = weight if weight is not None else 1.0 / n
    rows = []
    for k, lst in trades.items():
        df = data[k]
        idx = df.index
        fcum = None
        f = (fund or {}).get(k)
        if f is not None and len(f):
            fb = _funding_per_bar(idx, f)
            fcum = np.r_[0.0, np.cumsum(fb)]
        sc = side_cost(k)
        for e, x, s, px, xp, why in lst:
            g = s * (xp / px - 1)
            fpay = s * (fcum[x + 1] - fcum[e]) if fcum is not None else 0.0
            rows.append({"coin": k, "entry": idx[e], "exit": idx[x], "side": s, "g": g * wt, "c": 2 * sc * wt,
                         "mc": 2 * sc * maker_ratio(k) * wt, "f": fpay * wt, "why": why, "bars": x - e + 1,
                         "entry_px": px, "exit_px": xp})
    if not rows:
        empty = pd.Series(dtype=float)
        return Result(empty, empty, empty, empty, pd.DataFrame(), empty, empty, empty)
    t = pd.DataFrame(rows)
    t["ret"] = t["g"] - t["c"] - t["f"]
    day = t["exit"].dt.floor("D")
    allidx = pd.DatetimeIndex(sorted(set().union(*[set(df.index.floor("D")) for df in data.values()])))

    def tot(col):
        return t.groupby(day)[col].sum().reindex(allidx, fill_value=0.0)

    contrib = t.pivot_table(index=day, columns="coin", values="ret", aggfunc="sum").reindex(allidx).fillna(0.0)
    lp = t[t["side"] > 0].groupby(day[t["side"] > 0])["ret"].sum().reindex(allidx, fill_value=0.0)
    sp = t[t["side"] < 0].groupby(day[t["side"] < 0])["ret"].sum().reindex(allidx, fill_value=0.0)
    # 노출: 하루 중 보유한 시간 비율 × 비중(대략, 진입 날에 몰아서)
    step = min((df.index[1] - df.index[0]) for df in data.values() if len(df) > 1)
    held_days = t["bars"] * (step / pd.Timedelta(days=1)) * wt
    expo = held_days.groupby(t["entry"].dt.floor("D")).sum().reindex(allidx, fill_value=0.0)
    return Result(tot("g"), tot("c"), tot("mc"), tot("f"), contrib, lp, sp, expo,
                  t[["coin", "entry", "exit", "side", "ret", "bars", "why", "entry_px", "exit_px"]])


# ---------------------------------------------------------------- 성적
def vol_scale(r: pd.Series, target: float = TARGET_VOL, cap: float = MAX_LEV) -> tuple[pd.Series, pd.Series]:
    """미리 알 수 있는 정보만으로 변동성 맞춤: 어제까지 '보유한 날' 90일의 변동성으로 오늘 배율을 정한다."""
    act = r[r != 0]
    vol = act.rolling(90, min_periods=20).std().reindex(r.index).ffill().shift(1) * np.sqrt(365)
    lev = (target / vol).clip(upper=cap).fillna(1.0)
    lev = lev.where(vol > 0, 1.0)
    return r * lev, lev


def stats(r: pd.Series) -> dict:
    r = r.dropna()
    if len(r) < 20:
        return {}
    eq = (1 + r).cumprod()
    yrs = max(len(r) / 365, 1e-9)
    tot = float(eq.iloc[-1] - 1)
    sd = float(r.std())
    sh = float(r.mean() / sd * np.sqrt(365)) if sd > 0 else 0.0
    mdd = float((eq / eq.cummax() - 1).min())
    cagr = float(eq.iloc[-1] ** (1 / yrs) - 1) if eq.iloc[-1] > 0 else -1.0
    return {"sharpe": sh, "cagr": cagr, "total": tot, "mdd": mdd, "vol": sd * np.sqrt(365), "years": yrs,
            "t": sh * np.sqrt(yrs)}


def year_returns(r: pd.Series) -> dict:
    return {str(y): float((1 + g).prod() - 1) for y, g in r.groupby(r.index.year)}
