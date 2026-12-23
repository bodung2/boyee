"""조건을 넓게 섞어 매매 패턴을 기계적으로 찾는다(편견 없이 뒤지되, 우연을 걸러내는 절차를 먼저 고정).

    python -m perp_bot.lab.mine run|null

- 자료: 바이낸스 USDT 선물 전 종목(약 930개, 상장폐지 포함) 1시간 봉과 펀딩(data/lab/h1, data/lab/fund_all). 2020-01~2026-11.
- 조건: 특징 28개의 아래 10%·위 10%(경계는 찾는 기간 자료로만 정함) + 시간대·주말. 하나씩, 그리고 둘씩 모두 섞는다.
  신호는 봉이 끝난 뒤 다음 봉 시가에 들어가 1·4·24·72시간 뒤 시가에 나온다. 롱·숏 모두.
- 비용: 수수료 0.045% + 미끄러짐(하루 거래대금 2억 달러↑ 0.01%, 5천만↑ 0.03%, 2천만↑ 0.05%, 그 아래 0.10%)을 양쪽에. 펀딩 포함.
  최근 7일 평균 거래대금 500만 달러 이상인 때만.
- 세 단계: 찾기 2020~2022(t≥3, 100일·300건 이상) → 확인 2023~2024(t≥2) → 마지막 채점 2025~2026(손대지 않은 기간).
  수익은 신호마다 같은 금액을 건다고 보고, t는 같은 날 신호를 한 덩어리로 묶어 보유가 겹치는 만큼 뉴이-웨스트로 낮춘다.
- null: 종목마다 신호와 수익의 시점을 크게 어긋나게 해서(연결을 끊고) 똑같이 돌린다. 여기서도 비슷하게 많이 통과하면 진짜 결과도 우연이다.
"""
from __future__ import annotations

import sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

from . import data as D

H1, FA, OUT = D.ROOT / "h1", D.ROOT / "fund_all", D.ROOT / "mine"
HZ = (1, 4, 24, 72)
T0, T1, T2, T3 = (pd.Timestamp(x, tz="UTC") for x in ("2020-01-01", "2023-01-01", "2025-01-01", "2026-12-01"))
MIN_LIQ = 5e6
CONT = ("rsi14", "rsi3", "z20", "r1", "r4", "r24", "r168", "r720", "pos24", "pos168", "vol1", "vol24", "tb1", "tb24", "squeeze",
        "body", "wick_up", "wick_dn", "atr", "gap_ma200", "b24", "b168", "bvol", "rel24", "rel168", "f1", "f7d", "liq")
FLAGS = ("새 상장(30일 안)", "UTC 0~4시", "UTC 4~8시", "UTC 8~12시", "UTC 12~16시", "UTC 16~20시", "UTC 20~24시", "주말")
NAMES = {"rsi14": "RSI14", "rsi3": "RSI3", "z20": "볼린저 위치(20)", "r1": "1시간 수익", "r4": "4시간 수익", "r24": "24시간 수익",
         "r168": "7일 수익", "r720": "30일 수익", "pos24": "24시간 범위 속 위치", "pos168": "7일 범위 속 위치", "vol1": "1시간 거래량 배수",
         "vol24": "24시간 거래량 배수", "tb1": "1시간 시장가 매수 비율", "tb24": "24시간 시장가 매수 비율", "squeeze": "밴드 폭",
         "body": "캔들 몸통", "wick_up": "윗꼬리", "wick_dn": "아래꼬리", "atr": "변동성", "gap_ma200": "200봉 평균과 거리",
         "b24": "BTC 24시간", "b168": "BTC 7일", "bvol": "BTC 변동성", "rel24": "BTC 대비 24시간", "rel168": "BTC 대비 7일",
         "f1": "최근 펀딩", "f7d": "7일 펀딩", "liq": "거래대금"}
CONDS = [f"{NAMES[c]} {s}" for c in CONT for s in ("낮음", "높음")] + list(FLAGS)


def _rsi(c, n):
    d = c.diff()
    u, v = d.clip(lower=0).ewm(alpha=1 / n).mean(), (-d.clip(upper=0)).ewm(alpha=1 / n).mean()
    return 100 * u / (u + v)


