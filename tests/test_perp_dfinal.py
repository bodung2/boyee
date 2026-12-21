"""전략5(D 자동 전환 · 상위 15개 · 코인당 30%): 목표가 유한하고 코인당 ±0.30·합계 3배 이하, 주간 모드, 수집 장애 멈춤,
그리고 (하이퍼리퀴드 자료가 있으면) Codex 명세서의 검증 사례와 0.00001 안으로 같은지."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_strategy_lab import FakeCtx  # noqa: E402

from perp_bot import dfinal as DF  # noqa: E402
from perp_bot import multi  # noqa: E402

IDX = pd.date_range("2022-06-01", periods=1400, freq="1D", tz="UTC")


@pytest.fixture(scope="module")
def fake():
    ctx = FakeCtx(n=20, idx=IDX)
    return ctx, DF.plan(ctx)


def test_targets_are_capped_and_finite(fake):
    _, p = fake
    T = p["target"]
    assert np.isfinite(T.to_numpy()).all()
    assert T.abs().max().max() <= DF.CAP + 1e-12 and (T.abs().sum(axis=1) <= 3 + 1e-9).all()
    assert T.abs().to_numpy().sum() > 0
    assert T.index[0] == pd.Timestamp(DF.START, tz="UTC")          # 최소 분산 7일 주기의 기준일 고정


def test_weekly_mode_follows_monday_btc_and_holds_for_the_week(fake):
    _, p = fake
    up, mode = p["up"], p["mode_top"]
    mon = up.index.weekday == 0
    assert (mode[mon] == up[mon]).all()                          # 월요일 BTC > 100일 평균이면 TOP15(같으면 ALL: '>' 비교)
    for t in up.index[mon][:-1]:
        week = mode.loc[t:t + pd.Timedelta(days=6)]
        assert week.nunique() == 1                               # 주중엔 BTC가 선을 넘나들어도 모드 유지


def test_top15_only_uses_this_weeks_names(fake):
    ctx, p = fake
    T, mode = p["target"], p["mode_top"]
    data, c, v, q, f = DF.panel(ctx)
    el = p["eligible"]
    q30 = q.rolling(30, min_periods=25).mean().where(el)
    rank = q30.rank(axis=1, ascending=False, method="first")
    top = (rank <= DF.TOP_N).loc[c.index.weekday == 0].reindex(c.index).ffill().eq(True) & el
    on = mode & (c.index >= c.index[300])
    assert ((T[on].abs() > 0) & ~top[on]).sum().sum() == 0      # TOP15 모드면 주간 명단 밖 코인은 목표 0


def test_missing_btc_or_many_coins_stops_trading():
    c = pd.DataFrame({"BTC": [1.0, 1.0], "A": [1.0, np.nan], "B": [1.0, np.nan], "C": [1.0, np.nan], "D": [1.0, 1.0]})
    f = c.notna().astype(float).where(c.notna())
    with pytest.raises(DF.InputError):
        DF.check_inputs(c, f)
    c2 = c.copy()
    c2.loc[1, ["B", "C"]] = 1.0
    DF.check_inputs(c2, c2.notna().astype(float).where(c2.notna()))     # 하나만 빠지면 정상 탈락
    c3 = c2.copy()
    c3.loc[1, "BTC"] = np.nan
    with pytest.raises(DF.InputError):
        DF.check_inputs(c3, c3.notna().astype(float).where(c3.notna()))


def test_strategy_is_selectable_and_explained():
    assert "d15" in multi.STRATS and multi.explain("d15")["groups"]


HL = Path(__file__).resolve().parents[1] / "data" / "lab" / "hl" / "candles"


@pytest.mark.skipif(not (HL / "BTC_1d.pkl").exists(), reason="하이퍼리퀴드 일봉 캐시가 있는 PC·작업 공간에서만")
def test_matches_codex_spec_cases():
    from perp_bot.lab.hl_ctx import HLCtx
    p = DF.plan(HLCtx(), end="2026-11-30")
    T, mode = p["target"], p["mode_top"]
    cases = [("2026-08-24", True, 2.0175768, {"AAVE": .30, "ZEC": .30, "ADA": -0.1901455, "BTC": 0.0309921}),
             ("2026-11-09", False, 0.4154098, {"BTC": -0.0319419, "BCH": 0.0383853, "ZEC": 0.0064435})]
    for d, top, gross, want in cases:
        t = pd.Timestamp(d, tz="UTC")
        assert bool(mode.loc[t]) is top
        assert T.loc[t].abs().sum() == pytest.approx(gross, abs=1e-5)
        for k, w in want.items():
            assert T.loc[t, k] == pytest.approx(w, abs=1e-5)


def test_does_not_use_future_prices(fake):
    ctx, p = fake
    b = FakeCtx(n=20, idx=IDX)
    cut = 1200
    for k in b.d:
        b.d[k] = b.d[k].copy()
        b.d[k].iloc[cut:, :4] *= np.linspace(1, 2, len(b.d[k]) - cut)[:, None]
    q = DF.plan(b)
    t = IDX[cut - 1]
    a1, b1 = p["target"].loc[:t], q["target"].loc[:t]
    assert np.allclose(a1.to_numpy(), b1.to_numpy())
