"""전략5가 주 1회 갈아타는 요일의 운, 그리고 7일에 나눠 갈아타면 어떤가(docs/STRATEGY_FINDINGS.md 5-23).

    python -m perp_bot.lab.stagger BN|HL phase     # 월~일 요일마다(지금 봇은 월요일 자료 기준)
    python -m perp_bot.lab.stagger BN|HL split     # 지금 / 펀딩·저변동만 나눔 / 4개 모두 나눔

주간 매매법 4개(14일 강약·30일 강한 것 롱·펀딩·저변동)의 갈아타는 요일만 바꾼다. 상위 15개 종목을 고르는 요일은 그대로다.
"""
import sys
from unittest import mock

import numpy as np
import pandas as pd

from .. import dfinal as DF
from . import d15_check as Q

WEEKLY = DF.weekly
ALL = (0, 1, 2, 3)                   # model 안에서 weekly를 부르는 순서: xs_mom, xs_mom_long, fd_xs, low
WINDOWS = {"BN": [("2021-01-01", "2024-01-01"), ("2024-01-01", "2026-12-01")], "HL": [("2024-01-01", "2026-12-01")]}


def phased(score, long=False, gate=None, day=0):
    """월요일이 아니라 day일 뒤 요일의 점수로 갈아탄다(0=월, 6=일). 미래 자료는 쓰지 않는다."""
    def back(x):
        x = x.copy()
        x.index = x.index - pd.Timedelta(days=day)
        return x
    return WEEKLY(back(score), long, None if gate is None else back(gate))


def target(ctx, start, days=(0,), which=ALL):
    n = [0]

    def wk(score, long=False, gate=None):
        i = n[0] % 4
        n[0] += 1
        return np.mean([phased(score, long, gate, d) for d in days], axis=0) if i in which else WEEKLY(score, long, gate)
    with mock.patch.object(DF, "weekly", wk):
        return Q.s5_target(ctx, start)


def main():
    from .hl_ctx import HLCtx
    from .strategies import Ctx
    nm, what = sys.argv[1], sys.argv[2]
    ctx, start = Ctx() if nm == "BN" else HLCtx(refresh=False).full_fund(), Q.STARTS[nm]
    c, f = Q.market(ctx, start)
    jobs = ([(k, (i,), ALL) for i, k in enumerate("월화수목금토일")] if what == "phase" else
            [("지금", (0,), ALL), ("펀딩·저변동만 나눔", range(7), (2, 3)), ("4개 모두 나눔", range(7), ALL)])
    base = None
    for k, days, which in jobs:
        x = Q.evaluate(target(ctx, start, days, which), c, f).sum(axis=1)
        base = x if base is None else base
        out = []
        for a, b in WINDOWS[nm]:
            y, z = Q.cut(x, a, b), Q.cut(base, a, b)
            s, d = Q.stats(y), y - z
            out.append(f"{a[:4]}~ 샤프 {s['sharpe']:.2f} 연 {s['cagr']:+.0%} 낙폭 {s['mdd']:.0%}" + (f" 차이 t {d.mean() / d.std() * len(d) ** .5:.2f}" if d.std() > 0 else ""))
        print(nm, k, " | ".join(out), flush=True)


if __name__ == "__main__":
    main()
