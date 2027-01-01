"""전략5가 주 1회 갈아타는 요일의 운, 그리고 7일에 나눠 갈아타면 어떤가(docs/STRATEGY_FINDINGS.md 5-23).

    python -m perp_bot.lab.stagger BN|HL phase     # 월~일 요일마다(옛 봇은 월요일만)
    python -m perp_bot.lab.stagger BN|HL split     # 월요일만(옛 봇) / 펀딩·저변동만 나눔 / 4개 모두 나눔(지금 봇)

주간 매매법 4개(14일 강약·30일 강한 것 롱·펀딩·저변동)의 갈아타는 요일만 바꾼다. 상위 15개 종목을 고르는 요일은 그대로다.
"""
import sys
from unittest import mock

import numpy as np

from .. import dfinal as DF
from . import d15_check as Q

ALL = (0, 1, 2, 3)                   # model 안에서 weekly를 부르는 순서: xs_mom, xs_mom_long, fd_xs, low
WINDOWS = {"BN": [("2021-01-01", "2024-01-01"), ("2024-01-01", "2026-12-01")], "HL": [("2024-01-01", "2026-12-01")]}


def target(ctx, start, days=(0,), which=ALL):
    """days = 갈아타는 요일들, which에 없는 매매법은 월요일 그대로."""
    n = [0]

    def wk(score, long=False, gate=None):
        i = n[0] % 4
        n[0] += 1
        return np.mean([DF.phased(score, long, gate, d) for d in (days if i in which else (0,))], axis=0)
    with mock.patch.object(DF, "spread", wk):
        return Q.s5_target(ctx, start)


def main():
    from .hl_ctx import HLCtx
    from .strategies import Ctx
    nm, what = sys.argv[1], sys.argv[2]
    ctx, start = Ctx() if nm == "BN" else HLCtx(refresh=False).full_fund(), Q.STARTS[nm]
    c, f = Q.market(ctx, start)
    jobs = ([(k, (i,), ALL) for i, k in enumerate("월화수목금토일")] if what == "phase" else
            [("월요일만", (0,), ALL), ("펀딩·저변동만 나눔", range(7), (2, 3)), ("4개 모두 나눔", range(7), ALL)])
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
