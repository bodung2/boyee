"""넓게 찾기: 신호 수 편향이 없는 채점, 미래를 안 보는 특징, 칸 제한 모의 매매."""
import numpy as np
import pandas as pd
import pytest

from perp_bot.lab import dip, mine


def test_ratio_t_weights_every_signal_equally():
    s, n = np.array([[.05], [-.30]]), np.array([[1.], [10.]])      # 반등일 1건 +5%, 폭락일 10건 −3%씩
    m, t = mine.ratio_t(s, n, 1)
    assert m[0] == pytest.approx(-.25 / 11) and t[0] < 0           # 날짜별 평균이면 +1%로 잘못 나온다


def _bars(n=1500, seed=1):
    ix = pd.date_range("2024-01-01", periods=n, freq="h", tz="UTC")
    r = np.random.default_rng(seed)
    c = pd.Series(100 * np.exp(np.cumsum(r.normal(0, .01, n))), index=ix)
    o = c.shift(1).fillna(100)
    q = pd.Series(r.uniform(1e6, 2e6, n), index=ix)
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) * 1.002, "low": np.minimum(o, c) * .998, "close": c,
                         "volume": q / c, "quote_volume": q, "taker_buy_volume": q / c * .5})


def test_features_do_not_see_the_future():
    d = _bars()
    B = pd.DataFrame({k: 0.0 for k in ("b24", "b168", "bvol")}, index=d.index)
    e = d.copy()
    e.iloc[1200:] *= 3
    a, b = mine.features("없음", d, B).iloc[:1200], mine.features("없음", e, B).iloc[:1200]
    pd.testing.assert_frame_equal(a, b)


def test_simulate_enters_next_open_and_limits_slots(monkeypatch):
    monkeypatch.setattr(dip, "GRID", pd.date_range("2024-01-01", periods=6, freq="h", tz="UTC"))
    o = np.array([[10, 10, 10], [10, 10, 10], [11, 9, 10], [12, 8, 10], [12, 8, 10], [12, 8, 10]], float)
    P = {"open": o, "low": o * .9, "cf": np.zeros_like(o), "liq": np.full_like(o, 3e8), "syms": ["A", "B", "BTCUSDT"]}
    sig = np.array([0, 0]), np.array([0, 1]), np.array([-1., -5.])
    tr, pnl = dip.simulate(P, sig, 2, 1)
    assert list(tr.c) == [1] and tr.e[0] == 1                       # 한 칸이면 더 빠진 B만, 다음 봉 시가에
    assert tr.r[0] == pytest.approx(-.2 - 2 * .00055) and pnl.sum() == pytest.approx(tr.r[0])
