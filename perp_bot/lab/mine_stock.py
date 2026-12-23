"""주식·ETF·선물·지수에서도 같은 방식으로 패턴을 넓게 찾는다(야후 일봉, data/lab/yh).

    python -m perp_bot.lab.mine_stock run|null

- 묶음: 미국 ETF, 미국 대형주(지금 살아남은 이름이라 롱에 유리한 편향 있음), 선물(지수·원자재·채권·비트코인), 한국 ETF·주식.
- 조건: 특징 17개의 아래·위 10%(종목마다 지난 3년 안에서의 순위) + 요일 5 + 월말월초 + VIX 역전. 하나씩·둘씩 모두.
- 종가까지 보고 다음 날 시가에 들어가 1·3·5·10거래일 뒤 시가에 나온다.
- 오르는 시장에서 '그냥 들고 있기'를 실력으로 착각하지 않게, 수익에서 그 종목의 지난 3년 평균 상승분을 뺀다.
- 왕복 비용: 미국 ETF·선물 0.04%, 미국 주식 0.06%, 한국 ETF 0.06%, 한국 주식 0.25%(세금 포함).
- 찾기 2004~2015(t≥3) → 확인 2016~2020(t≥2) → 채점 2021~2026.
"""
from __future__ import annotations

import sys

import numpy as np
import pandas as pd

from . import data as D
from .mine import _rsi, accumulate, table

YH = D.ROOT / "yh"
ETF = ("SPY QQQ IWM DIA TLT GLD SLV USO UNG EEM EFA XLF XLK XLE XLV XLI XLU XLP XLY XLB SMH TQQQ SOXL UPRO TMF").split()
US = "AAPL MSFT NVDA AMZN META GOOGL TSLA AMD AVGO NFLX".split()
FUT = [f"{x}_F" for x in "ES NQ CL GC SI NG HG ZN ZB ZC ZS ZW BTC".split()]
KETF = "069500.KS 122630.KS 252670.KS 229200.KS 233740.KS".split()
KR = ("005930.KS 000660.KS 035420.KS 035720.KS 005380.KS 068270.KS 051910.KS 006400.KS 373220.KS 247540.KQ 086520.KQ 196170.KQ").split()
GROUPS = {"미국 ETF": (ETF, .0004), "미국 대형주": (US, .0006), "선물": (FUT, .0004), "한국 ETF·주식": (KETF + KR, .0025)}
HZ = (1, 3, 5, 10)
CONT = ("RSI2", "RSI14", "볼린저 위치(20)", "1일 수익", "5일 수익", "20일 수익", "120일 수익", "250일 수익", "20일 범위 속 위치",
        "250일 범위 속 위치", "거래량 배수", "그날 종가 위치", "시가 갭", "장중 수익", "변동성", "200일선과 거리", "VIX")
CONDS = [f"{c} {s}" for c in CONT for s in ("낮음", "높음")] + [f"{d}요일" for d in "월화수목금"] + ["월말월초(마지막 1일+첫 3일)", "VIX 역전(단기>3개월)"]
T0 = pd.Timestamp("2004-01-01")
CUTD = [pd.Timestamp(x) for x in ("2016-01-01", "2021-01-01")]
T3 = pd.Timestamp("2026-12-23")


def load(s: str) -> pd.DataFrame:
    d = pd.read_pickle(YH / f"{s}_1d.pkl")
    d = d.copy()
    d.index = d.index.tz_convert(d.attrs["tz"]).tz_localize(None).normalize()
    d = d[~d.index.duplicated(keep="last")].dropna(subset=["open", "close"])
    d = d[(d.open > 0) & (d.close > 0) & (d.low > 0)]
    if "adj" in d:
        k = d.adj / d.close
        for c in ("open", "high", "low", "close"):
            d[c] = d[c] * k
    return d


