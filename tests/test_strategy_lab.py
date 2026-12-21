"""전략 실험실: 비용·펀딩·손절 계산이 맞는지, 신호가 미래를 안 쓰는지, 결과 화면이 만들어지는지(네트워크 없이)."""
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from perp_bot.lab import engine as E
from perp_bot.lab import evaluate as V
from perp_bot.lab import ind
from perp_bot.lab import strategies as S

IDX = pd.date_range("2022-06-01", periods=1000, freq="1D", tz="UTC")     # 2024-01-01을 사이에 둔다


def _bars(drift=0.0, vol=0.03, seed=0, idx=IDX):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(drift, vol, len(idx))))
    open_ = np.r_[close[0], close[:-1]]
    hi = np.maximum(open_, close) * (1 + abs(rng.normal(0, vol / 3, len(idx))))
    lo = np.minimum(open_, close) * (1 - abs(rng.normal(0, vol / 3, len(idx))))
    v = rng.uniform(50, 150, len(idx))
    return pd.DataFrame({"open": open_, "high": hi, "low": lo, "close": close, "volume": v,
                         "quote_volume": v * close, "taker_buy_volume": v * rng.uniform(0.3, 0.7, len(idx))}, index=idx)


class FakeCtx(S.Ctx):
    """네트워크 대신 만든 시세를 돌려준다."""

    def __init__(self, n=10, idx=IDX):
        super().__init__(refresh=False)
        self.d = {f"C{i}": _bars(0.002 * (i % 3 - 1), seed=i, idx=idx) for i in range(n)}
        self.d["BTC"] = _bars(0.001, seed=99, idx=idx)
        f_idx = pd.date_range(idx[0], idx[-1], freq="8h", tz="UTC")
        self.f = {k: pd.Series(np.random.default_rng(1).normal(1e-4, 1e-4, len(f_idx)), index=f_idx) for k in self.d}

    def universe(self, u):
        return tuple(self.d) if u in ("broad", "majors", "carry", "bot") else (("BTC",) if u == "btc" else tuple(u))

    def bars(self, tf, u):
        return {k: self.d[k] for k in self.universe(u) if k in self.d}

    def fund(self, u):
        return {k: self.f[k] for k in self.universe(u) if k in self.f}

    def hl_fund(self, u):
        return self.fund(u)

    def spot(self, tf, u):
        return {k: v * 1.0 for k, v in self.bars(tf, u).items()}


def test_costs_and_funding_signs():
    df = _bars(0.0, seed=1)
    w = pd.Series(0.0, index=df.index)
    w.iloc[100:200] = 1.0                     # 100번째 종가에 롱, 199번째 종가에 정리
    f = pd.Series(0.001, index=df.index)      # 매일 0.1% 펀딩(롱이 낸다)
    r = E.run_weights({"BTC": df}, {"BTC": w}, {"BTC": f})
    assert r.cost.sum() == pytest.approx(2 * E.side_cost("BTC"))          # 들어갈 때·나올 때
    assert r.funding.sum() == pytest.approx(0.001 * 100)                     # 들고 있던 100일
    ret = df["close"].pct_change()
    assert r.gross.sum() == pytest.approx(ret.iloc[101:201].sum())          # 다음 봉부터 수익
    rs = E.run_weights({"BTC": df}, {"BTC": -w}, {"BTC": f})
    assert rs.funding.sum() == pytest.approx(-0.001 * 100)                   # 숏은 받는다
    assert len(r.trades) == 1 and r.trades["bars"].iloc[0] == 100


