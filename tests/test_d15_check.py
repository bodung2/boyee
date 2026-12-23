"""전략4·5 비교 계산기: 다음 날 체결, 비용(가격으로 달라진 비중 포함), 펀딩 부호, 펀딩 자르기."""
import pandas as pd
import pytest

from perp_bot.lab import d15_check as X
from perp_bot.lab import engine as E

IDX = pd.date_range("2024-01-01", periods=4, tz="UTC")


def test_evaluate_trades_next_day_with_drift_cost_and_funding():
    c = pd.DataFrame({"BTC": [100.0, 110.0, 121.0, 121.0]}, index=IDX)
    f = pd.DataFrame({"BTC": [0.0, 0.001, 0.0, 0.0]}, index=IDX)
    t = pd.DataFrame({"BTC": [0.5, 0.5, 0.0, 0.0]}, index=IDX)
    k = E.side_cost("BTC")
    got = X.evaluate(t, c, f)["BTC"].tolist()
    assert got[0] == 0                                                   # 첫날 정한 비중은 다음 날부터
    assert got[1] == pytest.approx(0.5 * (0.1 - 0.001) - 0.5 * k)        # 롱은 양수 펀딩을 낸다
    assert got[2] == pytest.approx(0.5 * 0.1 - 0.05 * k)                 # 오른 만큼 되돌려 맞추는 비용
    assert got[3] == pytest.approx(-0.55 * k)
    twice = X.evaluate(t, c, f, 2)["BTC"]
    assert twice.iloc[3] == pytest.approx(-1.1 * k)


def test_short_fund_keeps_only_recent_days():
    s = pd.Series(0.0, index=pd.date_range("2024-01-01", periods=24 * 30, freq="h", tz="UTC"))

    class Ctx:
        def fund(self, u):
            return {"BTC": s}
    got = X.ShortFund(Ctx(), days=10).fund("broad")["BTC"]
    assert got.index[0] == s.index[-1] - pd.Timedelta(days=10) and got.index[-1] == s.index[-1]


def test_drawdown_counts_a_loss_on_the_first_day():
    r = pd.Series([-0.2] + [0.0] * 40, index=pd.date_range("2024-01-01", periods=41, tz="UTC"))
    assert X.stats(r)["mdd"] == pytest.approx(-0.2)
