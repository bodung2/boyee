"""장세 나누기 실험: 미래를 보지 않는지, 진짜 법칙이 있고 자료가 넉넉하면 찾아내는지."""
import numpy as np
import pytest

from perp_bot.lab import regimes as G


@pytest.mark.parametrize("mode", ["고르기", "당기기"])
def test_policy_uses_only_past(mode):
    g = np.random.default_rng(0)
    z, s = g.normal(0, .01, (800, 5)), g.integers(0, 4, 800)
    a, _ = G.policy(z, s, 4, mode, 200)
    z2, s2 = z.copy(), s.copy()
    z2[600:], s2[600:] = z2[600:] + .05, 0
    b, _ = G.policy(z2, s2, 4, mode, 200)
    assert np.allclose(a[:400], b[:400]) and not np.allclose(a[400:], b[400:])


def test_policy_finds_a_real_law():
    g = np.random.default_rng(1)
    s = np.repeat(g.integers(0, 2, 400), 10)
    st = np.r_[0, s[:-1]]
    z = g.normal(0, .01, (4000, 4))
    z[:, 0] += np.where(st == 1, .003, -.003)
    z[:, 1] -= np.where(st == 1, .003, -.003)
    assert G.sh(G.policy(z, s, 2, "고르기", 365)[0]) > G.sh(G.policy(z, s * 0, 1, "고르기", 365)[0]) + 2
