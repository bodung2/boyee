"""시간 맞추기 검증: 정산 순간 손익 부호와 시각, 시간대 수익이 미래를 안 보는지."""
import numpy as np
import pandas as pd
import pytest

from perp_bot.lab import timing as X


def test_snipe_takes_receiving_side_and_minutes():
    t = pd.Timestamp("2024-01-01 08:00", tz="UTC")
    o = pd.Series([100.0, 99.0, 98.0], index=[t - pd.Timedelta(minutes=1), t, t + pd.Timedelta(minutes=1)])
    assert X.trade(o, t, 0.002, 1) == pytest.approx(0.02)       # 펀딩 양수 = 숏이 받음 → 내리면 이익
    assert X.trade(o, t, -0.002, 1) == pytest.approx(-0.02)
    assert np.isnan(X.trade(o, t, 0.002, 5))


def test_window_enters_at_open_and_signals_use_only_the_past():
    ix = pd.date_range("2024-01-01", periods=72, freq="h", tz="UTC")
    o = pd.Series(100 + np.arange(72.0), index=ix)
    df = pd.DataFrame({"open": o, "high": o + 1, "low": o - 2})
    w = X.window(df, 6, 4).loc["2024-01-02 06:00"]
    a = o.loc["2024-01-02 06:00"]
    assert w.r == pytest.approx((a + 4) / a - 1)
    assert w.pn == pytest.approx(a / (a - 4) - 1) and w.p24 == pytest.approx(a / (a - 24) - 1)
    assert w.hi == pytest.approx((a + 4) / a - 1) and w.lo == pytest.approx((a - 2) / a - 1)
