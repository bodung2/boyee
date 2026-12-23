"""두 가지 '시간 맞추기' 매매 검증: ① 정해진 시간대에만 고배율로 ② 펀딩 정산 순간에만 들어가 펀딩만 받기.

    python -m perp_bot.lab.timing hours|snipe

규칙(결과를 보기 전에 고정하고 전부 보고한다)
① hours — 바이낸스 BTC·ETH·SOL·XRP·DOGE 1시간 봉. 시작 시각 24가지 × 길이 1·2·4·8시간 × 방향 3가지 = 288개.
   방향: 고정(고르는 기간 평균의 부호로 롱/숏), 직전 같은 길이 따라가기, 직전 24시간 따라가기.
   2023년까지 샤프(비용 뺀 뒤)로 고르고 2024년부터는 채점만. 매일 들어가고 나오므로 왕복 시장가 비용을 매일 낸다.
   고배율은 고른 규칙에 10·20배를 걸었을 때, 시간대 안 고가·저가가 청산 거리(1/배율 − 유지 증거금 0.5%)에 닿은 날의 비율로 본다.
② snipe — 바이낸스 대형 40개 코인의 정산 기록 중 |펀딩| 0.1% 이상 전부. 펀딩을 '받는' 쪽으로 정산 1분 전 시가에 들어가
   정산 1·5·30·60분 뒤 시가에 나온다. 펀딩은 실제 확정값을 미리 안다고 쳐서 실제보다 유리하다.
   손익 = 받은 펀딩 + 가격 변화 − 왕복 비용(시장가). 하루에 여러 코인이 겹치므로 t는 날짜별 평균으로 계산한다.
   하이퍼리퀴드는 1시간마다 정산하므로 '한 번 정산 펀딩이 왕복 비용보다 큰 시간'이 얼마나 되는지 따로 센다.
"""
from __future__ import annotations

import math
import sys
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from . import data as D
from .engine import MAKER, SPLIT, side_cost

LENS, EXITS, LEVELS = (1, 2, 4, 8), (1, 5, 30, 60), (.001, .0015, .002, .003, .005)


def tstat(x) -> float:
    x = pd.Series(x).dropna()
    return float(x.mean() / x.std() * math.sqrt(len(x))) if len(x) > 5 and x.std() > 0 else float("nan")


def sharpe(x) -> float:
    return float(x.mean() / x.std() * math.sqrt(365)) if len(x) > 30 and x.std() > 0 else float("nan")


# ---------------------------------------------------------------- ① 시간대
def window(df: pd.DataFrame, h: int, n: int) -> pd.DataFrame:
    """날마다 h시(UTC) 시가에 들어가 n시간 뒤 시가에 나올 때: 수익, 직전 n시간·24시간 수익, 안에서의 최고·최저."""
    df = df[~df.index.duplicated()].reindex(pd.date_range(df.index[0], df.index[-1], freq="h"))
    o = df["open"]
    x = pd.DataFrame({"r": o.shift(-n) / o - 1, "pn": o / o.shift(n) - 1, "p24": o / o.shift(24) - 1,
                      "hi": df["high"][::-1].rolling(n).max()[::-1] / o - 1, "lo": df["low"][::-1].rolling(n).min()[::-1] / o - 1})
    return x[x.index.hour == h].dropna()


