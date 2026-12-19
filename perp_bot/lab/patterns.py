"""프랙탈·특이 패턴 검출 매매를 깊게 검증한다.

    python -m perp_bot.lab.patterns            # 전부
    python -m perp_bot.lab.patterns hurst analog

시험대 두 개(규칙은 contra.py와 같다: 그날 종가에 정한 비중을 다음 날 들고, 비용·펀딩 포함, 배율 1):
1) 하이퍼리퀴드 200개 코인(상장 폐지·새 상장 포함) — 숫자는 2023~2024년에서만 고르고 2025~2026년은 처음 보는 시험.
2) 바이낸스 선물 40개 코인(2021년 초 기준 대형 코인, 망한 LUNA·FTM 포함) — 하이퍼리퀴드에서 고른 숫자 그대로
   2020~2022년(어느 쪽에서도 고르지 않은 또 하나의 시험)과 2023~2026년(같은 시기·다른 거래소)을 본다.

'시장 몫 빼기': 롱만·숏만 하는 매매는 장이 오르내린 덕을 본다. 그날 거래 가능한 코인 전체를 같은 몫으로 든 수익(시장)에
회귀해서 시장 몫(베타)을 뺀 나머지(알파)의 샤프도 같이 본다.

여러 개를 시험하면 우연히 좋은 것이 나온다: 2년 시험에서 샤프의 오차는 약 ±0.7이라, 15개를 시험하면
아무 효과가 없어도 가장 좋은 것이 1.2쯤 나온다. 그래서 '두 시험대 모두'·'모든 변형'에서 좋아야 믿는다.
"""
from __future__ import annotations

import math
import sys

import numpy as np
import pandas as pd

from . import contra as C
from . import data as D

SPLIT = C.SPLIT
SPLIT_BN = pd.Timestamp("2023-01-01", tz="UTC")


# ---------------------------------------------------------------- 자료
def load_hl() -> dict:
    from . import hl_xs as H
    data = H.load()
    P = H.panel(data)
    for k in ("open", "high", "low", "volume"):
        P[k] = pd.DataFrame({c: df[k] for c, df in data.items()}).sort_index()
    P["ntl1"] = P["close"] * P["volume"]
    return P


def load_bn() -> dict:
    """바이낸스 선물 일봉 40개 코인을 하이퍼리퀴드 표와 같은 모양으로."""
    kl = D.load_many(D.BROAD, "1d")
    fu = D.load_funding(list(kl))
    P = {k: pd.DataFrame({c: df[k] for c, df in kl.items()}).sort_index() for k in ("open", "high", "low", "close", "volume")}
    P["ntl1"] = pd.DataFrame({c: df["quote_volume"] for c, df in kl.items()}).sort_index()
    P["ntl30"] = P["ntl1"].rolling(30, min_periods=5).mean()
    P["fund"] = pd.DataFrame({c: s.resample("D").sum(min_count=1) for c, s in fu.items()}).reindex(P["close"].index).fillna(0.0)
    age = P["close"].notna().cumsum()
    P["age"] = age.where(P["close"].notna())
    return P


