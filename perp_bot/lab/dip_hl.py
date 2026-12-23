"""급락 되돌림을 하이퍼리퀴드 자체 1시간 봉(최근 약 7개월)과 그 거래소의 거래대금·미끄러짐으로 다시 계산한다.

    python -m perp_bot.lab.dip_hl fetch   # 약 20분(API 한도 때문에 천천히)
    python -m perp_bot.lab.dip_hl
    python -m perp_bot.lab.dip_hl panic   # RSI<30·BTC 24시간 −4% 아래(5-15)
"""
# ruff: noqa: E501,E701,E702
import glob
import json
import sys
import time
import urllib.request

import numpy as np
import pandas as pd

from . import data as D
from .mine import _rsi

R = D.ROOT / "hl_h1"


def fetch():
    R.mkdir(parents=True, exist_ok=True)
    def post(b):
        for k in range(8):
            try: return json.load(urllib.request.urlopen(urllib.request.Request("https://api.hyperliquid.xyz/info",json.dumps(b).encode(),{"Content-Type":"application/json"}),timeout=30))
            except Exception as e: err=e; time.sleep(6+4*k)
        raise err
    m,c=post({"type":"metaAndAssetCtxs"}); now=int(time.time()*1000)
    d=pd.DataFrame([{"name":a["name"],"lev":a["maxLeverage"],"del":a.get("isDelisted",False),"vol":float(x["dayNtlVlm"] or 0),"oi":float(x["openInterest"] or 0)*float(x["markPx"] or 0),"imp":x.get("impactPxs"),"mid":x.get("midPx")} for a,x in zip(m["universe"],c)]); d.to_pickle(R/"_meta.pkl"); print(len(d),(~d["del"]).sum(),flush=True)
    for n in d.sort_values("vol",ascending=False).name:
        p=R/f"{n}.pkl"
        if p.exists(): continue
        q=post({"type":"candleSnapshot","req":{"coin":n,"interval":"1h","startTime":now-5000*3600000,"endTime":now}})
        x=pd.DataFrame(q)
        if len(x): x=x.set_index(pd.to_datetime(x.t,unit="ms",utc=True))[["o","h","l","c","v","n"]].astype(float)
        x.to_pickle(p); print(n,len(x),flush=True); time.sleep(4.5)


def main():
    ev=[]; px={}
    for f in glob.glob(str(R / "*.pkl")):
        k=f.split("/")[-1][:-4]
        if k=="_meta": continue
        d=pd.read_pickle(f)
        if len(d)<400: continue
        d=d.reindex(pd.date_range(d.index[0],d.index[-1],freq="h")); r=d.c.ffill().pct_change()
        q=(d.v*d.c).fillna(0); dv=q.rolling(168,min_periods=100).mean()*24
        ok=(_rsi(d.c.ffill(),14)<(30 if "panic" in sys.argv else 25))&(r.rolling(168,min_periods=100).std()>.0229)
        px[k]=d; zc=r/r.rolling(168,min_periods=100).std()
        r24=d.c.ffill().pct_change(24)/(r.rolling(168,min_periods=100).std()*24**.5)
        for i in np.flatnonzero(ok.to_numpy()): ev.append((d.index[i],k,dv.iloc[i],r24.iloc[i],i))
    E=pd.DataFrame(ev,columns=["t","k","dv","r24","i"]).sort_values(["t","r24"]).reset_index(drop=True); print("종목",len(px),"신호",len(E), min(d.index[0] for d in px.values()))
    def slip(dv): return .00045+np.select([dv>=2e7,dv>=5e6,dv>=1e6,dv>=3e5],[.0002,.0004,.0008,.0013],.0025)
    def sim(E,K,tp,mult=1,hold=24):
        ends=[];busy={};o=[]
        for t,g in E.groupby("t",sort=True):
            ends=[x for x in ends if x>t]
            for x in g.itertuples():
                if len(ends)>=K: break
                if busy.get(x.k,pd.Timestamp(0,tz="UTC"))>t: continue
                d=px[x.k]; w=d.iloc[x.i+1:x.i+2+hold]
                if len(w)<hold+1 or not np.isfinite(w.o.iloc[0]): continue
                p=w.o.iloc[0]; c=slip(x.dv)*mult; h=(w.h.iloc[:hold]>p*(1+tp)).to_numpy() if tp else np.zeros(1,bool)
                if h.any(): n=int(h.argmax())+1; r=tp-c-.00015
                else: n=hold; r=w.o.ffill().iloc[-1]/p-1-2*c
                busy[x.k]=t+pd.Timedelta(hours=n); ends.append(busy[x.k]); o.append((t,x.k,r,n,w.l.iloc[:n].min()/p-1))
        return pd.DataFrame(o,columns=["t","k","r","n","lo"])
    if "panic" in sys.argv:
        E["b"]=px["BTC"].c.pct_change(24).reindex(E.t).to_numpy()
        for th in (0,3e5,1e6):
            for h,t in ((48,.05),(48,.1),(72,.2)):
                o=sim(E[(E.dv>=th)&(E.b<-.04)],10,t,1,h); print(f"HL 거래대금≥{th/1e6}백만 {h}시간 익절{t}: {len(o)}건 {o.t.dt.date.nunique()}일 평균 {o.r.mean():+.2%} 승 {(o.r>0).mean():.0%} 월 {o.groupby(o.t.dt.month).r.agg(['size','mean']).round(3).T.to_dict('list')}")
        return
    for th in (0,3e5,1e6,5e6):
        e=E[E.dv>=th]
        for tp in (None,.1):
            o=sim(e,10,tp)
            if len(o)<5: print(th,len(o)); continue
            g=o.groupby(o.t.dt.floor("D")).r.agg(["sum","size"]); u=g["sum"]-o.r.mean()*g["size"]; m=o.groupby(o.t.dt.strftime("%m")).r.agg(["size","sum"])
            print(f"HL 거래대금≥{th/1e6:.1f}백만 익절{tp}: {len(o)}건 {len(g)}일 평균 {o.r.mean():+.2%} t{g['sum'].sum()/np.sqrt((u**2).sum()):.1f} 승 {(o.r>0).mean():.0%} 10칸 합계 {o.r.sum()/10:+.1%} 비용2배 {sim(e,10,tp,2).r.mean():+.2%} 월 {({a:(int(b),round(c*10,1)) for a,b,c in m.itertuples()})}")
    o=sim(E[E.dv>=1e6],10,.1); z=o[o.t>=pd.Timestamp("2026-12-01",tz="UTC")]; print("12월(본 적 없는 자료)",len(z),z.t.dt.date.nunique(),"일",round(z.r.mean(),4),"BTC 구간",px["BTC"].index[-1]); print(z.assign(r=z.r.round(3),lo=z.lo.round(3)).to_string())
    for K in (5,20): x=sim(E[E.dv>=1e6],K,.1); print(K,"칸",len(x),round(x.r.mean(),4),"합계",round(x.r.sum()/K,3))


if __name__ == "__main__":
    fetch() if "fetch" in sys.argv else main()
