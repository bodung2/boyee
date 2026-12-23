"""전략5와 폭락 되돌림 고수익형(5-15)을 섞으면? 비중별 성적·같이 무너지는 날·포지션 충돌.

    python -m perp_bot.lab.dip_mix       # dip build, dip_grid 자료 다음에. 바이낸스 가격, 2021-01~2026-11
    python -m perp_bot.lab.dip_mix 2019-10-01   # 전략5 자료를 더 일찍부터(첫 포지션 2020-07-21, 2021-05-19 폭락 포함)
'나눔' = 자금을 a:b로 나눔. '얹음' = 전략5는 그대로 두고 폭락 때만 b만큼 더 산다(폭락 때 총 배율이 커진다).
둘 다 날마다 비중을 다시 맞춘다고 보고 일수익을 복리로 굴린다."""
# ruff: noqa: F403,F405
from . import data as D
from . import strategies as S
from .d15_check import evaluate, market, s5_target
from .dip_plan import *


def stats(x) -> str:
    e = (1 + x).cumprod()
    y = " ".join(f"{(1 + g).prod() - 1:+.0%}" for _, g in x.groupby(x.index.year))
    return f"샤프 {x.mean() / x.std() * 365 ** .5:.2f} 연 {e.iloc[-1] ** (365 / len(x)) - 1:+.0%} 낙폭 {(e / e.cummax() - 1).min():.0%} 최악일 {x.min():+.1%} | {y}"


def main(start: str = "2021-01-01") -> None:
    ctx = S.Ctx(refresh=False)
    c, f = market(ctx, start)
    w = s5_target(ctx, start)
    s5 = evaluate(w, c, f).sum(axis=1)
    sg = signals(P, {"rsi14": ("<", 30), "atr": (">", .0229)})
    k = (b24[sg[0]] < -.04) & hl[sg[1]]
    tr, p = sim(tuple(v[k] for v in sg), hold=72, tp=.2)
    dip = p.resample("D").sum()
    dip.index = dip.index.tz_localize(None)
    s5.index = s5.index.tz_localize(None) if s5.index.tz else s5.index
    Z = pd.DataFrame({"a": s5, "b": dip}).loc[max(start, "2020-01-01"):"2026-11-30"].dropna()
    print(f"상관 전체 {Z.a.corr(Z.b):.2f} · 폭락 되돌림을 들고 있던 날만 {Z.a[Z.b != 0].corr(Z.b[Z.b != 0]):.2f} · 들고 있던 날 {(Z.b != 0).mean():.0%}")
    for lab, z in (("전체", Z), ("2025~26", Z.loc["2025":])):
        print("==", lab)
        for nm, x in [("전략5만", z.a), ("고수익형만", z.b)] + [(f"나눔 {1 - q:.0%}:{q:.0%}", (1 - q) * z.a + q * z.b) for q in (.2, .3, .4, .5)] + \
                [(f"얹음 100%+{q:.0%}", z.a + q * z.b) for q in (.2, .3, .5, 1.)]:
            print(f"  {nm:<14}{stats(x)}")
    for nm, col, o in (("전략5", "a", "b"), ("고수익형", "b", "a")):
        t = Z.nsmallest(6, col)
        print(f"{nm} 최악 6일:", [(f"{i:%Y-%m-%d}", f"{v:+.1%}", f"다른 쪽 {u:+.1%}") for i, v, u in zip(t.index, t[col], t[o])])
    m = pd.DataFrame({"a": Z.a, "b": Z.b}).resample("ME").sum()
    print(f"달: 전략5 손실 {(m.a < 0).sum()}달 가운데 고수익형 이익 {((m.a < 0) & (m.b > 0)).sum()}, 둘 다 손실 {((m.a < 0) & (m.b < 0)).sum()}")
    # 포지션 충돌과 총 배율
    ww = w.copy()
    ww.index = ww.index.tz_localize(None) if ww.index.tz else ww.index
    held = pd.DataFrame(0.0, index=Z.index, columns=["pos"])
    n = same = opp = 0
    for e, cc, h in tr[["e", "c", "h"]].itertuples(index=False):
        d0 = GRID[int(e)].tz_localize(None).floor("D")
        if d0 not in Z.index:
            continue
        for d in pd.date_range(d0, periods=int(h) // 24 + 1):
            if d in held.index:
                held.loc[d, "pos"] += .1
        n += 1
        x = ww.shift(1).loc[d0].get(sy[int(cc)][:-4], 0.0) if d0 in ww.index else 0.0
        same += x > 1e-6
        opp += x < -1e-6
    g = ww.abs().sum(axis=1).shift(1).reindex(Z.index)
    net = ww.sum(axis=1).shift(1).reindex(Z.index)
    on = held.pos > 0
    print(f"고수익형 {n}건 가운데 전략5가 같은 코인을 롱 {same}, 숏 {opp}")
    print(f"전략5 총비중 평균 {g.mean():.2f} 최대 {g.max():.2f} · 고수익형을 들고 있을 때 총 {g[on].mean():.2f}, 순 {net[on].mean():+.2f}")
    for q in (.3, .5, 1.):
        t = g + q * held.pos.clip(upper=1)
        print(f"  얹음 {q:.0%}: 합친 총배율 최대 {t.max():.2f}, 상위 1% {t.quantile(.99):.2f}")
    a0 = Z.a[Z.a != 0].index[0]
    print(f"전략5 첫 포지션 {a0:%Y-%m-%d}(그 전은 준비 기간이라 0) · 이때부터만 다시:")
    z = Z.loc[a0:]
    h = z.b - z.b.mean() / 2                                  # 폭락 되돌림 성적이 절반이라면
    h0 = z.b - z.b.mean()                                     # 앞으로 이익이 0이라면
    for nm, x in (("전략5만", z.a), ("나눔 70:30", .7 * z.a + .3 * z.b), ("얹음 30%", z.a + .3 * z.b), ("얹음 50%", z.a + .5 * z.b),
                  ("얹음 30%·절반", z.a + .3 * h), ("얹음 50%·절반", z.a + .5 * h), ("나눔 70:30·절반", .7 * z.a + .3 * h),
                  ("얹음 30%·이익0", z.a + .3 * h0), ("얹음 50%·이익0", z.a + .5 * h0), ("나눔 70:30·이익0", .7 * z.a + .3 * h0)):
        print(f"  {nm:<14}{stats(x)}")
    on = ww.sum(axis=1).shift(1).reindex(z.index)[z.b != 0]
    print(f"폭락 되돌림을 들고 있을 때 전략5 순비중: 하위5% {on.quantile(.05):+.2f} 중앙 {on.median():+.2f} 상위5% {on.quantile(.95):+.2f} 최대 {on.max():+.2f}")
    Z.to_pickle(D.ROOT / "mine" / "mix.pkl")


if __name__ == "__main__":
    main(*__import__("sys").argv[1:2])
