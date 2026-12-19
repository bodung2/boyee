"""하루 한 번 목표 비중으로 맞추는 전략들(실제 운용용). 대시보드에서 여러 개를 고를 수 있다.

전략마다 실험실 매매법(perp_bot/lab/strategies.py)을 하이퍼리퀴드 일봉·펀딩으로 그대로 돌려
① 지난 성적(하루 수익) ② 오늘 들고 있어야 할 코인별 비중을 함께 얻는다. 매매법 코드는 실험실과 같다.

- 전략1 장세 따라 바꾸기(regime): BTC가 100일 평균 위면 추세·모멘텀 5개, 아래면 눌림목 2개·펀딩 1개.
  각 묶음 안에서는 지난 90일 흔들림의 역수로 나눈다(같은 위험). 실험실 검증의 ③에서
  손절·익절 주문이 따로 필요한 '눌림목 + 손절·익절 고정'만 뺐다(빼도 성적이 같거나 낫다).
- 전략2 상승장 강한 코인만 롱(mom_long): BTC가 100일 평균 위일 때만 지난 30일 가장 강한 20% 코인 롱.
- 전략3 8개 같은 위험(parity): 위 8개 매매법을 같은 위험으로 늘 섞는다. 수익은 작고 낙폭이 가장 작다.

모든 전략은 지난 90일 흔들림으로 연 30%에 맞추고 배율 3배까지(미리 알 수 있는 값만 쓴다).
여러 개를 고르면 계좌를 똑같이 나눈다(비중을 평균).
"""
from __future__ import annotations

import math
from contextlib import contextmanager
from dataclasses import dataclass
from unittest import mock

import numpy as np
import pandas as pd

from .lab import strategies as S

TREND = {"tr_tsmom": {"n": 20}, "tr_ma": {"f": 10, "s": 50}, "pt_alligator": {"tf": "1d"},
         "xs_mom_long": {"look": 30}, "xs_mom": {"look": 14}}
CALM = {"sw_pullback": {"th": 30}, "sw_ndown": {"n": 2}, "fd_xs": {"look": 3}}
PARTS = {**TREND, **CALM}
TARGET_VOL, MAX_GROSS, MAX_COIN = 0.30, 3.0, 1.0
REGIME_DAYS = 100


@dataclass(frozen=True)
class Strat:
    key: str
    name: str
    desc: str


STRATS = {s.key: s for s in [
    Strat("regime", "전략1 장세 따라 바꾸기",
          "BTC가 100일 평균 위면 추세·모멘텀 5개, 아래면 눌림목·펀딩 3개. 2023-10~2026-12 하이퍼리퀴드 검증 샤프 1.4, 낙폭 −30%."),
    Strat("mom_long", "전략2 상승장 강한 코인만 롱",
          "BTC가 100일 평균 위일 때만 지난 30일 가장 강한 20% 코인 롱, 아니면 쉰다. 샤프 1.2, 낙폭 −36%."),
    Strat("parity", "전략3 8개 같은 위험",
          "8개 매매법을 늘 같은 위험으로 섞는다. 수익은 작고(연 18% 안팎) 낙폭이 가장 작다(−13% 안팎)."),
]}
DEFAULT = ("regime",)


@contextmanager
def _capture():
    """실험실 전략이 run_weights에 넘기는 코인별 비중을 가로챈다(결과는 그대로 돌려준다)."""
    got: dict = {}
    real = S.run_weights

    def spy(data, w, *a, **kw):
        got["w"] = w
        return real(data, w, *a, **kw)
    with mock.patch.object(S, "run_weights", spy):
        yield got


def parts(ctx) -> tuple[pd.DataFrame, dict[str, pd.DataFrame]]:
    """매매법별 하루 순수익 R(열 = 매매법)과 비중 W[매매법](행 = 날짜, 열 = 코인. 그날 종가에 정해 다음 날 들고 있을 비중)."""
    sp = {s.key: s for s in S.SPECS}
    R, W = {}, {}
    for k, p in PARTS.items():
        with _capture() as got:
            res = sp[k].fn(ctx, **p)
        R[k] = res.net()
        W[k] = pd.DataFrame(got.get("w", {})).fillna(0.0)
    R = pd.DataFrame(R).fillna(0.0)
    idx = R.index
    W = {k: w.reindex(idx).ffill().fillna(0.0) for k, w in W.items()}
    return R, W


def _inv_vol(R: pd.DataFrame) -> pd.DataFrame:
    """날짜 t의 값 = t까지의 90일 흔들림(그날 종가에 비중을 정할 때 아는 값)."""
    v = R.rolling(90, min_periods=60).std()
    return (1 / v).replace([np.inf, -np.inf], np.nan)


