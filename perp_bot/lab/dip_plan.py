"""급락 되돌림(dip)의 운용 세부 비교: 칸 수, 익절, 지정가 진입, BTC 조건, 거래대금(하이퍼리퀴드에 있는 코인, 바이낸스 가격).

    python -m perp_bot.lab.dip_plan      # dip build 다음에
    python -m perp_bot.lab.dip_plan panic   # BTC 급락 때만 사는 규칙
출력: 건수·평균·샤프·연·낙폭은 '2020~24 / 2025~26' 순서."""
# ruff: noqa: E501,E701,E702,F403,F405
from .dip import *

P=panel(); sy=np.array(P["syms"]); hl=on_hl(sy); r=lambda k:np.asarray(P[k]); O,H,L,R14=r("open"),r("high"),r("low"),r("rsi14"); cf=r("cf"); liq=r("liq"); n=len(O)
b=list(sy).index("BTCUSDT"); bc=pd.Series(O[:,b]).ffill(); b24=(bc.shift(-1)/bc.shift(23)-1).to_numpy()
s0=signals(P,BASE); m=hl[s0[1]]; s0=tuple(x[m] for x in s0)
def sim(sig,K=10,hold=24,tp=None,rsix=None,lim=None,wait=3,rank="r24",cap=None):
    t,s,rk=sig; o=[]; busy={}; ends=[]; pnl=np.zeros(n); bd=np.flatnonzero(np.r_[True,t[1:]!=t[:-1],True])
    for i in range(len(bd)-1):
        a,z=bd[i],bd[i+1]; e0=t[a]+1
        if e0+hold+wait>=n: break
        ends=[x for x in ends if x>e0]
        for j in a+np.argsort(rk[a:z],kind="stable"):
            if len(ends)>=K: break
            c=s[j]
            if busy.get(c,-1)>e0: continue
            e,px=e0,O[e0,c]
            if not np.isfinite(px): continue
            if lim:
                lp=px*(1-lim); f=[q for q in range(e0,e0+wait) if L[q,c]<lp]
                if not f: busy[c]=e0+wait; ends.append(e0+wait); continue
                e,px=f[0],lp
            x=e+hold; xp=None; q0=e+(1 if lim else 0)
            for q in range(q0,e+hold):
                if tp and H[q,c]>px*(1+tp): x,xp=q+1,px*(1+tp); break
                if rsix and q>e and R14[q,c]>=rsix: x=q+1; break
            path=pd.Series(np.array(O[e:x+1,c],"f8")).ffill().to_numpy().copy(); path[0]=px
            if xp: path[-1]=xp
            fc=np.array(cf[e:x+1,c],"f8"); fd=np.nan_to_num(np.diff(fc))
            cs=side_cost(np.array([liq[t[a],c]]))[0]; cost=(.00015 if lim else cs)+(.00015 if xp else cs)
            st=np.diff(path)/px-fd; st[0]-=cost; pnl[e:x]+=st/K; o.append((e,c,st.sum(),x-e)); busy[c]=x; ends.append(x)
    return pd.DataFrame(o,columns=["e","c","r","h"]),pd.Series(pnl,index=GRID)
def ep(tr):   # 24시간 넘게 비면 새 사건
    e=np.sort(tr.e.unique()); return np.r_[1,np.cumsum(np.diff(e)>24)+1].max() if len(e) else 0
