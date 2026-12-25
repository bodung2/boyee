"""새 지표 탐색기(deep)와 원화 상장 숏(listing)의 계산이 맞는지."""
import numpy as np
import pandas as pd
import pytest

pytest.importorskip("numba")

from perp_bot.lab import deep as X
from perp_bot.lab import listing as L


def test_formulas_do_not_see_future():
    z = np.random.default_rng(0)
    T, N, cut = 160, 20, 120
    P = {k: z.normal(size=(T, N)).astype("f4") for k in X.RAW}
    P["U"] = np.ones((T, N), bool)
    Q = {k: v.copy() for k, v in P.items()}
    for k in X.RAW:
        Q[k][cut:] = z.normal(size=(T - cut, N))      # 뒤쪽만 바꾼다
    q = np.random.default_rng(3)
    for f in [X.gen(q, 2) for _ in range(60)]:
        np.testing.assert_allclose(X.Ev(P)(f)[:cut], X.Ev(Q)(f)[:cut], rtol=1e-4, atol=1e-5, err_msg=X.text(f))


def test_rank_is_centered_and_ignores_outsiders():
    x = np.arange(20, dtype="f4")[None]
    U = np.ones((1, 20), bool)
    U[0, 19] = False
    r = X._rank(x, U)[0]
    assert np.isnan(r[19]) and r[0] == -.5 and r[18] == .5 and abs(np.nansum(r)) < 1e-5


def _lab(T=60):
    o = object.__new__(L.Lab)
    o.ix, o.nm = pd.date_range("2021-01-01", periods=T), ["BTCUSDT", "AAAUSDT", "1000BBBUSDT", "NEWUSDT"]
    o.T, o.N, o.b, o.ci = T, 4, 0, {k: i for i, k in enumerate(["BTCUSDT", "AAAUSDT", "1000BBBUSDT", "NEWUSDT"])}
    o.f, o.liq, o.first = np.zeros((T, 4)), np.full((T, 4), 5e8), np.array([0, 0, 0, 9])
    return o


def test_listing_events_need_existing_futures():
    t = pd.Timestamp("2021-01-11")
    ev = _lab().events({"AAA": t, "BBB": t, "NEW": t, "ZZZ": t})       # NEW는 선물이 하루 전에 생겨 제외
    assert ev == [(1, 10), (2, 10)]


def test_listing_short_is_hedged_with_btc():
    o = _lab()
    o.f[:, 1], o.f[:, 0] = -.02, .01                                  # 코인 -2%, BTC +1% → 하루 0.1 × 3%
    r = o.sim([(1, 10)], h=5, cm=0)
    assert r.sum() == pytest.approx(5 * .1 * .03) and (r != 0).sum() == 5
    assert o.sim([(1, 10)], h=5).sum() == pytest.approx(5 * .1 * .03 - 4 * .1 * .00055)
