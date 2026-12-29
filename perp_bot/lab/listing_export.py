"""전략7 화면 성적용 파일(listing_daily.csv)과 '실제 봇 규칙' 모의(perp_bot/listing.py의 상수를 그대로 씀).

    python -m perp_bot.lab.listing_export        # lab.listing 자료가 있어야 함
규칙: 조용한 상장 10%·시끄러운 상장 5%(전략 가치 대비) 숏, 진입 금액 합 50%까지, 같은 금액 BTC 롱, 수량은 바꾸지 않음, 30일, +150% 손절.
- hl(): 하이퍼리퀴드 실제 일봉·펀딩(2023-10~). 화면 성적은 이것을 쓴다. 손절은 그날 고가가 닿으면 1% 불리하게, 비용은 다리마다 편도 0.15%·BTC 0.06%.
- bn(): 바이낸스 선물 2020-07~(거래대금 기준만 300만 달러)."""
import time

import numpy as np
import pandas as pd

from .. import hl as H
from ..listing import CAP_W, DAYS, LIQ_MIN, LOUD_W, MIN_AGE, PAST, QUIET, QUIET_W, STOP
from . import data as D
from . import deep as X
from .listing import Lab, rep

DAY, END = pd.Timedelta(days=1), pd.Timestamp("2026-11-30")
SIDE, SIDE_BTC, SLIP = .0015, .0006, .01


def account(ev: list) -> tuple[pd.Series, list]:
    """ev: (코인, 진입일, 금액 비중, 코인 하루 수익, 하루 고가/시가, 펀딩 뺀 숏 이득에 더할 펀딩, BTC 하루 수익(펀딩 뺌)). 전략 가치 대비 하루 수익."""
    pnl, open_, log = {}, [], []
    for n, e, w, r, hi, f, b in sorted(ev, key=lambda x: x[1]):
        open_ = [(q, z) for q, z in open_ if q > e]
        w = min(w, CAP_W - sum(z for _, z in open_))
        if w < .01:
            continue
        q, tot, end = 1., 0., e
        for k, t in enumerate(r.index):
            end, out, x = t + DAY, False, r[t]
            if q * hi[t] >= 1 + STOP:
                x, out = max((1 + STOP) / q, 1.) * (1 + SLIP) - 1, True
            y = w * (-q * x + q * f[t] + b[t]) - (w * (SIDE + SIDE_BTC) if k == 0 else 0)
            q *= 1 + x
            if out or k == len(r) - 1:
                y -= w * (q * SIDE + SIDE_BTC)
            pnl[t], tot = pnl.get(t, 0.) + y, tot + y
            if out:
                break
        open_.append((end, w))
        log.append((n, e, w, tot))
    return pd.Series(pnl, dtype=float).sort_index(), log


def _dates() -> dict:
    return {p.stem: pd.read_pickle(p).index[0] for p in (D.ROOT / "bithumb_1d").glob("*.pkl")}


def size(v: pd.Series, t: pd.Timestamp, liq: float) -> float:
    """상장일 t까지의 하루 거래대금 → 비중(0이면 대상 아님). 봇의 listing.judge와 같은 식."""
    old = v[:t - DAY]
    if t not in v.index or len(old) < MIN_AGE or v[:t].tail(7).median() < liq:
        return 0.
    return QUIET_W if v[t] / old.tail(20).median() <= QUIET else LOUD_W