def show(nm,sig=s0,**k):
    tr,p=sim(sig,**k); q=GRID[tr.e]<Y(2025); a,z=stat(p,Y(2020),Y(2025)),stat(p,Y(2025),Y(2027)); g=tr.assign(d=tr.e//24).groupby("d").r.agg(["sum","size"]); u=g["sum"]-tr.r.mean()*g["size"]; tt=g["sum"].sum()/np.sqrt((u**2).sum())
    yr=" ".join(f"{stat(p,Y(y),Y(y+1))[1]:+.0%}" for y in range(2020,2027))
    print(f"{nm:<26}{q.sum():4d}/{(~q).sum():4d}건 평균 {tr.r[q].mean():+.2%}/{tr.r[~q].mean():+.2%} t{tt:.1f} 사건{ep(tr)} 보유{tr.h.mean():.0f}h 샤프 {a[0]:.2f}/{z[0]:.2f} 연 {a[1]:+.0%}/{z[1]:+.0%} 낙폭 {a[2]:+.0%}/{z[2]:+.0%} | {yr}",flush=True); return tr,p
def full(nm,sig,levs=(1,2,3,4,5),**k):
    tr,p=show(nm,sig,**k); x=p.to_numpy()
    print("   승률",f"{(tr.r>0).mean():.0%}","이김",f"{tr.r[tr.r>0].mean():+.1%} 짐 {tr.r[tr.r<=0].mean():+.1%} 최악",[(sy[c][:-4],str(GRID[e])[:10],round(r,2)) for e,c,r in tr.nsmallest(3,"r")[["e","c","r"]].itertuples(index=False)],"사건수/년",{y:ep(tr[GRID[tr.e].year==y]) for y in range(2020,2027)})
    d=p.resample("D").sum(); t=d.nlargest(10); print("   최고10일 빼면 연",f"{(d.sum()-t.sum())/len(d)*365:+.0%}","돈이 들어가 있는 시간",f"{(p!=0).mean():.0%}")
    for L_ in levs:
        eq=np.cumprod(np.maximum(1+L_*x,0)); print(f"   {L_}배 복리 연 {eq[-1]**(1/6.92)-1:+.0%} 낙폭 {(eq/np.maximum.accumulate(eq)-1).min():.0%} | "+" ".join(f"{eq[GRID.year==y][-1]/eq[GRID.year==y][0]-1:+.0%}" for y in range(2020,2027)))
    return tr,p
def panic():
    "BTC가 하루 4% 넘게 빠진 때만 사는 규칙(5-11)과 비교 대상"
    A={"rsi14":("<",30),"atr":(">",.0229)}
    sa=signals(P,A); c=b24[sa[0]]<-.04; sa=tuple(x[c] for x in sa); sh_=tuple(x[hl[sa[1]]] for x in sa)
    full("A 전종목 48h 익절5",sa,hold=48,tp=.05); full("A 하이퍼 48h 익절5",sh_,hold=48,tp=.05); full("A 하이퍼 72h 익절20",sh_,hold=72,tp=.2)
    for nm,k in (("A 하이퍼 48h 익절10",dict(hold=48,tp=.1)),("A 하이퍼 72h 익절20",dict(hold=72,tp=.2)),("A 하이퍼 5칸",dict(hold=48,tp=.05,K=5)),("A 하이퍼 20칸",dict(hold=48,tp=.05,K=20)),("A 하이퍼 익절10 5칸",dict(hold=48,tp=.1,K=5))): show(nm,sh_,**k)
    g=signals(P,A|{"rsi14":(">",40)}); c=b24[g[0]]<-.04; q=np.random.default_rng(0).random(len(c))<.1; g=tuple(x[c&q] for x in g); show("비교: BTC 폭락 중 RSI 40↑",g,hold=48,tp=.05)
    g=signals(P,A); c=(b24[g[0]]>=-.02); show("비교: BTC 안 빠진 날 RSI<30",tuple(x[c] for x in g),hold=48,tp=.05)
    i=np.flatnonzero((R14[:,b]<30)&(b24<-.04)); show("비교: BTC만 사기",(i,np.full(len(i),b),np.zeros(len(i))),hold=48,tp=.05,K=1)
if __name__=="__main__" and "panic" in __import__("sys").argv: panic()
elif __name__=="__main__":
    F=lambda th:tuple(x[b24[s0[0]]<th] for x in s0)
    show("기본(하이퍼 10칸)")
    for th in (.02,0,-.02,-.04,-.06): show(f"BTC 24시간<{th:+.0%}",F(th))
    for K in (3,5,20): show(f"{K}칸",K=K); show(f"  {K}칸·BTC<0",F(0),K=K)
    for x in (45,50,60): show(f"RSI {x} 넘으면 정리",rsix=x)
    for x in (.05,.1,.2,.3): show(f"익절 +{x:.0%}",tp=x)
    for x in (.005,.01,.02,.04): show(f"지정가 -{x:.1%}(3시간)",lim=x)
    for x in (12,36): show(f"{x}시간",hold=x)
    lq=liq[s0[0],s0[1]]
    for x in (1e7,2e7,5e7,1e8): show(f"거래대금>{x/1e6:.0f}백만",tuple(v[lq>=x] for v in s0))
    rng=np.random.default_rng(0); show("순서: 무작위",(s0[0],s0[1],rng.random(len(s0[0])))); show("순서: 거래대금 큰 것",(s0[0],s0[1],-lq)); show("순서: RSI 낮은 것",(s0[0],s0[1],R14[s0[0],s0[1]]))
