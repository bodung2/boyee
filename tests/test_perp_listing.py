"""전략7(전략6 + 원화 상장 숏): 상장 찾기, 숏·BTC 짝 체결, 만기·손절, 바꾸기, 주문 장애. 네트워크·실브로커 없음."""
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from perp_bot import bithumb, control, dip, listing, live, multi

T0 = datetime(2026, 12, 2, 1, 0, tzinfo=timezone.utc)
K, K6 = "d15_dip_list", "d15_dip"
RUN = {"mode": "run", "risk": 1.0}


def plans(w, *keys):
    return {"asof": "x", "btc_up": True, "strats": {k: {"name": k, "stats": {}, "weights": w} for k in keys or (K,)}}


class Rig:
    def __init__(self, tmp_path, mp, usd=1000.0, w=None, key=K, venue=None):
        self.t, self.key = T0 + timedelta(minutes=3), key
        self.mids = {"BTC": 50000.0, "AAA": 10.0, "BBB": 2.0, "CCC": 1.0, **{f"N{i}": 1.0 for i in range(12)}}
        mp.setattr(live, "now", lambda: self.t)
        mp.setattr(live, "max_total", lambda: None)
        self.b = live.PaperBroker(tmp_path / "p.json", mids=self.mids, cash=usd)
        self.b.tradable = lambda: set(self.mids)
        self.st = live.load_state(tmp_path / "live_state.json", account="paper")
        self.st["cfg"] = {key: live.default_cfg(usd)}
        self.w = w if w is not None else {"BTC": .3, "AAA": -.1}
        self.ctl = dict(RUN)
        self.daily()

    def daily(self):
        self.st["last_day"] = ""
        live.reconcile(self.st, self.b, self.mids)
        live.rebalance(self.st, self.b, self.ctl, plans=plans(self.w, *self.st["cfg"]))

    def sig(self, *coins, w=.1):
        return {"hour": listing._hour(self.t), "coins": [{"coin": c, "id": f"{c}@2026-12-01", "day": "2026-12-01", "w": w, "x": 1.0, "liq": 2e6} for c in coins]}

    def step(self, sig=None, dsig=None):
        live.mark(self.st, self.mids)
        live.reconcile(self.st, self.b, self.mids)
        r = dip.step(self.st, self.b, self.ctl, self.mids, dsig, self.t) + listing.step(self.st, self.b, self.ctl, self.mids, sig, self.t)
        assert not live.blocked(self.st)
        return r

    @property
    def bk(self):
        return self.st["book"][self.key]

    def usd(self, c):
        return self.b.positions().get(c, 0) * self.mids[c]


@pytest.fixture
def rig(tmp_path, monkeypatch):
    return lambda **k: Rig(tmp_path, monkeypatch, **k)


def vol(*x, end="2026-12-01"):
    return pd.Series([float(v) for v in x], pd.date_range(end=end, periods=len(x), tz="UTC"))


def test_judge_size_age_and_volume():
    day = pd.Timestamp("2026-12-01", tz="UTC")
    assert listing.judge(vol(*[2e6] * 20, 3.2e6), day)["w"] == .10       # 1.6배까지 조용
    assert listing.judge(vol(*[2e6] * 20, 3.3e6), day)["w"] == .05
    assert listing.judge(vol(2e6, 2e6, 2e6), day) is None                # 상장 전 이틀치뿐
    assert listing.judge(vol(*[9e5] * 20, 5e6), day) is None             # 거래대금 부족
    v = vol(*[2e6] * 20, 2e6, 9e9, end="2026-12-02")
    assert listing.judge(v, day)["x"] == 1.0                             # 상장 다음 날 거래량은 보지 않음
    assert listing.judge(vol(*[2e6] * 9, end="2026-11-30"), day) is None


def test_new_listings_window_and_cache(tmp_path, monkeypatch):
    kst = {"BTC": pd.date_range("2026-11-22", periods=10), "PEPE": pd.DatetimeIndex(["2026-12-01", "2026-12-02"]), "SOON": pd.DatetimeIndex([])}
    monkeypatch.setattr(bithumb, "markets", lambda: [*kst, "ONLYKRW"])
    asked = []

    def bars(c):
        asked.append(c)
        return pd.DataFrame({"close": 1.0}, index=kst[c])

    def go(t):
        return listing.new_listings(t, ["BTC", "kPEPE", "SOON"], bars, tmp_path / "k.json")
    assert go(T0 - timedelta(minutes=1)) == {} and sorted(asked) == ["BTC", "PEPE", "SOON"]
    asked.clear()
    assert go(T0) == {"kPEPE": ("PEPE", "2026-12-01")} and asked == ["SOON"]      # 확인한 마켓은 다시 묻지 않음, 거래 전이면 다시
    assert go(T0 + timedelta(hours=47)) and go(T0 + timedelta(hours=48)) == {}    # 이틀 넘게 늦으면 건너뜀