def test_bracket_stop_first_and_gap():
    idx = pd.date_range("2024-01-01", periods=6, freq="1D", tz="UTC")
    df = pd.DataFrame({"open": [100, 100, 100, 100, 100, 100], "high": [101, 101, 120, 101, 101, 101],
                       "low": [99, 99, 80, 99, 99, 99], "close": [100] * 6}, index=idx, dtype=float)
    ent = np.array([True, False, False, False, False, False])
    side = np.array([1, 0, 0, 0, 0, 0])
    t = E.bracket(df, ent, side, np.full(6, 90.0), np.full(6, 110.0), 4)
    assert t[0][5] == "손절" and t[0][4] == 90.0 and t[0][1] == 2       # 같은 봉에 둘 다 닿으면 손절 먼저
    df2 = df.copy()
    df2.loc[idx[2], ["open", "low", "high"]] = [85.0, 84.0, 86.0]          # 손절 아래로 갭
    t2 = E.bracket(df2, ent, side, np.full(6, 90.0), np.full(6, 110.0), 4)
    assert t2[0][4] == 85.0                                                  # 시가로 체결
    t3 = E.bracket(df, ent, side, np.full(6, np.nan), np.full(6, np.nan), 2)
    assert t3[0][5] == "시간 종료" and t3[0][1] == 2


def test_fractals_are_known_only_after_confirmation():
    df = _bars(seed=3)
    up, dn = ind.fractals(df)
    bumped = df.copy()
    bumped.iloc[601:, :4] *= 1.5
    up2, dn2 = ind.fractals(bumped)
    assert up.iloc[600] == pytest.approx(up2.iloc[600]) and dn.iloc[600] == pytest.approx(dn2.iloc[600])


@pytest.mark.parametrize("key", ["tr_tsmom", "tr_donchian", "mr_rsi2", "sw_pullback", "pt_fractal", "pt_alligator",
                                 "pt_inside", "fd_xs", "xs_mom", "fd_carry", "sp_trend"])
def test_strategies_do_not_use_future(key):
    """미래 가격을 크게 바꿔도 그 전날까지의 손익은 그대로여야 한다."""
    spec = next(s for s in S.SPECS if s.key == key)
    p = spec.grid[0]
    a = FakeCtx()
    b = FakeCtx()
    cut = 700
    for k in b.d:
        b.d[k] = b.d[k].copy()
        b.d[k].iloc[cut:, :4] *= np.linspace(1, 3, len(b.d[k]) - cut)[:, None]
    ra, rb = spec.fn(a, **p), spec.fn(b, **p)
    t = IDX[cut - 2]
    na, nb = ra.net(1.0), rb.net(1.0)
    if spec.fn in (S.pt_inside,):          # 거래형은 정리한 날에 손익이 잡히므로 그 전에 끝난 거래만 비교
        ta, tb = ra.trades, rb.trades
        ta = ta[ta["exit"] < t]
        tb = tb[tb["exit"] < t]
        assert len(ta) == len(tb) and np.allclose(ta["ret"].values, tb["ret"].values)
    else:
        assert np.allclose(na[na.index <= t].values, nb[nb.index <= t].values)


def test_spot_trend_is_long_only_cash_in_bear_and_never_borrows(monkeypatch):
    """현물 전략4: 롱만, 합계 1배 이하, BTC가 100일 평균 아래면 전부 현금, 펀딩 없음."""
    ctx = FakeCtx()
    got = {}
    real = S.run_weights

    def spy(data, w, *a, **kw):
        got["w"], got["fund"] = w, a[0] if a else kw.get("fund")
        return real(data, w, *a, **kw)
    monkeypatch.setattr(S, "run_weights", spy)
    res = S.sp_trend(ctx, tv=0.6)
    W = pd.DataFrame(got["w"]).fillna(0.0)
    assert got["fund"] is None and not res.vol_target and res.funding.abs().sum() == 0
    assert (W >= 0).all().all() and (W.sum(axis=1) <= 1 + 1e-9).all() and W.to_numpy().sum() > 0
    b = ctx.d["BTC"]["close"]
    down = (b <= b.rolling(100).mean()).reindex(W.index).fillna(True)
    assert (W[down].sum(axis=1) == 0).all()


