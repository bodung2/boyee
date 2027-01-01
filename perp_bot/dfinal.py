"""전략5 'D 자동 전환 · 상위 15개 · 코인당 30%'(Codex 확정안, D_FINAL_BTC15_CAP30_CLAUDE.md).

Codex 검증 코드(study5.py·strategy7.py, 재현 키 (15, 'btc', 0.30, 0), 하이퍼리퀴드 'fixed' 자료)를 실전 봇용으로 옮겼다.

- 후보: BROAD 40개 중 하이퍼리퀴드에 있는 것(별칭 MATIC→POL 등). 날짜별 적격 = 그날까지 거래량 양수 일봉 누적 200개 이상
  + 그날 거래량 양수 + 종가 있음 + 그날 펀딩 합계 있음(0도 유효).
- 매주 월요일(UTC) 마감: BTC 종가 > 그날 포함 100일 평균이면 다음 주는 TOP15, 아니면 ALL.
  TOP15 = 월요일까지 30일(최소 25개) 평균 거래대금(거래량 × 종가) 상위 15개 ∩ 그날 적격(주중에 채우지 않음).
- 두 모드(ALL, TOP15)를 매일 따로 계산한다: 8개 매매법 + 저변동성 롱숏, 장세(매일 BTC 100일선)에 따라 최소 분산 섞기,
  약세장에 20일 수익 양수 비율 ≥ 30%면 눌림목 2개 합 50%·펀딩 30%·저변동성 20%로 덮어쓰기, 흔들림 30%·최대 3배(_finish).
- 마지막에 고른 모드의 코인별 목표를 ±0.30으로 자른다(남는 몫은 다시 나누지 않음).
- 지표 시작일은 2023-02-19(일요일)로 고정한다. 최소 분산 7일 주기가 이 날짜 기준이라 바꾸면 결과가 달라진다.
- (2027-01-01, Codex 확정안과 다른 점) 주간 매매법 4개(xs_mom·xs_mom_long·fd_xs·low)는 월요일에 한꺼번에 갈아타지 않고
  매일 7분의 1씩 갈아탄다(PHASES). 어느 요일에 갈아타느냐는 운을 줄이려는 것(STRATEGY_FINDINGS.md 5-23). 종목군(TOP15/ALL)은 그대로 월요일.
주문·안전장치(10배 한도, 잔고 2/3 하한, 전략 손절선, 10달러·10% 문턱)는 live.py 그대로다.
"""
from __future__ import annotations

from unittest.mock import patch

import numpy as np
import pandas as pd

from . import multi as M
from .lab import engine as E
from .lab import strategies as S

START = "2023-02-19"
TOP_N, CAP = 15, 0.30
PHASES = tuple(range(7))             # 주간 매매법이 갈아타는 요일들(0=월)의 평균. (0,)이면 Codex 원안(월요일에 한꺼번에)
SIGNED = ("tr_tsmom", "tr_ma", "pt_alligator", "sw_pullback", "sw_ndown")


class InputError(RuntimeError):
    """가격·펀딩 수집 장애로 보이는 경우(이날은 주문하지 않는다)."""


def panel(ctx, end=None):
    from .lab.hl_ctx import ALIAS
    data = {ALIAS.get(k, k): d for k, d in ctx.bars("1d", "broad").items()}
    # 펀딩 기록이 하나도 없는 날은 0이 아니라 빈 값(수집 장애를 0으로 착각하지 않게)
    fund = {ALIAS.get(k, k): s.resample("D").sum(min_count=1) for k, s in ctx.fund("broad").items() if len(s)}
    last = pd.Timestamp(end, tz="UTC") if end else max(d.index.max() for d in data.values())
    idx = pd.date_range(pd.Timestamp(START, tz="UTC"), last.tz_convert("UTC").floor("D"))
    c = pd.DataFrame({s: d["close"] for s, d in data.items()}).reindex(idx)
    v = pd.DataFrame({s: d["volume"] for s, d in data.items()}).reindex(idx)
    f = pd.DataFrame(fund).reindex_like(c)
    return data, c, v, c * v, f


