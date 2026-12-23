"""전략4(최소 분산 섞기)와 전략5(D 자동 전환 · 상위 15개 · 코인당 30%)를 같은 조건으로 비교한다.

    python -m perp_bot.lab.d15_check [--refresh]

비교 규칙(결과를 보기 전에 고정하고 전부 보고한다)
- 같은 자료·같은 계산기: 두 전략의 '날짜별 코인 목표 비중'만 가져와 같은 식으로 다시 계산한다. 그날 종가에 정한 비중을
  다음 날 들고, 가격이 움직여 달라진 비중까지 맞추는 양에 코인별 수수료·미끄러짐을 매기고 펀딩을 뺀다.
  (화면 성적은 전략4가 '자르기 전 섞은 수익', 전략5가 '최종 목표 비중'으로 계산해 서로 식이 다르다.)
- 시험대: 하이퍼리퀴드 2024-01-01~(전략5는 코인마다 일봉 200개가 쌓여야 해서 그 전은 준비 기간),
  바이낸스 2021-01-01~2023-12-31(전략5를 정할 때 쓰지 않은 옛 기간)과 2024-01-01~.
- 볼 것: 샤프·연수익·낙폭·해마다 수익, 비용 2배, 가장 많이 번 코인 빼기, 수익 차이의 t값, 20일 묶음 재표본으로
  '전략5의 샤프가 더 높다' 비율.
- 흔들어 보기: 전략5의 종목 수 10·20·전체, 코인당 상한 20·50·없음, 전략4에 30% 상한만 붙이기,
  최소 분산을 다시 계산하는 요일(7가지)을 바꿨을 때 두 전략 성적의 범위.
- 펀딩 400일: 실전 봇처럼 펀딩을 최근 400일치만 넣으면 전략5 화면 성적이 어떻게 되는지.
"""
from __future__ import annotations

import math
import sys
from unittest import mock

import numpy as np
import pandas as pd

from .. import dfinal as DF
from .. import multi as M
from . import engine as E
from . import strategies as S
from .hl_ctx import ALIAS, HLCtx

WINDOWS = {"HL": [("2024-01-01", None)], "BN": [("2021-01-01", "2024-01-01"), ("2024-01-01", None)]}
STARTS = {"HL": DF.START, "BN": "2019-09-08"}      # 둘 다 일요일(전략5의 7일 주기 기준 요일을 맞춘다)