def test_evaluate_runs_end_to_end_and_page_renders(tmp_path, monkeypatch):
    from market_dashboard import lab_html

    ctx = FakeCtx()
    res = V.run(ctx, only=["tr_tsmom", "xs_mom", "fd_carry"])
    keys = {r["key"] for r in res["strategies"] if r.get("ok")}
    assert {"tr_tsmom", "xs_mom", "fd_carry"} <= keys
    for r in res["strategies"]:
        assert r["status"] in ("good", "watch", "drop") and r["checks"] and r["insights"]
        assert r["curve"]["t"] and len(r["variants"]) == len(next(s for s in S.SPECS if s.key == r["key"]).grid)
    path = V.save(res, tmp_path / "results.json")
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["log"] and all(x["kind"] == "new" for x in saved["log"])
    # 두 번째 저장: 같은 판정이면 새 기록 없음, 주간 기록은 날짜별로 하나
    V.save(V.run(ctx, only=["tr_tsmom", "xs_mom", "fd_carry"]), path)
    again = json.loads(path.read_text(encoding="utf-8"))
    assert len(again["log"]) == len(saved["log"]) and len(again["history"]) == 1
    out = lab_html.build(tmp_path, path)
    html = out.read_text(encoding="utf-8")
    assert "전략 실험실" in html and "신호가 아니며" in html
    assert html.count("</script>") == html.count("<script")     # 결과 글자가 스크립트를 끊지 못한다


def test_lab_tab_private_or_locked(monkeypatch):
    from market_dashboard import nav
    monkeypatch.delenv("MARKET_LAB_TAB", raising=False)
    monkeypatch.delenv("MARKET_LAB_URL", raising=False)
    assert "lab.html" not in nav.bar("index.html") and "전략 실험실" not in nav.bar("index.html")
    monkeypatch.setenv("MARKET_LAB_TAB", "1")
    assert 'href="lab.html"' in nav.bar("index.html")
    # 공개 사이트: 결과 파일 대신 '나만' 웹앱 주소로만 간다
    monkeypatch.delenv("MARKET_LAB_TAB")
    monkeypatch.setenv("MARKET_LAB_URL", "https://script.google.com/macros/s/abc/exec")
    bar = nav.bar("index.html")
    assert 'href="https://script.google.com/macros/s/abc/exec?page=lab"' in bar and "lab.html" not in bar
    monkeypatch.setenv("MARKET_LAB_URL", "https://example.com/x")  # 구글 웹앱 주소가 아니면 무시
    assert "전략 실험실" not in nav.bar("index.html")


def test_lab_page_for_webapp_links_to_public_site_and_uploads(tmp_path, monkeypatch):
    from market_dashboard import lab_html, nav
    monkeypatch.delenv("MARKET_LAB_TAB", raising=False)
    monkeypatch.delenv("MARKET_LAB_URL", raising=False)
    html = lab_html.render({"strategies": []}, base=nav.PUBLIC_URL)
    assert f'href="{nav.PUBLIC_URL}index.html" target="_top"' in html
    assert 'href="#" target="_top" class="on"' in html
    src = tmp_path / "results.json"
    src.write_text(json.dumps({"strategies": []}), encoding="utf-8")
    sent = []

    def send(url, body, ctype, method, token):
        sent.append((url, method, body))
        return {"id": "F1"}
    assert lab_html.upload(src, tmp_path / "drive.json", token="T", send=send) == "F1"
    assert b"strategy_lab.html" in sent[0][2] and b'target="_top"' in sent[0][2]
    gs = (Path(__file__).resolve().parents[1] / "webapp" / "Code.gs").read_text(encoding="utf-8")
    assert f"const LAB_FILE = '{lab_html.DRIVE_FILE}';" in gs and "page === 'lab'" in gs


def test_verdict_rules():
    m = {"ok": True, "is": {"sharpe": 1.0}, "oos": {"sharpe": 1.5, "t": 2.5}, "oos_2x": 1.0,
         "coins": {"n": 10, "pos": 7, "top": "A", "drop_top_sharpe": 1.2}}
    assert V.verdict(m)[0] == "good"
    m2 = dict(m, coins={"n": 10, "pos": 7, "top": "A", "drop_top_sharpe": 0.1})
    assert V.verdict(m2)[0] == "watch"                # 한 코인 덕
    m3 = dict(m, oos={"sharpe": -0.2, "t": -0.3})
    assert V.verdict(m3)[0] == "drop"
    m4 = dict(m, fwd={"days": 120, "sharpe": -1.0})
    assert V.verdict(m4)[0] == "watch"                # 등록 뒤 성적이 나쁘면 한 단계 내림