def load(s: str) -> pd.DataFrame | None:
    df = pd.read_pickle(H1 / f"{s}.pkl").astype("float64")
    if len(df) < 1000:
        return None
    dead = df["volume"] <= 0
    if dead.iloc[-48:].all():                              # 거래가 끊긴 뒤의 빈 봉은 버린다
        df = df[:df.index[~dead][-1]] if (~dead).any() else df[:0]
    if len(df) < 1000:
        return None
    return df.reindex(pd.date_range(df.index[0], df.index[-1], freq="h"))


def btc() -> pd.DataFrame:
    c = load("BTCUSDT")["close"]
    v = c.pct_change().rolling(168).std()
    return pd.DataFrame({"b24": c.pct_change(24), "b168": c.pct_change(168), "bvol": v})


def features(s: str, df: pd.DataFrame, B: pd.DataFrame) -> pd.DataFrame:
    """t행 = t봉이 끝난 때 아는 값."""
    o, h, l, c = (df[k] for k in ("open", "high", "low", "close"))
    q, r = df["quote_volume"], c.pct_change(fill_method=None)
    sd = r.rolling(168, min_periods=100).std()
    x = pd.DataFrame(index=df.index)
    x["rsi14"], x["rsi3"] = _rsi(c, 14), _rsi(c, 3)
    m20, s20 = c.rolling(20).mean(), c.rolling(20).std()
    x["z20"] = (c - m20) / s20
    for n in (1, 4, 24, 168, 720):
        x[f"r{n}"] = c.pct_change(n, fill_method=None) / (sd * np.sqrt(n))
    for n in (24, 168):
        hi, lo = h.rolling(n).max(), l.rolling(n).min()
        x[f"pos{n}"] = (c - lo) / (hi - lo)
    x["vol1"] = q / q.rolling(168, min_periods=100).mean()
    x["vol24"] = q.rolling(24).mean() / q.rolling(720, min_periods=300).mean()
    tb = df["taker_buy_volume"]
    x["tb1"], x["tb24"] = tb / df["volume"], tb.rolling(24).sum() / df["volume"].rolling(24).sum()
    bw = s20 / m20
    x["squeeze"] = bw / bw.rolling(168, min_periods=100).mean()
    rng = (h - l).replace(0, np.nan)
    x["body"], x["wick_up"], x["wick_dn"] = (c - o) / rng, (h - np.maximum(o, c)) / rng, (np.minimum(o, c) - l) / rng
    x["atr"] = sd
    x["gap_ma200"] = (c / c.rolling(200).mean() - 1) / (sd * np.sqrt(200))
    for k in B:
        x[k] = B[k].reindex(df.index)
    x["rel24"] = c.pct_change(24, fill_method=None) - x["b24"]
    x["rel168"] = c.pct_change(168, fill_method=None) - x["b168"]
    f = fund(s, df.index)
    per8 = f.rolling(8, min_periods=1).sum()               # 정산 주기가 1·4·8시간으로 달라 8시간 합으로 맞춘다
    x["f1"], x["f7d"] = per8, f.rolling(168, min_periods=100).sum()
    x["liq"] = q.rolling(168, min_periods=100).mean() * 24
    return x[list(CONT)]


def fund(s: str, idx) -> pd.Series:
    p = FA / f"{s}.pkl"
    f = pd.read_pickle(p) if p.exists() else pd.Series(dtype=float)
    return f.reindex(idx).fillna(0.0) if len(f) else pd.Series(0.0, index=idx)


def side_cost(liq: np.ndarray) -> np.ndarray:
    return 0.00045 + np.select([liq >= 2e8, liq >= 5e7, liq >= 2e7], [.0001, .0003, .0005], .001)


def forward(s: str, df: pd.DataFrame, h: int) -> np.ndarray:
    """t봉이 끝난 뒤 t+1봉 시가 → t+1+h봉 시가 롱 수익(낸 펀딩 뺀 값). 들고 있는 동안의 정산 시각만 센다."""
    o = df["open"]
    cf = fund(s, df.index).cumsum()
    return (o.shift(-1 - h) / o.shift(-1) - 1 - (cf.shift(-1 - h) - cf.shift(-1))).to_numpy()