def weekly(score: pd.DataFrame, long=False, gate=None) -> np.ndarray:
    """study5.weekly: 월요일 점수 위 20%(최소 1개) 롱, 아래 20% 숏(long이면 위만 1). 유효 점수 8개 미만·gate 거짓이면 비움."""
    ix = score.index
    a = np.zeros(score.shape)
    for i in np.where(ix.weekday == 0)[0]:
        vals = score.iloc[i].dropna()
        if len(vals) < 8 or (gate is not None and not gate.iloc[i]):
            continue
        order = score.columns.get_indexer(vals.sort_values(ascending=False).index)
        k = max(1, round(len(vals) * .2))
        a[i, order[:k]] = (1 if long else .5) / k
        if not long:
            a[i, order[-k:]] = -.5 / k
    return pd.DataFrame(a, index=ix, columns=score.columns).loc[ix.weekday == 0].reindex(ix).ffill().fillna(0).to_numpy()


def phased(score: pd.DataFrame, long=False, gate=None, day=0) -> np.ndarray:
    """weekly와 같되 월요일이 아니라 day일 뒤 요일(0=월, 6=일)의 점수로 갈아탄다. 미래 점수는 쓰지 않는다."""
    def back(x):
        return x.set_axis(x.index - pd.Timedelta(days=day))
    return weekly(back(score), long, None if gate is None else back(gate))


def spread(score: pd.DataFrame, long=False, gate=None) -> np.ndarray:
    """주간 매매법 비중: 요일별(PHASES) 비중의 평균 → 매일 7분의 1씩 갈아타는 것과 같다."""
    return np.mean([phased(score, long, gate, d) for d in PHASES], axis=0)


def signed(data, c) -> dict:
    class Local:
        def bars(self, *a):
            return data

        def fund(self, *a):
            return {}
    out = {}
    with patch.object(S, "ew", lambda d, sig: sig), patch.object(S, "run_weights", lambda d, w, *a, **k: w):
        for k in SIGNED:
            fn = next(v.fn for v in S.SPECS if v.key == k)
            out[k] = pd.DataFrame(fn(Local(), **M.PARTS[k])).reindex_like(c).fillna(0).to_numpy()
    return out


def model(c, f, valid, sig, up, r, ret, costs):
    """한 모드(valid = 날짜별 고를 수 있는 코인)의 목표 비중(그날 마감에 정해 다음 날 들 것, 자르기 전)."""
    idx = c.index
    mask = valid.to_numpy()
    cnt = mask.sum(1)
    W = {k: arr * mask / np.maximum(cnt[:, None], 1) for k, arr in sig.items()}
    scores = {"xs_mom": c.pct_change(14, fill_method=None), "xs_mom_long": c.pct_change(30, fill_method=None),
              "fd_xs": -f.rolling(3).mean(), "low": -r.rolling(20).std()}
    for k, x in scores.items():
        W[k] = spread(x.where(valid), k == "xs_mom_long", up if k == "xs_mom_long" else None) * mask

    def calc(w):
        held = np.roll(w, 1, axis=0)
        held[0] = 0
        turn = np.abs(np.diff(held, axis=0, prepend=0))
        return (held * ret - turn * costs).sum(1)
    R = pd.DataFrame({k: calc(w) for k, w in W.items()}, index=idx)

    def mv(cols):
        return M._mix_mv(R, {k: pd.DataFrame(index=idx) for k in cols}, list(cols), **M.MV)[2]
    wt, wc = mv(M.TREND), mv(M.CALM)
    a = pd.concat([wt.mul(up, axis=0), wc.mul(~up, axis=0)], axis=1)
    a["low"] = 0.0
    x = c.pct_change(20, fill_method=None).where(valid)
    gate = ~up & (((x > 0).sum(axis=1) / x.count(axis=1)) >= .3)
    keys = ["sw_pullback", "sw_ndown"]
    a.loc[gate, keys] = a.loc[gate, keys].div(a.loc[gate, keys].sum(axis=1), axis=0) * .5
    a.loc[gate, "low"] = .2
    a.loc[gate, "fd_xs"] = .3
    blend = (R * a.shift()).sum(axis=1)
    w = sum(W[k] * a[k].to_numpy()[:, None] for k in W)
    t = M._finish(blend, pd.DataFrame(w, index=idx, columns=c.columns))["target"]
    # 화면 태그용: 마지막 날 매매법별 코인 기여(목표 계산과 같은 값)
    contrib = {k: pd.Series(W[k][-1] * float(a[k].iloc[-1]), index=c.columns) for k in W if k in a.columns}
    return t, a, contrib