def hl() -> tuple[pd.Series, list]:
    p = D.ROOT / "hl_events.pkl"
    C = pd.read_pickle(p) if p.exists() else {}
    names = {a["name"] for a in H._post({"type": "meta"})["universe"]}

    def ms(t):
        return int(t.tz_localize("UTC").timestamp() * 1000)

    def bars(c, a, b):
        g = H._post({"type": "candleSnapshot", "req": {"coin": c, "interval": "1d", "startTime": ms(a), "endTime": ms(b)}}) or []
        return pd.DataFrame([[float(x[k]) for k in "ohlcv"] for x in g], columns=["o", "h", "l", "c", "v"], index=pd.to_datetime([x["t"] for x in g], unit="ms"))

    def fund(c, a, b):
        out, t = {}, ms(a)
        while True:
            g = H._post({"type": "fundingHistory", "coin": c, "startTime": t, "endTime": ms(b)}) or []
            out.update({x["time"]: float(x["fundingRate"]) for x in g})
            if len(g) < 500:
                break
            t = g[-1]["time"] + 1
        return pd.Series(out.values(), pd.to_datetime(list(out), unit="ms"), dtype=float).resample("D").sum() if out else pd.Series(dtype=float)
    t0 = time.time()
    for s, t in sorted(_dates().items(), key=lambda x: x[1]):
        c = s if s in names else "k" + s if "k" + s in names else None
        if not c or not pd.Timestamp("2023-09-01") < t < END - 31 * DAY or (c, t) in C:
            continue
        if time.time() - t0 > 100:
            pd.to_pickle(C, p)
            raise SystemExit(f"{len(C)}건 받음 — 다시 실행하면 이어서 받음")
        a = t + DAY
        d = bars(c, t - 30 * DAY, a + 32 * DAY)
        C[c, t] = (d, fund(c, a, a + (DAYS + 1) * DAY) if len(d) and d.index[0] <= t else pd.Series(dtype=float))
        time.sleep(.3)
    pd.to_pickle(C, p)
    b = bars("BTC", pd.Timestamp("2023-09-01"), END + 2 * DAY).o
    b = b.shift(-1) / b - 1 - .0003
    ev = []
    for (c, t), (d, f) in C.items():
        w = size(d.v * d.c, t, LIQ_MIN) if len(d) else 0
        x = d[t + DAY:t + (DAYS + 1) * DAY]
        if w and len(x) > 1:
            r = (x.o.shift(-1) / x.o - 1).dropna()
            ev.append((c, t + DAY, w, r, (x.h / x.o)[r.index], f.reindex(r.index).fillna(0), b.reindex(r.index).fillna(0)))
    return account(ev)


def bn() -> tuple[pd.Series, list]:
    L, ev, v = Lab(), [], X.load()["liq"]
    for j, i in L.events(_dates()):
        h = pd.read_pickle(D.ROOT / "h1" / f"{L.nm[j]}.pkl")
        h.index = h.index.tz_localize(None)
        e = L.ix[i] + pd.Timedelta(hours=25)
        r = pd.Series(L.f[i:i + DAYS, j], L.ix[i] + DAY * np.arange(1, 1 + min(DAYS, L.T - i))).dropna()
        x = h.loc[e:e + (DAYS + 1) * DAY]
        g = (x.index - e) // DAY
        hi = x.high.astype(float).groupby(g).max() / x.open.astype(float).groupby(g).first()
        hi = pd.Series(hi.reindex(range(len(r))).to_numpy(), r.index).fillna(1.)
        ev.append((L.nm[j], L.ix[i] + DAY, QUIET_W if v[i, j] / np.nanmedian(v[max(0, i - 20):i, j]) <= QUIET else LOUD_W, r, hi, r * 0,
                   pd.Series(np.nan_to_num(L.f[i:i + len(r), L.b]), r.index)))
    return account(ev)


def main() -> None:
    m = pd.read_pickle(D.ROOT / "mine" / "mix.pkl")
    s6 = m.a + .5 * m.b
    s6.index = s6.index.tz_localize(None) if s6.index.tz else s6.index
    for name, (r, log), a in (("바이낸스 2020-07~", bn(), "2020-07-21"), ("하이퍼리퀴드 2023-10~", hl(), "2023-10-01")):
        r = r.reindex(pd.date_range(a, END)).fillna(0)
        z = pd.concat([s6, r], axis=1).loc[a:].dropna()
        w = min(log, key=lambda x: x[3])
        print(f"== {name} {len(log)}건, 이긴 비율 {np.mean([x[3] > 0 for x in log]):.0%}, 한 건 최악 {w[0]} {w[3]:+.1%}, 해마다 건수", pd.Series([x[1].year for x in log]).value_counts().sort_index().to_dict())
        rep("상장 숏 몫만", r)
        rep("전략6", z.iloc[:, 0])
        rep("전략7(전략6 + 상장 숏)", z.sum(axis=1))
        rep("상장 숏 이익이 절반이면", z.sum(axis=1) - z.iloc[:, 1].mean() / 2)
        rep("상장 숏 이익이 0이면", z.sum(axis=1) - z.iloc[:, 1].mean())
    d = r.round(6)
    d.index = d.index.strftime("%Y-%m-%d")
    d.rename("ret").to_csv(PAST, index_label="day")
    print(PAST, len(d), round(d.sum(), 3))


if __name__ == "__main__":
    main()