def hours() -> None:
    data = D.load_many(D.MAJORS, "1h")
    rows, keep = [], {}
    for h in range(24):
        for n in LENS:
            w = {k: window(df, h, n) for k, df in data.items()}
            fix = np.sign(pd.concat([x.r[x.index < SPLIT] for x in w.values()]).mean())
            for how in ("고정", "직전 같은 길이", "직전 24시간"):
                pos = {k: (pd.Series(fix, index=x.index) if how == "고정" else np.sign(x.pn if how.startswith("직전 같") else x.p24))
                       for k, x in w.items()}
                g = pd.DataFrame({k: pos[k] * x.r for k, x in w.items()}).mean(axis=1)
                c = pd.DataFrame({k: pos[k].abs() * 2 * side_cost(k) for k in w}).mean(axis=1)
                net = g - c
                a, b = net.index < SPLIT, net.index >= SPLIT
                rows.append((h, n, how, sharpe(net[a]), sharpe(net[b]), sharpe(g[a]), sharpe(g[b]), g[b].mean(), c[b].mean(),
                             sharpe(g[a] - 2 * MAKER), sharpe(g[b] - 2 * MAKER)))
                keep[(h, n, how)] = (w, pos, net)
    R = pd.DataFrame(rows, columns=["h", "n", "how", "ins", "oos", "is0", "oos0", "g", "c", "insm", "oosm"])
    print(f"[시간대] {len(R)}개. 평가 2024~: 비용 뒤 샤프 플러스 {(R.oos > 0).sum()}개, 비용 전 플러스 {(R.oos0 > 0).sum()}개, "
          f"비용 뒤 중앙값 {R.oos.median():.2f}, 비용 전 중앙값 {R.oos0.median():.2f}")
    print(f"  고르는 기간과 평가 기간 샤프의 상관(비용 전): {R.is0.corr(R.oos0):.2f}")
    top = R.nlargest(10, "insm")
    print(f"  전부 지정가로 체결된다고 치면(왕복 {2 * MAKER:.2%}, 미체결·역선택 무시) 평가 플러스 {(R.oosm > 0).sum()}개, "
          f"고르는 기간 상위 10개의 평가 샤프 평균 {top.oosm.mean():.2f}, 1등 {top.insm.iloc[0]:.2f} → {top.oosm.iloc[0]:.2f}")
    yrs = (max(x.index[-1] for x in keep[(0, 1, '고정')][0].values()) - SPLIT).days / 365
    print(f"  실력 없이도 {len(R)}개 중 최고로 나올 평가 샤프 ≈ {math.sqrt(2 * math.log(len(R)) / yrs):.2f}")
    for title, T in (("고르는 기간 상위 10개", R.nlargest(10, "ins")), ("평가 기간 상위 5개(사후에 본 것)", R.nlargest(5, "oos"))):
        print(f"  -- {title}")
        for x in T.itertuples():
            print(f"  {x.h:02d}시부터 {x.n}시간(한국 {(x.h + 9) % 24:02d}시) {x.how:<9} 고르는 {x.ins:5.2f} → 평가 {x.oos:5.2f}"
                  f" | 비용 전 {x.is0:5.2f} → {x.oos0:5.2f} | 하루 {x.g * 1e4:+.1f}bp − 비용 {x.c * 1e4:.1f}bp")
    b = R.loc[R.ins.idxmax()]
    w, pos, _ = keep[(b.h, b.n, b.how)]
    print("  -- 고르는 기간 1등 규칙에 고배율(평가 기간, 코인별 하루 한 번, 매번 증거금 전부)")
    for k, x in w.items():
        x, p = x[x.index >= SPLIT], pos[k][pos[k].index >= SPLIT]
        adv = np.where(p > 0, -x.lo, x.hi)
        r = p * x.r - 2 * side_cost(k)
        out = []
        for lev in (10, 20):
            hit = adv >= 1 / lev - .005
            eq = np.cumprod(np.where(hit, 0.0, np.maximum(1 + lev * r, 0)))
            first = int(np.argmax(hit)) if hit.any() else None
            out.append(f"{lev}배: 청산 {hit.mean():.1%}인 날, 첫 청산 {'없음' if first is None else str(first) + '일째'}, "
                       f"청산이 없었다고 쳐도 {np.prod(np.maximum(1 + lev * r, 0)) - 1:+.0%}, 끝 잔고 {eq[-1]:.2f}배")
        print(f"  {k}: " + " / ".join(out))


# ---------------------------------------------------------------- ② 펀딩 정산 순간
def minute_day(coin: str, day: str) -> pd.Series | None:
    """그날 1분 봉 시가(하루 묶음을 받아 저장)."""
    p = D.ROOT / "m1" / f"{coin}_{day}.pkl"
    if p.exists():
        return pd.read_pickle(p)
    raw = D._get(f"{D.BASE}/futures/um/daily/klines/{coin}USDT/1m/{coin}USDT-1m-{day}.zip")
    s = D._klines_frame(D._read_zip(raw))["open"] if raw else pd.Series(dtype=float)
    p.parent.mkdir(parents=True, exist_ok=True)
    s.to_pickle(p)
    return s