def plan(ctx, end=None, guard=False, asof=None, listed=None) -> dict:
    """날짜별 최종 목표(TOP15/ALL 골라 ±0.30 자름), 모드, 지난 하루 수익(비용·펀딩 뺀 뒤).
    guard=True(실전): 자료가 어제(UTC)까지 다 왔는지 확인하고 아니면 InputError. asof=기준 시각(시험용), listed=상장 코인(시험용)."""
    data, c, v, q, f = panel(ctx, end)
    if guard:
        from .lab.hl_ctx import ALIAS
        fh = pd.DataFrame({ALIAS.get(k, k): s.resample("D").count() for k, s in ctx.fund("broad").items() if len(s)})
        check_inputs(c, f, v=v, fh=fh, asof=asof, listed=listed)
    r = c.pct_change(fill_method=None).fillna(0)
    ret = (r - f.fillna(0)).to_numpy()
    costs = np.array([E.side_cost(k) for k in c.columns])
    up = c.BTC > c.BTC.rolling(100).mean()
    eligible = (v.gt(0).cumsum() >= 200) & (v > 0) & c.notna() & f.notna()
    q30 = q.rolling(30, min_periods=25).mean().where(eligible)
    rank = q30.rank(axis=1, ascending=False, method="first")
    top = (rank <= TOP_N).loc[c.index.weekday == 0].reindex(c.index).ffill().eq(True) & eligible
    sig = signed(data, c)
    t_all, mix_all, why_all = model(c, f, eligible, sig, up, r, ret, costs)
    t_top, mix_top, why_top = model(c, f, top, sig, up, r, ret, costs)
    mode_top = up.loc[c.index.weekday == 0].reindex(c.index).ffill().eq(True)
    target = t_top.where(mode_top, t_all, axis=0).clip(-CAP, CAP)
    held = target.shift(1).fillna(0.0)
    carried = (held * (1 + r)).shift(1).fillna(0.0)
    net = (held * (r - f.fillna(0))).sum(axis=1) - ((held - carried).abs() * costs).sum(axis=1)
    mix = (mix_top if bool(mode_top.iloc[-1]) else mix_all).iloc[-1]
    names = list(c.columns[(rank <= TOP_N).loc[c.index.weekday == 0].iloc[-1].fillna(False).to_numpy()]) if (c.index.weekday == 0).any() else []
    return {"ret": net, "target": target, "mode_top": mode_top, "up": up, "eligible": eligible,
            "mix": {k: round(float(x), 3) for k, x in mix.items()}, "week_names": names,
            "state": state(c, up, mode_top, top, eligible, mix, q30),
            "why": M.why(why_top if bool(mode_top.iloc[-1]) else why_all, target.iloc[-1])}


def state(c, up, mode_top, top, eligible, mix, q30) -> dict:
    """화면용 오늘 상태(마지막 일봉 마감 기준, 주문 계산과 같은 값): 종목군 모드, 20일 상승 비율, 저변동성 롱숏, 대상 종목."""
    top_now = bool(mode_top.iloc[-1])
    valid = (top if top_now else eligible).iloc[-1]
    x = c.pct_change(20, fill_method=None).iloc[-1].where(valid)
    n = int(x.count())
    ratio = float((x > 0).sum() / n) if n else None
    up_now = bool(up.iloc[-1])
    gate = (not up_now) and ratio is not None and ratio >= .3
    mondays = c.index[c.index.weekday == 0]
    names = list(valid[valid].index)
    if top_now:                                   # 거래대금 순서로
        names.sort(key=lambda k: -(q30.loc[mondays[-1], k] if len(mondays) and pd.notna(q30.loc[mondays[-1], k]) else 0))
    else:
        names.sort()
    return {"day": f"{c.index[-1]:%Y-%m-%d}", "mode": f"TOP{TOP_N}" if top_now else "ALL",
            "mode_day": f"{mondays[-1]:%Y-%m-%d}" if len(mondays) else None,
            "mode_btc_up": bool(up.loc[mondays[-1]]) if len(mondays) else None,
            "btc_up": up_now, "up20": None if ratio is None else round(ratio, 3), "up20_n": n, "up20_th": .3,
            "group": 0 if up_now else (2 if gate else 1), "low_on": gate, "low_w": round(float(mix.get("low", 0.0)), 3),
            "names": names, "cap": CAP}