def test_scan_drops_same_name_different_coin(monkeypatch):
    d = pd.DataFrame({"close": 1.0, "volume": vol(*[2e6] * 21)})
    monkeypatch.setattr(bithumb, "_get", lambda *a, **k: [{"market": "KRW-AAA", "trade_price": 1500.0}, {"market": "KRW-USDT", "trade_price": 1500.0}])

    def go(mid):
        return listing.scan(T0, lambda t, n: {"AAA": ("AAA", "2026-12-01")}, lambda c: d, None, lambda: {"AAA": mid})["coins"]
    assert [x["coin"] for x in go(1.1)] == ["AAA"] and go(30.0) == [] and listing.same_coin("AAA", "kAAA", 1000.0)


def test_short_with_btc_pair_kept_through_daily_then_expire(rig):
    r = rig()
    day = r.st["last_day"]
    assert r.step(r.sig("BBB", "AAA"))
    assert r.usd("BBB") == pytest.approx(-100, abs=.5) and r.usd("AAA") == pytest.approx(-200, abs=1)
    assert r.usd("BTC") == pytest.approx(500, abs=2) and r.st["last_day"] == day
    r.t += timedelta(minutes=1)
    assert r.step() == [] and not listing.need(r.st, r.t) and "lst_btc" not in r.bk
    n = len(r.st["log"])
    r.t += timedelta(hours=1)
    assert r.step(r.sig("BBB")) == [] and len(r.st["log"]) == n                  # 같은 상장은 한 번만
    r.t += timedelta(hours=23)
    r.daily()
    assert r.usd("BBB") == pytest.approx(-100, abs=1) and r.usd("BTC") == pytest.approx(500, abs=2)
    r.mids["BBB"] = 4.9
    assert r.step() == []
    r.t = T0 + timedelta(days=30)
    assert r.step() and r.usd("BBB") == 0 and r.usd("AAA") == pytest.approx(-100, abs=1) and r.usd("BTC") == pytest.approx(300, abs=2)
    assert not listing.slots(r.bk) and sum(h["qty"] * r.mids[c] for c, h in r.bk["hold"].items()) == pytest.approx(r.usd("BTC") + r.usd("AAA"))


def test_stop_at_150_percent(rig):
    r = rig(w={"BTC": .3})
    r.step(r.sig("BBB", "CCC", w=.05))
    r.mids["BBB"] = 5.01
    assert "150% 손절" in r.step()[0]
    assert r.usd("BBB") == 0 and r.usd("CCC") == pytest.approx(-50, abs=.5) and r.usd("BTC") == pytest.approx(350, abs=2)


def test_total_cap_small_account_and_pause(rig):
    r = rig(w={"BTC": .9})
    r.ctl["mode"] = "pause"
    assert r.step(r.sig("N0")) == []
    r.ctl["mode"] = "run"
    r.step(r.sig(*[f"N{i}" for i in range(8)]))
    assert len(listing.slots(r.bk)) == 5 and r.usd("BTC") == pytest.approx(1400, abs=5)
    r.t += timedelta(hours=1)
    r.step(r.sig("N9"))
    assert len(listing.slots(r.bk)) == 5


def test_small_pair_is_ordered_even_below_band(rig):
    r = rig(w={"BTC": .9})
    r.step(r.sig("BBB", w=.05))                                                  # BTC 950 중 50은 10% 문턱 아래지만 맞춘다
    assert r.usd("BTC") == pytest.approx(950, abs=3)


def test_too_small_account_skips(rig):
    r = rig(usd=150.0, w={"BTC": .3})
    r.step(r.sig("BBB", w=.05))
    assert not listing.slots(r.bk) and "건너뜀" in r.st["log"][-1]["text"] and set(r.b.positions()) == {"BTC"}


