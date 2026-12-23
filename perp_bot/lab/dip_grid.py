"""급락 되돌림의 조건을 넓게 바꿔 2020~2026년 성적을 해마다 보고, 어떤 조건이 효과가 큰지 가린다.

    pip install numba
    python -m perp_bot.lab.dip_grid events fut|spot   # 신호와 결과를 모은다(spot = 바이낸스 현물, 2017-08~)
    python -m perp_bot.lab.dip_grid cond              # 조건 하나하나의 효과(해마다)
    python -m perp_bot.lab.dip_grid unseen            # 정한 규칙을 안 본 현물 자료로 시험
    python -m perp_bot.lab.dip_grid grid              # 2,000개 조합 + 해마다 과거만 보고 고르기

- 신호: 1시간 봉 RSI14 < 35, 7일 평균 하루 거래대금 기준 이상. 다음 봉 시가에 사고 hold시간 뒤 시가 또는 익절 지정가에 판다.
- 비용: 선물은 dip과 같고(펀딩 포함), 현물은 수수료 편도 0.1% + 미끄러짐. 현물은 펀딩·배율이 없다.
- 계좌: 10칸, 총 1배, 신호가 많으면 많이 빠진 것부터, 같은 코인은 하나만. 손익은 정리한 날에 적는다(낙폭은 dip_plan 쪽이 정확).
- 고르기 검증: Y년에는 Y−1년까지의 샤프로 고른 조합만 쓴다. 그해 성적은 고를 때 보지 않는다.
"""
# ruff: noqa: E701,E702
from __future__ import annotations

import sys
from concurrent.futures import ProcessPoolExecutor
from itertools import product

import numba as nb
import numpy as np
import pandas as pd

from . import data as D
from . import mine as M

E0 = pd.Timestamp("2017-08-01", tz="UTC")
HOLD, TP = (6, 12, 24, 48, 72), (0.0, .05, .10, .20)
FEAT = ("rsi14", "atr", "r24", "r168", "r720", "vol1", "vol24", "tb24", "gap_ma200", "wick_dn", "squeeze", "rel24", "f1", "liq", "b24", "b168")
SPOT = D.ROOT / "spot_h1"
STABLE = {"USDC", "TUSD", "BUSD", "FDUSD", "USDP", "PAX", "DAI", "UST", "USTC", "EUR", "GBP", "AUD", "USDS", "USDSB", "SUSD", "EURI", "AEUR",
          "XUSD", "USD1", "BFUSD", "PAXG", "WBTC", "WBETH", "BNSOL", "USDE"}


@nb.njit(cache=True)
def outcomes(o, h, cf, idx, hold, tp, fee_tp):
    n, a, b = len(idx), len(hold), len(tp)
    R, H = np.full((n, a, b), np.nan, np.float32), np.zeros((n, a, b), np.int16)
    for z in range(n):
        e = idx[z] + 1
        if e >= len(o) or not np.isfinite(o[e]): continue
        px = o[e]
        for j in range(b):
            hit = -1
            if tp[j] > 0:
                for q in range(e, min(e + hold[-1], len(o))):
                    if h[q] > px * (1 + tp[j]): hit = q; break
            for i in range(a):
                x = e + hold[i]
                if x >= len(o): continue
                if hit >= 0 and hit < x:
                    R[z, i, j], H[z, i, j] = tp[j] - (cf[hit] - cf[e]) - fee_tp, hit - e + 1
                else:
                    R[z, i, j], H[z, i, j] = o[x] / px - 1 - (cf[x] - cf[e]), hold[i]
    return R, H


