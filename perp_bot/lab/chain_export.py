"""전략8의 온체인 몫에 쓰는 저장소 파일 만들기와 '봇이 실제로 낼 주문' 모의(perp_bot/chainflow.py의 식·상수를 그대로 씀).

    python -m perp_bot.lab.chain_export files    # chain_map.json(주소·체인 표), chain_seed.csv.gz(옛 기록), chain_daily.csv(화면 성적)
    python -m perp_bot.lab.chain_export sim      # 전략5 목표에 얹어 10달러·10% 주문 문턱까지 넣은 계좌 크기별 성적
먼저 perp_bot.lab.eth_flow get·build와 DefiLlama 체인 자료, 하이퍼리퀴드 일봉(hl_px2.pkl)이 있어야 한다.
새로 상장된 코인은 이 표에 없으면 쓰임 신호 대상이 아니다(표를 다시 만들어야 들어온다).
"""
import json
import sys

import numpy as np
import pandas as pd

from .. import chainflow as X
from . import eth_flow as E
from . import onchain as O

START, END = "2024-02-01", "2026-12-31"


def hl_name(s):
    return "k" + s[4:] if s.startswith("1000") else s


def slip(v):
    """편도 비용: 시장가 0.045% + 하루 거래대금별 미끄러짐."""
    return .00045 + (.0002 if v >= 2e7 else .0005 if v >= 5e6 else .001 if v >= 1e6 else .002) if v == v else .002


def data():
    P, V = pd.read_pickle(O.D / "hl_px2.pkl")
    P, V = P[:END], V[:END]
    F = pd.read_pickle(O.D / "px.pkl")[2].rename(columns=hl_name)
    h = pd.read_csv(X.LAB / "hl_funding_daily.csv.gz", index_col=0)
    h.index = pd.to_datetime(h.index, utc=True)
    F = h.reindex(P.index).reindex(columns=P.columns).fillna(F.reindex(P.index).reindex(columns=P.columns)).fillna(0.0)
    x = pd.read_pickle(O.D / "eth_flow.pkl")
    U = lambda k: x[k].unstack("s").astype(float)                       # noqa: E731
    two = ["USDT", "USDC"]
    e = pd.DataFrame({"in": U("in_sum")[two].sum(axis=1), "out": U("out_sum")[two].sum(axis=1), "new": (U("mint") - U("burn"))["USDC"]}) / 1e12
    ad = (U("snd") + U("rcv")).drop(columns=two).rename(columns=hl_name)
    ad = ad[[c for c in ad if c in P]].drop(columns=list(E.WRONG), errors="ignore")
    ix = pd.date_range(e.index[0], e.index[-1])
    dex = O.chain_panel()["dex"].rename(columns=hl_name)
    return P, V, F, e.reindex(ix), ad.reindex(ix), dex[[c for c in dex if c in P]]


def weights(P, V, e, ad, dex):
    """날짜 t 마감에 들고 있을 비중(t−1 자료까지)."""
    w = X.usage(X.score(dex, ad, X.eligible(P, V))).shift(1).fillna(0.0) * X.USE_W
    b = (X.BTC_W * (2 * X.dollar(e) - 1)).reindex(P.index).shift(1).fillna(0.0)
    return w, b