def test_josa_follows_final_consonant():
    assert V.josa("펀딩비 매매", "이", "가") == "가"
    assert V.josa("단타(스캘핑)", "이", "가") == "이"


def test_combo_does_not_lever_up_carry_and_joins_late_members():
    idx = pd.date_range("2021-01-01", "2025-06-30", freq="D", tz="UTC")
    rng = np.random.default_rng(1)
    trend = pd.Series(rng.normal(0.001, 0.03, len(idx)), index=idx)
    trend2 = pd.Series(rng.normal(0.001, 0.03, len(idx)), index=idx)
    carry = pd.Series(0.0002, index=idx[idx >= pd.Timestamp("2023-05-01", tz="UTC")])  # 거의 안 흔들리는 차익, 늦게 시작

    def row(key, vt):
        return {"key": key, "name": key, "ok": True, "is": {"sharpe": 1.0}, "oos": {"sharpe": 1.0},
                "vol_target": vt, "variants": [{"is_trades": 50}]}
    c = V.combine([row("a", True), row("b", True), row("c", False)], {"a": trend, "b": trend2, "c": carry})
    assert c["curve"]["t"][0] < "2021-02-01"  # 늦게 시작하는 매매법을 기다리지 않는다
    assert c["oos"]["cagr"] < 5  # 차익거래를 10배로 키웠다면 터무니없는 수익이 나온다


def test_first_run_log_is_one_line():
    new = {"updated": "2026-12-10 09:00", "strategies": [
        {"key": k, "name": k, "ok": True, "status": "drop", "status_name": "버림", "oos": {"sharpe": 0}, "chosen": "x"}
        for k in ("a", "b", "c")]}
    out = V.merge_history(new, None)
    assert len(out["log"]) == 1 and "3개" in out["log"][0]["text"]


def test_hl_xs_longs_low_funding_and_collects_it():
    """하이퍼리퀴드 재검증: 펀딩 낮은 코인 롱·높은 코인 숏, 가격이 그대로면 펀딩만 받고 비용만 낸다. 상장 폐지는 정리."""
    import numpy as np
    import pandas as pd
    from perp_bot.lab import hl_xs as H
    idx = pd.date_range("2024-01-01", periods=120, freq="D", tz="UTC")
    coins = [f"C{i}" for i in range(12)]
    close = pd.DataFrame(100.0, index=idx, columns=coins)
    close.loc[idx[90]:, "C11"] = np.nan                       # 가장 펀딩 높은 코인이 중간에 상장 폐지
    fund = pd.DataFrame({c: (i - 5.5) * 1e-4 for i, c in enumerate(coins)}, index=idx)
    P = {"close": close, "fund": fund, "ntl30": pd.DataFrame(1e9, index=idx, columns=coins),
         "age": pd.DataFrame(np.arange(120)[:, None].repeat(12, 1) + 100, index=idx, columns=coins)}
    p = H.Params(look=3, frac=0.2, fee=0.0, max_lev=1.0, target_vol=10.0)
    W = H.targets(P, p)
    assert (W.index.dayofweek == 0).all()
    first = W.iloc[0]
    assert set(first[first > 0].index) == {"C0", "C1"} and set(first[first < 0].index) == {"C10", "C11"}
    res = H.simulate(P, p)
    rep = H.report(res)
    assert rep["price_usd"] == 0 and rep["funding_usd"] > 0 and 0 < rep["cost_usd"] < 5
    assert any(why == "폐지 정리" and c == "C11" for _, c, why, _ in res["trades"])


def test_hl_xs_momentum_longs_recent_winners():
    import numpy as np
    import pandas as pd
    from perp_bot.lab import hl_xs as H
    idx = pd.date_range("2024-01-01", periods=60, freq="D", tz="UTC")
    coins = [f"C{i}" for i in range(10)]
    close = pd.DataFrame({c: 100 * (1 + 0.002 * (i - 4.5)) ** np.arange(60) for i, c in enumerate(coins)}, index=idx)
    P = {"close": close, "fund": pd.DataFrame(0.0, index=idx, columns=coins),
         "ntl30": pd.DataFrame(1e9, index=idx, columns=coins),
         "age": pd.DataFrame(100, index=idx, columns=coins)}
    first = H.targets(P, H.Params(signal="mom", look=14)).iloc[0]
    assert set(first[first > 0].index) == {"C8", "C9"} and set(first[first < 0].index) == {"C0", "C1"}