def test_dip_and_short_on_same_coin(rig):
    r = rig(w={"BTC": .3})
    r.step(r.sig("BBB"))
    r.step(None, {"hour": listing._hour(r.t), "btc24": -.06, "coins": [{"coin": "BBB"}], "seen": 1, "bad": 0})
    assert r.usd("BBB") == pytest.approx(-50, abs=.5) and listing.slots(r.bk)["BBB"]["qty"] == pytest.approx(-50, abs=.3)
    r.t = T0 + timedelta(hours=73)
    r.step()
    assert r.usd("BBB") == pytest.approx(-100, abs=.5) and not dip.slots(r.bk)
    r.step(None, None)
    r.t = T0 + timedelta(days=31)
    r.step()
    assert r.usd("BBB") == 0 and r.usd("BTC") == pytest.approx(300, abs=2)


def test_flatten_stop_and_delist(rig):
    r = rig()
    r.step(r.sig("BBB", "CCC"))
    r.b.tradable = lambda: set(r.mids) - {"CCC"}
    r.step()
    assert set(listing.slots(r.bk)) == {"BBB"} and r.usd("BTC") == pytest.approx(400, abs=2)
    r.bk["val"] = 100.0
    live.guard(r.st, r.b, r.mids)
    listing.step(r.st, r.b, r.ctl, r.mids, None, r.t)
    assert r.bk["off"] and not listing.slots(r.bk) and not r.b.positions() and not listing.need(r.st, r.t + timedelta(hours=1))


def test_rejected_short_leaves_no_btc_and_retries_three_times(rig):
    r = rig(w={"BTC": .3})
    real, n = r.b.order, []
    r.b.order = lambda c, dq, cloid=None: n.append(c) or 0.0 if c == "BBB" else real(c, dq, cloid)
    for _ in range(5):
        r.step(r.sig("BBB"))
        r.t += timedelta(hours=1)
    assert len(n) == 3 and set(r.b.positions()) == {"BTC"} and r.usd("BTC") == pytest.approx(300, abs=2) and not listing.slots(r.bk)


@pytest.mark.parametrize("to", [K, K6])
def test_swap_6_and_7_keeps_dip_slot(rig, to):
    r = rig(key=K6 if to == K else K, w={"BTC": .3})
    r.step(None, {"hour": listing._hour(r.t), "btc24": -.06, "coins": [{"coin": "AAA"}], "seen": 1, "bad": 0})
    old = dict(dip.slots(r.bk)["AAA"])
    if to == K6:
        r.step(r.sig("BBB"))
    live.set_selected(r.st, [to])
    r.key = to
    n = len(r.b.d["fills"])
    r.daily()
    live.reconcile(r.st, r.b, r.mids)
    assert dip.slots(r.bk)["AAA"] == old and r.usd("AAA") == pytest.approx(50, abs=.5) and set(r.st["book"]) == {to}
    if to == K:
        assert len(r.b.d["fills"]) == n                                          # 전략6 → 7: 주문 없음
    else:
        assert r.usd("BBB") == 0 and r.usd("BTC") == pytest.approx(300, abs=2)   # 전략7 → 6: 상장 숏만 정리


def test_signal_once_per_hour_and_backoff(rig, monkeypatch):
    r = rig()
    n = []

    def scan(t):
        n.append(1)
        if len(n) == 1:
            raise RuntimeError("빗썸 응답 없음")
        return r.sig("BBB")
    monkeypatch.setattr(control.listing, "scan", scan)
    control._LST.clear()
    assert control._lst_signal(r.st) is None and control._lst_signal(r.st) is None and len(n) == 1
    r.t += timedelta(minutes=11)
    assert control._lst_signal(r.st)["coins"] and control._lst_signal(r.st) and len(n) == 2
    control._LST.clear()
    r.st["cfg"] = {K6: live.default_cfg(1000.0)}
    assert control._lst_signal(r.st) is None


def test_stats_and_screen(rig):
    e = multi.explain(K)
    assert e["groups"][-1]["parts"][0]["name"] == "원화 상장 숏"
    ret = pd.Series(0.0, index=pd.date_range("2023-10-01", "2027-01-01", tz="UTC"))
    assert multi._add_ret(K, ret).sum() - multi._add_ret(K6, ret).sum() == pytest.approx(listing.past_daily().sum())
    r = rig()
    r.step(r.sig("BBB"))
    x = live.strat_rows(r.st, r.mids)[0]
    assert x["lst"][0]["coin"] == "BBB" and x["lst"][0]["usd"] == pytest.approx(100, abs=.5) and x["why"]["BBB"] == [["lst", -1, 1.0]] and x["dip"] == []


