"""지표(모두 그 봉까지의 정보만 쓴다)."""
from __future__ import annotations

import numpy as np
import pandas as pd


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False, min_periods=n).mean()


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n, min_periods=n).mean()


def smma(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    pc = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)
    return tr.rolling(n, min_periods=n).mean()


def rsi(s: pd.Series, n: int) -> pd.Series:
    d = s.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def trend_x(close: pd.Series, horizons=(7, 14, 28), vol_window: int = 60) -> pd.Series:
    """추세 강도: 여러 기간 수익률 ÷ (변동성 × √기간)의 평균(대시보드·선물봇과 같은 방식)."""
    lr = np.log(close).diff()
    vol = lr.rolling(vol_window, min_periods=vol_window).std()
    parts = [np.log(close / close.shift(h)) / (vol * np.sqrt(h)) for h in horizons]
    return pd.concat(parts, axis=1).mean(axis=1, skipna=False)


def fractals(df: pd.DataFrame, k: int = 2) -> tuple[pd.Series, pd.Series]:
    """윌리엄스 프랙탈: 앞뒤 k봉보다 높은 고점(낮은 저점). 오른쪽 k봉이 지나야 확정되므로 k봉 늦게 알려진다.
    반환: (그 시점까지 확정된 가장 최근 위 프랙탈 가격, 아래 프랙탈 가격)"""
    h, lo = df["high"], df["low"]
    w = 2 * k + 1
    up = h.rolling(w, center=True).max() == h
    dn = lo.rolling(w, center=True).min() == lo
    up_px = h.where(up).shift(k)          # k봉 뒤에야 확정
    dn_px = lo.where(dn).shift(k)
    return up_px.ffill(), dn_px.ffill()


def hold_for(sig: pd.Series, n: int) -> pd.Series:
    """신호(+1/−1/0)가 난 뒤 n봉 동안 같은 방향을 유지(새 신호가 나면 그쪽으로)."""
    s = sig.replace(0, np.nan)
    last = s.ffill(limit=n - 1) if n > 1 else s
    return last.fillna(0.0)


def state(entry_long: np.ndarray, exit_long: np.ndarray, entry_short: np.ndarray | None = None,
          exit_short: np.ndarray | None = None, max_hold: int | None = None) -> np.ndarray:
    """진입·정리 조건으로 봉마다 포지션(+1/0/−1)을 만든다(그 봉 종가 기준)."""
    n = len(entry_long)
    es = entry_short if entry_short is not None else np.zeros(n, bool)
    xs = exit_short if exit_short is not None else np.zeros(n, bool)
    out = np.zeros(n)
    cur, age = 0, 0
    for i in range(n):
        if cur > 0:
            age += 1
            if exit_long[i] or (max_hold and age >= max_hold):
                cur = 0
        elif cur < 0:
            age += 1
            if xs[i] or (max_hold and age >= max_hold):
                cur = 0
        if cur == 0:
            if entry_long[i]:
                cur, age = 1, 0
            elif es[i]:
                cur, age = -1, 0
        out[i] = cur
    return out


def nz(a) -> np.ndarray:
    return np.nan_to_num(np.asarray(a, dtype=float), nan=0.0).astype(bool) if np.asarray(a).dtype != bool \
        else np.asarray(a)


def b(s: pd.Series) -> np.ndarray:
    """조건 Series → bool 배열(nan은 거짓)."""
    return s.fillna(False).astype(bool).values