def test_hl_ctx_maps_names_and_combos_use_only_past():
    import numpy as np
    import pandas as pd
    from perp_bot.lab import hl_check
    from perp_bot.lab.hl_ctx import HLCtx
    idx = pd.date_range("2023-01-01", periods=400, freq="D", tz="UTC")
    df = pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0}, index=idx)
    ctx = HLCtx(candles={"BTC": df, "POL": df, "kPEPE": df.iloc[:100]})
    got = ctx.bars("1d", ["BTC", "MATIC", "PEPE", "LUNA"])
    assert set(got) == {"BTC", "MATIC"}            # 이름 맞춤, 200봉 미만·없는 코인은 뺀다
    assert ctx.bars("4h", ["BTC"]) == {}
    # 섞기: 마지막 날 수익을 바꿔도 그 전 날들의 결과는 그대로(미래를 안 본다)
    rng = np.random.default_rng(0)
    R = pd.DataFrame(rng.normal(0.001, 0.02, (400, len(hl_check.CHOSEN))), index=idx, columns=list(hl_check.CHOSEN))
    btc = pd.Series(np.linspace(100, 200, 400), index=idx)
    a = hl_check.combos(R, btc)
    R2 = R.copy()
    R2.iloc[-1] = 0.5
    b = hl_check.combos(R2, btc)
    for k in a:
        pd.testing.assert_series_equal(a[k].iloc[:-1], b[k].iloc[:-1])


def test_contra_runner_costs_funding_and_no_lookahead():
    import numpy as np
    import pandas as pd
    from perp_bot.lab import contra as K
    idx = pd.date_range("2024-01-01", periods=100, freq="D", tz="UTC")
    close = pd.DataFrame({"A": np.linspace(100, 200, 100), "B": 100.0}, index=idx)
    P = {"close": close, "fund": pd.DataFrame({"A": 0.001, "B": 0.0}, index=idx),
         "ntl30": pd.DataFrame(1e9, index=idx, columns=["A", "B"]), "age": pd.DataFrame(500, index=idx, columns=["A", "B"])}
    W = pd.DataFrame(0.0, index=idx, columns=["A", "B"])
    W.loc[idx[10]:, "A"] = 1.0
    d = K.run(P, W)
    assert d["net"].iloc[10] == 0 and d["cost"].iloc[11] == pytest.approx(1.0 * (K.H.TAKER + 0.0001))
    assert d["fund"].iloc[12] == pytest.approx(-0.001) and d["price"].iloc[12] > 0     # 롱은 양수 펀딩을 낸다
    # 이벤트형: 신호 다음 날부터 hold일
    sig = pd.DataFrame(False, index=idx, columns=["A", "B"])
    sig.iloc[5, 0] = True
    e = K.event(sig, 3, -1.0, max_coins=1)
    assert list(e["A"].iloc[4:9]) == [0, -1, -1, -1, 0]


def _pat_panel(n=200, seed=0):
    import numpy as np
    import pandas as pd
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2023-01-01", periods=n, freq="D", tz="UTC")
    cols = [f"C{i}" for i in range(12)]
    close = pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(0, 0.03, (n, 12)), axis=0)), index=idx, columns=cols)
    op = close.shift(1).fillna(close)
    hi = np.maximum(op, close) * (1 + rng.uniform(0, 0.02, (n, 12)))
    lo = np.minimum(op, close) * (1 - rng.uniform(0, 0.02, (n, 12)))
    one = pd.DataFrame(1.0, index=idx, columns=cols)
    return {"open": op, "high": hi, "low": lo, "close": close, "volume": one * 1e6, "ntl1": one * 1e8,
            "ntl30": one * 1e8, "fund": one * 0.0, "age": one * 500}


