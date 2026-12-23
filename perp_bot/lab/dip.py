"""mine에서 살아남은 '급락 코인 되돌림'을 실제 계좌처럼 굴려 본다(칸 수 제한, 그 시각까지 아는 것만 사용).

    python -m perp_bot.lab.dip build     # 신호 재료를 한 번 모아 둔다
    python -m perp_bot.lab.dip grid      # 규칙 비교(2020~2024로 고르고 2025~2026 채점)
    python -m perp_bot.lab.dip check     # 남은 후보를 조건·칸·비용·지연을 바꿔 다시(하이퍼리퀴드 종목만도)

- 돈을 K칸으로 나눠 신호가 나면 다음 봉 시가에 한 칸(자본의 1/K × 배율)씩 산다. 칸이 모자라면 더 많이 빠진 것부터.
- 정해진 시간 뒤 시가에 판다. 비용·펀딩은 mine과 같다. 한 종목은 한 번에 한 칸만.
- hedge: 산 만큼 BTC를 숏(시장 전체 하락을 지운다. BTC 왕복 비용 0.11% 추가).
- 자본은 1로 고정해 더한 수익(일 단위)으로 샤프를 재고, 복리·청산은 따로 계산한다.
"""
from __future__ import annotations

import sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

from .mine import H1, MIN_LIQ, OUT, T0, T3, btc, features, fund, load, side_cost

GRID = pd.date_range(T0, T3, freq="h", inclusive="left")
KEYS = ("rsi14", "rsi3", "z20", "r1", "r24", "r168", "atr", "vol1", "tb24", "f1", "liq", "open", "high", "low", "cf")


def _one(s):
    df = load(s)
    if df is None:
        return None
    x = features(s, df, _B)
    x["open"], x["high"], x["low"], x["cf"] = df["open"], df["high"], df["low"], fund(s, df.index).cumsum()
    x.loc[x.index[:168], "liq"] = np.nan
    return s, x[list(KEYS)].reindex(GRID).to_numpy("f4")


_B = None


def build() -> None:
    global _B
    _B = btc()
    syms = sorted(p.stem for p in H1.glob("*.pkl"))
    with ProcessPoolExecutor(3) as ex:
        got = [g for g in ex.map(_one, syms, chunksize=8) if g is not None and (g[1][:, KEYS.index("liq")] >= MIN_LIQ).any()]
    for i, k in enumerate(KEYS):
        np.save(OUT / f"p_{k}.npy", np.column_stack([g[1][:, i] for g in got]))
    pd.Series([g[0] for g in got]).to_pickle(OUT / "p_syms.pkl")
    print(len(got), "종목")


def panel() -> dict:
    P = {k: np.load(OUT / f"p_{k}.npy", mmap_mode="r") for k in KEYS}
    P["syms"] = list(pd.read_pickle(OUT / "p_syms.pkl"))
    return P


def signals(P, cond, top=None):
    """cond: {특징: (방향, 경계)}. → 신호 (시각, 종목) 목록과 정렬용 하락 정도(24시간 수익 점수)."""
    ok = np.asarray(P["liq"]) >= (top or MIN_LIQ)
    for k, (sg, th) in cond.items():
        ok = ok & ((P[k] <= th) if sg == "<" else (P[k] >= th))
    t, s = np.nonzero(ok)
    return t, s, np.asarray(P["r24"])[t, s]


def simulate(P, sig, hold, K, hedge=False, extra=0.0, delay=0):
    """→ 거래표(들어간 시각, 종목, 순수익, 거래 중 최저), 시간별 손익(칸 1/K 기준)."""
    t, s, rank = sig
    O, L, cf, liq = P["open"], P["low"], P["cf"], P["liq"]
    b = P["syms"].index("BTCUSDT")
    n = len(O)
    busy, free, rel, tr = {}, K, [], []
    pnl = np.zeros(n)
    bounds = np.flatnonzero(np.r_[True, t[1:] != t[:-1], True])
    for i in range(len(bounds) - 1):
        a, z = bounds[i], bounds[i + 1]
        e = t[a] + 1 + delay
        x = e + hold
        if x >= n:
            break
        while rel and rel[0] <= e:
            rel.pop(0)
            free += 1
        if free <= 0:
            continue
        for j in a + np.argsort(rank[a:z], kind="stable"):
            if free <= 0:
                break
            c = s[j]
            if busy.get(c, -1) > e:
                continue
            p = np.array(O[e:x + 1, c], "f8")
            if not np.isfinite(p[0]):
                continue
            p = pd.Series(p).ffill().to_numpy()            # 거래가 끊기면 마지막 가격으로 정리
            step = np.diff(p) / p[0] - np.diff(np.nan_to_num(np.array(cf[e:x + 1, c], "f8"), nan=np.nanmax(cf[e:x + 1, c])))
            cost = 2 * (float(side_cost(np.array([liq[t[a], c]]))[0]) + extra)
            if hedge and c != b:
                q = np.array(O[e:x + 1, b], "f8")
                step = step - np.diff(q) / q[0] + np.diff(np.array(cf[e:x + 1, b], "f8"))
                cost += 0.0011
            step[0] -= cost
            pnl[e:x] += step / K
            lo = np.nanmin(L[e:x, c]) / p[0] - 1
            tr.append((e, c, step.sum(), lo))
            busy[c] = x
            rel.append(x)
            free -= 1
    return pd.DataFrame(tr, columns=["e", "c", "r", "lo"]), pd.Series(pnl, index=GRID)


def stat(pnl, a, z):
    d = pnl[(pnl.index >= a) & (pnl.index < z)].resample("D").sum()
    eq = d.cumsum()
    return d.mean() / d.std() * 365 ** .5 if d.std() else np.nan, d.mean() * 365, (eq - eq.cummax()).min(), d.min()