def _ev(a):
    s, kind = a
    if kind == "spot":
        M.H1, M.FA = SPOT, SPOT / "없음"
    df = M.load(s)
    if df is None:
        return None
    x = M.features(s, df, _ev.B)
    ok = (x.rsi14 < 35) & (x.liq >= (1e6 if kind == "spot" else 5e6)) & (np.arange(len(x)) >= 168)
    i = np.flatnonzero(ok.to_numpy())
    if not len(i):
        return None
    side = M.side_cost(x.liq.to_numpy()[i]) + (.00055 if kind == "spot" else 0)
    tpfee = .001 if kind == "spot" else .00015
    R, H = outcomes(df.open.ffill().to_numpy(), df.high.fillna(0).to_numpy(), M.fund(s, df.index).cumsum().to_numpy(), i, np.array(HOLD), np.array(TP), tpfee)
    hit = H < np.array(HOLD)[None, :, None]
    R -= (side[:, None, None] * np.where(hit, 1, 2)).astype("f4")          # 익절로 나가면 나가는 쪽은 지정가 비용만
    e = x.iloc[i][list(FEAT)].astype("f4").reset_index(drop=True)
    e.insert(0, "s", s)
    e.insert(0, "t", ((x.index[i] - E0) // pd.Timedelta(hours=1)).astype("i4"))
    e["age"] = (i / 24).astype("f4")
    return e, R.reshape(len(i), -1), H.reshape(len(i), -1)


def _btc(kind):
    if kind == "fut":
        return M.btc()
    c = pd.read_pickle(SPOT / "BTCUSDT.pkl").close.astype(float)
    c = c.reindex(pd.date_range(c.index[0], c.index[-1], freq="h")).ffill()
    return pd.DataFrame({"b24": c.pct_change(24), "b168": c.pct_change(168), "bvol": c.pct_change().rolling(168).std()})


def _init(B):
    _ev.B = B


def events(kind: str) -> None:
    syms = sorted(p.stem for p in (SPOT if kind == "spot" else M.H1).glob("*.pkl"))
    syms = [s for s in syms if s[:-4] not in STABLE]
    with ProcessPoolExecutor(4, initializer=_init, initargs=(_btc(kind),)) as ex:
        got = [g for g in ex.map(_ev, [(s, kind) for s in syms], chunksize=6) if g]
    E = pd.concat([g[0] for g in got], ignore_index=True)
    R, H = np.concatenate([g[1] for g in got]), np.concatenate([g[2] for g in got])
    o = np.lexsort((E.r24.to_numpy(), E.t.to_numpy()))
    E = E.iloc[o].reset_index(drop=True)
    E["n"] = (E.rsi14 < 25).groupby(E.t).transform("sum").astype("f4")      # 같은 시각에 RSI 25 아래인 코인 수
    E["yr"] = (E0 + pd.to_timedelta(E.t, unit="h")).dt.year.astype("i2")
    E.to_pickle(M.OUT / f"ev_{kind}.pkl")
    np.save(M.OUT / f"ev_{kind}_R.npy", R[o]); np.save(M.OUT / f"ev_{kind}_H.npy", H[o])
    print(kind, len(got), "종목", len(E), "신호", E.groupby("yr").size().to_dict())


@nb.njit(cache=True)
def book(t, s, r, h, keep, K, ns):
    """칸 K개 계좌 → 실제로 산 신호 번호."""
    end, busy, out = np.zeros(K, np.int64), np.zeros(ns, np.int64), []
    for i in range(len(t)):
        if not keep[i] or not np.isfinite(r[i]): continue
        e = t[i] + 1
        if busy[s[i]] > e: continue
        for k in range(K):
            if end[k] <= e:
                end[k] = busy[s[i]] = e + h[i]
                out.append(i); break
    return np.array(out, np.int64)


class Ev:
    def __init__(self, kind):
        self.E = pd.read_pickle(M.OUT / f"ev_{kind}.pkl")
        self.R, self.H = np.load(M.OUT / f"ev_{kind}_R.npy", mmap_mode="r"), np.load(M.OUT / f"ev_{kind}_H.npy", mmap_mode="r")
        self.t = self.E.t.to_numpy("i8"); self.s, u = pd.factorize(self.E.s); self.s = self.s.astype("i8"); self.ns = len(u)
        self.yr = self.E.yr.to_numpy(); self.c: dict = {}

    def col(self, hold, tp):
        k = HOLD.index(hold) * len(TP) + TP.index(tp)
        if k not in self.c:
            self.c = {k: (np.array(self.R[:, k], "f8"), np.array(self.H[:, k], "i8"))}
        return self.c[k]

    def run(self, keep, hold=24, tp=.1, K=10):
        r, h = self.col(hold, tp)
        i = book(self.t, self.s, r, h, keep, K, self.ns)
        return i, r[i], (self.t[i] + 1 + h[i]) // 24


def tday(r, d) -> float:
    g = pd.DataFrame({"r": r, "d": d}).groupby("d").r.agg(["sum", "size"])
    e = g["sum"] - r.mean() * g["size"]
    return float(r.sum() / np.sqrt((e ** 2).sum())) if len(g) > 5 else np.nan


def daily(r, d, a, z, K=10) -> np.ndarray:
    x = np.bincount(np.clip(d, 0, 4000), r / K, 4001)
    return x[max(0, (pd.Timestamp(f"{a}-01-01", tz="UTC") - E0).days):(pd.Timestamp(f"{z}-01-01", tz="UTC") - E0).days]


def sh(x) -> float:
    return float(x.mean() / x.std() * 365 ** .5) if x.std() > 0 else np.nan


def line(nm, V, keep, years, **k) -> str:
    i, r, d = V.run(keep, **k)
    y = V.yr[i]
    ys = " ".join(f"{q % 100}:{r[y == q].mean() if (y == q).any() else np.nan:+.1%}({(y == q).sum()})" for q in years)
    return f"{nm:<30}{len(r):6d}건 {r.mean():+.2%} t{tday(r, V.t[i] // 24):4.1f} 승{(r > 0).mean():.0%} 샤프 {sh(daily(r, d, years[0], years[-1] + 1)):5.2f} | {ys}"


BUCK = {"RSI": ("rsi14", [0, 15, 20, 25, 30, 35]), "7일 변동성": ("atr", [0, .01, .016, .0229, .03, 9]), "24시간 하락(σ)": ("r24", [-99, -3, -2, -1.2, 9]),
        "7일 수익(σ)": ("r168", [-99, -2, -1, 0, 99]), "30일 수익(σ)": ("r720", [-99, -1, 0, 1, 99]), "BTC 24시간": ("b24", [-1, -.08, -.05, -.02, 0, .02, 1]),
        "BTC 7일": ("b168", [-1, -.1, 0, .1, 9]), "BTC보다 더 빠짐(24h)": ("rel24", [-9, -.2, -.1, -.05, 0, 9]), "같이 급락한 코인 수": ("n", [-1, 1, 5, 20, 60, 9999]),
        "1시간 거래량 배수": ("vol1", [0, 1, 2, 5, 999]), "24시간 거래량 배수": ("vol24", [0, .7, 1.5, 3, 999]), "24h 시장가 매수 비율": ("tb24", [0, .46, .48, .5, 1]),
        "아래꼬리": ("wick_dn", [-1, .1, .3, .6, 1.1]), "펀딩": ("f1", [-9, -.0005, 0, .0001, 9]), "하루 거래대금": ("liq", [0, 1e7, 3e7, 1e8, 3e8, 1e13]),
        "상장 뒤 일수": ("age", [0, 30, 90, 365, 9999])}


def cond() -> None:
    V = Ev("fut"); years = range(2020, 2027); E = V.E
    base = (E.rsi14 < 30).to_numpy() & (E.atr >= .016).to_numpy()
    print("바탕: RSI<30, 변동성 1.6%↑, 24시간·익절 10%. 조건 효과를 보려고 칸 수 제한 없음. 괄호는 건수\n" + line("바탕", V, base, years, K=500))
    for nm, (c, b) in BUCK.items():
        print("--", nm)
        x = E[c].to_numpy()
        bs = (E.rsi14 < 35).to_numpy() & (E.atr >= .016).to_numpy() if c == "rsi14" else (E.rsi14 < 30).to_numpy() if c == "atr" else base
        for a, z in zip(b, b[1:]):
            print(line(f"  {a:g} ~ {z:g}", V, bs & (x > a) & (x <= z), years, K=500))
    for h, t in product(HOLD, TP):
        print(line(f"  {h}시간 익절 {t:.0%}", V, base, years, K=500, hold=h, tp=t))


G = dict(rsi=(15, 20, 25, 30, 35), atr=(0., .016, .0229, .03), btc=(9., 0., -.02, -.04, -.06), hold=HOLD, tp=TP)


def allrules(V, a, z) -> tuple[pd.DataFrame, np.ndarray]:
    rs, at, bt = (V.E[k].to_numpy() for k in ("rsi14", "atr", "b24"))
    rows, D_ = [], []
    for h, t in product(HOLD, TP):
        for q, v, b in product(G["rsi"], G["atr"], G["btc"]):
            i, r, d = V.run((rs < q) & (at >= v) & (bt < b), h, t)
            y = V.yr[i]
            rows.append(dict(rsi=q, atr=v, btc=b, hold=h, tp=t, n=len(r), m=r.mean() if len(r) else np.nan, t=tday(r, V.t[i] // 24)) |
                        {f"n{k}": (y == k).sum() for k in range(a, z)} | {f"m{k}": r[y == k].mean() if (y == k).any() else np.nan for k in range(a, z)})
            D_.append(daily(r, d, a, z))
    return pd.DataFrame(rows), np.array(D_)


def grid() -> None:
    V = Ev("fut"); T, X = allrules(V, 2020, 2027)
    T.to_pickle(M.OUT / "dgrid.pkl"); np.save(M.OUT / "dgrid.npy", X)
    yi = np.array([(pd.Timestamp("2020-01-01") + pd.Timedelta(days=i)).year for i in range(X.shape[1])])
    S = lambda x: x.mean(1) / np.where(x.std(1) > 0, x.std(1), np.nan) * 365 ** .5  # noqa: E731
    Yr = np.column_stack([X[:, yi == y].sum(1) for y in range(2020, 2027)])
    T["sh"], T["pos"] = S(X), (Yr > 0).sum(1)
    print(f"조합 {len(T)}개: 7년 전체 플러스 {(X.sum(1) > 0).mean():.0%}, 7년 모두 플러스 {(T.pos == 7).sum()}개, 6년 이상 {(T.pos >= 6).sum()}개, 샤프 중앙 {T.sh.median():.2f}")
    for k in G:
        print(f"-- {k}: " + " | ".join(f"{v:g}: 샤프 중앙 {g.sh.median():.2f}, 거래당 {g.m.median():+.2%}, 플러스 연도 {g.pos.mean():.1f}" for v, g in T.groupby(k)))
    T["yr"] = [" ".join(f"{v:+.0%}" for v in q) for q in Yr]
    for nm, Q in (("샤프 상위", T[T.n >= 300].nlargest(12, "sh")), ("t 상위", T[T.n >= 300].nlargest(8, "t"))):
        print("--", nm); print(Q[["rsi", "atr", "btc", "hold", "tp", "n", "m", "t", "sh", "pos", "yr"]].round(4).to_string(index=False))
    print("-- 해마다 과거만 보고 고르기(그해 수익 / 샤프)")
    one, ens = [], []
    for y in range(2021, 2027):
        past, now = X[:, yi < y], X[:, yi == y]
        n = T[[f"n{k}" for k in range(2020, y)]].sum(1).to_numpy()
        s = np.where(n >= 60 * (y - 2020), S(past), -9); o = np.argsort(-np.nan_to_num(s, nan=-9))
        b = T.iloc[o[0]]; one.append(now[o[0]]); ens.append(now[o[:50]].mean(0))
        print(f"  {y}: 1등 RSI<{b.rsi:g} 변동성≥{b.atr:g} BTC<{b.btc:g} {b.hold:g}시간 익절 {b.tp:g} (과거 샤프 {s[o[0]]:.2f}) → {now[o[0]].sum():+.0%} / {sh(now[o[0]]):.2f}"
              f" · 상위 50개 평균 {ens[-1].sum():+.0%} / {sh(ens[-1]):.2f} · 전체 조합 평균 {now.mean(0).sum():+.0%}")
    for nm, q in (("1등", one), ("상위 50개 평균", ens)):
        q = np.concatenate(q); e = np.cumsum(q); print(f"  {nm} 이어 붙이면 2021~26 샤프 {sh(q):.2f}, 연 {q.mean() * 365:+.0%}, 낙폭 {(e - np.maximum.accumulate(e)).min():+.0%}")


# 선물 2020~2026 결과로 정한 뒤, 현물(2017~2019년·현물에만 있던 코인)로 시험할 때는 바꾸지 않는다
FINAL = {"A 폭락 되돌림 48시간·익절5": (30, .0229, -.04, 48, .05), "A 48시간·익절10": (30, .0229, -.04, 48, .10), "A 72시간·익절20": (30, .0229, -.04, 72, .20),
         "B 지난 운용안(BTC 조건 없음)": (25, .0229, 9., 24, .10), "C B에서 BTC가 안 빠진 날만": (25, .0229, None, 24, .10)}


def unseen() -> None:
    fut = {p.stem for p in M.H1.glob("*.pkl")}
    V = Ev("spot"); E = V.E
    only = ~E.s.isin(fut | {s.replace("1000", "") for s in fut if s.startswith("1000")}).to_numpy()
    for nm, m, ys in (("현물 2017~2019(선물 자료 이전)", E.yr.to_numpy() < 2020, range(2017, 2020)), ("현물에만 있던 코인 2020~2026", only & (E.yr.to_numpy() >= 2020), range(2020, 2027))):
        print(f"== {nm}: 코인 {E.s[m].nunique()}개")
        for k, (q, a, b, h, t) in FINAL.items():
            c = (E.b24 >= -.02) if b is None else (E.b24 < b)
            print(line(k, V, m & ((E.rsi14 < q) & (E.atr >= a) & c).to_numpy(), ys, hold=h, tp=t))


if __name__ == "__main__":
    {"events": lambda: events(sys.argv[2]), "cond": cond, "grid": grid, "unseen": unseen}[sys.argv[1]]()
