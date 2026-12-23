"""화면 성적만 전체 기간 펀딩으로: 옛 펀딩 붙이기, 주문 비중은 그대로, 실패해도 주문 계산은 계속."""
import pandas as pd
import pytest

from perp_bot import multi as M
from perp_bot.lab import hl_ctx as H


class Bot:
    """펀딩을 2026-01-10 15시부터만 가진 봇 자료."""
    s = pd.Series(1e-5, index=pd.date_range("2026-01-10 15:00", periods=100, freq="h", tz="UTC"))

    def bars(self, *a):
        return {}

    def fund(self, u):
        return {"BTC": self.s, "MATIC": self.s, "NOPE": self.s}


def test_old_funding_is_joined_without_gap_or_double_count():
    past = H.past_funding()
    got = H.FullFundCtx(Bot()).fund("broad")
    for k, name in (("BTC", "BTC"), ("MATIC", "POL")):
        d = got[k].resample("D").sum(min_count=1)
        assert got[k].index.is_monotonic_increasing and got[k].index.is_unique
        assert d.index[0] == past[name].dropna().index[0]
        assert d.loc["2026-01-10"] == pytest.approx(past[name].loc["2026-01-10"])     # 덜 찬 첫날은 옛 자료 하루 합계
        assert d.loc["2026-01-11"] == pytest.approx(24e-5)                            # 그다음부터 봇 자료
    assert got["NOPE"] is Bot.s


def _fake(full_stats, boom=False):
    class Ctx:
        def full_fund(self):
            if boom:
                raise RuntimeError("x")
            return "full"
    calls = []

    def plans(keys, ctx, guard=True):
        calls.append((ctx == "full", guard))
        full = ctx == "full"
        return {"strats": {"d15": {"stats": full_stats if full else {"sharpe": 1}, "weights": {"BTC": 9 if full else .1}}}}
    return Ctx(), plans, calls


def test_only_stats_come_from_full_history(monkeypatch):
    ctx, fake, calls = _fake({"sharpe": 2})
    monkeypatch.setattr(M, "_plans", fake)
    v = M.plans(["d15"], ctx)["strats"]["d15"]
    assert v["stats"] == {"sharpe": 2} and v["weights"] == {"BTC": .1}
    assert calls == [(False, True), (True, False)]        # 주문용은 수집 장애 검사, 성적용은 검사 없음


@pytest.mark.parametrize("stats,boom", [({}, False), ({"sharpe": 2}, True)])
def test_failure_keeps_recent_stats_and_orders(monkeypatch, stats, boom):
    ctx, fake, _ = _fake(stats, boom)
    monkeypatch.setattr(M, "_plans", fake)
    v = M.plans(["d15"], ctx)["strats"]["d15"]
    assert v["stats"] == {"sharpe": 1} and v["weights"] == {"BTC": .1}


def test_order_guard_error_still_stops(monkeypatch):
    from perp_bot.dfinal import InputError

    def boom(*a, **k):
        raise InputError("장애")
    monkeypatch.setattr(M, "_plans", boom)
    with pytest.raises(InputError):
        M.plans(["d15"], object())