def _mix(R, W, cols, iv) -> tuple[pd.Series, pd.DataFrame]:
    """cols 매매법을 같은 위험으로 섞은 하루 수익(t의 수익은 t−1에 정한 몫)과 날짜별 코인 비중."""
    ww = iv[cols].div(iv[cols].sum(axis=1), axis=0).fillna(0.0)
    ret = (R[cols] * ww.shift(1)).sum(axis=1)
    pos = sum(W[c].mul(ww[c], axis=0) for c in cols)
    return ret, pos


def _vol_scale(ret: pd.Series) -> pd.Series:
    """날짜 t의 배수 = t까지 90일 흔들림으로 연 30%에 맞춤(3배까지)."""
    v = ret.rolling(90, min_periods=60).std() * math.sqrt(365)
    return (TARGET_VOL / v).clip(upper=MAX_GROSS).fillna(0.0)


def plan(key: str, R: pd.DataFrame, W: dict[str, pd.DataFrame], btc_close: pd.Series) -> dict:
    """전략 하나: 지난 하루 수익(배율 맞춘 뒤)과 날짜별 목표 비중."""
    iv = _inv_vol(R)
    if key == "regime":
        rt, pt = _mix(R, W, list(TREND), iv)
        rc, pc = _mix(R, W, list(CALM), iv)
        up = (btc_close > btc_close.rolling(REGIME_DAYS).mean()).reindex(R.index).fillna(False).astype(bool)
        ret = pd.Series(np.where(up.shift(1, fill_value=False), rt, rc), index=R.index)
        pos = pt.where(up, pc, axis=0)
    elif key == "mom_long":
        ret, pos = R["xs_mom_long"], W["xs_mom_long"]
    elif key == "parity":
        ret, pos = _mix(R, W, list(PARTS), iv)
    else:
        raise KeyError(key)
    return _finish(ret, pos)


def _finish(ret: pd.Series, pos: pd.DataFrame) -> dict:
    """흔들림을 연 30%에 맞추고(3배까지) 코인 하나 1배·합계 3배로 자른다."""
    k = _vol_scale(ret)
    scaled = ret * k.shift(1)
    target = pos.mul(k, axis=0).clip(lower=-MAX_COIN, upper=MAX_COIN)
    gross = target.abs().sum(axis=1)
    over = (gross / MAX_GROSS).clip(lower=1.0)
    target = target.div(over, axis=0)
    return {"ret": scaled, "target": target}


def stats(r: pd.Series, since: str = "2023-10-01") -> dict:
    r = r.dropna()
    r = r[r.index >= pd.Timestamp(since, tz="UTC")]
    if len(r) < 30 or r.std() == 0:
        return {}
    eq = (1 + r).cumprod()
    return {"sharpe": round(float(r.mean() / r.std() * math.sqrt(365)), 2), "ann": round(float(r.mean() * 365), 3),
            "mdd": round(float((eq / eq.cummax() - 1).min()), 3), "from": f"{r.index[0]:%Y-%m-%d}",
            "years": {str(y): round(float(v), 3) for y, v in r.groupby(r.index.year).sum().items()},
            "last30": round(float(r.iloc[-30:].sum()), 3)}


def targets(selected, ctx) -> dict:
    """고른 전략들의 오늘 목표 비중(계좌 대비, 코인 = 하이퍼리퀴드 이름)과 전략별 지난 성적."""
    from .lab.hl_ctx import ALIAS
    selected = [k for k in selected if k in STRATS]
    R, W = parts(ctx)
    btc = ctx.bars("1d", ["BTC"])["BTC"]["close"]
    out, total = {}, None
    for key in STRATS:
        p = plan(key, R, W, btc)
        out[key] = {"name": STRATS[key].name, "stats": stats(p["ret"])}
        if key in selected:
            t = p["target"].iloc[-1]
            total = t if total is None else total.add(t, fill_value=0.0)
    w = (total / len(selected)) if selected else pd.Series(dtype=float)
    w = w[w.abs() > 1e-6]
    up = bool(btc.iloc[-1] > btc.rolling(REGIME_DAYS).mean().iloc[-1])
    return {"asof": f"{R.index[-1]:%Y-%m-%d}", "weights": {ALIAS.get(c, c): round(float(v), 5) for c, v in w.items()},
            "strats": out, "btc_up": up}


