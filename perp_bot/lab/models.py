"""수학 모델로 코인 가격 변동을 '예측'해 보고, 예측이 실제로 맞는지와 매매로 돈이 되는지를 따로 검증한다.

    python -m perp_bot.lab.models              # 전부
    python -m perp_bot.lab.models ridge kalman

모델(numpy·pandas만 씀):
- ar      자기회귀: 지난 1~5일 수익(흔들림으로 나눔)으로 내일 수익을 맞히는 선형식. 모든 코인을 한 식으로(풀링), 30일마다 다시 맞춤.
- ridge   능형 회귀 예측: 모멘텀 6개·흔들림·펀딩·거래량·평균 거리 등 12개 특징으로 다음 h일 '다른 코인보다 나은 정도'를 예측.
- kalman  칼만 필터: 로그 가격 = 수준 + 기울기(+ 잡음)로 보고 기울기를 매일 추정. 기울기의 t값만큼 롱·숏.
- pca     PCA 잔차 평균회귀(통계적 차익): 시장 공통 움직임(주성분)을 뺀 코인별 '나머지'가 OU 과정처럼 되돌아온다고 보고,
          s점수(평균에서 몇 표준편차)가 크면 반대로 건다. 시장 중립.
- hmm     숨은 마르코프 모형: 시장 수익이 '좋은 장'·'나쁜 장' 두 상태를 오간다고 보고(EM으로 맞춤), 오늘 좋은 장일 확률로 시장 롱·숏.
- garch   GARCH(1,1) 변동성 예측: 방향은 20일 추세 그대로, 코인별 몫을 예측 흔들림에 반비례(위험 같게).
- fourier 푸리에 주기: 128일 로그 가격에서 추세를 빼고 가장 센 주기 k개로 다음 h일을 이어 그림.
- entropy 순열 엔트로피: 오르내림 순서가 덜 무작위(엔트로피 낮음)인 코인만 20일 추세를 따라감.
- leadlag 선행·후행: BTC가 오늘 움직이면 내일 따라 움직이는 코인(코인별 선행 계수)을 미리 산다.

'맞히는 힘(IC)': 그날 예측 점수와 다음 날(또는 h일) 실제 수익의 순위 상관을 날마다 구해 평균. 0.02만 넘어도
코인 수십 개에서 매일 쓰면 의미가 있지만, 비용(바꾼 비중 × 수수료·미끄러짐)을 넘어야 돈이 된다.
비교 기준 mom20(20일 방향 따라가기)과의 수익 상관도 본다 — 높으면 새 모델이 아니라 추세를 다르게 쓴 것일 뿐이다.

시험대·규칙은 patterns.py와 같다(하이퍼리퀴드 200개: 2023~2024로 고르고 2025~2026 처음 보는 시험,
바이낸스 40개: 2020~2022 또 하나의 시험). 모든 모델은 그날 종가까지 아는 값만 쓴다(test_lab_models에서 확인).
"""
from __future__ import annotations

import math
import sys

import numpy as np
import pandas as pd

from . import contra as C
from . import patterns as PT


# ---------------------------------------------------------------- 공통
def _r(P) -> pd.DataFrame:
    return P["close"].pct_change(fill_method=None)