def files():
    P, V, F, e, ad, dex = data()
    ch = {c["name"]: hl_name(O.ALIAS.get(c["tokenSymbol"], c["tokenSymbol"])) for c in json.load(open(O.D / "ll" / "chains.json"))
          if c["tokenSymbol"] and O.series(O.D / "ll" / "ch" / f"{c['name'].replace(' ', '_')}_dex.json") is not None}
    ch = {c: s for c, s in ch.items() if s in P}
    tk = {a: hl_name(s) for a, s in E.tokens().items() if hl_name(s) in ad or s in ("USDT", "USDC")}
    X.MAP.write_text(json.dumps({"chains": ch, "tokens": tk}, indent=0), encoding="utf-8")
    a = ad[sorted(set(tk.values()) & set(ad))].copy()
    a[a.index < a.index[-1] - pd.Timedelta(days=75)] = np.nan
    s = pd.concat([e, a], axis=1).iloc[-560:]
    s = s[s["in"].notna()]
    s.index = s.index.strftime("%Y-%m-%d")
    s.round(4).to_csv(X.SEED, compression={"method": "gzip", "mtime": 0})
    w, b = weights(P, V, e, ad, dex)
    R, c = P.pct_change(fill_method=None) - F, V.rolling(20).mean().map(slip)
    use = (w.shift(1) * R).sum(axis=1) - (w.diff().abs().shift(1) * c).sum(axis=1)
    usd = b.shift(1) * R.BTC - b.diff().abs().shift(1) * c.BTC
    y = (use + usd)[START:END]
    y.index = y.index.strftime("%Y-%m-%d")
    y.rename("ret").rename_axis("day").round(7).to_csv(X.PAST)
    for n, z in (("쓰임 50%", use), ("달러 유입 BTC 30%", usd), ("둘", use + usd)):
        z = z[START:END]
        print(f"{n:<16} 샤프 {O.sh(z):.2f} t{O.t_(z):+.1f}", {k.year: round(q.sum() * 100, 1) for k, q in z.groupby(pd.Grouper(freq='YE'))}, f"12월 {z['2026-12'].sum():+.1%}")
    print("체인", len(ch), "토큰", len(tk), "기록", len(s), s.index[[0, -1]].tolist())


def account(T, R, C, usd, every=None):
    """목표 비중 T(날짜 t 마감)를 봇처럼 맞춘다: 10달러 미만·목표의 10% 미만 차이는 안 하고, 목표 0은 전부 정리. (하루 수익, 하루 평균 주문 수)."""
    T, R, C = (x.to_numpy() for x in (T, R, C))
    h, v, out, n = np.zeros(T.shape[1]), float(usd), [], 0
    for i in range(len(T) - 1):
        want, d = T[i] * v, T[i] * v - h
        go = np.where(want == 0, h != 0, (abs(d) >= 10) & (abs(d) >= .1 * abs(want)))
        d = np.where(go, d, 0.)
        n += int(go.sum())
        h = h + d
        g = h * np.nan_to_num(R[i + 1])
        x = g.sum() - (abs(d) * C[i]).sum()
        out.append(x / v)
        h, v = h + g, v + x
    return np.array(out), n / max(len(T) - 1, 1)


def sim():
    from .. import dfinal
    from .d15_check import stats
    from .hl_ctx import ALIAS, HLCtx
    P, V, F, e, ad, dex = data()
    T5 = dfinal.plan(HLCtx())["target"].rename(columns=ALIAS)
    w, b = weights(P, V, e, ad, dex)
    cols = P.columns.union(T5.columns)
    miss = [c for c in T5 if c not in P]
    px = pd.concat([P, pd.DataFrame({c: HLCtx()._daily(c)["close"] for c in miss if HLCtx()._daily(c) is not None})], axis=1)
    ix = P[START:END].index
    R = (px.pct_change(fill_method=None).reindex(columns=cols) - F.reindex(columns=cols).fillna(0)).reindex(ix)
    C = V.rolling(20).mean().map(slip).reindex(columns=cols).fillna(.0008).reindex(ix)
    T5 = T5.reindex(ix).reindex(columns=cols).fillna(0.0)
    O8 = w.reindex(ix).reindex(columns=cols).fillna(0.0)
    O8["BTC"] += b.reindex(ix)
    print("전략5 목표가 있는 기간", T5.index[T5.abs().sum(axis=1) > 0][[0, -1]].tolist(), "시세 없는 코인", [c for c in miss if c not in px])
    for usd in (300, 600, 1000, 2000, 5000, 1e6):
        for nm, T in (("전략5", T5), ("전략5+온체인", T5 + O8)):
            y, n = account(T, R, C, usd)
            s = stats(pd.Series(y, ix[1:]))
            print(f"{usd:>9,.0f}달러 {nm:<9} 샤프 {s['sharpe']:.2f} 연 {s['cagr']:+.0%} 낙폭 {s['mdd']:.0%} 하루 주문 {n:.1f}건")


if __name__ == "__main__":
    {"files": files, "sim": sim}[sys.argv[1]]()