def trade(o: pd.Series, t: pd.Timestamp, rate: float, k: int) -> float:
    """펀딩을 받는 쪽(양수 = 숏)으로 t−1분 시가 → t+k분 시가의 가격 손익."""
    a, b = o.get(t - pd.Timedelta(minutes=1)), o.get(t + pd.Timedelta(minutes=k))
    return float("nan") if a is None or b is None else -np.sign(rate) * (b / a - 1)


def snipe() -> None:
    ev = []
    for c in D.BROAD:
        f = D.funding(c, refresh=False)
        f = f[f.abs() >= LEVELS[0]]
        ev += [(c, t.round("min"), r) for t, r in f.items()]
    need = {(c, f"{(t + pd.Timedelta(minutes=m)):%Y-%m-%d}") for c, t, _ in ev for m in (-1, 60)}
    with ThreadPoolExecutor(24) as ex:
        got = dict(zip(need, ex.map(lambda x: minute_day(*x), need)))
    rows = []
    for c, t, r in ev:
        o = pd.concat([got[(c, d)] for d in sorted({f"{(t + pd.Timedelta(minutes=m)):%Y-%m-%d}" for m in (-1, 60)})])
        rows.append((c, t, abs(r), 2 * side_cost(c), *[trade(o, t, r, k) for k in EXITS]))
    X = pd.DataFrame(rows, columns=["c", "t", "f", "cost", *EXITS])
    print(f"[정산 순간] |펀딩| 0.1% 이상 {len(X)}건, 가격 있음 {X[1].notna().sum()}건")
    X = X.dropna()
    m = X.f + X[1] - 2 * MAKER
    for nm, q in (("2020~2023", X.t < SPLIT), ("2024~", X.t >= SPLIT)):
        print(f"  {nm} 양쪽 지정가로 다 체결된다고 치고 1분 뒤 나오면: 순 {m[q].mean() * 1e4:+.1f}bp, "
              f"t {tstat(m[q].groupby(X.t[q].dt.floor('D')).mean()):+.1f}")
    for nm, P in (("2020~2023", X[X.t < SPLIT]), ("2024~", X[X.t >= SPLIT])):
        print(f"  == {nm}")
        for i, lv in enumerate(LEVELS):
            hi = LEVELS[i + 1] if i + 1 < len(LEVELS) else 9
            Y = P[(P.f >= lv) & (P.f < hi)]
            if len(Y) < 10:
                print(f"  |펀딩| {lv:.2%}~: {len(Y)}건뿐")
                continue
            s = f"  |펀딩| {lv:.2%}~{'' if hi == 9 else format(hi, '.2%')} {len(Y):5d}건  받은 펀딩 {Y.f.mean() * 1e4:5.1f}bp 비용 {Y.cost.mean() * 1e4:4.1f}bp |"
            for k in EXITS:
                net = Y.f + Y[k] - Y.cost
                s += f" {k}분: 가격 {Y[k].mean() * 1e4:+6.1f} 순 {net.mean() * 1e4:+6.1f}(t {tstat(net.groupby(Y.t.dt.floor('D')).mean()):+.1f}, 승 {(net > 0).mean():.0%})"
            print(s)
    hl = {p.stem[:-8]: pd.read_pickle(p) for p in (D.ROOT / "hl").glob("*_funding.pkl")}
    if hl:
        n = sum(len(s) for s in hl.values())
        over = sum(int((s.abs() > 2 * side_cost(k)).sum()) for k, s in hl.items())
        mk = sum(int((s.abs() > 2 * MAKER).sum()) for s in hl.values())
        y = pd.concat(hl).abs()
        print(f"[하이퍼리퀴드] {len(hl)}개 코인 {n:,}시간: 한 번 펀딩 중앙값 {y.median():.5%}, 왕복 시장가 비용보다 큰 시간 {over}번({over / n:.4%}), "
              f"양쪽 지정가 비용(0.03%)보다 큰 시간 {mk}번({mk / n:.3%})")


if __name__ == "__main__":
    {"hours": hours, "snipe": snipe}[sys.argv[1]]()