def quantiles(B: pd.DataFrame, syms: list[str]) -> tuple[np.ndarray, np.ndarray]:
    """찾는 기간(~2022) 자료를 고르게 뽑아 특징별 10%·90% 경계."""
    xs = []
    for s in syms[::3]:
        df = load(s)
        if df is None or df.index[0] >= T1:
            continue
        x = features(s, df, B)
        x = x[(x.index < T1) & (x.liq >= MIN_LIQ)].iloc[720::29]
        xs.append(x)
    X = pd.concat(xs)
    return X.quantile(.1).to_numpy(), X.quantile(.9).to_numpy()


_G: dict = {}


def _init(B, lo, hi, shift):
    _G.update(B=B, lo=lo, hi=hi, shift=shift)


def accumulate(R, C, N, M, F, day, c) -> None:
    """한 종목의 조건 행렬 M(봉×조건)·앞으로의 수익 F(봉×보유)·비용 c를 날짜별 조건쌍 합계에 더한다."""
    for j in range(M.shape[1]):
        e = np.flatnonzero(M[:, j])
        if not len(e):
            continue
        Mj, dj = M[e], day[e]
        st = np.flatnonzero(np.r_[True, dj[1:] != dj[:-1]])
        ud = dj[st]
        N[ud, j] += np.add.reduceat(Mj, st)
        C[ud, j] += np.add.reduceat(Mj * c[e, None], st)
        for hh in range(F.shape[1]):
            R[ud, j, :, hh] += np.add.reduceat(Mj * F[e, hh, None], st)