def test_patterns_no_lookahead_and_weight_limits():
    """프랙탈·패턴 매매: 미래 값을 바꿔도 그 전날까지의 비중은 그대로, 한쪽 합 ≤ 1."""
    import numpy as np
    from perp_bot.lab import patterns as PT
    P = _pat_panel()
    cut = 150
    P2 = {k: v.copy() for k, v in P.items()}
    for k in ("open", "high", "low", "close"):
        P2[k].iloc[cut:] = P2[k].iloc[cut:] * 3.0           # 뒤쪽 값을 크게 바꾼다
    for key, (_, fn, grid) in PT.STRATS.items():
        p = dict(grid[0])
        if key == "analog":
            continue                                          # 도서관이 2000개를 넘어야 해서 아래에서 따로
        a, b = fn(P, **p), fn(P2, **p)
        assert np.allclose(a.iloc[:cut].fillna(0).to_numpy(), b.iloc[:cut].fillna(0).to_numpy()), key
        assert (a.clip(lower=0).sum(axis=1) <= 1 + 1e-9).all() and (a.clip(upper=0).sum(axis=1) >= -1 - 1e-9).all(), key


def test_fractal_levels_confirm_late():
    import pandas as pd
    from perp_bot.lab import patterns as PT
    idx = pd.date_range("2024-01-01", periods=9, freq="D", tz="UTC")
    h = pd.DataFrame({"A": [1, 2, 3, 9, 3, 2, 1, 1, 1.0]}, index=idx)
    up, _ = PT.fractal_levels({"high": h, "low": h}, 2)
    assert up["A"].iloc[4] != 9 and up["A"].iloc[5] == 9       # 3번째 날 고점은 2봉 뒤(5번째)에야 알려진다


def test_analog_uses_only_finished_outcomes():
    import numpy as np
    from perp_bot.lab import patterns as PT
    P = _pat_panel(n=700, seed=1)
    cut = 600
    P2 = {k: v.copy() for k, v in P.items()}
    P2["close"].iloc[cut:] = P2["close"].iloc[cut:] * 2.0
    a, b = PT.analog(P, K=20, min_lib=200), PT.analog(P2, K=20, min_lib=200)
    assert (a.abs().sum(axis=1) > 0).any()
    assert np.allclose(a.iloc[:cut].to_numpy(), b.iloc[:cut].to_numpy())


def test_lab_summary_for_webapp():
    """웹앱 🧪 탭 요약: 판정 순 정렬·곡선 줄이기·채택 가능 여부와 이유."""
    from perp_bot.lab import summary

    def row(key, status, sharpe, n=300):
        return {"key": key, "name": key, "family": "trend", "tf": "1d", "ok": True, "status": status,
                "status_name": status, "oos": {"sharpe": sharpe}, "vt_oos": {"cagr": 0.1, "mdd": -0.2},
                "curve": {"t": [str(i) for i in range(n)], "v": [1 + i / n for i in range(n)]}}
    res = {"updated": "2026-12-19", "families": [{"key": "trend", "name": "추세"}],
           "memo": {"date": "2026-12-10", "lines": ["한 줄"]},
           "combo": {"members": [{"key": "tr_ma", "name": "이동평균"}], "is": {"sharpe": 1.5}, "oos": {"sharpe": 1.6},
                     "avg_corr": 0.2, "years": {"2024": 0.3}, "member_oos": {"tr_ma": 0.4},
                     "curve": {"t": [str(i) for i in range(500)], "v": [1.0] * 500}},
           "strategies": [row("tr_ma", "watch", 0.4), row("tr_tsmom", "good", 0.9), row("fd_carry", "good", 3.0),
                          {"key": "bad", "ok": False}]}
    out = summary.build(res)
    assert [r["key"] for r in out["strategies"]] == ["fd_carry", "tr_tsmom", "tr_ma"]
    assert out["counts"] == {"good": 2, "watch": 1, "drop": 0}
    by = {r["key"]: r for r in out["strategies"]}
    assert by["tr_tsmom"]["adoptable"] and not by["tr_tsmom"]["why_not"]
    assert not by["fd_carry"]["adoptable"] and by["fd_carry"]["why_not"]
    c = by["tr_ma"]["curve"]
    assert len(c["v"]) <= 110 and c["v"][0] == 1 and c["t"][-1] == "299"
    assert by["tr_ma"]["family_name"] == "추세"
    assert {b["key"] for b in out["builtin"]} >= {"regime"}
    assert out["memo"] == ["한 줄"] and out["memo_date"] == "2026-12-10"
    cb = out["combo"]
    assert cb["oos"]["sharpe"] == 1.6 and cb["member_oos"] == {"tr_ma": 0.4} and len(cb["curve"]["v"]) <= 90


