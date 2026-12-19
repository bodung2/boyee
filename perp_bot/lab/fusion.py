"""수학 모델 × 지금 전략 '융합' 검증: 서로 보완해서 더 나아지는 방법이 있는지.

    python -m perp_bot.lab.fusion

재료: 전략1~3을 이루는 매매법 8개(multi.PARTS)의 날짜별 코인 비중, 그리고 models.py의 수학 모델 점수.
시험대 두 개 — 바이낸스 40개 코인(2020~2026), 하이퍼리퀴드 32개 코인(2023~2026). 모든 변형을 같은 계산기로 다시 계산한다
(그날 종가에 정한 비중을 다음 날 들고, 코인별 수수료·미끄러짐, 펀딩 포함, 마지막에 연 흔들림 30%로 맞춤 — 실제 운용과 같다).

융합 방법(4갈래):
1) 거르개   — 매매법이 고른 코인 중 수학 모델이 반대로 보는 것을 뺀다(능형 회귀 점수, PCA s점수).
2) 몫 나누기 — 코인별 몫을 GARCH 예측 흔들림에 반비례(위험 같게).
3) 장세 판단 — 전략1의 'BTC 100일 평균'을 HMM·칼만 기울기·다른 평균 길이로 바꾸거나 같이 쓴다.
4) 섞는 법  — 매매법·전략을 섞는 비율(같은 위험 / 같은 금액 / 최근 성적 따라 / 최소 분산), 전체 흔들림 예측(90일 / 지수 가중),
              통계적 차익(PCA) 덧붙이기, 전략1~3 같이 쓰기.

판정: 기준(지금 전략1)과 '날마다 수익 차이'의 t값, 그리고 기간별(바이낸스 2021~22·2023~24·2025~26, 하이퍼리퀴드 2024·2025~26)
샤프 차이. 많이 시험하면 우연히 좋은 것이 나오므로, 처음 보는 기간을 포함한 모든 기간에서 같은 쪽으로 나아야 믿는다.
"""
from __future__ import annotations

import math
import sys

import numpy as np
import pandas as pd

from .. import multi
from . import contra as C
from . import models as MD
from .engine import side_cost

WINDOWS = {"BN": [("2021-01-01", "2023-01-01"), ("2023-01-01", "2025-01-01"), ("2025-01-01", None)],
           "HL": [("2024-01-01", "2025-01-01"), ("2025-01-01", None)]}


# ---------------------------------------------------------------- 자료·계산기
def panel(bars: dict, fund: dict) -> dict:
    close = pd.DataFrame({c: df["close"] for c, df in bars.items()}).sort_index()
    vol = pd.DataFrame({c: (df["quote_volume"] if "quote_volume" in df else df["close"] * df["volume"]) for c, df in bars.items()})
    f = pd.DataFrame({c: s.resample("D").sum(min_count=1) for c, s in fund.items()}).reindex(close.index)
    P = {"close": close, "fund": f.reindex(columns=close.columns).fillna(0.0), "ntl1": vol.reindex_like(close)}
    P["ntl30"] = P["ntl1"].rolling(30, min_periods=5).mean()
    P["age"] = close.notna().cumsum().where(close.notna())
    return P


def run(P: dict, W: pd.DataFrame) -> pd.Series:
    """하루 순수익(배율 그대로). 비용 = 바뀐 비중 × 코인별 (수수료 + 미끄러짐), 롱은 양수 펀딩을 낸다."""
    close = P["close"]
    W = W.reindex(index=close.index, columns=close.columns).fillna(0.0).where(close.notna(), 0.0)
    held = W.shift(1).fillna(0.0)
    ret = close.pct_change(fill_method=None).fillna(0.0)
    sc = pd.Series({c: side_cost(c) for c in close.columns})
    cost = (W - W.shift(1).fillna(0.0)).abs().shift(1).fillna(0.0).mul(sc, axis=1)
    return (held * ret - held * P["fund"] - cost).sum(axis=1)


def sharpe(r: pd.Series) -> float:
    r = r.dropna()
    return float(r.mean() / r.std() * math.sqrt(365)) if len(r) > 30 and r.std() > 0 else float("nan")


def mdd(r: pd.Series) -> float:
    eq = (1 + r.fillna(0)).cumprod()
    return float((eq / eq.cummax() - 1).min())


