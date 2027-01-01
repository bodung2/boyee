"""요일을 나눠 갈아타기: 월요일이면 지금과 같고, 다른 요일도 미래 점수를 쓰지 않는지."""
import numpy as np
import pandas as pd
import pytest

from perp_bot import dfinal as G


def _score():
    ix = pd.date_range("2026-01-05", periods=60, tz="UTC")
    return pd.DataFrame(np.random.default_rng(0).normal(size=(60, 12)), index=ix, columns=[f"C{i}" for i in range(12)])


def test_monday_phase_is_the_codex_rule():
    s = _score()
    assert np.array_equal(G.phased(s), G.weekly(s))


@pytest.mark.parametrize("day", range(7))
def test_trades_only_on_its_day_and_never_looks_ahead(day):
    s = _score()
    a = G.phased(s, day=day)
    moved = np.flatnonzero(np.abs(np.diff(a, axis=0)).sum(1) > 0) + 1
    assert len(moved) and set(s.index[moved].weekday) == {day}
    s2 = s.copy()
    s2.iloc[30:] *= -1
    assert np.array_equal(a[:30], G.phased(s2, day=day)[:30])


def test_spread_moves_a_seventh_each_day():
    """매일 갈아타는 양이 월요일에 한꺼번에 갈아타는 것의 7분의 1 이하이고, 요일 평균과 같다."""
    s = _score()
    a = G.spread(s)
    assert np.allclose(a, np.mean([G.phased(s, day=d) for d in range(7)], axis=0))
    day = np.abs(np.diff(a, axis=0)).sum(1)[10:]
    assert (day > 0).all() and day.max() <= 2 / 7 + 1e-9             # 롱 .5 + 숏 .5를 전부 뒤집어도 2
    assert np.allclose(a[10:].sum(1), 0) and (np.abs(a).sum(1) <= 1 + 1e-9).all()


def test_gate_turns_each_part_off_on_its_own_day():
    s = _score()
    gate = pd.Series(np.arange(60) < 28, s.index)                     # 28일째(월요일)부터 상승장 아님
    left = np.abs(G.spread(s, True, gate)).sum(1)
    assert np.allclose(left[27:36], [1, 6 / 7, 5 / 7, 4 / 7, 3 / 7, 2 / 7, 1 / 7, 0, 0])