def market(ctx, start: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(종가, 하루 펀딩 합계). 열 = 하이퍼리퀴드 이름."""
    with mock.patch.object(DF, "START", start):
        _, c, _, _, f = DF.panel(ctx)
    return c, f


def evaluate(target: pd.DataFrame, c: pd.DataFrame, f: pd.DataFrame, cost_mult: float = 1.0) -> pd.DataFrame:
    """목표 비중 → 코인별 하루 순수익. 두 전략에 똑같이 쓴다."""
    w = target.reindex(index=c.index, columns=c.columns).fillna(0.0).where(c.notna(), 0.0)
    r = c.pct_change(fill_method=None).fillna(0.0)
    held = w.shift(1).fillna(0.0)
    carried = (held * (1 + r)).shift(1).fillna(0.0)
    cost = pd.Series({k: E.side_cost(k) for k in c.columns}) * cost_mult
    return held * (r - f.reindex_like(c).fillna(0.0)) - (held - carried).abs() * cost


def s4_target(R, W, btc, phase: int = 0) -> pd.DataFrame:
    """전략4 목표. phase = 앞에서 며칠 빼고 시작하나(최소 분산 7일 주기의 요일이 바뀐다)."""
    t = M.plan("regime_mv", R.iloc[phase:], {k: w.iloc[phase:] for k, w in W.items()}, btc)["target"]
    return t.rename(columns=ALIAS)


def s5_target(ctx, start: str, top_n: int = DF.TOP_N, cap: float = DF.CAP) -> pd.DataFrame:
    with mock.patch.multiple(DF, START=start, TOP_N=top_n, CAP=cap):
        return DF.plan(ctx)["target"]


def cut(x, a, b):
    x = x[x.index >= pd.Timestamp(a, tz="UTC")]
    return x if b is None else x[x.index < pd.Timestamp(b, tz="UTC")]


def sharpe(r) -> float:
    return float(r.mean() / r.std() * math.sqrt(365)) if len(r) > 30 and r.std() > 0 else float("nan")


def stats(r: pd.Series) -> dict:
    eq = (1 + r).cumprod()
    peak = np.maximum(eq.cummax(), 1.0)
    return {"sharpe": sharpe(r), "cagr": float(eq.iloc[-1] ** (365 / len(r)) - 1), "vol": float(r.std() * math.sqrt(365)),
            "mdd": float((eq / peak - 1).min()),
            "years": {int(y): float((1 + g).prod() - 1) for y, g in r.groupby(r.index.year)}}


def boot(a: pd.Series, b: pd.Series, n: int = 4000, block: int = 20, seed: int = 7) -> tuple[float, float, float]:
    """20일 묶음 재표본: (b 샤프 > a 샤프 비율, 샤프 차이 5%, 95%)."""
    rng = np.random.default_rng(seed)
    x = np.column_stack([a, b])
    k = math.ceil(len(x) / block)
    st = rng.integers(0, len(x), (n, k))
    ix = ((st[:, :, None] + np.arange(block)) % len(x)).reshape(n, -1)[:, :len(x)]
    y = x[ix]
    d = (y.mean(1) / y.std(1)) * math.sqrt(365)
    d = d[:, 1] - d[:, 0]
    return float((d > 0).mean()), float(np.quantile(d, .05)), float(np.quantile(d, .95))


def line(name: str, r: pd.Series) -> str:
    s = stats(r)
    return (f"  {name:<26} 샤프 {s['sharpe']:5.2f}  연 {s['cagr']:+7.1%}  흔들림 {s['vol']:5.1%}  낙폭 {s['mdd']:6.1%}  | "
            + " ".join(f"{y} {v:+.0%}" for y, v in s["years"].items()))


class ShortFund:
    """펀딩만 최근 days일로 자른 자료 묶음(실전 봇 화면과 같은 상태)."""

    def __init__(self, ctx, days: int = 400):
        self.ctx, self.days = ctx, days

    def bars(self, *a):
        return self.ctx.bars(*a)

    def fund(self, u):
        return {k: s[s.index >= s.index[-1] - pd.Timedelta(days=self.days)] for k, s in self.ctx.fund(u).items() if len(s)}

    def __getattr__(self, k):
        return getattr(self.ctx, k)


def run(name: str, ctx) -> None:
    start = STARTS[name]
    c, f = market(ctx, start)
    R, W = M.parts(ctx)
    btc = ctx.bars("1d", ["BTC"])["BTC"]["close"]
    t4, t5 = s4_target(R, W, btc), s5_target(ctx, start)
    e4, e5 = evaluate(t4, c, f), evaluate(t5, c, f)
    d4, d5 = evaluate(t4, c, f, 2), evaluate(t5, c, f, 2)
    var = {f"전략5 종목 {n if n < 99 else '전체'}": s5_target(ctx, start, top_n=n) for n in (10, 20, 99)}
    var |= {f"전략5 상한 {('없음' if k > 9 else format(k, '.0%'))}": s5_target(ctx, start, cap=k) for k in (.2, .5, 10.)}
    var["전략4 + 상한 30%"] = t4.clip(-.3, .3)
    ev = {k: evaluate(t, c, f).sum(axis=1) for k, t in var.items()}
    p4 = [evaluate(s4_target(R, W, btc, k), c, f).sum(axis=1) for k in range(7)]
    p5 = [evaluate(s5_target(ctx, f"{pd.Timestamp(start) + pd.Timedelta(days=k):%Y-%m-%d}"), c, f).sum(axis=1)
          for k in range(7)]
    print(f"\n##### {name}: 코인 {c.shape[1]}개, {c.index[0]:%Y-%m-%d}~{c.index[-1]:%Y-%m-%d}")
    for a, b in WINDOWS[name]:
        print(f"\n== {a} ~ {b or '끝'} ==")
        x4, x5 = cut(e4, a, b), cut(e5, a, b)
        r4, r5 = x4.sum(axis=1), x5.sum(axis=1)
        print(line("전략4", r4) + "\n" + line("전략5", r5))
        print(line("BTC 보유", cut(c.BTC.pct_change(fill_method=None).fillna(0), a, b)))
        for lab, t, r in (("전략4", t4, x4), ("전략5", t5, x5)):
            g = cut(t.abs().sum(axis=1), a, b)
            best = r.sum().nlargest(3)
            print(f"  {lab}: 평균 합계 비중 {g.mean():.2f}배, 비중 0인 날 {(g < 1e-9).mean():.0%}, 많이 번 코인 "
                  + ", ".join(f"{k} {v:+.0%}" for k, v in best.items())
                  + f" · 1등 빼면 샤프 {sharpe(r.drop(columns=best.index[0]).sum(axis=1)):.2f}")
        print(f"  비용 2배 샤프: 전략4 {sharpe(cut(d4, a, b).sum(axis=1)):.2f}, 전략5 {sharpe(cut(d5, a, b).sum(axis=1)):.2f}")
        d = r5 - r4 * (r5.std() / r4.std())
        p, lo, hi = boot(r4, r5)
        print(f"  상관 {r4.corr(r5):.2f} · 같은 흔들림으로 맞춘 수익 차이(5−4) 연 {d.mean() * 365:+.1%}, "
              f"t {d.mean() / d.std() * math.sqrt(len(d)):+.2f} · 전략5 샤프가 더 높을 비율 {p:.0%}(차이 90% 범위 {lo:+.2f}~{hi:+.2f})")
        for k, r in ev.items():
            print(line(k, cut(r, a, b)))
        for lab, ps in (("전략4", p4), ("전략5", p5)):
            print(f"  {lab} 다시 계산 요일 7가지 샤프: " + " ".join(f"{sharpe(cut(r, a, b)):.2f}" for r in ps))
    if name == "HL":
        print("\n== 화면 성적 재현(multi.stats, 2023-10-01~) ==")
        for lab, cx in (("펀딩 전체", ctx), ("펀딩 최근 400일", ShortFund(ctx))):
            R2, W2 = M.parts(cx)
            print(f"  {lab} 전략4 {M.stats(M.plan('regime_mv', R2, W2, btc)['ret'])}")
            print(f"  {lab} 전략5 {M.stats(DF.plan(cx)['ret'])}")


def main() -> int:
    ref = "--refresh" in sys.argv
    only = [a for a in sys.argv[1:] if a in WINDOWS] or list(WINDOWS)
    for n in only:
        run(n, HLCtx(refresh=ref) if n == "HL" else S.Ctx(refresh=ref))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
