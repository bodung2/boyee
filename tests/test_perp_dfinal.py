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


def _day(cols, last="2026-12-20"):
    ix = pd.date_range(end=last, periods=3, freq="1D", tz="UTC")
    c = pd.DataFrame(1.0, index=ix, columns=cols)
    return c, c.copy(), c.copy(), pd.DataFrame(24, index=ix, columns=cols)


NOW = "2026-12-21 00:15"          # 기준 시각 → 어제 = 12-20


def test_inputs_must_reach_yesterday_with_volume_and_funding_hours():
    cols = ["BTC", "A", "B", "D"]
    c, f, v, fh = _day(cols)
    DF.check_inputs(c, f, v=v, fh=fh, asof=NOW, listed=set(cols))           # 다 있으면 통과
    with pytest.raises(DF.InputError, match="어제"):                         # 갱신 실패로 옛 자료만(전부 하루 밀림)
        DF.check_inputs(*[x.iloc[:-1] for x in (c, f)], v=v.iloc[:-1], fh=fh.iloc[:-1], asof=NOW, listed=set(cols))
    c3 = c.copy()
    c3.iloc[-1, 0] = np.nan
    with pytest.raises(DF.InputError, match="BTC"):
        DF.check_inputs(c3, f, v=v, fh=fh, asof=NOW, listed=set(cols))
    fh2 = fh.copy()
    fh2.iloc[-1, 1] = 5                                                      # A: 펀딩 5시간만 → 상장 코인이면 장애
    with pytest.raises(DF.InputError, match="A"):
        DF.check_inputs(c, f, v=v, fh=fh2, asof=NOW, listed=set(cols))
    DF.check_inputs(c, f, v=v, fh=fh2, asof=NOW, listed={"BTC", "B", "D"})   # A 상장 폐지 → 정상 탈락
    v2 = v.copy()
    v2.iloc[-1, 2] = 0.0                                                     # B 거래량 0(코인 하나라도)
    with pytest.raises(DF.InputError, match="B"):
        DF.check_inputs(c, f, v=v2, fh=fh, asof=NOW, listed=set(cols))
    f3 = f.copy()
    f3.iloc[-2:, 1] = np.nan                                                 # A 펀딩 이틀 연속 빠짐 → 그래도 잡는다
    with pytest.raises(DF.InputError, match="A"):
        DF.check_inputs(c, f3, v=v, fh=fh, asof=NOW, listed=set(cols))
    f4 = f.copy()
    f4.iloc[1:, 1] = np.nan                                                  # A 펀딩이 오래(7일 넘게 가정) 빠짐 → 상장이면 멈춤
    with pytest.raises(DF.InputError, match="A"):
        DF.check_inputs(c, f4, v=v, fh=fh, asof=NOW, listed=set(cols))
    DF.check_inputs(c, f4, v=v, fh=fh, asof=NOW, listed={"BTC", "B", "D"})    # 상장 폐지면 정상 탈락
    f2 = f.copy()
    f2.iloc[-1, 3] = np.nan
    with pytest.raises(DF.InputError, match="D"):
        DF.check_inputs(c, f2, v=v, fh=fh, asof=NOW, listed=set(cols))
    # 펀딩 기록이 통째로 없는데 거래되던 상장 코인 → 멈춤(조용히 후보에서 빠지지 않게)
    with pytest.raises(DF.InputError, match="A"):
        DF.check_inputs(c, f.drop(columns="A"), v=v, fh=fh, asof=NOW, listed=set(cols))
    f5, v5 = f.copy(), v.copy()
    f5["A"] = np.nan
    v5.iloc[:-1, 1] = 0.0                       # 거래량 0인 빈 일봉(상장 폐지 기간)만 있던 코인 → 장애 아님
    f5.iloc[-1, 1] = np.nan
    v5.iloc[-1, 1] = 0.0
    DF.check_inputs(c, f5, v=v5, fh=fh, asof=NOW, listed=set(cols))


def test_empty_funding_day_is_missing_not_zero():
    class Ctx:
        def bars(self, *a):
            ix = pd.date_range("2026-12-10", "2026-12-20", freq="1D", tz="UTC")
            return {"BTC": pd.DataFrame({"close": 1.0, "volume": 1.0}, index=ix)}

        def fund(self, *a):
            ix = pd.date_range("2026-12-10", "2026-12-20 23:00", freq="1h", tz="UTC")
            s = pd.Series(0.0001, index=ix)
            return {"BTC": s[s.index.floor("D") != pd.Timestamp("2026-12-15", tz="UTC")]}
    _, c, v, q, f = DF.panel(Ctx())
    assert np.isnan(f.loc["2026-12-15", "BTC"]) and f.loc["2026-12-14", "BTC"] > 0


def test_strategy_is_selectable_and_explained():
    assert "d15" in multi.STRATS and multi.explain("d15")["groups"]


