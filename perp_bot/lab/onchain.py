"""온체인 자료로 코인 수익을 맞힐 수 있나(docs/STRATEGY_FINDINGS.md). 자료: Coin Metrics 공개 CSV(~2026-05-23), DefiLlama 공개 API.

    python -m perp_bot.lab.onchain panel     # 바이낸스 선물 전체(폐지 포함) 일봉·펀딩 모으기
    python -m perp_bot.lab.onchain timing    # 시장 전체: 온체인 신호로 BTC·알트 시점 고르기
    python -m perp_bot.lab.onchain cross     # 코인 고르기: 온체인 지표 위·아래 롱숏

온체인 하루치는 다음 날에야 확정되므로 t일 자료로 t+1일 마감에 사고 t+2일 수익부터 센다(LAG=2).
고르는 기간은 2023년까지, 채점 기간은 2024년부터. 방향은 결과를 보기 전에 정한다.
"""
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

LAB = Path(__file__).resolve().parents[2] / "data" / "lab"
D = LAB / "onchain"
LAG, CUT, COST = 2, "2024-01-01", .0007


def _one(s):
    try:
        x = pd.read_pickle(LAB / "h1" / f"{s}.pkl")
        x.index = pd.DatetimeIndex(x.index)
        g = x.resample("1D")
        c, n = g["close"].last(), g["close"].count()
        v = (x["close"] * x["volume"]).resample("1D").sum() if "quote" not in x else x["quote"].resample("1D").sum()
        f = pd.read_pickle(LAB / "fund_all" / f"{s}.pkl")
        f = f if isinstance(f, pd.Series) else f.iloc[:, -1]
        return s, c.where(n >= 20), v, f.resample("1D").sum()
    except Exception as e:
        return s, None, None, str(e)


def panel():
    S = sorted(p.stem for p in (LAB / "h1").glob("*.pkl"))
    with ProcessPoolExecutor(4) as ex:
        R = list(ex.map(_one, S, chunksize=20))
    bad = [(r[0], r[3]) for r in R if r[1] is None]
    ok = [r for r in R if r[1] is not None]
    out = [pd.DataFrame({r[0].removesuffix("USDT"): r[i] for r in ok}) for i in (1, 2, 3)]
    out = [x.tz_localize("UTC") if x.index.tz is None else x for x in out]
    pd.to_pickle((out[0], out[1].reindex_like(out[0]), out[2].reindex_like(out[0]).fillna(0)), D / "px.pkl")
    print("코인", len(ok), "실패", len(bad), bad[:3], out[0].index[[0, -1]].tolist())


def cm(k):
    d = pd.read_csv(D / "cm" / f"{k}.csv", low_memory=False, parse_dates=["time"]).set_index("time")
    return d.tz_localize("UTC")


def sh(x):
    x = x.dropna()
    return x.mean() / x.std() * 365 ** .5 if len(x) > 60 and x.std() > 0 else np.nan


def t_(x):
    x = x.dropna()
    return x.mean() / x.std() * len(x) ** .5


def pct(x, n=730):
    """지난 n일 안에서 몇 번째로 큰가(0~1). 미래를 쓰지 않는다."""
    return x.rolling(n, min_periods=250).rank(pct=True)


