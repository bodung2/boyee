"""요일을 나눠 갈아타기: 월요일이면 지금과 같고, 다른 요일도 미래 점수를 쓰지 않는지."""
import numpy as np
import pandas as pd
import pytest

from perp_bot.lab import stagger as G


def _score():
    ix = pd.date_range("2026-01-05", periods=60, tz="UTC")
    return pd.DataFrame(np.random.default_rng(0).normal(size=(60, 12)), index=ix, columns=[f"C{i}" for i in range(12)])


def test_monday_is_current_rule():
    s = _score()
    assert np.array_equal(G.phased(s), G.WEEKLY(s))


@pytest.mark.parametrize("day", range(7))
def test_trades_only_on_its_day_and_never_looks_ahead(day):
    s = _score()
    a = G.phased(s, day=day)
    moved = np.flatnonzero(np.abs(np.diff(a, axis=0)).sum(1) > 0) + 1
    assert len(moved) and set(s.index[moved].weekday) == {day}
    s2 = s.copy()
    s2.iloc[30:] *= -1
    assert np.array_equal(a[:30], G.phased(s2, day=day)[:30])
