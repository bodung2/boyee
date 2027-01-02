"""온체인 실험: 미래를 보지 않는지, 진짜 신호가 있으면 벌고 없으면 비용만 내는지."""
import numpy as np
import pandas as pd

from perp_bot.lab import onchain as O


def _world(n=400, k=30, seed=0):
    g = np.random.default_rng(seed)
    ix = pd.date_range("2024-01-01", periods=n, tz="UTC")
    co = [f"C{i}" for i in range(k)]
    s = pd.DataFrame(g.normal(size=(n, k)), ix, co).rolling(10, min_periods=1).mean()
    return s, pd.DataFrame(g.normal(0, .03, (n, k)), ix, co), pd.DataFrame(0.0, ix, co), pd.DataFrame(True, ix, co)


def test_weights_use_only_past_scores():
    s, r, f, ok = _world()
    a = O.ls(s, r, f, ok)
    s2 = s.copy()
    s2.iloc[200:] *= -1
    b = O.ls(s2, r, f, ok)
    assert np.allclose(a[:201], b[:201], equal_nan=True) and not np.allclose(a[202:], b[202:], equal_nan=True)


def test_real_signal_earns_and_noise_pays_costs():
    s, r, f, ok = _world()
    good = r + .01 * s.shift(1).fillna(0) * 3
    assert O.sh(O.ls(s, good, f, ok, hold=1)) > 3
    noise = [O.sh(O.ls(*_world(seed=i), hold=1)) for i in range(1, 9)]
    assert np.mean(noise) < .5


def test_rank_is_rolling_and_growth_ignores_zero_volume():
    x = pd.Series(np.arange(800.0), pd.date_range("2024-01-01", periods=800, tz="UTC"))
    y = x.copy()
    y.iloc[500:] = -5
    assert O.pct(x)[:500].equals(O.pct(y)[:500]) and O.pct(x).iloc[-1] == 1
    v = pd.DataFrame({"A": np.r_[np.zeros(60), np.ones(60) * 100]})
    g = O.grow(v, 7, 30)["A"]
    assert g[:60].isna().all() and abs(g.iloc[-1]) < 1e-9
