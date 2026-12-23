"""전략6 화면 성적용 파일(dip_daily.csv)을 다시 만든다: 규칙 A 고수익형의 하루 수익(하이퍼리퀴드에 있는 코인, 바이낸스 가격, 10칸 1배).

    python -m perp_bot.lab.dip_export    # dip build 다음에
"""
# ruff: noqa: F403,F405
from ..dip import BTC_MAX, HOLD_H, PAST, RSI_MAX, SLOTS, TP, VOL_MIN
from .dip_plan import *


def main() -> None:
    sg = signals(P, {"rsi14": ("<", RSI_MAX), "atr": (">", VOL_MIN)})
    k = (b24[sg[0]] < BTC_MAX) & hl[sg[1]]
    _, p = sim(tuple(v[k] for v in sg), K=SLOTS, hold=HOLD_H, tp=TP)
    d = p.resample("D").sum().loc["2020":"2026-11-30"].round(6)
    d.index = d.index.strftime("%Y-%m-%d")
    d.rename("ret").to_csv(PAST, index_label="day")
    print(PAST, len(d), d.sum())


if __name__ == "__main__":
    main()