def test_leverage_never_above_coin_maximum():
    b = live.HLBroker.__new__(live.HLBroker)
    b._lev_done, b._meta, got = set(), {"universe": [{"name": "AAA", "maxLeverage": 3}, {"name": "BTC", "maxLeverage": 40}]}, []

    class Ex:
        def update_leverage(self, n, c, is_cross):
            got.append((c, n))
            return {"status": "ok"}

        def _slippage_price(self, *a):
            raise RuntimeError("여기까지만")
    b.ex = Ex()
    for c in ("AAA", "BTC"):
        with pytest.raises(live.NotSent):
            b.order(c, 1.0)
    assert got == [("AAA", 3), ("BTC", 5)]


@pytest.mark.parametrize("seed", range(80))
def test_faults_never_oversell_and_return_to_core(tmp_path, monkeypatch, seed):
    """응답 유실·일부 체결·늦은 조회·거절·저장 전 꺼짐을 숏 진입과 정리 때 섞는다."""
    from tests import order_fakes as F
    g = np.random.default_rng(seed)
    v = F.Venue()
    monkeypatch.setattr(live, "now", lambda: v.t())
    monkeypatch.setattr(live, "max_total", lambda: None)
    st, mids, low = F.state(tmp_path, strat=K), dict(F.MIDS), 0.0
    v.mids = lambda: dict(mids)
    w = {"BTC": .3, "LINK": float(g.choice([-.1, 0.0, .1]))}
    knob = {"lose": {"lose": 1}, "frac": {"frac": [.4]}, "reject": {"reject": 1}, "garble": {"garble": 1}, "lag": {"pos_lag": 2, "fills_lag": 2}, "none": {}}
    sig = None

    def minute(m, crash=False):
        nonlocal st, low
        v.at(m)
        live.reconcile(st, v, mids, t=v.t())
        listing.step(st, v, RUN, mids, sig, v.t())
        if live.due(st, v.t()) and not live.blocked(st):
            live.rebalance(st, v, RUN, plans=F.plans(w, K))
        if crash:
            st = live.load_state(tmp_path / "live_state.json", account="paper")
        else:
            live.save_state(st, tmp_path / "live_state.json")
        low = min(low, v.truth.get("ETH", 0.0))
    for m in range(3):
        minute(m)
    core = {c: v.truth.get(c, 0.0) for c in ("LINK", "BTC")}
    v.set(**knob[str(g.choice(list(knob)))])
    sig = {"hour": F.T0.isoformat(), "coins": [{"coin": c, "id": c + "@x", "day": "x", "w": .1, "x": 1.0} for c in ("LINK", "ETH")]}
    minute(3, crash=bool(g.random() < .3))
    for m in range(4, 18):
        minute(m)
    assert not live.blocked(st), st["log"][-3:]
    s = listing.slots(st["book"][K])
    val = st["book"][K]["start"]
    assert low >= -.1 * val / 100 - .002
    assert v.truth.get("ETH", 0.0) == pytest.approx(s["ETH"]["qty"] if "ETH" in s else 0, abs=.002)
    assert v.truth.get("LINK", 0.0) == pytest.approx(core["LINK"] + (s["LINK"]["qty"] if "LINK" in s else 0), abs=.11)
    short = sum(-x["qty"] * x["entry"] for x in s.values())
    assert (v.truth["BTC"] - core["BTC"]) * 50000 == pytest.approx(short, abs=11)           # BTC 짝은 실제 숏만큼(최소 주문 10달러 안)
    sig = None
    v.set(pos_lag=0, fills_lag=0, frac=[], **{k: 0 for k in ("lose", "reject", "garble")})
    v.set(**knob[str(g.choice(list(knob)))])
    mids.update(LINK=50.2, ETH=251.0)
    for m in range(20, 45):
        minute(m)
    assert not live.blocked(st), st["log"][-3:]
    assert not listing.slots(st["book"][K]) and v.truth.get("ETH", 0.0) == pytest.approx(0, abs=.002)
    assert (v.truth["BTC"] - core["BTC"]) * 50000 == pytest.approx(0, abs=11)