def _model_panel(n=520, k=20, seed=3):
    import numpy as np
    import pandas as pd
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2022-01-01", periods=n, freq="D", tz="UTC")
    cols = ["BTC"] + [f"C{i}" for i in range(k - 1)]
    mkt = rng.normal(0, 0.02, (n, 1))
    close = pd.DataFrame(100 * np.exp(np.cumsum(mkt + rng.normal(0, 0.02, (n, k)), axis=0)), index=idx, columns=cols)
    one = pd.DataFrame(1.0, index=idx, columns=cols)
    return {"close": close, "volume": one * 1e6, "ntl1": one * 1e8 * (1 + rng.uniform(0, 1, (n, k))),
            "ntl30": one * 1e8, "fund": one * 1e-4 * rng.normal(0, 1, (n, k)), "age": one * 500}


def test_math_models_no_lookahead_and_weight_limits():
    """수학 모델: 뒤쪽 가격·펀딩을 바꿔도 그 전날까지의 비중·점수는 그대로, 롱·숏 합 각각 ≤ 1."""
    import numpy as np
    from perp_bot.lab import models as MD
    P = _model_panel()
    cut = 430
    rng = np.random.default_rng(9)
    P2 = {k: v.copy() for k, v in P.items()}
    P2["close"].iloc[cut:] = P2["close"].iloc[cut:] * np.exp(np.cumsum(rng.normal(0, 0.05, P2["close"].iloc[cut:].shape), axis=0))
    P2["fund"].iloc[cut:] = 0.01
    for key, (_, fn, grid) in MD.STRATS.items():
        for p in grid[:2]:
            a, b = fn(P, **p), fn(P2, **p)
            assert np.allclose(a.iloc[:cut].to_numpy(), b.iloc[:cut].to_numpy(), equal_nan=True), (key, p)
            sa, sb = a.attrs.get("score"), b.attrs.get("score")
            if sa is not None:
                assert np.allclose(sa.iloc[:cut].to_numpy(float), sb.iloc[:cut].to_numpy(float), equal_nan=True), (key, p)
            assert (a.clip(lower=0).sum(axis=1) <= 1 + 1e-9).all() and (a.clip(upper=0).sum(axis=1) >= -1 - 1e-9).all(), key
    assert (MD.ridge(P).abs().sum(axis=1) > 0).any() and (MD.pca(P).abs().sum(axis=1) > 0).any()


def test_math_models_find_planted_signals():
    """심어 둔 규칙을 찾는지: 칼만은 꾸준히 오르는 코인을 롱, IC는 완벽한 점수에서 1."""
    import numpy as np
    import pandas as pd
    from perp_bot.lab import models as MD
    P = _model_panel()
    P["close"]["C0"] = 100 * np.exp(np.arange(len(P["close"])) * 0.01)
    W = MD.kalman(P)
    assert W["C0"].iloc[-1] > 0
    fwd = P["close"].shift(-1) / P["close"] - 1
    assert MD.ic(fwd, P)["ic"] == pytest.approx(1.0)
    assert MD.ic(-fwd, P)["ic"] == pytest.approx(-1.0)
    x = np.r_[np.random.default_rng(0).normal(-0.02, 0.01, 300), np.random.default_rng(1).normal(0.02, 0.01, 300)]
    mu, var, A, pi = MD._hmm_em(x)
    assert sorted(np.round(mu, 2)) == [-0.02, 0.02] and A[0, 0] > 0.9
