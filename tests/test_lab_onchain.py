"""온체인 실험: 미래를 보지 않는지, 진짜 신호가 있으면 벌고 없으면 비용만 내는지."""
import numpy as np
import pandas as pd

from perp_bot.lab import eth_flow as E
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


def test_exchange_flow_ignores_transfers_between_exchanges():
    w = list(E.WALLET)
    other = next(a for a in w if E.WALLET[a] != E.WALLET[w[0]])
    x = pd.DataFrame([("USDC", "0xme", w[0], 10.0), ("USDC", w[0], "0xyou", 4.0), ("USDC", w[0], other, 99.0), ("USDC", E.ZERO, "0xme", 7.0)],
                     columns=["s", "from_address", "to_address", "value"])
    n = E.summarize(x).loc["USDC"]
    assert (n.in_sum, n.out_sum, n.mint, n.burn, n.tx) == (10, 4, 7, 0, 4)


def test_dollar_signal_uses_only_past():
    g = np.random.default_rng(0)
    ix = pd.date_range("2024-01-01", periods=600, tz="UTC")
    D = {k: pd.DataFrame(g.random((600, 2)) * 1e6, ix, ["USDT", "USDC"]) for k in ("in_sum", "out_sum", "mint", "burn")}
    D2 = {k: pd.concat([v[:500], v[500:] * (50 if k == "mint" else .1)]) for k, v in D.items()}
    a, b = E.dollar(D.get), E.dollar(D2.get)
    assert a[:500].equals(b[:500]) and not a[500:].equals(b[500:]) and a[400:].between(0, 1).all()