def market_signals():
    """(신호, 미리 정한 방향). +1 = 높을수록 오른다고 본다."""
    b, e = cm("btc"), cm("eth")
    st = pd.DataFrame({k: cm(k)["SplyCur"] for k in ("usdt", "usdc", "dai", "busd", "tusd")}).ffill().sum(axis=1)
    tv = pd.Series({pd.Timestamp(x["date"], unit="s", tz="UTC").floor("D"): x["tvl"] for x in json.load(open(D / "ll" / "all.json"))})
    dx = json.load(open(D / "ll" / "dexs.json"))["totalDataChart"]
    dx = pd.Series({pd.Timestamp(a, unit="s", tz="UTC").floor("D"): v for a, v in dx}).astype(float)
    g = lambda x, n: np.log(x / x.shift(n))           # noqa: E731
    nf = lambda d, n: (d["FlowInExNtv"] - d["FlowOutExNtv"]).rolling(n).sum() / d["SplyCur"]     # noqa: E731
    S = {
        "BTC 거래소 순유입 7일": (nf(b, 7), -1), "BTC 거래소 순유입 30일": (nf(b, 30), -1),
        "ETH 거래소 순유입 7일": (nf(e, 7), -1), "ETH 거래소 순유입 30일": (nf(e, 30), -1),
        "BTC 거래소 입금 규모(7/90일)": (b.FlowInExNtv.rolling(7).mean() / b.FlowInExNtv.rolling(90).mean(), -1),
        "BTC MVRV 수준": (b.CapMVRVCur, -1), "BTC MVRV 30일 변화": (g(b.CapMVRVCur, 30), 1),
        "BTC 활성 주소(30/365일)": (b.AdrActCnt.rolling(30).mean() / b.AdrActCnt.rolling(365).mean(), 1),
        "ETH 활성 주소(30/365일)": (e.AdrActCnt.rolling(30).mean() / e.AdrActCnt.rolling(365).mean(), 1),
        "BTC 시총/거래건수(NVT)": (b.CapMrktCurUSD / b.TxTfrCnt.rolling(30).mean(), -1),
        "BTC 해시레이트(30/60일)": (b.HashRate.rolling(30).mean() / b.HashRate.rolling(60).mean(), 1),
        "BTC 수수료 급증(7/90일)": (b.FeeTotNtv.rolling(7).mean() / b.FeeTotNtv.rolling(90).mean(), -1),
        "ETH 수수료(30/365일)": (e.FeeTotNtv.rolling(30).mean() / e.FeeTotNtv.rolling(365).mean(), 1),
        "BTC 보유 주소 수 30일 증가": (g(b.AdrBalCnt, 30), 1),
        "스테이블코인 발행 7일": (g(st, 7), 1), "스테이블코인 발행 30일": (g(st, 30), 1),
        "시총/스테이블코인(SSR)": (b.CapMrktCurUSD / st, -1),
        "예치금(ETH로 환산) 30일": (g(tv / e.PriceUSD, 30), 1),
        "탈중앙 거래소 거래대금(7/90일)": (dx.rolling(7).mean() / dx.rolling(90).mean(), 1),
    }
    return S


def timing():
    c, v, f = pd.read_pickle(D / "px.pkl")
    b = cm("btc").PriceUSD
    rb = b.pct_change()
    r = c.pct_change(fill_method=None)
    ok = (v.rolling(30).mean().shift() > 5e6) & c.shift(30).notna()
    alt = (r - f).where(ok).drop(columns=["BTC", "ETH"], errors="ignore").clip(-.9, 1).mean(axis=1).where(ok.sum(axis=1) > 15)
    up = (b > b.rolling(100).mean()).astype(float)
    print("신호 | BTC: 고르는 기간(2016~2023) / 채점(2024~) 샤프, t | 추세와 섞은 것 대비 | 알트: 고르는(2020~23) / 채점")
    for k, (x, d) in market_signals().items():
        p = pct(x).reindex(b.index)
        pos = (d * (2 * p - 1)).shift(LAG)
        q = pos * rb - pos.diff().abs() * COST
        a = (d * (2 * p - 1)).shift(LAG).reindex(alt.index)
        qa = a * alt - a.diff().abs() * COST * 2
        # 추세(100일선 위면 보유)에 더하는 값: 상승장 안에서 신호 좋은 날 vs 나쁜 날
        u = up.shift(1) == 1
        good = rb[u & (pos > 0)]
        bad = rb[u & (pos <= 0)]
        print(f"{k:<26} {sh(q['2016':'2023']):+.2f} / {sh(q[CUT:]):+.2f} t{t_(q[CUT:]):+.1f} | 상승장 속 좋음 {sh(good[:'2023']):+.1f}/{sh(good[CUT:]):+.1f} 나쁨 {sh(bad[:'2023']):+.1f}/{sh(bad[CUT:]):+.1f}"
              f" | 알트 {sh(qa[:'2023']):+.2f} / {sh(qa[CUT:]):+.2f}", flush=True)