HL = Path(__file__).resolve().parents[1] / "data" / "lab" / "hl" / "candles"


@pytest.mark.skipif(not (HL / "BTC_1d.pkl").exists(), reason="하이퍼리퀴드 일봉 캐시가 있는 PC·작업 공간에서만")
def test_matches_codex_spec_cases(monkeypatch):
    monkeypatch.setattr(DF, "PHASES", (0,))                     # Codex 원안은 월요일에 한꺼번에 갈아탄다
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


def test_today_state_matches_the_order_calculation(fake):
    """화면의 오늘 상태가 주문 계산과 같은 값: 모드, 20일 상승 비율(그 모드 후보 기준), 저변동성 적용·비중, 대상 종목."""
    ctx, p = fake
    s = p["state"]
    data, c, v, q, f = DF.panel(ctx)
    top_now = bool(p["mode_top"].iloc[-1])
    assert s["mode"] == ("TOP15" if top_now else "ALL") and s["btc_up"] == bool(p["up"].iloc[-1])
    el = p["eligible"]
    q30 = q.rolling(30, min_periods=25).mean().where(el)
    rank = q30.rank(axis=1, ascending=False, method="first")
    top = (rank <= DF.TOP_N).loc[c.index.weekday == 0].reindex(c.index).ffill().eq(True) & el
    valid = (top if top_now else el).iloc[-1]
    assert set(s["names"]) == set(valid[valid].index) and (len(s["names"]) <= 15 if top_now else True)
    x = c.pct_change(20, fill_method=None).iloc[-1].where(valid)
    assert s["up20"] == pytest.approx((x > 0).sum() / x.count(), abs=1e-3)
    gate = not s["btc_up"] and s["up20"] >= .3
    assert s["low_on"] == gate and s["group"] == (0 if s["btc_up"] else 2 if gate else 1)
    assert s["low_w"] == (pytest.approx(.2) if gate else 0.0) and s["low_w"] == p["mix"].get("low", 0.0)
    # 오늘 쓰는 묶음의 매매법 몫만 0보다 큼
    grp = multi.explain("d15")["groups"][s["group"]]
    assert {k for k, w in p["mix"].items() if w > 1e-9} <= {x["key"] for x in grp["parts"]}
    assert len(multi.explain("d15")["groups"]) == 3 and grp["parts"][-1]["name"] if s["group"] == 2 else True


def test_low_vol_part_is_named():
    g = multi.explain("d15")["groups"][2]
    assert [x["key"] for x in g["parts"]][-1] == "low" and g["parts"][-1]["name"] == "저변동성 롱숏" and g["parts"][-1]["rule"]


def test_why_tags_explain_each_target_coin(fake):
    """코인별 매수 근거: 오늘 목표가 있는 코인마다 같은 방향의 매매법이 큰 순서로, 오늘 묶음 안의 매매법만."""
    _, p = fake
    t = p["target"].iloc[-1]
    w = p["why"]
    on = {c for c, v in t.items() if v}
    assert set(w) <= on and len(w) >= len(on) * 0.8
    grp = {x["key"] for x in multi.explain("d15")["groups"][p["state"]["group"]]["parts"]}
    for c, lst in w.items():
        sgn = 1 if t[c] > 0 else -1
        assert lst and all(s == sgn and k in grp for k, s, _ in lst)
        shares = [sh for *_, sh in lst]
        assert shares == sorted(shares, reverse=True) and all(sh >= 0.1 for sh in shares)


def test_why_helper_keeps_same_direction_parts_only():
    t = pd.Series({"A": 0.2, "B": -0.1, "C": 0.0})
    contrib = {"x": pd.Series({"A": 0.3, "B": 0.05}), "y": pd.Series({"A": -0.1, "B": -0.2}), "z": pd.Series({"A": 0.01})}
    w = multi.why(contrib, t)
    assert w == {"A": [["x", 1, 0.968]], "B": [["y", -1, 1.0]]}


@pytest.mark.parametrize("key", ["regime", "regime_mv", "parity", "mom_long"])
def test_why_tags_for_other_strategies(fake, key):
    """전략1~4도 코인별 매수 근거가 나오고, 그날 쓰는 매매법에서만 나온다."""
    ctx, _ = fake
    R, W = multi.parts(ctx)
    btc = ctx.bars("1d", ["BTC"])["BTC"]["close"]
    p = multi.plan(key, R, W, btc)
    t = p["target"].iloc[-1]
    on = {c for c, v in t.items() if v}
    assert set(p["why"]) <= on and (bool(p["why"]) == bool(on))
    allowed = {"mom_long": {"xs_mom_long"}, "parity": set(multi.PARTS)}.get(key, set(multi.TREND) | set(multi.CALM))
    for c, lst in p["why"].items():
        assert all(k in allowed and s == (1 if t[c] > 0 else -1) for k, s, _ in lst)