# ---------------------------------------------------------------- 실험실 전략 그대로 채택
# 하루 한 번 목표 비중으로 맞출 수 있는 실험실 매매법(일봉 + 코인별 비중을 내는 것). 손절·익절 주문이 따로 필요한
# 매매법(sw_bracket, pt_inside, pt_pinbar, pt_nr7), 현물을 같이 사야 하는 차익(fd_carry, fd_carry_hl), 4시간 이하 봉
# 매매법은 이 방식(선물만, 하루 한 번)으로 돌릴 수 없어 뺀다.
LAB_OK = ("tr_tsmom", "tr_ma", "tr_donchian", "mr_rsi2", "mr_crash", "mr_xsrev", "sw_pullback", "sw_ndown", "sw_weekly",
          "pt_fractal", "pt_alligator", "pt_engulf", "fd_contra", "fd_xs", "xs_mom", "xs_mom_long")
WHY_NOT = {"fd_carry": "현물을 같이 사야 하는 차익이라 선물만으로는 못 돌립니다",
           "fd_carry_hl": "현물을 같이 사야 하는 차익이라 선물만으로는 못 돌립니다",
           "sw_bracket": "손절·익절 주문이 매매법의 일부라 하루 한 번 맞추기로는 못 돌립니다",
           "pt_inside": "손절·익절 주문이 매매법의 일부라 하루 한 번 맞추기로는 못 돌립니다",
           "pt_pinbar": "손절·익절 주문이 매매법의 일부라 하루 한 번 맞추기로는 못 돌립니다",
           "pt_nr7": "손절·익절 주문이 매매법의 일부라 하루 한 번 맞추기로는 못 돌립니다"}


def why_not(key: str) -> str:
    """채택할 수 없는 이유(채택할 수 있으면 빈 글)."""
    if known(key):
        return ""
    if key in WHY_NOT:
        return WHY_NOT[key]
    sp = {s.key: s for s in S.SPECS}.get(key)
    if sp is not None and sp.tf != "1d":
        return f"{sp.tf} 봉 매매법이라 하루 한 번 맞추기로는 못 돌립니다(지금 운용 방식은 일봉만)"
    return "자동 투자로 돌릴 수 없는 매매법입니다"

def known(key: str) -> bool:
    return key in STRATS or key in LAB_OK


def _lab_rows() -> dict:
    from .lab import evaluate
    try:
        import json
        res = json.loads(evaluate.OUT.read_text(encoding="utf-8"))
        return {r["key"]: r for r in res.get("strategies", []) if r.get("ok")}
    except Exception:  # noqa: BLE001
        return {}


def info(key: str) -> dict:
    """화면에 보일 이름·설명."""
    if key in STRATS:
        s = STRATS[key]
        return {"name": s.name, "desc": s.desc, "lab": False}
    sp = {s.key: s for s in S.SPECS}.get(key)
    if sp is None:
        return {"name": key, "desc": "", "lab": True}
    row = _lab_rows().get(key, {})
    return {"name": "실험실 · " + sp.name, "desc": sp.summary + (f" (변형 {row['chosen']})" if row.get("chosen") else ""),
            "lab": True, "status": row.get("status")}


def lab_params(key: str) -> dict:
    """실험실이 고른 대표 변형(고르는 기간 성적으로 고름). 결과 파일이 없으면 첫 변형."""
    row = _lab_rows().get(key)
    if row and isinstance(row.get("params"), dict):
        return row["params"]
    return {s.key: s for s in S.SPECS}[key].grid[0]


def plans(keys, ctx) -> dict:
    """여러 전략의 오늘 목표 비중(전략 가치 대비, 하이퍼리퀴드 이름)과 지난 성적. 고르지 않은 기본 전략 3개의 성적도 같이."""
    from .lab.hl_ctx import ALIAS
    keys = [k for k in keys if known(k)]
    R, W = parts(ctx)
    btc = ctx.bars("1d", ["BTC"])["BTC"]["close"]
    sp = {s.key: s for s in S.SPECS}
    out = {}
    for key in list(STRATS) + [k for k in keys if k not in STRATS]:
        if key in STRATS:
            p = plan(key, R, W, btc)
        else:
            with _capture() as got:
                res = sp[key].fn(ctx, **lab_params(key))
            r = res.net().reindex(R.index).fillna(0.0)
            w = pd.DataFrame(got.get("w", {})).fillna(0.0).reindex(R.index).ffill().fillna(0.0)
            p = _finish(r, w)
        t = p["target"].iloc[-1] if len(p["target"]) else pd.Series(dtype=float)
        t = t[t.abs() > 1e-6]
        out[key] = {**info(key), "stats": stats(p["ret"]),
                    "weights": {ALIAS.get(c, c): round(float(v), 5) for c, v in t.items()}}
    up = bool(btc.iloc[-1] > btc.rolling(REGIME_DAYS).mean().iloc[-1])
    return {"asof": f"{R.index[-1]:%Y-%m-%d}", "btc_up": up, "strats": out}