# ---------------------------------------------------------------- 전략 만들기(multi와 같은 규칙, 재료를 바꿀 수 있게)
def _mix(R, W, cols, how="erc", look=90, mv_look=180, shrink=0.5, cap=1.0, every=7, info=None):
    """매매법 cols를 섞는 몫(t의 몫은 t까지 아는 값). erc = 같은 위험(지금), ew = 같은 금액, mom = 최근 look일 샤프가
    플러스인 것만 그 크기만큼, minvar = 줄인 공분산으로 최소 분산(음수 몫 없음)."""
    Rc = R[cols]
    if how == "ew":
        ww = pd.DataFrame(1.0 / len(cols), index=R.index, columns=cols)
    elif how == "mom":
        sh = (Rc.rolling(look, min_periods=look // 2).mean() / Rc.rolling(look, min_periods=look // 2).std()).clip(lower=0)
        iv = 1 / Rc.rolling(90, min_periods=60).std()
        raw = sh * iv
        ww = raw.div(raw.sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)
    elif how == "minvar":
        rows = {}
        arr = Rc.to_numpy()
        for i, t in enumerate(R.index):
            if i < 60 or i % every:
                continue
            X = arr[max(0, i - mv_look):i + 1]
            X = X[np.isfinite(X).all(axis=1)]
            if len(X) < 60:
                continue
            S = np.cov(X.T)
            S = (1 - shrink) * S + shrink * np.diag(np.diag(S))   # 줄이기(대각 쪽으로)
            w = multi._minvar_w(S, cap)
            rows[t] = w
        ww = pd.DataFrame(rows, index=cols).T.reindex(R.index).ffill().fillna(1.0 / len(cols))
    elif how == "rp":                                     # 상관까지 본 '위험 기여 같게'
        rows = {}
        arr = Rc.to_numpy()
        for i, t in enumerate(R.index):
            if i < 60 or i % every:
                continue
            X = arr[max(0, i - mv_look):i + 1]
            X = X[np.isfinite(X).all(axis=1)]
            if len(X) < 60:
                continue
            S = np.cov(X.T)
            S = (1 - shrink) * S + shrink * np.diag(np.diag(S))
            rows[t] = _rp_w(S)
        ww = pd.DataFrame(rows, index=cols).T.reindex(R.index).ffill().fillna(1.0 / len(cols))
    else:
        iv = multi._inv_vol(Rc)
        ww = iv.div(iv.sum(axis=1), axis=0).fillna(0.0)
    if info is not None:
        info["w"] = ww
    ret = (Rc * ww.shift(1)).sum(axis=1)
    pos = sum(W[c].mul(ww[c], axis=0) for c in cols)
    return ret, pos


def _rp_w(S: np.ndarray, iters: int = 200) -> np.ndarray:
    """위험 기여(w_i × (Sw)_i)가 모두 같은 몫(고정점 반복)."""
    n = len(S)
    w = 1 / np.sqrt(np.clip(np.diag(S), 1e-12, None))
    w /= w.sum()
    for _ in range(iters):
        m = S @ w
        w_new = 1 / np.clip(m, 1e-12, None)
        w_new /= w_new.sum()
        w = 0.5 * w + 0.5 * w_new
    return w / w.sum()


def _finish(ret, pos, vol="roll90"):
    """연 흔들림 30%로 맞추기(3배까지, 코인 하나 1배). vol: roll90(지금) / ewm94 / ewm97 = 지수 가중 흔들림 예측."""
    if vol == "roll90":
        v = ret.rolling(90, min_periods=60).std() * math.sqrt(365)
    else:
        lam = {"ewm94": 0.94, "ewm97": 0.97}[vol]
        v = np.sqrt((ret ** 2).ewm(alpha=1 - lam, min_periods=60).mean()) * math.sqrt(365)
    k = (multi.TARGET_VOL / v).clip(upper=multi.MAX_GROSS).fillna(0.0)
    target = pos.mul(k, axis=0).clip(lower=-multi.MAX_COIN, upper=multi.MAX_COIN)
    over = (target.abs().sum(axis=1) / multi.MAX_GROSS).clip(lower=1.0)
    return target.div(over, axis=0)


def regime(P, R, W, bull: pd.Series, how="erc", vol="roll90", info=None, **kw) -> pd.DataFrame:
    it, ic_ = ({}, {}) if info is not None else (None, None)
    rt, pt = _mix(R, W, list(multi.TREND), how, info=it, **kw)
    rc, pc = _mix(R, W, list(multi.CALM), how, info=ic_, **kw)
    if info is not None:
        info["trend"], info["calm"] = it.get("w"), ic_.get("w")
    up = bull.reindex(R.index).fillna(False).astype(bool)
    ret = pd.Series(np.where(up.shift(1, fill_value=False), rt, rc), index=R.index)
    pos = pt.where(up, pc, axis=0)
    return _finish(ret, pos, vol)


def parity(P, R, W, how="erc", vol="roll90", **kw):
    return _finish(*_mix(R, W, list(multi.PARTS), how, **kw), vol)


def mom_long(P, R, W, vol="roll90"):
    return _finish(R["xs_mom_long"], W["xs_mom_long"], vol)


# ---------------------------------------------------------------- 융합 재료
def gate_ma(P, n=100) -> pd.Series:
    b = P["close"]["BTC"]
    return b > b.rolling(n).mean()


def gate_hmm(P, thr=0.5) -> pd.Series:
    W = MD.hmm(P, hi=thr, lo=thr)
    return W.sum(axis=1) > 0


def gate_kalman(P) -> pd.Series:
    sc = MD.kalman(P, qs=1e-3).attrs["score"]
    return sc["BTC"] > 0


def filt(W: pd.DataFrame, score: pd.DataFrame, cut=0.3, tilt=None) -> pd.DataFrame:
    """롱 중 점수가 그날 아래 cut, 숏 중 위 cut인 코인을 뺀다(tilt면 빼는 대신 몫 × (1 ± tilt·순위)). 원래 총 비중으로 다시 맞춤."""
    rk = score.reindex_like(W).rank(axis=1, pct=True)
    if tilt is not None:
        m = (1 + tilt * (rk - 0.5) * 2 * np.sign(W)).clip(lower=0).fillna(1.0)
        out = W * m
    else:
        bad = ((W > 0) & (rk < cut)) | ((W < 0) & (rk > 1 - cut))
        out = W.where(~bad, 0.0)
    g0, g1 = W.abs().sum(axis=1), out.abs().sum(axis=1)
    return out.mul((g0 / g1.replace(0, np.nan)).fillna(0.0).clip(upper=3.0), axis=0)


def size_by(W: pd.DataFrame, sigma: pd.DataFrame) -> pd.DataFrame:
    """코인별 몫 ∝ 1/예측 흔들림(같은 총 비중)."""
    s = sigma.reindex_like(W)
    out = W / s
    g0, g1 = W.abs().sum(axis=1), out.abs().sum(axis=1)
    return out.mul((g0 / g1.replace(0, np.nan)).fillna(0.0), axis=0).fillna(0.0)


def parts_returns(P, W) -> pd.DataFrame:
    return pd.DataFrame({k: run(P, w) for k, w in W.items()}).fillna(0.0)


# ---------------------------------------------------------------- 실험
def experiments(P, W) -> dict[str, pd.Series]:
    """이름 → 하루 순수익(연 흔들림 30% 맞춘 뒤)."""
    R = parts_returns(P, W)
    ma100 = gate_ma(P, 100)
    out = {}

    def add(name, target):
        out[name] = run(P, target)

    add("기준: 전략1(BTC 100일 평균, 같은 위험)", regime(P, R, W, ma100))
    # 1) 거르개
    rs = MD.ridge(P, h=7, lam=10, net=True).attrs["score"]
    ps = MD.pca(P, k=1).attrs["score"]
    for nm, sc, cut, tilt in (("능형 회귀로 30% 거르기", rs, 0.3, None), ("능형 회귀로 50% 거르기", rs, 0.5, None),
                              ("능형 회귀 기울이기(±50%)", rs, None, 0.5), ("PCA s점수로 30% 거르기", ps, 0.3, None)):
        Wf = {k: filt(w, sc, cut or 0.3, tilt) for k, w in W.items()}
        add("거르개: " + nm, regime(P, parts_returns(P, Wf), Wf, ma100))
    Wc = {k: (filt(w, ps, 0.3) if k in multi.CALM else w) for k, w in W.items()}
    add("거르개: PCA는 되돌림 매매법(눌림목·펀딩)에만", regime(P, parts_returns(P, Wc), Wc, ma100))
    # 2) 몫 나누기
    sig = MD.garch(P).attrs["sigma"]
    Wg = {k: size_by(w, sig) for k, w in W.items()}
    add("몫: 코인별 GARCH 예측 흔들림에 반비례", regime(P, parts_returns(P, Wg), Wg, ma100))
    sig30 = MD._vol(P, 30)
    Ws = {k: size_by(w, sig30) for k, w in W.items()}
    add("몫: 코인별 30일 흔들림에 반비례", regime(P, parts_returns(P, Ws), Ws, ma100))
    # 3) 장세 판단
    for nm, g in (("BTC 50일 평균", gate_ma(P, 50)), ("BTC 200일 평균", gate_ma(P, 200)), ("HMM 좋은 장 확률 > 0.5", gate_hmm(P)),
                  ("칼만 BTC 기울기 > 0", gate_kalman(P)), ("100일 평균 + HMM 둘 다", ma100 & gate_hmm(P)),
                  ("100일 평균 + 칼만 둘 다", ma100 & gate_kalman(P))):
        add("장세: " + nm, regime(P, R, W, g))
    # 4) 섞는 법
    for nm, how in (("같은 금액", "ew"), ("최근 90일 성적 따라", "mom"), ("최소 분산", "minvar")):
        add("섞기: 매매법 " + nm, regime(P, R, W, ma100, how))
    for nm, v in (("지수 가중 흔들림(λ 0.94)", "ewm94"), ("지수 가중 흔들림(λ 0.97)", "ewm97")):
        add("섞기: 전체 크기 " + nm, regime(P, R, W, ma100, vol=v))
    base_t = regime(P, R, W, ma100)
    pca_t = _finish(run(P, MD.pca(P, k=1)), MD.pca(P, k=1))
    add("섞기: 전략1 + PCA 통계적 차익(같은 위험)", _blend(P, [base_t, pca_t]))
    add("섞기: 전략1 + 능형 회귀 순위 매매(같은 위험)",
        _blend(P, [base_t, _finish(run(P, MD.ridge(P, h=7, net=True)), MD.ridge(P, h=7, net=True))]))
    add("섞기: 전략1 + 전략2 + 전략3(같은 위험)", _blend(P, [base_t, mom_long(P, R, W), parity(P, R, W)]))
    add("섞기: 전략1 + 전략2(같은 위험)", _blend(P, [base_t, mom_long(P, R, W)]))
    add("참고: 전략2 상승장 강한 코인만 롱", mom_long(P, R, W))
    add("참고: 전략3 8개 같은 위험", parity(P, R, W))
    return out


def _blend(P, targets: list[pd.DataFrame]) -> pd.DataFrame:
    """여러 전략(각각 연 30%로 맞춘 목표)을 같은 위험으로 섞고 다시 연 30%로."""
    rets = pd.DataFrame({i: run(P, t) for i, t in enumerate(targets)})
    iv = multi._inv_vol(rets)
    ww = iv.div(iv.sum(axis=1), axis=0).fillna(1.0 / len(targets))
    pos = sum(t.reindex_like(targets[0]).fillna(0.0).mul(ww[i], axis=0) for i, t in enumerate(targets))
    ret = (rets * ww.shift(1)).sum(axis=1)
    return _finish(ret, pos)


def table(name: str, res: dict[str, pd.Series], start: str) -> list[dict]:
    base = list(res.values())[0]
    rows = []
    for k, r in res.items():
        r = r[r.index >= pd.Timestamp(start, tz="UTC")]
        b = base.reindex(r.index)
        d = (r - b).dropna()
        row = {"name": k, "all": round(sharpe(r), 2), "mdd": round(mdd(r), 2),
               "diff_t": round(float(d.mean() / d.std() * math.sqrt(len(d))), 2) if d.std() > 0 else 0.0,
               "corr": round(float(r.corr(b)), 2)}
        for a, z in WINDOWS[name]:
            rr = r[(r.index >= pd.Timestamp(a, tz="UTC")) & ((r.index < pd.Timestamp(z, tz="UTC")) if z else True)]
            row[a[:4] + ("~" if z is None else "")] = round(sharpe(rr), 2)
        rows.append(row)
    return rows


def load(refresh=False) -> dict:
    from . import strategies as S
    from .hl_ctx import HLCtx
    out = {}
    for nm, ctx in (("BN", S.Ctx(refresh=refresh)), ("HL", HLCtx(refresh=refresh))):
        _, W = multi.parts(ctx)
        u = sorted(set().union(*[set(w.columns) for w in W.values()]))
        out[nm] = (panel(ctx.bars("1d", u), ctx.fund(u)), W)
    return out


def main(argv=None) -> None:
    for nm, (P, W) in load().items():
        print(f"\n===== {nm} =====")
        for r in table(nm, experiments(P, W), "2021-01-01" if nm == "BN" else "2024-01-01"):
            print(r)


if __name__ == "__main__":
    main()