def ls(score, r, f, ok, hold=7, frac=.2, minn=10):
    """점수 위 frac 롱·아래 frac 숏(각 0.5), hold일로 나눠 갈아타기. 반환: 비용 뒤 하루 수익."""
    s = score.where(ok)
    n = s.count(axis=1)
    k = s.rank(axis=1, pct=True)
    w = (k > 1 - frac).astype(float)
    z = (k <= frac).astype(float)
    w = (w.div(w.sum(axis=1), axis=0) - z.div(z.sum(axis=1), axis=0)).where(n >= minn, 0).fillna(0) * .5
    w = w.rolling(hold).mean().shift(1).fillna(0)
    return (w * (r - f)).sum(axis=1).where(n.shift(1) >= minn) - w.diff().abs().sum(axis=1) * COST


def report(name, score, r, f, ok, d=1, **kw):
    x = ls(d * score.reindex(r.index).reindex(columns=r.columns).shift(LAG - 1), r, f, ok, **kw)
    a, b = x[:"2023"], x[CUT:]
    y = {k.year: round(v.sum() * 100) for k, v in x.groupby(pd.Grouper(freq="YE")) if v.notna().sum() > 60}
    print(f"{name:<30} 고르는 {sh(a):+.2f} (t{t_(a):+.1f}) | 채점 {sh(b):+.2f} (t{t_(b):+.1f}) | 해마다% {y}", flush=True)
    return x


ALIAS = {"SHIB": "1000SHIB", "PEPE": "1000PEPE", "BONK": "1000BONK", "FLOKI": "1000FLOKI", "GRAM": "TON", "MATIC": "POL"}


def series(p):
    try:
        d = json.load(open(p))
    except Exception:
        return None
    d = [(x["date"], x["tvl"]) for x in d] if isinstance(d, list) else d.get("totalDataChart") or []
    if len(d) < 200:
        return None
    x = pd.Series({pd.Timestamp(int(a), unit="s", tz="UTC").floor("D"): float(v or 0) for a, v in d})
    return x[~x.index.duplicated(keep="last")].iloc[:-1]           # 마지막 날은 아직 다 차지 않음


def chain_panel():
    """체인 코인별 예치금·탈중앙 거래대금·수수료(달러)."""
    out = {"tvl": {}, "dex": {}, "fee": {}}
    for c in json.load(open(D / "ll" / "chains.json")):
        for k in out:
            x = series(D / "ll" / "ch" / f"{c['name'].replace(' ', '_')}_{k}.json") if c["tokenSymbol"] else None
            if x is not None:
                s = ALIAS.get(c["tokenSymbol"], c["tokenSymbol"])
                out[k][s] = out[k][s].add(x, fill_value=0) if s in out[k] else x
    return {k: pd.DataFrame(v) for k, v in out.items()}


def app_panel(what):
    """앱 코인별 수수료(fees)·매출(rev)·거래대금(dexs): 프로토콜 이름 → 코인 기호. 여러 개면 더한다."""
    P = json.load(open(D / "ll" / "protocols.json"))
    sym = {p["name"]: p["symbol"] for p in P if p.get("symbol") and p["symbol"] != "-"}
    par = {}
    for p in P:
        if p.get("parentProtocol") and p["name"] in sym:
            par.setdefault(p["parentProtocol"], sym[p["name"]])
    for p in P:
        if p["name"] not in sym and p.get("parentProtocol") in par:
            sym[p["name"]] = par[p["parentProtocol"]]
    d = json.load(open(D / "ll" / f"{what}.json"))
    meta = {p["displayName"]: p for p in d["protocols"]} | {p["name"]: p for p in d["protocols"]}
    chains = {c["name"] for c in json.load(open(D / "ll" / "chains.json"))}
    X = pd.DataFrame({pd.Timestamp(a, unit="s", tz="UTC").floor("D"): v for a, v in d["totalDataChartBreakdown"]}).T.sort_index().iloc[:-1]
    m = {}
    for k in X:
        q = meta.get(k, {})
        if q.get("protocolType") == "chain" or k in chains:
            continue
        s = sym.get(k) or par.get(q.get("parentProtocol"))
        if s:
            m[k] = ALIAS.get(s.upper(), s.upper())
    X = X[list(m)].astype(float)
    return X.T.groupby(m).sum(min_count=1).T