FUND_HOURS = 20   # 하루 24번 중 이만큼은 펀딩 기록이 있어야 '그날 펀딩 있음'으로 본다


def _listed() -> set[str]:
    """하이퍼리퀴드에 지금 상장된(상장 폐지 아닌) 코인 이름(공개 정보 조회)."""
    from . import hl
    return {a["name"] for a in hl._post({"type": "meta"})["universe"] if not a.get("isDelisted")}


def check_inputs(c, f, v=None, fh=None, asof=None, listed=None) -> None:
    """수집 장애로 보이면 InputError(그날은 주문하지 않음).
    - 자료 마지막 날이 '어제(UTC, asof 기준)'가 아니면(갱신 실패로 옛 자료만 있음) 멈춘다.
    - BTC는 어제 종가·거래량이 있어야 한다.
    - 최근 7일 중 종가·펀딩이 있던 코인(=후보·보유 코인)은 어제 종가·거래량(>0)·펀딩(하루 FUND_HOURS시간 이상)이 있어야 한다.
      7일 넘게 빠진 코인도 예전에 자료가 있었으면 어제 종가·펀딩이 있어야 한다. 빠진 코인이 아직 상장돼 있으면 장애로 보고 멈추고, 상장 폐지면 정상 탈락(목표 0)으로 본다."""
    t = pd.Timestamp(asof) if asof is not None else pd.Timestamp.now(tz="UTC")
    t = t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")
    expect = t.floor("D") - pd.Timedelta(days=1)
    if len(c) < 2:
        raise InputError("일봉 자료가 없습니다(수집 장애로 보고 오늘은 주문하지 않음)")
    last = c.index[-1]
    if last != expect:
        raise InputError(f"자료 마지막 날이 {last:%Y-%m-%d}입니다(어제 {expect:%Y-%m-%d}가 아님) — 갱신 실패로 보고 오늘은 주문하지 않음")
    vol = v.iloc[-1] if v is not None else pd.Series(1.0, index=c.columns)
    if pd.isna(c["BTC"].iloc[-1]) or not vol.get("BTC", 0) > 0:
        raise InputError("BTC 어제 일봉(종가·거래량)이 없습니다(수집 장애로 보고 오늘은 주문하지 않음)")
    # 후보·보유 코인 = 최근 7일 중 하루라도 종가·펀딩이 있던 코인(이틀 연속 빠져도 놓치지 않게)
    f = f.reindex(index=c.index, columns=c.columns)
    had = (c.iloc[-8:-1].notna() & f.iloc[-8:-1].notna()).any()
    hours = fh.reindex(index=c.index, columns=c.columns).iloc[-1].fillna(0) if fh is not None else pd.Series(24, index=c.columns)
    ok = c.iloc[-1].notna() & (vol.reindex(c.columns).fillna(0) > 0) & f.iloc[-1].notna() & (hours >= FUND_HOURS)
    # 오래 빠졌다가 돌아온 코인도 포함: 예전에 종가·펀딩이 있던 코인은 모두 어제 종가·거래량>0·펀딩 시간 수까지 같은 기준으로 본다
    ever = had | (c.iloc[:-1].notna() & f.iloc[:-1].notna()).any()
    # 펀딩 기록이 통째로 빠진 코인도 놓치지 않게: 그저께까지 7일 안에 실제로 거래된(가격·거래량>0) 코인은 펀딩도 있어야 한다
    # (어제 처음 거래된 신규 상장, 거래량 0인 상장 폐지 기간의 빈 일봉은 제외. 상장 폐지는 아래에서 정상 탈락)
    traded = c.iloc[-8:-1].notna() & (v.reindex(index=c.index, columns=c.columns).iloc[-8:-1].fillna(0) > 0) if v is not None \
        else c.iloc[-8:-1].notna()
    ever = ever | traded.any()
    lost = [k for k in c.columns if ever[k] and not ok[k]]
    if not lost:
        return
    live_names = set(listed) if listed is not None else _listed()
    bad = [k for k in lost if k in live_names]
    if bad:
        raise InputError(f"어제 가격·거래량·펀딩이 빠진 상장 코인 {len(bad)}개({', '.join(bad[:6])}) — 수집 장애로 보고 오늘은 주문하지 않음")
