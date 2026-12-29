"""원화 거래소 새 상장 뒤 숏: 해외 선물이 이미 있던 코인이 빗썸 원화 마켓에 새로 올라오면 30일 숏 + 같은 금액 BTC 롱.

    python -m perp_bot.lab.listing hl        # 하이퍼리퀴드 실제 가격·펀딩으로 빗썸 상장 다시 채점(API, 약 2분)
    python -m perp_bot.lab.listing [upbit]   # fetch h1·fund → deep_fetch bithumb(upbit) → deep panel 다음에
규칙(처음 정한 것): 상장일(첫 일봉) UTC 하루가 끝난 뒤 다음 날 01시 시가에 들어가 30일 보유. 직전 7일 거래대금 중앙 300만 달러 이상.
날마다 같은 금액으로 맞추고 펀딩·비용(거래대금별 0.055~0.15%)을 뺀다. 수익률은 하루 수익의 합.
비교: ① BTC ② 같은 날 나이·거래대금이 비슷한(각각 1/2~2배, 1/5~5배) 다른 코인 평균 ③ 상장일을 45~150일 옮긴 가짜 날짜."""
import sys
import time

import numpy as np
import pandas as pd

from . import data as D
from . import deep as X


def sh(r):
    return r.mean() / r.std() * 365 ** .5


def rep(k, r):
    e = (1 + r).cumprod()
    print(f"{k:<34} 샤프 {sh(r):5.2f} 연 {e.iloc[-1] ** (365 / len(r)) - 1:+6.1%} 낙폭 {(e / e.cummax() - 1).min():6.1%} 최악일 {r.min():+.1%} | " + " ".join(f"{y % 100}:{(1 + x).prod() - 1:+.0%}" for y, x in r.groupby(r.index.year)), flush=True)


class Lab:
    def __init__(self):
        P = X.load()
        self.ix, self.nm, self.f = pd.DatetimeIndex(P["ix"]), [str(x) for x in P["names"]], P["fwd"]
        self.T, self.N = self.f.shape
        self.liq = pd.DataFrame(P["liq"]).rolling(7, min_periods=1).median().to_numpy()
        ok = np.isfinite(P["close"])
        self.first = np.where(ok.any(0), ok.argmax(0), self.T)
        self.ci = {c: i for i, c in enumerate(self.nm)}
        self.b = self.ci["BTCUSDT"]

    def events(self, dates: dict) -> list:
        """{코인: 상장일} → [(열, 행)]. 이미 선물이 3일 넘게 있던 코인만."""
        out = []
        for s, t in dates.items():
            j = next((self.ci[q] for q in (s + "USDT", "1000" + s + "USDT") if q in self.ci), None)
            if j is None or not pd.Timestamp("2020-07-01") < t < self.ix[-1] - pd.Timedelta(days=29):
                continue
            i = self.ix.get_loc(t)
            if i - self.first[j] >= 3 and self.liq[i, j] > 3e6:
                out.append((j, i))
        return sorted(out, key=lambda x: x[1])

    def sim(self, ev, h=30, w=.1, cap=1., cm=1.):
        W = np.zeros((self.T, self.N))
        for j, i in ev:
            k = np.isfinite(self.f[i:i + h, j])
            W[i:i + (len(k) if k.all() else k.argmin()), j] = -w
        W *= np.minimum(1, cap / np.maximum(np.abs(W).sum(1), 1e-9))[:, None]
        W[:, self.b] += np.abs(W).sum(1)
        k = np.where(self.liq > 1e8, .00055, np.where(self.liq > 2e7, .00095, .0015))
        r = (W * np.nan_to_num(self.f)).sum(1) - cm * (np.abs(np.diff(np.vstack([np.zeros(self.N), W]), axis=0)) * k).sum(1)
        return pd.Series(r, self.ix + pd.Timedelta(days=1))["2020-07":"2026-11-27"]

    def study(self, ev, h=30):
        q, a = lambda i, c: np.nansum(self.f[i:i + h, c]), []
        for j, i in ev:
            g, v = i - self.first[j], self.liq[i, j]
            pool = [c for c in range(self.N) if c != j and np.isfinite(self.f[i, c]) and max(g * .5, 3) <= i - self.first[c] <= max(g * 2, 10) and v / 5 < self.liq[i, c] < v * 5]
            a.append((self.ix[i], q(i, self.b) - q(i, j), np.mean([q(i, c) for c in pool]) - q(i, j) if len(pool) >= 5 else np.nan))
        a = pd.DataFrame(a, columns=["t", "BTC", "비슷한 코인"])
        for c in a.columns[1:]:
            x = a[c].dropna()
            t = x.mean() / (((x - x.mean()).groupby(a.t[x.index].dt.to_period("W")).sum() ** 2).sum() ** .5 / len(x))      # 같은 주 상장은 한 묶음
            print(f"  {c} 대비 숏 {x.mean():+.1%} (중앙 {x.median():+.1%}, 이긴 비율 {(x > 0).mean():.0%}, t {t:.1f}, n {len(x)}) 해마다", {y: f"{v:+.0%}" for y, v in x.groupby(a.t[x.index].dt.year).mean().items()})
        z, P = np.random.default_rng(1), []
        for _ in range(200):
            e = [(j, i + int(z.integers(45, 150)) * (1 if z.random() < .7 else -1)) for j, i in ev]
            P.append(np.mean([q(i, self.b) - q(i, j) for j, i in e if self.first[j] + 3 < i < self.T - 30]))
        print(f"  가짜 날짜 200번: 평균 {np.mean(P):+.1%}, 최대 {max(P):+.1%}")


