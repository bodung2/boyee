"""미국 폐쇄형 펀드(CEF): 평소보다 할인이 커진 펀드 10개를 산다. 순자산가치(NAV)는 야후의 X로 시작하는 종목코드.

    python -m perp_bot.lab.cef fetch     # 약 30초
    python -m perp_bot.lab.cef           # 채점
규칙: 할인율(가격/NAV-1)이 최근 120거래일 평균에서 몇 표준편차 낮은지로 줄 세워 주 1회 상위 10개. 신호 다음 날 종가 체결, 편도 0.1%, 배당 재투자(세전).
주의: 지금 살아 있는 펀드만 있다(청산된 펀드는 보통 NAV로 돌려주지만 확인 못 함)."""
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from .deep_fetch import YD, _js

PAIRS = {"PDI":"XPDIX","PTY":"XPTYX","PCN":"XPCNX","PHK":"XPHKX","ADX":"XADEX","GAB":"XGABX","UTF":"XUTFX","UTG":"XUTGX","GDV":"XGDVX","ETY":"XETYX","ETV":"XETVX","ETG":"XETGX","EVT":"XEVTX","EXG":"XEXGX","NEA":"XNEAX","NAD":"XNADX","NVG":"XNVGX","NZF":"XNZFX","JPC":"XJPCX","USA":"XUSAX","TY":"XTYCX","GAM":"XGAMX","CET":"XCETX","SOR":"XSORX","RVT":"XRVTX","RMT":"XRMTX","HTD":"XHTDX","BST":"XBSTX","BME":"XBMEX","BGT":"XBGTX","AWF":"XAWFX","KYN":"XKYNX","QQQX":"XQQQX","DNP":"XDNPX","MMU":"XMMUX","CHY":"XCHYX","CHI":"XCHIX","IFN":"XIFNX","TWN":"XTWNX","GF":"XGFNX","SWZ":"XSWZX","KF":"XKFDX","MXF":"XMXFX","CEE":"XCEEX","EEA":"XEEAX","ASA":"XASAX","BIF":"XBIFX","STK":"XSTKX","CII":"XCIIX","BDJ":"XBDJX","HYT":"XHYTX","FAX":"XFAXX","TDF":"XTDFX","JOF":"XJOFX","CAF":"XCAFX","NFJ":"XNFJX","AOD":"XAODX","THQ":"XTHQX","HQH":"XHQHX","HQL":"XHQLX"}


def _get(s):
    r = _js(f"https://query1.finance.yahoo.com/v8/finance/chart/{s}?period1=0&period2={int(time.time())}&interval=1d")
    try:
        r = r["chart"]["result"][0]
        q = r["indicators"]["quote"][0]
        x = pd.DataFrame({k: q[k] for k in ("open", "close", "volume")}, index=pd.to_datetime(r["timestamp"], unit="s", utc=True).tz_convert("America/New_York").tz_localize(None).normalize())
        x["adj"] = r["indicators"]["adjclose"][0]["adjclose"]
    except (TypeError, KeyError):
        return
    x = x.dropna(subset=["close"])
    x[~x.index.duplicated(keep="last")].to_pickle(YD / f"cef_{s}.pkl")


def fetch():
    YD.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(6) as ex:
        list(ex.map(_get, ["SPY", *PAIRS, *PAIRS.values()]))


def line(k, r):
    o = []
    for a, b in (("2001", "2010"), ("2011", "2018"), ("2019", "2026")):
        x = r[a:b].dropna()
        e = (1 + x).cumprod()
        o.append(f"{a[2:]}~{b[2:]} 샤프 {x.mean() / x.std() * 252 ** .5:.2f} 연 {e.iloc[-1] ** (252 / len(x)) - 1:+.1%} 낙폭 {(e / e.cummax() - 1).min():.0%}")
    print(f"{k:<26}" + " | ".join(o))


def main():
    g = {s: pd.read_pickle(YD / f"cef_{s}.pkl") for s in ["SPY", *PAIRS, *PAIRS.values()] if (YD / f"cef_{s}.pkl").exists()}
    M = {k: v for k, v in PAIRS.items() if k in g and v in g and min(len(g[k]), len(g[v])) > 500}
    px = pd.DataFrame({k: g[k].close for k in M}).loc["1999-06":]
    R = pd.DataFrame({k: g[k].adj for k in M}).reindex(px.index).pct_change(fill_method=None)
    R = R.where(R.abs() < .5)
    nav = pd.DataFrame({k: g[v].close for k, v in M.items()}).reindex(px.index)
    d = px / nav - 1
    d = d.where(d.abs() < .6).where(nav.diff().eq(0).rolling(10).sum() <= 7)          # NAV가 멈춘 구간 제외
    z = (d - d.rolling(120, min_periods=60).mean()) / d.rolling(120, min_periods=60).std()
    U = d.notna() & R.notna()
    spy = g["SPY"].adj.pct_change().reindex(px.index)

    def port(k=10, off=0, cost=.001, lag=2):
        w = (z.where(U).rank(axis=1) <= k).astype(float)
        w = w.div(w.sum(axis=1).replace(0, np.nan), axis=0).fillna(0)
        w = w.where(pd.Series(np.arange(len(w)) % 5 == off, w.index), np.nan, axis=0).ffill().fillna(0)
        return (w.shift(lag) * R.fillna(0)).sum(axis=1) - w.shift(lag - 1).diff().abs().sum(axis=1) * cost
    print("펀드", len(M), "개, 마지막 날", px.index[-1].date())
    line("S&P500", spy)
    line("펀드 전체 똑같이", R.where(U.shift(2, fill_value=False)).mean(axis=1))
    for k, r in (("할인 커진 10개", port()), ("요일 +2", port(off=2)), ("5개", port(k=5)), ("비용 편도 0.2%", port(cost=.002)), ("비용 편도 0.3%", port(cost=.003)), ("사흘 늦게", port(lag=5))):
        line(k, r)


if __name__ == "__main__":
    fetch() if sys.argv[1:] == ["fetch"] else main()
