"""mine·mine_stock·dip이 쓰는 자료를 받아 data/lab에 둔다(git 제외).

    python -m perp_bot.lab.fetch h1       # 바이낸스 USDT 선물 전 종목 1시간 봉(약 5분)
    python -m perp_bot.lab.fetch fund     # 위 종목들의 펀딩(약 4분, h1 다음에)
    python -m perp_bot.lab.fetch spot     # 바이낸스 USDT 현물 전 종목 1시간 봉(2017-08~)
    python -m perp_bot.lab.fetch yahoo    # 미국·한국 주식, ETF, 선물 일봉(약 1분)
"""
# ruff: noqa: E501,E701,E702
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

import pandas as pd

from . import data as D

S3="https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
out = D.ROOT / "h1"
def ls(prefix,delim=True):
    r=[];m=""
    while True:
        x=D._get(f"{S3}?prefix={prefix}"+("&delimiter=/" if delim else "")+(f"&marker={m}" if m else "")).decode()
        k=re.findall(r"<Key>([^<]+)</Key>",x); p=re.findall(r"<Prefix>([^<]+)</Prefix></CommonPrefixes>",x)
        r+=p if delim else k
        if "<IsTruncated>true" not in x: return r
        m=re.search(r"<NextMarker>([^<]+)",x); m=m.group(1) if m else (k or p)[-1]
def h1(s):
    p=out/f"{s}.pkl"
    if p.exists(): return s,-1
    try:
        ks=[k for k in ls(f"data/futures/um/monthly/klines/{s}/1h/",False) if k.endswith(".zip")]
        ks=[k for k in ks if k[-11:-4]>="2020-01"]
        with ThreadPoolExecutor(8) as ex: raw=list(ex.map(lambda k:D._get(f"https://data.binance.vision/{k}"),ks))
        fr=[D._klines_frame(D._read_zip(r)) for r in raw if r]
        df=pd.concat(fr) if fr else pd.DataFrame(columns=D.KEEP)
        df=df[~df.index.duplicated()].sort_index().astype("float32"); df.to_pickle(p); return s,len(df)
    except Exception as e: return s,repr(e)


def spot(s):
    p=o3/f"{s}.pkl"
    if p.exists(): return s,-1
    try:
        ks=[k for k in ls(f"data/spot/monthly/klines/{s}/1h/",False) if k.endswith(".zip")]
        pass
        with ThreadPoolExecutor(8) as ex: raw=list(ex.map(lambda k:D._get(f"https://data.binance.vision/{k}"),ks))
        fr=[D._klines_frame(D._read_zip(r)) for r in raw if r]
        df=pd.concat(fr) if fr else pd.DataFrame(columns=D.KEEP)
        df=df[~df.index.duplicated()].sort_index().astype("float32"); df.to_pickle(p); return s,len(df)
    except Exception as e: return s,repr(e)

o2 = D.ROOT / "fund_all"
o3 = D.ROOT / "spot_h1"


def fund(s):
    p=o2/f"{s}.pkl"
    if p.exists(): return s,-1
    try:
        ks=[k for k in ls(f"data/futures/um/monthly/fundingRate/{s}/",False) if k.endswith(".zip")]
        with ThreadPoolExecutor(8) as ex: raw=list(ex.map(lambda k:D._get(f"https://data.binance.vision/{k}"),ks))
        fr=[D._read_zip(r) for r in raw if r]
        if fr:
            d=pd.concat([x.set_axis(["t","i","r"],axis=1) for x in fr]); q=pd.Series(d.r.astype(float).values,index=pd.to_datetime(d.t,unit="ms",utc=True).dt.floor("h"))
            q=q[~q.index.duplicated()].sort_index()
        else: q=pd.Series(dtype=float)
        q.to_pickle(p); return s,len(q)
    except Exception as e: return s,repr(e)

R = D.ROOT / "yh"
YAHOO = ("SPY QQQ IWM DIA TQQQ SOXL UPRO TMF UVXY SVXY VXX TLT GLD SLV USO UNG EEM EFA XLF XLK XLE XLV XLI XLU XLP XLY XLB SMH ^VIX ^VIX3M ^KS11 ^KQ11 ^KS200 KRW=X EURUSD=X JPY=X ES=F NQ=F CL=F GC=F SI=F NG=F HG=F ZN=F ZB=F ZC=F ZS=F ZW=F BTC=F AAPL MSFT NVDA AMZN META GOOGL TSLA AMD AVGO NFLX 069500.KS 122630.KS 252670.KS 229200.KS 233740.KS 005930.KS 000660.KS 035420.KS 035720.KS 005380.KS 068270.KS 051910.KS 006400.KS 373220.KS 247540.KQ 086520.KQ 196170.KQ").split()


def get(s,iv,rng):
    p=R/f"{re.sub('[^A-Za-z0-9.]','_',s)}_{iv}.pkl"
    if p.exists(): return len(pd.read_pickle(p))
    u=f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(s)}?{rng}&interval={iv}&events=div%2Csplit"
    for k in range(4):
        try:
            j=json.load(urllib.request.urlopen(urllib.request.Request(u,headers={"User-Agent":"Mozilla/5.0"}),timeout=30))["chart"]["result"][0]; break
        except Exception as e: err=repr(e); time.sleep(2+4*k)
    else: return err
    q=j["indicators"]["quote"][0]; d=pd.DataFrame(q,index=pd.to_datetime(j["timestamp"],unit="s",utc=True))
    if "adjclose" in j["indicators"]: d["adj"]=j["indicators"]["adjclose"][0]["adjclose"]
    d.attrs["tz"]=j["meta"]["exchangeTimezoneName"]; d.to_pickle(p); return len(d)


if __name__ == "__main__":
    what = sys.argv[1]
    for p in (out, o2, o3, R):
        p.mkdir(parents=True, exist_ok=True)
    if what == "yahoo":
        for s in YAHOO:
            print(s, get(s, "1d", "period1=0&period2=%d" % time.time()), flush=True)
            time.sleep(.3)
    else:
        src = {"h1": "data/futures/um/monthly/klines/", "spot": "data/spot/monthly/klines/"}
        syms = [x.split("/")[-2] for x in ls(src[what])] if what in src else [p.stem for p in out.glob("*.pkl")]
        syms = [s for s in syms if not re.search(r"(UP|DOWN|BULL|BEAR)USDT$", s) or s in ("JUPUSDT", "SYRUPUSDT")] if what == "spot" else syms
        with ProcessPoolExecutor(6) as ex:
            for i, (s, n) in enumerate(ex.map({"h1": h1, "spot": spot, "fund": fund}[what], [s for s in syms if re.fullmatch(r"[A-Z0-9]+USDT", s)])):
                if i % 100 == 0 or isinstance(n, str):
                    print(i, s, n, flush=True)