RULES = {
    "RSI14<35": {"rsi14": ("<", 35)},
    "RSI14<25": {"rsi14": ("<", 25)},
    "RSI14<20": {"rsi14": ("<", 20)},
    "RSI14<35·변동성 큼": {"rsi14": ("<", 35), "atr": (">", .0229)},
    "RSI14<25·변동성 큼": {"rsi14": ("<", 25), "atr": (">", .0229)},
    "RSI3<16·1시간 급락": {"rsi3": ("<", 16), "r1": ("<", -1.12)},
    "RSI3<5·1시간 급락 3σ": {"rsi3": ("<", 5), "r1": ("<", -3)},
    "RSI3<16·24시간 급락": {"rsi3": ("<", 16), "r24": ("<", -1.13)},
    "24시간 −2.5σ·RSI14<25": {"r24": ("<", -2.5), "rsi14": ("<", 25)},
    "볼린저<−1.7·1시간 거래량 3배": {"z20": ("<", -1.7), "vol1": (">", 3)},
    "볼린저<−1.7·7일 하락": {"z20": ("<", -1.7), "r168": ("<", -1.08)},
}
Y = lambda y: pd.Timestamp(f"{y}-01-01", tz="UTC")  # noqa: E731


def _job(a):
    nm, h, K, hg = a
    P = panel()
    tr, pnl = simulate(P, signals(P, RULES[nm]), h, K, hg)
    return nm, h, K, hg, len(tr), tr.r.mean(), *stat(pnl, Y(2020), Y(2023)), *stat(pnl, Y(2023), Y(2025)), *stat(pnl, Y(2025), Y(2027))


def grid() -> None:
    jobs = [(nm, h, 10, hg) for nm in RULES for h in (4, 24) for hg in (False, True)]
    with ProcessPoolExecutor(4) as ex:
        R = pd.DataFrame(ex.map(_job, jobs), columns=["rule", "h", "K", "hedge", "n", "avg"] + [f"{k}{p}" for p in (1, 2, 3) for k in ("sh", "yr", "dd", "wd")])
    R.to_pickle(OUT / "grid.pkl")
    R["sel"] = R[["sh1", "sh2"]].min(axis=1)
    for r in R.sort_values("sel", ascending=False).itertuples():
        print(f"{r.rule:<24}{r.h:>3}h {'BTC숏' if r.hedge else '     '} {r.n:6d}건 평균 {r.avg:+.2%} | " +
              " | ".join(f"샤프 {getattr(r, f'sh{p}'):5.2f} 연 {getattr(r, f'yr{p}'):+5.0%} 낙폭 {getattr(r, f'dd{p}'):+4.0%} 최악일 {getattr(r, f'wd{p}'):+4.0%}" for p in (1, 2, 3)))


BASE = {"rsi14": ("<", 25), "atr": (">", .0229)}


def on_hl(syms) -> np.ndarray:
    """하이퍼리퀴드에 있는(있었던) 코인인가. 지금의 목록이라 2023년 이전 성적에는 '살아남은 코인' 편향이 있다."""
    import json
    import urllib.request
    q = urllib.request.Request("https://api.hyperliquid.xyz/info", b'{"type":"meta"}', {"Content-Type": "application/json"})
    u = {a["name"] for a in json.load(urllib.request.urlopen(q, timeout=30))["universe"]}
    return np.array([s[:-4] in u or (s.startswith("1000") and "k" + s[:-4].lstrip("10") in u) for s in syms])


def check() -> None:
    P = panel()

    def show(nm, sig, h=24, K=20, **k):
        tr, p = simulate(P, sig, h, K, **k)
        a, b = stat(p, Y(2020), Y(2025)), stat(p, Y(2025), Y(2027))
        yr = " ".join(f"{y % 100}:{stat(p, Y(y), Y(y + 1))[1]:+.0%}" for y in range(2020, 2027))
        print(f"{nm:<22}{len(tr):5d}건 평균 {tr.r.mean():+.2%} 샤프 {a[0]:.2f}/{b[0]:.2f} 낙폭 {a[2]:+.0%}/{b[2]:+.0%} | {yr}", flush=True)
        return tr, p

    sig = signals(P, BASE)
    show("기본", sig)
    for r in (15, 20, 30, 35):
        show(f"RSI<{r}", signals(P, BASE | {"rsi14": ("<", r)}))
    for a in (.012, .016, .03, .035):
        show(f"변동성>{a}", signals(P, BASE | {"atr": (">", a)}))
    for h in (6, 12, 48, 72):
        show(f"{h}시간 보유", sig, h=h)
    for K in (5, 10, 40):
        show(f"{K}칸", sig, K=K)
    show("비용 +0.3%씩", sig, extra=.003)
    show("1시간 늦게", sig, delay=1)
    show("BTC 숏 헤지", sig, hedge=True)
    m = on_hl(P["syms"])[sig[1]]
    _, p = show("하이퍼리퀴드 코인만", tuple(x[m] for x in sig))
    for nm, q in (("전체", simulate(P, sig, 24, 20)[1]), ("하이퍼리퀴드", p)):
        for lev in (1, 2, 3, 5, 10):
            eq = np.cumprod(np.maximum(1 + lev * q.to_numpy(), 0))
            print(f"  {nm} 총 {lev}배: 복리 연 {eq[-1] ** (1 / 6.92) - 1:+.0%}, 최대 낙폭 {(eq / np.maximum.accumulate(eq) - 1).min():.0%}")


if __name__ == "__main__":
    {"build": build, "grid": grid, "check": check}[sys.argv[1]]()