def features(d: pd.DataFrame, vix: pd.Series, inv: pd.Series) -> tuple[pd.DataFrame, np.ndarray]:
    o, h, l, c = d.open, d.high, d.low, d.close
    r = c.pct_change(fill_method=None)
    x = pd.DataFrame(index=d.index)
    cols = [_rsi(c, 2), _rsi(c, 14), (c - c.rolling(20).mean()) / c.rolling(20).std(), r, *[c.pct_change(n, fill_method=None) for n in (5, 20, 120, 250)],
            *[(c - l.rolling(n).min()) / (h.rolling(n).max() - l.rolling(n).min()) for n in (20, 250)],
            d.volume / d.volume.rolling(20).mean(), (c - l) / (h - l).replace(0, np.nan), o / c.shift(1) - 1, c / o - 1,
            r.rolling(20).std(), c / c.rolling(200).mean() - 1, vix.reindex(d.index, method="ffill")]
    for n, v in zip(CONT, cols):
        x[n] = v
    R = x.rolling(750, min_periods=250).rank(pct=True).to_numpy()
    M = np.zeros((len(x), len(CONDS)), "f4")
    with np.errstate(invalid="ignore"):
        M[:, 0:2 * len(CONT):2], M[:, 1:2 * len(CONT):2] = R <= .1, R >= .9
    k = 2 * len(CONT)
    wd = d.index.weekday.to_numpy()
    for i in range(5):
        M[:, k + i] = wd == i                               # 신호가 나온 날(종가)의 요일
    m = d.index.to_period("M")
    pos = pd.Series(1, index=d.index).groupby(m).cumsum().to_numpy()
    left = pd.Series(1, index=d.index)[::-1].groupby(m[::-1]).cumsum()[::-1].to_numpy().copy()
    if len(left):
        left[m == m[-1]] = 99                               # 마지막 달은 아직 월말을 모른다
    M[:, k + 5] = (left == 2) | (left == 1) | (pos <= 2)    # 다음 날 시가에 들어가므로 하루 앞서 본다
    M[:, k + 6] = inv.reindex(d.index, method="ffill").fillna(False).to_numpy(dtype=float)
    return x, M


def run(null: bool) -> None:
    v, v3 = load("_VIX").close, load("_VIX3M").close
    inv = (v / v3.reindex(v.index)).dropna() > 1
    # 미국 VIX는 한국보다 늦게 끝난다 → 한국 종목에는 하루 늦춰 쓴다
    k = len(CONDS)
    cut = [slice(0, (CUTD[0] - T0).days), slice((CUTD[0] - T0).days, (CUTD[1] - T0).days), slice((CUTD[1] - T0).days, None)]
    out = []
    for g, (syms, cost) in GROUPS.items():
        nd = (T3 - T0).days
        A = np.zeros((nd, k, k, 4), "f4"), np.zeros((nd, k, k), "f4"), np.zeros((nd, k, k), "f4")
        for s in syms:
            d = load(s)
            kr = g.startswith("한국")
            _, M = features(d, v.shift(1) if kr else v, inv.shift(1, fill_value=False) if kr else inv)
            drift = (d.open / d.open.shift(1) - 1).rolling(750, min_periods=250).mean()
            F = np.column_stack([(d.open.shift(-1 - h) / d.open.shift(-1) - 1 - h * drift).to_numpy() for h in HZ])
            if null:
                F = np.roll(F, len(F) // 2 + 61, axis=0)
            ok = np.isfinite(F).all(1) & (d.index >= T0) & (d.index < T3) & (np.arange(len(d)) >= 250)
            n = int(ok.sum())
            if n:
                accumulate(*A, M[ok], F[ok].astype("f4"), ((d.index[ok] - T0).days).to_numpy(), np.full(n, .0006 if s in KETF else cost, "f4"))
        T = table(*A, cut=cut, lags=list(HZ), hz=HZ)
        T["g"] = g
        E = T[(T["d찾기"] >= 100)]
        a = E[E["t찾기"] >= 3]
        w = a[a["t확인"] >= 2]
        print(f"[{'가짜' if null else '진짜'}] {g}: 표본 충분 {len(E):,} → 찾기 t≥3 {len(a)} → 확인 t≥2 {len(w)} → 채점 플러스 {(w['m채점'] > 0).sum()}, t≥2 {(w['t채점'] >= 2).sum()}")
        if not null:
            for r in w.sort_values("t확인", ascending=False).head(12).itertuples():
                nm = CONDS[r.a] + ("" if r.a == r.b else " + " + CONDS[r.b])
                print(f"   {'롱' if r.side > 0 else '숏'} {r.h}일 {nm:<44} 찾기 {r.m찾기:+.2%}(t{r.t찾기:.1f}) 확인 {r.m확인:+.2%}(t{r.t확인:.1f}) 채점 {r.m채점:+.2%}(t{r.t채점:.1f}, {int(r.d채점)}일)")
        out.append(T)
    (D.ROOT / "mine").mkdir(exist_ok=True)
    pd.concat(out).to_pickle(D.ROOT / "mine" / f"stock_{'null' if null else 'run'}.pkl")


if __name__ == "__main__":
    run(sys.argv[1] == "null")