def _chunk(syms):
    nd, k, nh = (T3 - T0).days, len(CONDS), len(HZ)
    R, C, N = np.zeros((nd, k, k, nh), "f4"), np.zeros((nd, k, k), "f4"), np.zeros((nd, k, k), "f4")
    for s in syms:
        df = load(s)
        if df is None:
            continue
        x = features(s, df, _G["B"])
        a = x.to_numpy()
        ix = x.index
        F = np.column_stack([forward(s, df, h) for h in HZ])
        if _G["shift"]:
            F = np.roll(F, len(F) // 2 + 317, axis=0)
        ok = (x.liq.to_numpy() >= MIN_LIQ) & np.isfinite(F).all(1) & (ix >= T0) & (ix < T3) & (np.arange(len(x)) >= 168)
        with np.errstate(invalid="ignore"):
            M = np.empty((len(x), k), "f4")
            M[:, 0:2 * len(CONT):2], M[:, 1:2 * len(CONT):2] = a <= _G["lo"], a >= _G["hi"]
        hr = ix.hour.to_numpy()
        fl = [np.arange(len(x)) < 720] + [(hr // 4) == j for j in range(6)] + [ix.weekday.to_numpy() >= 5]
        M[:, 2 * len(CONT):] = np.column_stack(fl)
        M, F, day, c = M[ok], F[ok].astype("f4"), ((ix[ok] - T0).days).to_numpy(), side_cost(x.liq.to_numpy()[ok]).astype("f4") * 2
        if not len(M):
            continue
        accumulate(R, C, N, M, F, day, c)
    return R, C, N


def ratio_t(S: np.ndarray, n: np.ndarray, lag: int) -> tuple[np.ndarray, np.ndarray]:
    """신호마다 같은 금액을 걸 때의 평균 수익과 t(날짜별로 묶고 뉴이-웨스트). S: 날짜별 수익 합, n: 날짜별 신호 수.

    날짜별 평균을 다시 평균 내면 안 된다: 금방 반등한 날은 신호가 적고 계속 빠진 날은 많아서, 그날이 끝나야 아는
    신호 수로 돈을 나눈 셈이 되어 되돌림 규칙이 크게 부풀려진다(2026-12-23에 실제로 겪음)."""
    m = S.sum(0) / np.maximum(n.sum(0), 1)
    e = S - m * n
    v = (e ** 2).sum(0)
    for g in range(1, lag + 1):
        v = v + 2 * (1 - g / (lag + 1)) * (e[g:] * e[:-g]).sum(0)
    return m, S.sum(0) / np.sqrt(np.maximum(v, 1e-12))


def table(R, C, N, cut=None, lags=None, hz=HZ) -> pd.DataFrame:
    k = R.shape[1]
    I, J = np.triu_indices(k)
    n = N[:, I, J]
    lags = lags or [int(np.ceil(h / 24)) for h in hz]
    cut = cut or [slice(0, (T1 - T0).days), slice((T1 - T0).days, (T2 - T0).days), slice((T2 - T0).days, None)]
    out = []
    c = C[:, I, J].astype("f8")
    n = n.astype("f8")
    for hh, h in enumerate(hz):
        g = R[:, I, J, hh].astype("f8")
        for side in (1, -1):
            d = {"a": I, "b": J, "h": h, "side": side}
            for p, sl in zip(("찾기", "확인", "채점"), cut):
                m, t = ratio_t(side * g[sl] - c[sl], n[sl], lags[hh])
                d |= {f"t{p}": t, f"m{p}": m, f"g{p}": side * g[sl].sum(0) / np.maximum(n[sl].sum(0), 1),
                      f"d{p}": (n[sl] > 0).sum(0), f"n{p}": n[sl].sum(0)}
            out.append(pd.DataFrame(d))
    return pd.concat(out, ignore_index=True)


def name(r) -> str:
    a = CONDS[int(r.a)] + ("" if r.a == r.b else " + " + CONDS[int(r.b)])
    return f"{'롱' if r.side > 0 else '숏'} {int(r.h)}시간: {a}"


def main(null: bool) -> None:
    syms = sorted(p.stem for p in H1.glob("*.pkl"))
    B = btc()
    lo, hi = quantiles(B, syms)
    big = sorted(syms, key=lambda s: -(H1 / f"{s}.pkl").stat().st_size)
    parts = [big[i::12] for i in range(12)]
    tot = None
    with ProcessPoolExecutor(3, initializer=_init, initargs=(B, lo, hi, null)) as ex:
        for p in ex.map(_chunk, parts):
            tot = p if tot is None else tuple(a + b for a, b in zip(tot, p))
    T = table(*tot)
    OUT.mkdir(exist_ok=True)
    T.to_pickle(OUT / ("null.pkl" if null else "run.pkl"))
    if not null:
        np.savez_compressed(OUT / "daily.npz", R=tot[0], C=tot[1], N=tot[2], lo=lo, hi=hi)
    report(T, null)


def report(T: pd.DataFrame, null: bool = False) -> None:
    E = T[(T["d찾기"] >= 100) & (T["n찾기"] >= 300)]
    A = E[E["t찾기"] >= 3]
    V = A[A["t확인"] >= 2]
    P = V[(V["t채점"] >= 2)]
    print(f"[{'가짜(시점 어긋남)' if null else '진짜'}] 규칙 {len(T):,}개 중 표본 충분 {len(E):,}개 → 찾기 통과 {len(A):,} → 확인 통과 {len(V):,} "
          f"→ 채점 기간 플러스 {(V['m채점'] > 0).sum():,}, t≥2 {len(P):,}")
    print(f"  비용 전으로만 보면: 찾기 기간 플러스 {(E['g찾기'] > 0).mean():.0%}")
    for h in HZ:
        a, v = A[A.h == h], V[V.h == h]
        print(f"  {h}시간 보유: 찾기 {len(a)} → 확인 {len(v)} → 채점 플러스 {(v['m채점'] > 0).sum()} / t≥2 {(v['t채점'] >= 2).sum()}")
    for r in V.sort_values("t확인", ascending=False).head(40).itertuples():
        print(f"  {name(r):<60} 찾기 {r.m찾기:+.2%}(t{r.t찾기:.1f}) 확인 {r.m확인:+.2%}(t{r.t확인:.1f}) 채점 {r.m채점:+.2%}(t{r.t채점:.1f}, {int(r.n채점):,}건·{int(r.d채점)}일)")


if __name__ == "__main__":
    main(sys.argv[1] == "null")
