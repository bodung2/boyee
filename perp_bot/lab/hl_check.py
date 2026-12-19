"""실험실 후보를 하이퍼리퀴드 자료로 다시 돌리고, 여러 전략을 섞는 방법을 비교한다(모의투자 전 1단계).

    python -m perp_bot.lab.hl_check

- 후보마다 바이낸스 검증에서 고른 숫자 그대로(하이퍼리퀴드에 맞춰 고르지 않는다), 같은 코인으로 두 거래소를 나란히.
- 섞기 네 가지(모두 연 변동성 30%에 맞춤, 배율 3배까지, 미리 알 수 있는 값만):
  ① 같은 금액 ② 같은 위험(지난 90일 흔들림의 역수) ③ 장세 따라 바꾸기(BTC가 100일 평균 위면 추세·모멘텀 묶음,
  아래면 되돌림·펀딩 묶음) ④ 매달 지난 90일 샤프 상위 3개.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from . import strategies as S
from .hl_ctx import HLCtx

CHOSEN = {"tr_tsmom": {"n": 20}, "tr_ma": {"f": 10, "s": 50}, "pt_alligator": {"tf": "1d"}, "xs_mom_long": {"look": 30},
          "xs_mom": {"look": 14}, "sw_pullback": {"th": 30}, "sw_ndown": {"n": 2}, "sw_bracket": {"rr": 3.0}, "fd_xs": {"look": 3}}
TREND = ["tr_tsmom", "tr_ma", "pt_alligator", "xs_mom_long", "xs_mom"]
CALM = ["sw_pullback", "sw_ndown", "sw_bracket", "fd_xs"]
START = pd.Timestamp("2023-10-01", tz="UTC")     # 하이퍼리퀴드 일봉(2023-01~)에 200일 준비 기간이 지난 뒤


def returns(ctx) -> pd.DataFrame:
    """후보별 하루 순수익(시장가 비용·펀딩 뺀 뒤, 계좌 대비)."""
    sp = {s.key: s for s in S.SPECS}
    return pd.DataFrame({k: sp[k].fn(ctx, **p).net() for k, p in CHOSEN.items()}).fillna(0.0)


def scale(r: pd.Series, tv: float = 0.30, cap: float = 3.0) -> pd.Series:
    v = r.rolling(90, min_periods=60).std().shift(1) * math.sqrt(365)
    return r * (tv / v).clip(upper=cap)


def combos(R: pd.DataFrame, btc_close: pd.Series, regime_days: int = 100) -> dict[str, pd.Series]:
    vol = R.rolling(90, min_periods=60).std().shift(1)
    w = (1 / vol).replace(np.inf, np.nan)

    def basket(cols):
        ww = w[cols].div(w[cols].sum(axis=1), axis=0)
        return (R[cols] * ww).sum(axis=1)
    up = (btc_close > btc_close.rolling(regime_days).mean()).shift(1).reindex(R.index).fillna(False).astype(bool)
    sh90 = (R.rolling(90, min_periods=60).mean() / R.rolling(90, min_periods=60).std()).shift(1)
    firsts = R.index[R.index.day == 1]
    pick = pd.DataFrame(0.0, index=firsts, columns=R.columns)
    for t in firsts:
        s = sh90.loc[t].dropna()
        if len(s) >= 3:
            pick.loc[t, s.nlargest(3).index] = 1.0
    wp = pick.reindex(R.index).ffill().fillna(0.0) * w
    wp = wp.div(wp.sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)
    return {"① 같은 금액": R.mean(axis=1), "② 같은 위험": basket(list(R.columns)),
            "③ 장세 따라 바꾸기": pd.Series(np.where(up, basket(TREND), basket(CALM)), index=R.index),
            "④ 최근 잘 된 3개": (R * wp).sum(axis=1)}


def stats(r: pd.Series) -> dict:
    r = r.dropna()
    r = r[r.index >= START]
    eq = (1 + r).cumprod()
    sh = r.mean() / r.std() * math.sqrt(365) if r.std() > 0 else float("nan")
    return {"sharpe": round(sh, 2), "t": round(sh * math.sqrt(len(r) / 365), 1), "ann": round(r.mean() * 365, 3),
            "mdd": round(float((eq / eq.cummax() - 1).min()), 3),
            "years": {int(y): round(float(v), 3) for y, v in r.groupby(r.index.year).sum().items()}}


def main() -> None:
    hl = HLCtx()
    btc = hl.bars("1d", ["BTC"])["BTC"]["close"]
    for name, ctx in (("하이퍼리퀴드", hl), ("바이낸스", S.Ctx(refresh=False))):
        R = returns(ctx)
        print(f"\n== {name} ==")
        for k in R:
            print(f"  {k:14s}", stats(scale(R[k])))
        for k, s in combos(R, btc).items():
            print(f"  {k:14s}", stats(scale(s)))


if __name__ == "__main__":
    main()
