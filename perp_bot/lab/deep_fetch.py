"""새 지표 탐색(deep.py)이 쓰는, 잘 안 쓰이는 자료를 받는다(data/lab, git 제외).

    python -m perp_bot.lab.deep_fetch metrics   # 바이낸스 선물 미결제약정·상위 트레이더 롱숏·시장가 매수매도 비율(5분 → 1시간), 약 30분
    python -m perp_bot.lab.deep_fetch bithumb   # 빗썸 원화 코인 일봉(김치 프리미엄·원화 상장일). upbit도 같다
    python -m perp_bot.lab.deep_fetch yahoo     # 변동성 지수·우선주·환율 등
h1 자료(fetch h1)가 먼저 있어야 한다. metrics는 7일 평균 거래대금 500만 달러 이상이던 날(앞 35일 포함)만 받는다."""
import io
import json
import sys
import time
import urllib.request
import zipfile
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

import numpy as np
import pandas as pd

from . import data as D

H1, ME, BT, YD = D.ROOT / "h1", D.ROOT / "metrics", D.ROOT / "bithumb_1d", D.ROOT / "yh_deep"
COLS = ["oi", "oi_usd", "top_cnt", "top_pos", "all_cnt", "taker"]
YAHOO = ["^VIX", "^VIX3M", "^VIX9D", "^VVIX", "^SKEW", "^VIX6M", "^GSPC", "SPY", "SVXY", "VIXY", "VXX", "VIXM", "TLT", "IEF", "HYG", "GLD", "USO", "QQQ", "SH", "KRW=X", "BTC-USD",
         "ETHE", "GBTC", "MSTR", "COIN", "IBIT", "005930.KS", "005935.KS", "005380.KS", "005385.KS", "005387.KS", "005389.KS", "066570.KS", "066575.KS", "051910.KS",
         "051915.KS", "006400.KS", "006405.KS", "000810.KS", "000815.KS", "090430.KS", "090435.KS", "051900.KS", "051905.KS", "003550.KS", "003555.KS",
         "000660.KS", "003490.KS", "003495.KS", "034730.KS", "03473K.KS", "096770.KS", "096775.KS", "071050.KS", "071055.KS", "006800.KS", "006805.KS", "069500.KS"]


def one(s: str):
    import urllib3
    p = ME / f"{s}.pkl"
    if p.exists():
        return s, -1
    df = pd.read_pickle(H1 / f"{s}.pkl")
    if not len(df):
        return s, 0
    ok = df["quote_volume"].resample("D").sum().rolling(7, min_periods=5).mean() >= 5e6
    ok = ok[::-1].rolling(35, min_periods=1).max()[::-1] > 0
    days = [d for d in ok.index[ok] if d >= pd.Timestamp("2020-09-01", tz="UTC")]
    px, kw = urllib.request.getproxies().get("https"), {"maxsize": 24, "timeout": 20, "retries": urllib3.Retry(4, backoff_factor=.5, status_forcelist=[500, 502, 503])}
    pool = urllib3.ProxyManager(px, **kw) if px else urllib3.PoolManager(**kw)

    def get(d):
        r = pool.request("GET", f"https://data.binance.vision/data/futures/um/daily/metrics/{s}/{s}-metrics-{d:%Y-%m-%d}.zip")
        if r.status != 200:
            return None
        z = zipfile.ZipFile(io.BytesIO(r.data))
        x = pd.read_csv(z.open(z.namelist()[0]))
        x.index = pd.to_datetime(x.pop("create_time"), utc=True)
        x = x.drop(columns="symbol").apply(pd.to_numeric, errors="coerce")
        x.columns = COLS
        g = x.groupby(x.index.floor("h"))
        return pd.concat([g[COLS[:5]].last(), g["taker"].mean()], axis=1)
    with ThreadPoolExecutor(24) as ex:
        got = [x for x in ex.map(get, days) if x is not None]
    out = pd.concat(got).sort_index().astype("float32") if got else pd.DataFrame(columns=COLS)
    out[~out.index.duplicated(keep="last")].to_pickle(p)
    return s, len(got)


def metrics():
    ME.mkdir(parents=True, exist_ok=True)
    syms = sorted(p.stem for p in H1.glob("*USDT.pkl"))
    t = time.time()
    with ProcessPoolExecutor(4) as ex:
        for i, r in enumerate(ex.map(one, syms)):
            if i % 25 == 0:
                print(i, len(syms), r, round(time.time() - t), flush=True)


def _js(url):
    for i in range(6):
        try:
            return json.load(urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=30))
        except Exception as e:  # noqa: BLE001
            err = e
            if "404" in str(e):
                return None
            time.sleep(1 + 2 * i)
    raise err


def bithumb(host="api.bithumb.com", BT=BT, n=12):
    """빗썸과 업비트는 주소만 다르고 형식이 같다."""
    BT.mkdir(parents=True, exist_ok=True)
    mk = [m["market"] for m in _js(f"https://{host}/v1/market/all") if m["market"].startswith("KRW-")]

    def get(m):
        p, rows, to = BT / f"{m[4:]}.pkl", [], None
        if p.exists():
            return
        while True:
            g = _js(f"https://{host}/v1/candles/days?market={m}&count=200" + (f"&to={to}" if to else ""))
            if not g:
                break
            rows += g
            to = g[-1]["candle_date_time_utc"]
            if len(g) < 200:
                break
        x = pd.DataFrame(rows)
        if len(x):
            x.index = pd.to_datetime(x["candle_date_time_kst"]).dt.floor("D")
            x = x[["opening_price", "high_price", "low_price", "trade_price", "candle_acc_trade_price"]].set_axis(["open", "high", "low", "close", "krw"], axis=1)
            x[~x.index.duplicated()].sort_index().astype(float).to_pickle(p)
    with ThreadPoolExecutor(n) as ex:
        list(ex.map(get, mk))
    print(host, len(mk), len(list(BT.glob("*.pkl"))), flush=True)


def upbit():
    bithumb("api.upbit.com", D.ROOT / "upbit_1d", 3)


def yahoo():
    YD.mkdir(parents=True, exist_ok=True)
    for s in YAHOO:
        try:
            r = _js(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.request.quote(s)}?period1=0&period2={int(time.time())}&interval=1d&events=div")
            r = r["chart"]["result"][0]
            q = r["indicators"]["quote"][0]
            x = pd.DataFrame({k: q[k] for k in ("open", "high", "low", "close", "volume")}, index=pd.to_datetime(r["timestamp"], unit="s", utc=True))
            x["adj"] = r["indicators"].get("adjclose", [{"adjclose": q["close"]}])[0]["adjclose"]
            x.dropna(subset=["close"]).replace([np.inf], np.nan).to_pickle(YD / f"{s.replace('^', '_').replace('=', '_')}.pkl")
        except Exception as e:  # noqa: BLE001
            print(s, repr(e)[:80])
        time.sleep(.3)
    print(len(list(YD.glob("*.pkl"))))


if __name__ == "__main__":
    {"metrics": metrics, "bithumb": bithumb, "upbit": upbit, "yahoo": yahoo}[sys.argv[1]]()