# ---------------------------------------------------------------- 공통 부품
def fractal_levels(P: dict, k: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    """윌리엄스 프랙탈(앞뒤 k봉보다 높은 고점·낮은 저점). 오른쪽 k봉이 지나야 확정되므로 k봉 늦게 알린다."""
    h, lo = P["high"], P["low"]
    w = 2 * k + 1
    up = h.rolling(w, center=True).max() == h
    dn = lo.rolling(w, center=True).min() == lo
    return h.where(up).shift(k).ffill(), lo.where(dn).shift(k).ffill()


def state_w(pos: pd.DataFrame, ok: pd.DataFrame, min_n: int = 10) -> pd.DataFrame:
    """+1/−1/0 상태 → 비중(같은 몫, 합 ≤ 1)."""
    pos = pos.where(ok, 0.0).fillna(0.0)
    n = (pos != 0).sum(axis=1).clip(lower=min_n)
    return pos.div(n, axis=0)


def both(long_sig, short_sig, hold, max_coins=10):
    """롱 신호·숏 신호를 각각 hold일 들고(한쪽당 최대 max_coins개 몫) 합친다."""
    return C.event(long_sig, hold, +0.5, max_coins) + C.event(short_sig, hold, -0.5, max_coins)


def _ret(P):
    return P["close"].pct_change(fill_method=None)


# ---------------------------------------------------------------- 프랙탈
def fractal_break(P, k=2, filt=False):
    """프랙탈 돌파: 종가가 확정된 위 프랙탈을 넘으면 롱, 아래 프랙탈을 깨면 숏, 반대 신호까지 유지."""
    c = P["close"]
    up, dn = fractal_levels(P, k)
    x_up = (c > up) & (c.shift(1) <= up.shift(1))
    x_dn = (c < dn) & (c.shift(1) >= dn.shift(1))
    pos = pd.DataFrame(np.where(x_up, 1.0, np.where(x_dn, -1.0, np.nan)), index=c.index, columns=c.columns).ffill()
    if filt:   # 큰 흐름(100일 평균) 쪽만
        m = c.rolling(100, min_periods=100).mean()
        pos = pos.where(((pos > 0) & (c > m)) | ((pos < 0) & (c < m)), 0.0)
    return state_w(pos, C.ok_mask(P))


def fractal_fail(P, k=2, hold=5, within=2):
    """프랙탈 가짜 돌파 되치기: 위 프랙탈을 넘었다가 within일 안에 다시 그 아래로 닫으면 숏(반대도). '터틀 수프' 꼴."""
    c = P["close"]
    up, dn = fractal_levels(P, k)
    broke_up = (c > up) & (c.shift(1) <= up.shift(1))
    broke_dn = (c < dn) & (c.shift(1) >= dn.shift(1))
    lv_up, lv_dn = up.where(broke_up), dn.where(broke_dn)
    short = pd.DataFrame(False, index=c.index, columns=c.columns)
    long = short.copy()
    for j in range(1, within + 1):
        short |= broke_up.shift(j, fill_value=False) & (c < lv_up.shift(j))
        long |= broke_dn.shift(j, fill_value=False) & (c > lv_dn.shift(j))
    ok = C.ok_mask(P)
    return both(long & ok, short & ok, hold)


def fractal_mtf(P, small=2, big=8):
    """여러 크기 프랙탈 맞추기: 작은(2봉)·큰(8봉) 프랙탈 돌파 방향이 같을 때만 그쪽으로."""
    c = P["close"]

    def st(k):
        up, dn = fractal_levels(P, k)
        x_up = (c > up) & (c.shift(1) <= up.shift(1))
        x_dn = (c < dn) & (c.shift(1) >= dn.shift(1))
        return pd.DataFrame(np.where(x_up, 1.0, np.where(x_dn, -1.0, np.nan)), index=c.index, columns=c.columns).ffill()

    a, b = st(small), st(big)
    return state_w(a.where(a == b, 0.0), C.ok_mask(P))


def fractal_bounce(P, k=3, hold=5):
    """프랙탈 지지·저항 되튐: 저가가 아래 프랙탈(지지)을 찔렀다가 종가가 그 위로 돌아오면 롱(위 프랙탈은 반대로 숏)."""
    c = P["close"]
    up, dn = fractal_levels(P, k)
    long = (P["low"] < dn) & (c > dn) & (c.shift(1) > dn)
    short = (P["high"] > up) & (c < up) & (c.shift(1) < up)
    ok = C.ok_mask(P)
    return both(long & ok, short & ok, hold)


def _variance_ratio(P, win, q):
    lr = np.log(P["close"]).diff()
    v1 = lr.rolling(win, min_periods=win).var()
    vq = lr.rolling(q).sum().rolling(win, min_periods=win).var()
    return vq / (q * v1)


def hurst(P, win=90, thr=0.2, mode="both", q=5):
    """허스트(분산비) 장세 나누기: 분산비 > 1+thr(추세가 이어지는 코인)이면 20일 방향 따라가기,
    < 1−thr(되돌아오는 코인)이면 5일 방향 거꾸로. mode=trend/revert는 한쪽만."""
    vr = _variance_ratio(P, win, q)
    c = P["close"]
    trend = np.sign(c.pct_change(20, fill_method=None))
    rev = -np.sign(c.pct_change(5, fill_method=None))
    pos = pd.DataFrame(0.0, index=c.index, columns=c.columns)
    if mode in ("both", "trend"):
        pos = pos.mask(vr > 1 + thr, trend)
    if mode in ("both", "revert"):
        pos = pos.mask(vr < 1 - thr, rev)
    return state_w(pos.fillna(0.0), C.ok_mask(P))


def fractal_eff(P, n=20, hi=0.4, lo=0.15):
    """프랙탈 차원(효율비) 장세: 효율비 = |n일 변화| ÷ 하루 변화 절대값 합. 높으면(매끈한 추세) 따라가고, 낮으면(들쭉날쭉) 거꾸로."""
    c = P["close"]
    er = (c - c.shift(n)).abs() / c.diff().abs().rolling(n, min_periods=n).sum()
    d = np.sign(c - c.shift(n))
    pos = pd.DataFrame(0.0, index=c.index, columns=c.columns).mask(er > hi, d).mask(er < lo, -np.sign(c - c.shift(5)))
    return state_w(pos.fillna(0.0), C.ok_mask(P))


# ---------------------------------------------------------------- 차트 꼴
def _loop(P, fn):
    """코인마다 numpy 배열로 돌려 (롱 신호, 숏 신호) 표를 만든다."""
    c = P["close"]
    L = pd.DataFrame(False, index=c.index, columns=c.columns)
    S = L.copy()
    for col in c.columns:
        o, h, lo, cl = (P[k][col].to_numpy(float) for k in ("open", "high", "low", "close"))
        l_, s_ = fn(o, h, lo, cl)
        L[col], S[col] = l_, s_
    return L, S


def _pivots(h, lo, k):
    """확정된 날 인덱스 → (위치, 가격). 확정은 k봉 뒤."""
    n = len(h)
    ups, dns = [], []
    for i in range(k, n - k):
        if np.isnan(h[i]):
            continue
        wh, wl = h[i - k:i + k + 1], lo[i - k:i + k + 1]
        if h[i] == np.nanmax(wh):
            ups.append((i + k, i, h[i]))
        if lo[i] == np.nanmin(wl):
            dns.append((i + k, i, lo[i]))
    return ups, dns


def double_top_bottom(P, k=3, tol=0.03, min_gap=10, max_gap=60, hold=10):
    """쌍바닥·쌍봉: 확정된 두 저점이 tol 안으로 비슷하고 min_gap~max_gap일 떨어져 있으면, 그 사이 최고가(목선)를
    종가가 넘는 날 롱. 쌍봉은 반대로 목선(사이 최저가)을 깨면 숏. 두 번째 꼭지 뒤 30일 안의 돌파만 센다."""

    def fn(o, h, lo, cl):
        n = len(cl)
        L, S = np.zeros(n, bool), np.zeros(n, bool)
        ups, dns = _pivots(h, lo, k)
        for piv, out, is_low in ((dns, L, True), (ups, S, False)):
            for a, b in zip(piv, piv[1:]):
                (_, i1, p1), (known, i2, p2) = a, b
                if not (min_gap <= i2 - i1 <= max_gap) or abs(p2 / p1 - 1) > tol:
                    continue
                neck = np.nanmax(h[i1:i2 + 1]) if is_low else np.nanmin(lo[i1:i2 + 1])
                for t in range(known, min(n, i2 + 30)):
                    if t > 0 and ((is_low and cl[t] > neck >= cl[t - 1]) or (not is_low and cl[t] < neck <= cl[t - 1])):
                        out[t] = True
                        break
        return L, S

    L, S = _loop(P, fn)
    ok = C.ok_mask(P)
    return both(L & ok, S & ok, hold)


def head_shoulders(P, k=3, tol=0.05, hold=10):
    """머리어깨: 확정된 세 고점 중 가운데가 가장 높고 양 어깨가 tol 안으로 비슷하면, 어깨 사이 최저가(목선)를
    깨는 날 숏. 거꾸로 된 머리어깨(세 저점)는 목선을 넘는 날 롱. 마지막 어깨 뒤 30일 안만."""

    def fn(o, h, lo, cl):
        n = len(cl)
        L, S = np.zeros(n, bool), np.zeros(n, bool)
        ups, dns = _pivots(h, lo, k)
        for piv, out, inv in ((ups, S, False), (dns, L, True)):
            for a, b, c3 in zip(piv, piv[1:], piv[2:]):
                (_, i1, p1), (_, i2, p2), (known, i3, p3) = a, b, c3
                if i3 - i1 > 90:
                    continue
                head = (p2 < min(p1, p3)) if inv else (p2 > max(p1, p3))
                if not head or abs(p3 / p1 - 1) > tol:
                    continue
                neck = np.nanmax(h[i1:i3 + 1]) if inv else np.nanmin(lo[i1:i3 + 1])
                for t in range(known, min(n, i3 + 30)):
                    if t > 0 and ((inv and cl[t] > neck >= cl[t - 1]) or (not inv and cl[t] < neck <= cl[t - 1])):
                        out[t] = True
                        break
        return L, S

    L, S = _loop(P, fn)
    ok = C.ok_mask(P)
    return both(L & ok, S & ok, hold)


def flag(P, pole=0.30, m=7, tight=0.15, hold=10):
    """깃발: 10일에 pole 이상 오른 뒤(깃대) m일 동안 좁게(고저 폭 < tight) 쉬다가 그 박스 위로 닫으면 롱. 내림 깃발은 숏."""
    c, h, lo = P["close"], P["high"], P["low"]
    pole_r = c.shift(m) / c.shift(m + 10) - 1
    bh = h.shift(1).rolling(m, min_periods=m).max()
    bl = lo.shift(1).rolling(m, min_periods=m).min()
    narrow = (bh - bl) / c.shift(1) < tight
    ok = C.ok_mask(P)
    long = (pole_r >= pole) & narrow & (c > bh) & ok
    short = (pole_r <= -pole * 0.7) & narrow & (c < bl) & ok
    return both(long, short, hold)


def squeeze(P, n=20, hold=10, kc=1.5):
    """변동성 압축 풀림(볼린저 띠가 켈트너 채널 안에 있다가 밖으로): 풀리는 날 12일 방향으로 hold일."""
    c, h, lo = P["close"], P["high"], P["low"]
    ma = c.rolling(n, min_periods=n).mean()
    sd = c.rolling(n, min_periods=n).std()
    tr = pd.concat([h - lo, (h - c.shift(1)).abs(), (lo - c.shift(1)).abs()]).groupby(level=0).max()
    atr = tr.rolling(n, min_periods=n).mean()
    sq = (2 * sd) < (kc * atr)
    fire = sq.shift(1, fill_value=False) & ~sq
    mom = c.pct_change(12, fill_method=None)
    ok = C.ok_mask(P)
    return both(fire & (mom > 0) & ok, fire & (mom < 0) & ok, hold)


def wick(P, ratio=2.0, look=20, hold=5):
    """꼬리 거부: look일 최저가를 새로 찍고 아래꼬리가 몸통의 ratio배·하루 폭의 60% 이상이면 롱(위꼬리는 숏)."""
    o, h, lo, c = P["open"], P["high"], P["low"], P["close"]
    body = (c - o).abs()
    rng = (h - lo).replace(0, np.nan)
    low_w = np.minimum(o, c) - lo
    up_w = h - np.maximum(o, c)
    new_lo = lo <= lo.shift(1).rolling(look, min_periods=look).min()
    new_hi = h >= h.shift(1).rolling(look, min_periods=look).max()
    ok = C.ok_mask(P)
    long = new_lo & (low_w >= ratio * body) & (low_w >= 0.6 * rng) & ok
    short = new_hi & (up_w >= ratio * body) & (up_w >= 0.6 * rng) & ok
    return both(long, short, hold)


def soldiers(P, hold=5, fade=False):
    """적삼병·흑삼병: 3일 연속 고가 근처에서 닫히는 양봉(종가가 하루 폭 위쪽 30%)이면 롱, 반대는 숏. fade=True면 거꾸로."""
    o, h, lo, c = P["open"], P["high"], P["low"], P["close"]
    rng = (h - lo).replace(0, np.nan)
    up = (c > o) & ((h - c) / rng < 0.3) & (c > c.shift(1))
    dn = (c < o) & ((c - lo) / rng < 0.3) & (c < c.shift(1))
    u3 = up & up.shift(1, fill_value=False) & up.shift(2, fill_value=False)
    d3 = dn & dn.shift(1, fill_value=False) & dn.shift(2, fill_value=False)
    ok = C.ok_mask(P)
    if fade:
        u3, d3 = d3, u3
    return both(u3 & ok, d3 & ok, hold)


def spring(P, look=30, hold=5):
    """와이코프 스프링·업스러스트: 저가가 지난 look일 박스 바닥을 깼는데 종가는 박스 안으로 돌아오면 롱(천장은 숏)."""
    c, h, lo = P["close"], P["high"], P["low"]
    bot = lo.shift(1).rolling(look, min_periods=look).min()
    top = h.shift(1).rolling(look, min_periods=look).max()
    ok = C.ok_mask(P)
    return both((lo < bot) & (c > bot) & ok, (h > top) & (c < top) & ok, hold)


def analog(P, L=20, H=7, K=50, frac=0.2, min_lib=2000):
    """닮은 꼴 찾기(최근접 이웃): 매주 월요일 각 코인의 최근 L일 가격 모양(흔들림으로 나눈 일간 수익 줄)을 과거 모든 코인의
    모양과 비교해 가장 닮은 K개가 그 뒤 H일에 어떻게 됐는지 평균 → 좋을 코인 롱·나쁠 코인 숏(위·아래 frac).
    과거 모양은 결과(H일 뒤)가 이미 나온 것만 쓴다."""
    c = P["close"]
    lr = np.log(c).diff()
    ok = C.ok_mask(P)
    mondays = c.index[c.index.dayofweek == 0]
    pos = {d: i for i, d in enumerate(c.index)}
    A = lr.to_numpy()
    CL = np.log(c.to_numpy())
    lib_x, lib_y = [], []
    score = pd.DataFrame(np.nan, index=c.index, columns=c.columns)
    pending = []   # (결과가 나오는 위치, 모양, 코인 번호, 시작 위치, 흔들림)
    for t in mondays:
        i = pos[t]
        keep = []
        for (ready, x, j, i0, s0) in pending:   # 결과가 나온 모양만 도서관에 넣는다(결과는 흔들림 단위)
            if ready <= i:
                y = CL[i0 + H, j] - CL[i0, j]
                if np.isfinite(y):
                    lib_x.append(x)
                    lib_y.append(y / (s0 * math.sqrt(H)))
            else:
                keep.append((ready, x, j, i0, s0))
        pending = keep
        if i < L:
            continue
        win = A[i - L + 1:i + 1]
        good = np.isfinite(win).all(axis=0)
        sd = win.std(axis=0)
        okr = ok.iloc[i].to_numpy() & good & (sd > 0)
        Xq = np.where(okr[None, :], (win - win.mean(axis=0)) / np.where(sd > 0, sd, 1), 0.0).T
        Xq = Xq / math.sqrt(L)
        for j in np.where(good & (sd > 0))[0]:
            pending.append((i + H, Xq[j], j, i, sd[j]))
        if len(lib_x) >= min_lib and okr.sum() >= 10:
            X = np.asarray(lib_x)
            Y = np.asarray(lib_y)
            sim = Xq[okr] @ X.T
            kk = min(K, len(Y) - 1)
            idx = np.argpartition(-sim, kk, axis=1)[:, :kk]
            pred = Y[idx].mean(axis=1)
            score.iloc[i, np.where(okr)[0]] = pred
    return C.rank_ls(score, ok, frac, long_high=True)


STRATS = {
    "fractal_break": ("프랙탈 돌파(넘으면 롱·깨면 숏)", fractal_break,
                      [{"k": 2}, {"k": 3}, {"k": 5}, {"k": 2, "filt": True}]),
    "fractal_fail": ("프랙탈 가짜 돌파 되치기", fractal_fail, [{"hold": 3}, {"hold": 5}, {"hold": 10}]),
    "fractal_mtf": ("작은·큰 프랙탈 방향이 같을 때만", fractal_mtf, [{"big": 5}, {"big": 8}, {"big": 13}]),
    "fractal_bounce": ("프랙탈 지지·저항 되튐", fractal_bounce, [{"k": 2}, {"k": 3}, {"k": 5}]),
    "hurst": ("허스트(분산비)로 추세·되돌림 나누기", hurst,
              [{"thr": 0.2}, {"thr": 0.3}, {"thr": 0.2, "mode": "trend"}, {"thr": 0.2, "mode": "revert"}, {"win": 180, "thr": 0.2}]),
    "fractal_eff": ("프랙탈 차원(효율비)으로 추세·되돌림 나누기", fractal_eff, [{"n": 10}, {"n": 20}, {"n": 40}]),
    "double": ("쌍바닥 롱·쌍봉 숏(목선 돌파)", double_top_bottom, [{"hold": 5}, {"hold": 10}, {"hold": 20}]),
    "head_shoulders": ("머리어깨 숏·거꾸로 머리어깨 롱", head_shoulders, [{"hold": 5}, {"hold": 10}, {"hold": 20}]),
    "flag": ("깃발(급등 뒤 좁은 쉼 → 돌파)", flag, [{"pole": 0.2}, {"pole": 0.3}, {"pole": 0.5}]),
    "squeeze": ("변동성 압축 풀림", squeeze, [{"hold": 5}, {"hold": 10}, {"hold": 20}]),
    "wick": ("긴 꼬리 거부(새 저점 아래꼬리 롱·새 고점 위꼬리 숏)", wick, [{"ratio": 1.5}, {"ratio": 2.0}, {"ratio": 3.0}]),
    "soldiers": ("적삼병·흑삼병(따라가기/거꾸로)", soldiers, [{"fade": False}, {"fade": True}, {"hold": 10}]),
    "spring": ("와이코프 스프링·업스러스트(박스 가짜 이탈)", spring, [{"look": 20}, {"look": 30}, {"look": 60}]),
    "analog": ("닮은 꼴 찾기(과거 비슷한 모양의 다음 7일)", analog, [{"K": 20}, {"K": 50}, {"K": 200}]),
}


# ---------------------------------------------------------------- 평가
def market(P) -> pd.Series:
    """거래 가능한 코인 전체를 같은 몫으로 든 하루 수익(시장)."""
    ok = C.ok_mask(P).shift(1, fill_value=False)
    return _ret(P).where(ok).mean(axis=1).fillna(0.0)


def alpha(net: pd.Series, mkt: pd.Series) -> dict:
    d = pd.concat([net, mkt], axis=1).dropna()
    if len(d) < 60 or d.iloc[:, 1].var() == 0:
        return {"beta": float("nan"), "alpha_sharpe": float("nan")}
    b = d.iloc[:, 0].cov(d.iloc[:, 1]) / d.iloc[:, 1].var()
    res = d.iloc[:, 0] - b * d.iloc[:, 1]
    return {"beta": round(float(b), 2), "alpha_sharpe": round(float(res.mean() / res.std() * math.sqrt(365)), 2)}


def _slice(d, a=None, b=None):
    if a is not None:
        d = d[d.index >= a]
    if b is not None:
        d = d[d.index < b]
    return d


def evaluate(P: dict, Pb: dict | None = None, keys=None) -> list[dict]:
    out = []
    start = P["close"].index[0] + pd.Timedelta(days=60)
    mkt = market(P)
    mkt_b = market(Pb) if Pb is not None else None
    for key, (name, fn, grid) in STRATS.items():
        if keys and key not in keys:
            continue
        runs = []
        for p in grid:
            d = _slice(C.run(P, fn(P, **p)), start)
            runs.append((p, d, C.stats(_slice(d, b=SPLIT)["net"]), C.stats(_slice(d, SPLIT)["net"])))
        p, d, is_, oos = max(runs, key=lambda x: -9 if math.isnan(x[2]["sharpe"]) else x[2]["sharpe"])
        o = _slice(d, SPLIT)
        r = {"key": key, "name": name, "chosen": p, "is": is_, "oos": oos,
             "oos_alpha": alpha(o["net"], mkt), "oos_all_variants": [x[3]["sharpe"] for x in runs],
             "oos_parts": {k: round(float(o[k].mean() * 365), 3) for k in ("price", "fund", "cost", "long", "short")},
             "oos_years": {int(y): round(float(v), 3) for y, v in o["net"].groupby(o.index.year).sum().items()},
             "avg_n": round(float(d["n"].mean()), 1)}
        if Pb is not None:
            db = C.run(Pb, fn(Pb, **p))
            db = _slice(db, Pb["close"].index[0] + pd.Timedelta(days=60))
            old = _slice(db, b=SPLIT_BN)
            r["bn_2020_22"] = C.stats(old["net"]) | alpha(old["net"], mkt_b)
            r["bn_2023_26"] = C.stats(_slice(db, SPLIT_BN)["net"])
        out.append(r)
    return out


def main(argv=None) -> None:
    keys = (argv if argv is not None else sys.argv[1:]) or None
    P, Pb = load_hl(), load_bn()
    for r in evaluate(P, Pb, keys):
        print(f"\n{r['name']} [{r['key']}] 고른 숫자 {r['chosen']} · 평균 보유 {r['avg_n']}개")
        print(f"  HL 고르는 기간 2023~2024: {r['is']}")
        print(f"  HL 시험 2025~2026: {r['oos']} · 시장 몫 뺀 뒤 {r['oos_alpha']} · 연도 {r['oos_years']}")
        print(f"  HL 시험 변형별 샤프 {r['oos_all_variants']} · 1년 기준 가격/펀딩/비용/롱/숏 {r['oos_parts']}")
        print(f"  바이낸스 2020~2022: {r.get('bn_2020_22')}")
        print(f"  바이낸스 2023~2026: {r.get('bn_2023_26')}")


if __name__ == "__main__":
    main()