def _vol(P, n=30) -> pd.DataFrame:
    return _r(P).rolling(n, min_periods=n // 2).std()


def _xz(df: pd.DataFrame, ok: pd.DataFrame, clip: float = 3.0) -> pd.DataFrame:
    """날마다 거래 가능한 코인끼리 표준화(시장 전체 움직임을 뺀다)."""
    x = df.where(ok)
    z = x.sub(x.mean(axis=1), axis=0).div(x.std(axis=1).replace(0, np.nan), axis=0)
    return z.clip(-clip, clip)


def score_w(score: pd.DataFrame, ok: pd.DataFrame, mode: str = "xs", step: int = 1, smooth: int = 1,
            min_n: int = 10) -> pd.DataFrame:
    """예측 점수 → 비중. xs: 코인끼리 평균을 뺀 점수에 비례(롱·숏 각 절반쯤, 합 |w| = 1).
    ts: 점수 부호대로 같은 몫(코인 min_n개 미만이면 몫을 줄임). step일마다만 바꾸고 그 사이는 유지."""
    s = score.where(ok)
    if smooth > 1:
        s = s.ewm(span=smooth, min_periods=1).mean().where(ok)
    if mode == "xs":
        z = s.sub(s.mean(axis=1), axis=0)
        cnt = z.notna().sum(axis=1)
        W = z.div(z.abs().sum(axis=1).replace(0, np.nan), axis=0).where(cnt >= min_n, 0.0)
    else:
        sg = np.sign(s).fillna(0.0)
        W = sg.div((sg != 0).sum(axis=1).clip(lower=min_n), axis=0)
    W = W.fillna(0.0)
    if step > 1:
        keep = np.arange(len(W)) % step == 0
        W = W.where(pd.Series(keep, index=W.index), np.nan).ffill().fillna(0.0)
        W = W.where(ok, 0.0)
    W.attrs["score"] = score
    return W


def _fit_days(idx: pd.Index, refit: int) -> list[int]:
    """다시 맞출 날의 위치(자료 맨 앞부터 refit일 간격 — 자료를 뒤에서 잘라도 같은 날)."""
    return list(range(0, len(idx), refit))


# ---------------------------------------------------------------- 1) 자기회귀(풀링)
def ar(P, lags=5, fit=365, refit=30, mode="ts", step=1):
    r = _r(P)
    v = _vol(P).replace(0, np.nan)
    ok = C.ok_mask(P)
    X = [(r.shift(k) / v).clip(-5, 5) for k in range(lags)]          # x_k(t) = r(t−k)/흔들림(t)
    y = (r.shift(-1) / v).clip(-5, 5)                                  # 내일 수익(맞힐 것)
    idx = r.index
    F = pd.DataFrame(np.nan, index=idx, columns=r.columns)
    Xa = np.stack([x.to_numpy() for x in X], axis=-1)                  # (T, N, lags)
    ya, oka = y.to_numpy(), ok.to_numpy()
    beta = None
    for i in range(len(idx)):
        if i % refit == 0 and i >= 120:
            a = max(0, i - fit)
            xs, ys = Xa[a:i - 1].reshape(-1, lags), ya[a:i - 1].reshape(-1)   # i−1까지(내일 수익이 이미 알려진 날)
            m = oka[a:i - 1].reshape(-1) & np.isfinite(ys) & np.isfinite(xs).all(axis=1)
            if m.sum() > 500:
                A = np.c_[np.ones(m.sum()), xs[m]]
                beta = np.linalg.lstsq(A, ys[m], rcond=None)[0]
        if beta is not None:
            F.iloc[i] = beta[0] + Xa[i] @ beta[1:]
    return score_w(F, ok, mode, step)


# ---------------------------------------------------------------- 2) 능형 회귀 예측
FEATS = ("m1", "m3", "m7", "m14", "m30", "m90", "lvol", "vratio", "f3", "f30", "volu", "ma50", "maxr")


def features(P) -> dict[str, pd.DataFrame]:
    c, r, ok = P["close"], _r(P), C.ok_mask(P)
    v = _vol(P).replace(0, np.nan)
    f = {f"m{k}": c.pct_change(k, fill_method=None) / (v * math.sqrt(k)) for k in (1, 3, 7, 14, 30, 90)}
    f["lvol"] = np.log(v)
    f["vratio"] = r.rolling(7, min_periods=5).std() / r.rolling(60, min_periods=30).std()
    f["f3"] = P["fund"].rolling(3, min_periods=1).mean()
    f["f30"] = P["fund"].rolling(30, min_periods=10).mean()
    f["volu"] = np.log(P["ntl1"].rolling(7, min_periods=3).mean() / P["ntl1"].rolling(30, min_periods=10).mean())
    f["ma50"] = (c / c.rolling(50, min_periods=30).mean() - 1) / v
    f["maxr"] = r.rolling(30, min_periods=15).max() / v
    return {k: _xz(f[k].replace([np.inf, -np.inf], np.nan), ok).fillna(0.0) for k in FEATS}


def ridge(P, h=7, lam=10.0, fit=730, refit=30, step=7, net=False, top=None, riskw=False, coefs: list | None = None):
    """특징 13개(코인끼리 표준화) → 다음 h일 '코인끼리 표준화한 수익'. 30일마다 지난 fit일로 다시 맞춘다.
    net=True면 맞힐 값 = 가격 수익 − 그동안 펀딩(롱이 내는 돈) — 펀딩을 많이 내는 쪽을 피하게.
    top=0.2면 점수 위 20% 롱·아래 20% 숏(같은 몫), 없으면 점수에 비례."""
    ok = C.ok_mask(P)
    fe = features(P)
    fwd = P["close"].shift(-h) / P["close"] - 1
    if net:
        fwd = fwd - P["fund"].fillna(0.0).rolling(h, min_periods=1).sum().shift(-h)
    y = _xz(fwd, ok)
    Xa = np.stack([fe[k].to_numpy() for k in FEATS], axis=-1)
    ya, oka = y.to_numpy(), ok.to_numpy()
    idx = P["close"].index
    F = pd.DataFrame(np.nan, index=idx, columns=P["close"].columns)
    beta = None
    nf = len(FEATS)
    for i in range(len(idx)):
        if i % refit == 0 and i >= 200:
            a, b = max(0, i - fit), i - h                                # b까지: h일 뒤 수익이 이미 알려진 날
            xs, ys = Xa[a:b].reshape(-1, nf), ya[a:b].reshape(-1)
            m = oka[a:b].reshape(-1) & np.isfinite(ys)
            if m.sum() > 1000:
                xm, yv = xs[m], ys[m]
                beta = np.linalg.solve(xm.T @ xm + lam * len(yv) / 1000 * np.eye(nf), xm.T @ yv)
                if coefs is not None:
                    coefs.append((idx[i], dict(zip(FEATS, np.round(beta, 3)))))
        if beta is not None:
            F.iloc[i] = Xa[i] @ beta
    if riskw:                                                         # 몫 ∝ 점수 ÷ 흔들림(폭등하는 코인 숏을 작게)
        W = score_w(F, ok, "xs", step)
        W = W / _vol(P).where(W != 0)
        W = W.div(W.abs().sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)
        W.attrs["score"] = F
        return W
    if top:
        W = C.rank_ls(F, ok, top, weekly=False)
        keep = pd.Series(np.arange(len(W)) % step == 0, index=W.index)
        W = W.where(keep, np.nan).ffill().fillna(0.0).where(ok, 0.0)
        W.attrs["score"] = F
        return W
    return score_w(F, ok, "xs", step)


# ---------------------------------------------------------------- 3) 칼만 필터(수준 + 기울기)
def kalman(P, qs=1e-2, ql=1.0, rv=0.1, cap=2.0):
    """y(t) = 로그 가격 = 수준 + 잡음, 수준(t+1) = 수준 + 기울기, 기울기는 천천히 변함. 잡음 크기는 코인 흔들림(90일 분산)에 비례:
    수준 잡음 ql·v, 기울기 잡음 qs·v, 관측 잡음 rv·v. 점수 = 기울기 ÷ 기울기 불확실성(t값)."""
    y = np.log(P["close"]).to_numpy()
    var = (_r(P).rolling(90, min_periods=30).var()).to_numpy()
    T, N = y.shape
    lvl, slo = np.full(N, np.nan), np.zeros(N)
    p11, p12, p22 = np.zeros(N), np.zeros(N), np.zeros(N)
    out = np.full((T, N), np.nan)
    for t in range(T):
        yt, v = y[t], var[t]
        new = np.isnan(lvl) & np.isfinite(yt) & np.isfinite(v)
        lvl[new], slo[new] = yt[new], 0.0
        p11[new], p12[new], p22[new] = 10 * v[new], 0.0, v[new]
        go = np.isfinite(lvl) & np.isfinite(yt) & np.isfinite(v) & ~new
        if go.any():
            vv = v[go]
            # 예측
            l1 = lvl[go] + slo[go]
            a11 = p11[go] + 2 * p12[go] + p22[go] + ql * vv
            a12 = p12[go] + p22[go]
            a22 = p22[go] + qs * vv
            # 갱신
            s = a11 + rv * vv
            k1, k2 = a11 / s, a12 / s
            e = yt[go] - l1
            lvl[go] = l1 + k1 * e
            slo[go] = slo[go] + k2 * e
            p11[go], p12[go], p22[go] = (1 - k1) * a11, (1 - k1) * a12, a22 - k2 * a12
        with np.errstate(invalid="ignore", divide="ignore"):
            out[t] = slo / np.sqrt(p22)
    sc = pd.DataFrame(out, index=P["close"].index, columns=P["close"].columns)
    sc = sc.where(np.isfinite(sc))
    ok = C.ok_mask(P)
    pos = (sc.clip(-cap, cap) / cap).where(ok).fillna(0.0)
    W = pos.div((pos != 0).sum(axis=1).clip(lower=10), axis=0)
    W.attrs["score"] = sc
    return W


# ---------------------------------------------------------------- 4) PCA 잔차 평균회귀(통계적 차익)
def pca(P, win=60, k=1, entry=1.25, exit_=0.5, top=40, max_hl=30):
    """매일: 거래대금 상위 top개 코인의 지난 win일 수익으로 주성분 k개(시장 공통 움직임)를 구하고, 코인마다 그 몫을 뺀
    나머지를 누적 → AR(1)로 OU 과정을 맞춰 s점수 = (지금 − 평균) ÷ 평형 표준편차. 반감기 max_hl일 넘는(느린) 코인은 뺀다.
    s < −entry 롱, s > entry 숏, |s| < exit_면 정리(아빌라네다·리 2010)."""
    r, ok = _r(P), C.ok_mask(P)
    ra, oka, ntl = r.to_numpy(), ok.to_numpy(), P["ntl30"].to_numpy()
    T, N = ra.shape
    S = np.full((T, N), np.nan)
    pos = np.zeros(N)
    W = np.zeros((T, N))
    for t in range(win, T):
        cand = np.where(oka[t] & np.isfinite(ra[t - win + 1:t + 1]).all(axis=0))[0]
        if len(cand) < 15:
            pos[:] = 0
            continue
        cand = cand[np.argsort(-np.nan_to_num(ntl[t, cand]))][:top]
        R = ra[t - win + 1:t + 1, cand]
        sd = R.std(axis=0)
        sd[sd == 0] = 1.0
        Z = (R - R.mean(axis=0)) / sd
        _, ev = np.linalg.eigh(np.corrcoef(Z.T))
        V = ev[:, ::-1][:, :k] / sd[:, None]                 # 고유 포트폴리오(흔들림으로 나눈 몫)
        Fr = R @ V                                            # 공통 요인 수익 (win, k)
        A = np.c_[np.ones(win), Fr]
        B = np.linalg.lstsq(A, R, rcond=None)[0]
        E = R - A @ B                                         # 코인별 나머지
        X = np.cumsum(E, axis=0)
        x0, x1 = X[:-1], X[1:]
        mx0, mx1 = x0.mean(axis=0), x1.mean(axis=0)
        b = ((x0 - mx0) * (x1 - mx1)).sum(axis=0) / ((x0 - mx0) ** 2).sum(axis=0)
        a = mx1 - b * mx0
        zeta = x1 - (a + b * x0)
        good = (b > 0) & (b < math.exp(-math.log(2) / max_hl))
        with np.errstate(invalid="ignore", divide="ignore"):
            m = a / (1 - b)
            seq = np.sqrt(zeta.var(axis=0) / (1 - b ** 2))
            s = (X[-1] - m) / seq
        s = np.where(good, s, np.nan)
        s = s - np.nanmean(s) if np.isfinite(s).any() else s
        S[t, cand] = s
        st = np.full(N, np.nan)
        st[cand] = s
        new = pos.copy()
        inn = np.zeros(N, bool)
        inn[cand] = True
        new[~inn | ~np.isfinite(st)] = 0
        f = np.isfinite(st) & inn
        new[f & (pos == 0) & (st < -entry)] = 1
        new[f & (pos == 0) & (st > entry)] = -1
        new[f & (pos == 1) & (st > -exit_)] = 0
        new[f & (pos == -1) & (st < exit_)] = 0
        pos = new
        n = max((pos != 0).sum(), 10)
        W[t] = pos / n
    Wd = pd.DataFrame(W, index=r.index, columns=r.columns)
    Wd.attrs["score"] = pd.DataFrame(-S, index=r.index, columns=r.columns)   # s가 낮을수록 오를 것
    return Wd


# ---------------------------------------------------------------- 5) 숨은 마르코프 모형(두 상태)
def _hmm_em(x: np.ndarray, iters: int = 60):
    """가우시안 2상태 HMM을 EM(바움·웰치)으로 맞춘다. 반환: (평균, 분산, 전이행렬, 처음 확률)."""
    mu = np.array([np.quantile(x, 0.25), np.quantile(x, 0.75)])
    var = np.array([x.var(), x.var()])
    A = np.array([[0.95, 0.05], [0.05, 0.95]])
    pi = np.array([0.5, 0.5])
    n = len(x)
    for _ in range(iters):
        B = np.exp(-(x[:, None] - mu) ** 2 / (2 * var)) / np.sqrt(2 * np.pi * var) + 1e-300
        al = np.zeros((n, 2))
        c = np.zeros(n)
        al[0] = pi * B[0]
        c[0] = al[0].sum()
        al[0] /= c[0]
        for t in range(1, n):
            al[t] = (al[t - 1] @ A) * B[t]
            c[t] = al[t].sum()
            al[t] /= c[t]
        be = np.ones((n, 2))
        for t in range(n - 2, -1, -1):
            be[t] = (A @ (B[t + 1] * be[t + 1])) / c[t + 1]
        g = al * be
        g /= g.sum(axis=1, keepdims=True)
        xi = (al[:-1, :, None] * A[None] * (B[1:] * be[1:])[:, None, :]) / c[1:, None, None]
        A = xi.sum(axis=0) / g[:-1].sum(axis=0)[:, None]
        pi = g[0]
        mu = (g * x[:, None]).sum(axis=0) / g.sum(axis=0)
        var = np.maximum((g * (x[:, None] - mu) ** 2).sum(axis=0) / g.sum(axis=0), 1e-8)
    return mu, var, A, pi


def _hmm_filter(x, mu, var, A, pi) -> np.ndarray:
    """그날까지 자료로 본 상태 확률(앞으로만 — 미래 자료 안 씀)."""
    B = np.exp(-(x[:, None] - mu) ** 2 / (2 * var)) / np.sqrt(2 * np.pi * var) + 1e-300
    al = np.zeros((len(x), 2))
    p = pi
    for t in range(len(x)):
        a = (p @ A if t else p) * B[t]
        al[t] = a / a.sum()
        p = al[t]
    return al


def hmm(P, fit=1095, refit=30, hi=0.6, lo=0.4, short=True):
    """시장(같은 몫) 하루 수익에 두 상태 HMM. 평균이 높은 상태 확률 > hi면 시장 롱, < lo면(short) 시장 숏."""
    mkt = PT.market(P)
    x = mkt.to_numpy()
    idx = mkt.index
    prob = np.full(len(x), np.nan)
    par = None
    for i in range(len(x)):
        if i % refit == 0 and i >= 365:
            par = _hmm_em(x[max(0, i - fit):i + 1])
            seg = min(len(x), i + refit)
            st = max(0, i - fit)
            pr = _hmm_filter(x[st:seg], *par)
            good = int(np.argmax(par[0]))
            prob[i:seg] = pr[i - st:, good]
    p = pd.Series(prob, index=idx)
    ok = C.ok_mask(P)
    side = pd.Series(0.0, index=idx).mask(p > hi, 1.0)
    if short:
        side = side.mask(p < lo, -1.0)
    n = ok.sum(axis=1).clip(lower=10)
    W = ok.astype(float).div(n, axis=0).mul(side, axis=0)
    W.attrs["score"] = pd.DataFrame({c: p for c in ok.columns}).where(ok)
    return W


# ---------------------------------------------------------------- 6) GARCH(1,1) 변동성 예측
def _garch_sig(r: np.ndarray, a: float, b: float, lv: np.ndarray) -> np.ndarray:
    """코인마다 내일 분산 예측. 장기 분산 lv(지난 365일)로 ω = lv·(1−a−b)."""
    T, N = r.shape
    h = np.full((T, N), np.nan)
    cur = np.full(N, np.nan)
    for t in range(T):
        rt, w = r[t], lv[t] * (1 - a - b)
        cur = np.where(np.isfinite(cur) & np.isfinite(rt), w + a * rt ** 2 + b * cur, np.where(np.isfinite(rt), lv[t], cur))
        h[t] = cur
    return h


def garch(P, n=20, fit_year=True, cap=3.0):
    """α·β는 해마다 1월 1일에 그 전 자료로 모든 코인 공통으로 고른다(로그우도 최대). 방향 = n일 부호, 몫 ∝ 1/예측 흔들림."""
    r = _r(P)
    ra = r.to_numpy()
    lv = r.rolling(365, min_periods=60).var().to_numpy()
    grid = [(a, b) for a in (0.03, 0.05, 0.08, 0.12, 0.18) for b in (0.75, 0.82, 0.88, 0.92, 0.95) if a + b < 0.995]
    years = sorted(set(r.index.year))
    h = np.full(ra.shape, np.nan)
    hs = {g: _garch_sig(ra, *g, lv) for g in grid}
    for y in years:
        past = r.index.year < y
        cur = r.index.year == y
        if past.sum() < 200:
            best = (0.08, 0.88)
        else:
            def ll(g):
                hh = hs[g][:-1][past[1:]]
                rr = ra[1:][past[1:]]
                m = np.isfinite(hh) & np.isfinite(rr) & (hh > 0)
                return -0.5 * np.sum(np.log(hh[m]) + rr[m] ** 2 / hh[m])
            best = max(grid, key=ll)
        h[cur] = hs[best][cur]
    sig = pd.DataFrame(np.sqrt(h), index=r.index, columns=r.columns)
    ok = C.ok_mask(P)
    d = np.sign(P["close"].pct_change(n, fill_method=None)).where(ok).fillna(0.0)
    iv = (1 / sig).where(ok & (d != 0))
    w = d * iv
    W = w.div(iv.sum(axis=1).replace(0, np.nan), axis=0)
    cnt = (d != 0).sum(axis=1)
    W = W.mul((cnt / cnt.clip(lower=10)), axis=0).fillna(0.0)
    W.attrs["score"] = d * iv / iv.mean(axis=1).values[:, None]
    W.attrs["sigma"] = sig
    return W


# ---------------------------------------------------------------- 7) 푸리에 주기
def fourier(P, win=128, k=3, h=5, step=5):
    lp = np.log(P["close"]).to_numpy()
    T, N = lp.shape
    S = np.full((T, N), np.nan)
    tt = np.arange(win)
    fut = np.arange(win, win + h)
    for t in range(win - 1, T, step):
        Y = lp[t - win + 1:t + 1]
        good = np.isfinite(Y).all(axis=0)
        if good.sum() == 0:
            continue
        Y = Y[:, good]
        A = np.c_[np.ones(win), tt]
        coef = np.linalg.lstsq(A, Y, rcond=None)[0]
        D = Y - A @ coef
        F = np.fft.rfft(D, axis=0)
        amp = np.abs(F)
        amp[0] = 0
        top = np.argsort(-amp, axis=0)[:k]
        pred_last, pred_fut = np.zeros(Y.shape[1]), np.zeros(Y.shape[1])
        for j in range(k):
            fi = top[j]
            Fj = F[fi, np.arange(Y.shape[1])]
            mag, ph = np.abs(Fj) * 2 / win, np.angle(Fj)
            om = 2 * np.pi * fi / win
            pred_last += mag * np.cos(om * (win - 1) + ph)
            pred_fut += mag * np.cos(om * fut[-1] + ph)
        S[t, np.where(good)[0]] = pred_fut - pred_last
    sc = pd.DataFrame(S, index=P["close"].index, columns=P["close"].columns).ffill(limit=step - 1)
    return score_w(sc, C.ok_mask(P), "ts", 1)


# ---------------------------------------------------------------- 8) 순열 엔트로피
def perm_entropy(P, m=3, win=60) -> pd.DataFrame:
    r = _r(P).to_numpy()
    T, N = r.shape
    stk = np.stack([np.roll(r, j, axis=0) for j in range(m - 1, -1, -1)], axis=-1)   # (T, N, m) = r(t−m+1..t)
    stk[:m - 1] = np.nan
    bad = ~np.isfinite(stk).all(axis=-1)
    order = np.argsort(np.nan_to_num(stk), axis=-1)
    code = np.zeros((T, N), int)
    for j in range(m):
        code = code * m + order[..., j]
    pats = np.unique(code[~bad])
    H = np.zeros((T, N))
    cnt_all = np.zeros((T, N))
    probs = []
    for pv in pats:
        hit = pd.DataFrame(((code == pv) & ~bad).astype(float))
        c = hit.rolling(win, min_periods=win).sum().to_numpy()
        probs.append(c)
        cnt_all = cnt_all + np.nan_to_num(c)
    for c in probs:
        with np.errstate(invalid="ignore", divide="ignore"):
            p = c / cnt_all
            H = H - np.where(p > 0, p * np.log(p), 0.0)
    H = H / math.log(math.factorial(m))
    out = pd.DataFrame(H, index=P["close"].index, columns=P["close"].columns)
    full = pd.DataFrame(cnt_all, index=out.index, columns=out.columns) >= win * 0.9
    return out.where(full)


def entropy(P, m=3, win=60, frac=0.3, n=20):
    """엔트로피가 날마다 가장 낮은 frac 코인만 n일 추세(부호)를 따라간다."""
    ok = C.ok_mask(P)
    H = perm_entropy(P, m, win).where(ok)
    low = H.le(H.quantile(frac, axis=1), axis=0)
    d = np.sign(P["close"].pct_change(n, fill_method=None)).where(low & ok).fillna(0.0)
    W = d.div((d != 0).sum(axis=1).clip(lower=10), axis=0)
    W.attrs["score"] = -H
    return W


# ---------------------------------------------------------------- 9) BTC 선행·후행
def leadlag(P, win=90, mode="xs", step=1):
    """코인별 선행 계수 β = 지난 win일 '오늘 BTC 수익 → 내일 코인 수익' 기울기. 점수 = β × 오늘 BTC 수익."""
    r = _r(P)
    btc = r["BTC"] if "BTC" in r else r.iloc[:, 0]
    x = btc.shift(1)                                      # 어제 BTC
    cov = (r.mul(x, axis=0)).rolling(win, min_periods=win // 2).mean() - r.rolling(win, min_periods=win // 2).mean().mul(
        x.rolling(win, min_periods=win // 2).mean(), axis=0)
    beta = cov.div(x.rolling(win, min_periods=win // 2).var(), axis=0)
    sc = beta.mul(btc, axis=0)
    if "BTC" in sc:
        sc["BTC"] = np.nan
    return score_w(sc, C.ok_mask(P), mode, step)


# ---------------------------------------------------------------- 비교 기준
def mom20(P, n=20):
    ok = C.ok_mask(P)
    d = np.sign(P["close"].pct_change(n, fill_method=None)).where(ok).fillna(0.0)
    W = d.div((d != 0).sum(axis=1).clip(lower=10), axis=0)
    W.attrs["score"] = P["close"].pct_change(n, fill_method=None)
    return W


STRATS = {
    "mom20": ("비교 기준: 20일 방향 따라가기", mom20, [{"n": 20}]),
    "ar": ("자기회귀(지난 1~5일 → 내일)", ar, [{"lags": 1, "mode": "ts"}, {"lags": 5, "mode": "ts"}, {"lags": 5, "mode": "xs"},
                                          {"lags": 5, "mode": "xs", "step": 5}]),
    "ridge": ("능형 회귀 예측(특징 13개 → 다음 h일)", ridge, [{"h": 7, "lam": 10}, {"h": 7, "lam": 10, "net": True},
                                                   {"h": 7, "lam": 10, "net": True, "top": 0.2}, {"h": 7, "lam": 10, "riskw": True},
                                                   {"h": 14, "lam": 10}]),
    "kalman": ("칼만 필터 추세 기울기", kalman, [{"qs": 1e-3}, {"qs": 1e-2}, {"qs": 1e-1}]),
    "pca": ("PCA 잔차 평균회귀(통계적 차익)", pca, [{"k": 1}, {"k": 3}, {"k": 1, "win": 30, "max_hl": 15}]),
    "hmm": ("숨은 마르코프 2상태(시장 타이밍)", hmm, [{"hi": 0.5, "lo": 0.5}, {"hi": 0.6, "lo": 0.4}, {"hi": 0.6, "short": False}]),
    "garch": ("GARCH 변동성 예측으로 위험 같게 + 20일 추세", garch, [{"n": 20}, {"n": 30}]),
    "fourier": ("푸리에 주기 이어 그리기", fourier, [{"k": 1}, {"k": 3}, {"k": 3, "win": 64, "h": 3}]),
    "entropy": ("순열 엔트로피 낮은 코인만 추세", entropy, [{"m": 3, "frac": 0.3}, {"m": 4, "win": 90, "frac": 0.3}]),
    "leadlag": ("BTC 선행 → 코인 후행", leadlag, [{"mode": "xs"}, {"mode": "ts"}, {"mode": "xs", "win": 180}]),
}


# ---------------------------------------------------------------- 맞히는 힘(IC)
def ic(score: pd.DataFrame, P: dict, h: int = 1, a=None, b=None) -> dict:
    """날마다 '점수 순위'와 '다음 h일 수익 순위'의 상관(스피어만). 평균·t값·양수인 날 비율."""
    ok = C.ok_mask(P)
    fwd = P["close"].shift(-h) / P["close"] - 1
    s, f = score.where(ok & fwd.notna()), fwd.where(ok & score.notna())
    rs, rf = s.rank(axis=1), f.rank(axis=1)
    rs = rs.sub(rs.mean(axis=1), axis=0)
    rf = rf.sub(rf.mean(axis=1), axis=0)
    c = (rs * rf).sum(axis=1) / np.sqrt((rs ** 2).sum(axis=1) * (rf ** 2).sum(axis=1))
    c = c[(s.notna().sum(axis=1) >= 10)].dropna()
    c = PT._slice(c, a, b)
    if len(c) < 30:
        return {"ic": float("nan"), "t": float("nan"), "pos": float("nan")}
    sub = c.iloc[::h]                                    # 겹치지 않게 h일마다
    if sub.std() == 0 or len(sub) < 2:
        return {"ic": round(float(c.mean()), 4), "t": float("nan"), "pos": round(float((c > 0).mean()), 3)}
    return {"ic": round(float(c.mean()), 4), "t": round(float(sub.mean() / sub.std() * math.sqrt(len(sub))), 2),
            "pos": round(float((c > 0).mean()), 3)}


def evaluate(P: dict, Pb: dict | None = None, keys=None) -> list[dict]:
    out = []
    start = P["close"].index[0] + pd.Timedelta(days=60)
    mkt = PT.market(P)
    base = PT._slice(C.run(P, mom20(P)), PT.SPLIT)["net"]
    for key, (name, fn, grid) in STRATS.items():
        if keys and key not in keys:
            continue
        runs = []
        for p in grid:
            W = fn(P, **p)
            d = PT._slice(C.run(P, W), start)
            runs.append((p, W, d, C.stats(PT._slice(d, b=PT.SPLIT)["net"]), C.stats(PT._slice(d, PT.SPLIT)["net"])))
        p, W, d, is_, oos = max(runs, key=lambda x: -9 if math.isnan(x[3]["sharpe"]) else x[3]["sharpe"])
        o = PT._slice(d, PT.SPLIT)
        h = int(p.get("h", 1))
        sc = W.attrs.get("score")
        r = {"key": key, "name": name, "chosen": p, "is": is_, "oos": oos,
             "oos_alpha": PT.alpha(o["net"], mkt), "oos_all_variants": [x[4]["sharpe"] for x in runs],
             "oos_parts": {k: round(float(o[k].mean() * 365), 3) for k in ("price", "fund", "cost", "long", "short")},
             "oos_years": {int(y): round(float(v), 3) for y, v in o["net"].groupby(o.index.year).sum().items()},
             "turnover": round(float((W - W.shift(1)).abs().sum(axis=1).mean() * 365), 1),
             "corr_mom20": round(float(o["net"].corr(base)), 2) if key != "mom20" else 1.0,
             "avg_n": round(float(d["n"].mean()), 1)}
        if sc is not None:
            r["ic_is"] = ic(sc, P, h, start, PT.SPLIT)
            r["ic_oos"] = ic(sc, P, h, PT.SPLIT)
        if Pb is not None:
            Wb = fn(Pb, **p)
            db = PT._slice(C.run(Pb, Wb), Pb["close"].index[0] + pd.Timedelta(days=60))
            old = PT._slice(db, b=PT.SPLIT_BN)
            r["bn_2020_22"] = C.stats(old["net"]) | PT.alpha(old["net"], PT.market(Pb))
            r["bn_2023_26"] = C.stats(PT._slice(db, PT.SPLIT_BN)["net"])
            if Wb.attrs.get("score") is not None:
                r["ic_bn_2020_22"] = ic(Wb.attrs["score"], Pb, h, None, PT.SPLIT_BN)
        out.append(r)
    return out


def main(argv=None) -> None:
    keys = (argv if argv is not None else sys.argv[1:]) or None
    P, Pb = PT.load_hl(), PT.load_bn()
    for r in evaluate(P, Pb, keys):
        print(f"\n{r['name']} [{r['key']}] 고른 숫자 {r['chosen']} · 평균 보유 {r['avg_n']}개 · 1년 회전 {r['turnover']}배")
        print(f"  맞히는 힘(IC) 고르는 기간 {r.get('ic_is')} · 시험 {r.get('ic_oos')} · 바이낸스 2020~22 {r.get('ic_bn_2020_22')}")
        print(f"  HL 고르는 기간 2023~2024: {r['is']}")
        print(f"  HL 시험 2025~2026: {r['oos']} · 시장 몫 뺀 뒤 {r['oos_alpha']} · 연도 {r['oos_years']} · 20일 추세와 상관 {r['corr_mom20']}")
        print(f"  HL 시험 변형별 샤프 {r['oos_all_variants']} · 1년 기준 가격/펀딩/비용/롱/숏 {r['oos_parts']}")
        print(f"  바이낸스 2020~2022: {r.get('bn_2020_22')}")
        print(f"  바이낸스 2023~2026: {r.get('bn_2023_26')}")


if __name__ == "__main__":
    main()