def setup():
    c, v, f = pd.read_pickle(D / "px.pkl")
    r = c.pct_change(fill_method=None).clip(-.95, 3)
    ok = (v.rolling(30).mean() > 3e6) & c.shift(30).notna() & c.notna()
    return c, v, f, r, ok


def grow(x, a, b):
    """최근 a일 평균이 지난 b일 평균보다 얼마나 큰가(로그)."""
    return np.log(x.rolling(a, min_periods=a // 2).mean().where(lambda z: z > 0) / x.rolling(b, min_periods=b // 2).mean().where(lambda z: z > 0))


def cross():
    c, v, f, r, ok = setup()
    mom = np.log(c / c.shift(30))
    # 1) 코인 메트릭스: 주소·거래 증가, 싸기(시총/주소), MVRV
    K = [p.stem for p in (D / "cm").glob("*.csv") if p.stem.upper() in c.columns]
    X = {k.upper(): cm(k) for k in K}
    F = lambda col: pd.DataFrame({k: d[col] for k, d in X.items() if col in d and d[col].notna().sum() > 400})   # noqa: E731
    adr, tx, cap, bal, mv = F("AdrActCnt"), F("TxTfrCnt"), F("CapMrktCurUSD"), F("AdrBalCnt"), F("CapMVRVCur")
    print("== 코인 메트릭스 코인", adr.shape[1], "개")
    for n, s, d in (("활성 주소 증가 7/90일", grow(adr, 7, 90), 1), ("활성 주소 증가 30/180일", grow(adr, 30, 180), 1), ("전송 건수 증가 7/90일", grow(tx, 7, 90), 1),
                    ("보유 주소 수 30일 증가", np.log(bal / bal.shift(30)), 1), ("시총/활성 주소(쌀수록)", np.log(cap / adr.rolling(30).mean()), -1),
                    ("시총/활성 주소, 제 1년 평균 대비", grow(cap / adr.rolling(7).mean(), 7, 365), -1), ("MVRV(낮을수록)", mv, -1),
                    ("MVRV 제 1년 평균 대비", grow(mv, 1 * 2, 365), -1), ("주소 증가 − 가격 상승", grow(adr, 7, 90).sub(np.log(c / c.shift(30)).reindex(adr.index), fill_value=np.nan), 1)):
        report(n, s, r, f, ok, d)
    C = chain_panel()
    print("== 체인 코인", {k: x.columns.intersection(c.columns).size for k, x in C.items()})
    tok = C["tvl"] / c.reindex(C["tvl"].index).reindex(columns=C["tvl"].columns)          # 예치금을 제 코인 수로
    for n, s in (("예치금 증가 30일(달러)", np.log(C["tvl"] / C["tvl"].shift(30))), ("예치금 증가 30일(코인 수)", np.log(tok / tok.shift(30))), ("예치금 증가 7일(코인 수)", np.log(tok / tok.shift(7))),
                 ("탈중앙 거래대금 증가 7/90", grow(C["dex"], 7, 90)), ("탈중앙 거래대금 증가 7/30", grow(C["dex"], 7, 30)), ("체인 수수료 증가 7/90", grow(C["fee"], 7, 90)),
                 ("체인 수수료 증가 30/180", grow(C["fee"], 30, 180))):
        report("체인 " + n, s, r, f, ok)
    for w, nm in (("fees", "수수료"), ("rev", "매출"), ("dexs", "거래대금")):
        A = app_panel(w)
        print("== 앱", nm, A.columns.intersection(c.columns).size)
        for n, s in (("증가 7/30", grow(A, 7, 30)), ("증가 7/90", grow(A, 7, 90)), ("증가 30/180", grow(A, 30, 180))):
            report(f"앱 {nm} {n}", s, r, f, ok)
        s = grow(A, 7, 90)
        report(f"앱 {nm} 7/90 − 가격 상승", s - mom.reindex(s.index).reindex(columns=s.columns), r, f, ok)
    for n, s, d in (("비교: 가격 30일 강약", mom, 1), ("비교: 가격 7일 강약", np.log(c / c.shift(7)), 1)):
        report(n, s, r, f, ok, d)


if __name__ == "__main__":
    {"panel": panel, "timing": timing, "cross": lambda: cross()}[sys.argv[1]]()