def main(src="bithumb"):
    L = Lab()
    dates = {p.stem: pd.read_pickle(p).index[0] for p in (D.ROOT / f"{src}_1d").glob("*.pkl")}
    ev = L.events(dates)
    print(src, "원화 상장", len(ev), "건")
    L.study(ev)
    for h in (14, 30, 45):
        rep(f"숏 {h}일 + BTC 롱(칸 10%, 최대 1배)", L.sim(ev, h))
    rep("비용 2배", L.sim(ev, cm=2))
    rep("하루 더 늦게", L.sim([(j, i + 1) for j, i in ev]))
    L.sim(ev).to_pickle(X.OUT / f"listing_{src}.pkl")


def hl():
    """상장일에 하이퍼리퀴드 선물이 이미 있던 코인만. 다음 날 0시(UTC) 시가 진입, 30일, 칸 10%·최대 1배, 비용 왕복 0.42%(BTC 다리 포함)."""
    import json
    import urllib.request

    def info(b):
        for i in range(8):
            try:
                q = urllib.request.Request("https://api.hyperliquid.xyz/info", json.dumps(b).encode(), {"Content-Type": "application/json"})
                return json.load(urllib.request.urlopen(q, timeout=30))
            except Exception:  # noqa: BLE001
                time.sleep(2 + 2 * i)
        raise RuntimeError("하이퍼리퀴드 응답 없음")

    def get(coin, a, b):
        def ms(t):
            return int(t.tz_localize("UTC").timestamp() * 1000)
        c = info({"type": "candleSnapshot", "req": {"coin": coin, "interval": "1d", "startTime": ms(a), "endTime": ms(b)}}) or []
        o, fr, t = pd.Series({pd.Timestamp(x["t"], unit="ms"): float(x["o"]) for x in c}, dtype=float), [], ms(a)
        while len(o):
            g = info({"type": "fundingHistory", "coin": coin, "startTime": t, "endTime": ms(b)}) or []
            fr += g
            if len(g) < 500:
                break
            t = g[-1]["time"] + 1
        f = pd.Series([float(x["fundingRate"]) for x in fr], pd.to_datetime([x["time"] for x in fr], unit="ms"))
        return (o.shift(-1) / o - 1 - f.resample("D").sum().reindex(o.index).fillna(0)).dropna() if len(f) else f
    L, uni, X_, n = Lab(), {a["name"] for a in info({"type": "meta"})["universe"]}, {}, 0
    day = pd.Timedelta(days=1)
    b = pd.read_pickle(D.ROOT / "h1" / "BTCUSDT.pkl").open      # BTC 다리는 바이낸스 가격(두 곳이 거의 같다), 펀딩은 하루 0.03%로 넉넉히
    b = b[b.index.hour == 0].tz_localize(None)
    b = b.shift(-1) / b - 1 - .0003
    for j, i in L.events({p.stem: pd.read_pickle(p).index[0] for p in (D.ROOT / "bithumb_1d").glob("*.pkl")}):
        c, t = L.nm[j][:-4], L.ix[i]
        c = "k" + c[4:] if c.startswith("1000") else c
        if t < pd.Timestamp("2023-06-01") or c not in uni:
            continue
        r = get(c, t - 2 * day, t + 32 * day)
        if len(r) and r.index[0] <= t:
            X_[c, t], n = (b - r).loc[t + day:t + 30 * day], n + 1
    x = pd.DataFrame(X_)
    v = x.sum()
    y = pd.Series(v.to_numpy(), [t for _, t in x.columns])
    print(f"하이퍼리퀴드 {n}건: 30일 순이익 {v.mean():+.1%} 중앙 {v.median():+.1%} t {v.mean() / v.std() * n ** .5:.1f} 최악 {v.min():+.0%} | 해마다", {k: f"{len(g)}건 {g.mean():+.0%}" for k, g in y.groupby(y.index.year)})
    k = x.notna().sum(axis=1)
    w = np.minimum(.1, 1 / k.clip(lower=1))
    r = x.sum(axis=1) * w - x.notna().astype(float).mul(w, axis=0).diff().abs().sum(axis=1) * .0021
    rep("칸 10%, 최대 1배", r.reindex(pd.date_range("2023-10-01", "2026-11-27")).fillna(0))


if __name__ == "__main__":
    hl() if sys.argv[1:] == ["hl"] else main(*sys.argv[1:2])
