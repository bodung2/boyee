"""급락 되돌림 조합 찾기: 익절·보유 결과와 칸 제한."""
import numpy as np
import pytest

nb = pytest.importorskip("numba")
from perp_bot.lab import dip_grid as G  # noqa: E402


def test_outcomes_take_profit_and_time_exit():
    o = np.array([10., 10, 10.2, 9, 8, 8]); h = np.array([99., 10.1, 11.5, 9, 8, 8]); cf = np.zeros(6)
    R, H = G.outcomes(o, h, cf, np.array([0]), np.array([1, 3]), np.array([0., .1]), .001)
    assert R[0, 1, 0] == pytest.approx(-.2) and H[0, 1, 0] == 3        # 신호 봉의 고가 99는 쓰지 않는다
    assert R[0, 1, 1] == pytest.approx(.099) and H[0, 1, 1] == 2
    assert R[0, 0, 1] == pytest.approx(.02)                            # 익절에 닿기 전에 보유 시간이 끝남


def test_book_respects_slots_and_same_coin():
    t, s = np.array([0, 0, 1, 5]), np.array([0, 1, 0, 0])
    got = G.book(t, s, np.ones(4), np.full(4, 3), np.ones(4, bool), 1, 2)
    assert list(got) == [0, 3]
