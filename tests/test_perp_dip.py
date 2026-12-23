"""전략6(전략5 + 폭락 되돌림): 신호 식, 사고팔기, 전략5 하루 맞추기와 합치기. 네트워크·실브로커 없음."""
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from perp_bot import control, dip, live, multi
from perp_bot.lab import mine

T0 = datetime(2026, 12, 1, 5, 0, tzinfo=timezone.utc)
K = "d15_dip"


def bars(n=312, seed=0, drop=0.0, vol=0.03, last=T0, q=1e6):
    g = np.random.default_rng(seed)
    r = g.normal(0, vol, n)
    r[-24:] -= drop / 24
    c = 100 * np.exp(np.cumsum(r))
    ix = pd.date_range(end=pd.Timestamp(last) - pd.Timedelta(hours=1), periods=n, freq="h")
    o = np.r_[100, c[:-1]]
    return pd.DataFrame({"open": o, "high": np.maximum(o, c), "low": np.minimum(o, c), "close": c, "volume": q / c}, index=ix)


def test_feature_matches_research_code(monkeypatch):
    monkeypatch.setattr(mine, "fund", lambda s, ix: pd.Series(0.0, index=ix))
    df = bars(drop=0.4)
    x = df.assign(quote_volume=df.volume * df.close, taker_buy_volume=df.volume / 2)
    f = mine.features("X", x, pd.DataFrame({k: 0.0 for k in ("b24", "b168", "bvol")}, index=df.index)).iloc[-1]
    got = dip.feature(df)
    assert got["rsi"] == pytest.approx(f.rsi14) and got["sd"] == pytest.approx(f.atr)
    assert got["score"] == pytest.approx(f.r24) and got["liq"] == pytest.approx(f.liq)


def test_scan_needs_btc_drop_and_fresh_bars():
    fall, flat = bars(drop=.6, vol=.024), bars(vol=.001)
    asked = []

    def get(data):
        def f(c):
            asked.append(c)
            return data[c]
        return f
    s = dip.scan(T0, get({"BTC": flat, "A": fall}), lambda: ["A"], pause=0)
    assert s["coins"] == [] and asked == ["BTC"]                       # BTC가 안 빠졌으면 다른 코인은 받지도 않음
    btc = bars(drop=.08, vol=.001)
    s = dip.scan(T0 + timedelta(minutes=3), get({"BTC": btc, "A": fall, "B": flat, "C": fall.iloc[:-1]}), lambda: ["A", "B", "C"], pause=0)
    assert [x["coin"] for x in s["coins"]] == ["A"] and s["bad"] == 1  # C는 옛 봉이라 쓰지 않음
    with pytest.raises(RuntimeError):
        dip.scan(T0 + timedelta(hours=1), get({"BTC": btc}), lambda: [], pause=0)


class Rig:
    def __init__(self, tmp_path, mp, usd=1000.0, w=None, mids=None):
        self.t = T0 + timedelta(minutes=3)
        self.mids = dict(mids or {"BTC": 50000.0, "AAA": 10.0, "BBB": 2.0, "CCC": 1.0})
        mp.setattr(live, "now", lambda: self.t)
        mp.setattr(live, "max_total", lambda: None)
        self.b = live.PaperBroker(tmp_path / "p.json", mids=self.mids, cash=usd)
        self.b.tradable = lambda: set(self.mids)
        self.st = live.load_state(tmp_path / "live_state.json", account="paper")
        self.st["cfg"] = {K: live.default_cfg(usd)}
        self.w = w if w is not None else {"BTC": .3, "AAA": -.1}
        self.ctl = {"mode": "run", "risk": 1.0}
        self.daily()

    def daily(self):
        self.st["last_day"] = ""
        live.reconcile(self.st, self.b, self.mids)
        live.rebalance(self.st, self.b, self.ctl, plans={"asof": "x", "btc_up": True,
                       "strats": {K: {"name": K, "stats": {}, "weights": self.w}}})

    def sig(self, *coins):
        h = self.t.replace(minute=0, second=0, microsecond=0)
        return {"hour": h.isoformat(), "btc24": -.06, "coins": [{"coin": c} for c in coins], "seen": 1, "bad": 0}

    def step(self, sig=None):
        live.mark(self.st, self.mids)
        live.reconcile(self.st, self.b, self.mids)
        r = dip.step(self.st, self.b, self.ctl, self.mids, sig, self.t)
        assert not live.blocked(self.st)
        return r

    @property
    def bk(self):
        return self.st["book"][K]

    def usd(self, c):
        return self.b.positions().get(c, 0) * self.mids[c]


@pytest.fixture
def rig(tmp_path, monkeypatch):
    return lambda **k: Rig(tmp_path, monkeypatch, **k)


def test_buy_keep_through_daily_then_take_profit(rig):
    r = rig()
    btc = r.usd("BTC")
    day = r.st["last_day"]
    r.step(r.sig("BBB", "AAA"))
    assert r.usd("BBB") == pytest.approx(50, abs=.5)                   # 한 칸 = 전략 가치의 5%
    assert r.usd("AAA") == pytest.approx(-50, abs=.5)                  # 전략5 숏 100과 상쇄(한 코인 한 목표)
    assert r.usd("BTC") == btc and r.st["last_day"] == day             # 다른 코인·하루 맞추기 기록은 그대로
    assert not dip.need(r.st, r.t) and r.step(r.sig("CCC")) == []      # 한 시간에 한 번만
    r.t += timedelta(hours=20)
    r.daily()
    assert r.usd("BBB") == pytest.approx(50, abs=.5) and r.usd("AAA") == pytest.approx(-50, abs=1)   # 하루 맞추기가 팔지 않음
    r.mids["BBB"] = 2.39
    assert r.step() == [] and r.usd("BBB") > 0
    r.mids["BBB"] = 2.41
    assert r.step() and r.usd("BBB") == 0 and set(dip.slots(r.bk)) == {"AAA"}
    r.t = T0 + timedelta(hours=72)
    assert r.step() and r.usd("AAA") == pytest.approx(-100, abs=2) and not dip.slots(r.bk)     # 72시간 뒤 전략5 숏만 남음
    assert sum(h["qty"] * r.mids[c] for c, h in r.bk["hold"].items()) == pytest.approx(r.usd("BTC") + r.usd("AAA"))


def test_core_change_while_holding_slot(rig):
    r = rig(w={"BBB": .2})
    r.step(r.sig("BBB"))
    assert r.usd("BBB") == pytest.approx(250, abs=1)
    r.w = {"BTC": .1}
    r.t += timedelta(hours=20)
    r.daily()
    assert r.usd("BBB") == pytest.approx(50, abs=1)                    # 전략5 몫만 빠짐
    r.mids["BBB"] = 2.5
    r.step()
    assert r.usd("BBB") == 0


def test_ten_slots_pause_small_account_and_window(rig):
    m = {"BTC": 50000.0, **{f"C{i:02d}": 1.0 for i in range(14)}}
    r = rig(mids=m, w={"BTC": .3})
    r.ctl["mode"] = "pause"
    assert r.step(r.sig("C00")) == []
    r.ctl["mode"] = "run"
    r.step(r.sig(*[f"C{i:02d}" for i in range(14)]))
    assert len(dip.slots(r.bk)) == 10 and "C09" in dip.slots(r.bk) and "C10" not in dip.slots(r.bk)
    r.ctl["mode"] = "pause"                                            # 새 진입 멈춤이어도 정리는 한다
    r.t = T0 + timedelta(hours=72, minutes=1)
    r.step()
    assert not dip.slots(r.bk) and set(r.b.positions()) == {"BTC"}
    r.t = T0 + timedelta(hours=80, minutes=25)
    assert not dip.need(r.st, r.t)                                     # 정각에서 멀면 사지 않음


def test_small_account_does_not_buy(rig):
    r = rig(usd=150.0)
    r.step(r.sig("BBB"))
    assert not dip.slots(r.bk) and "최소 주문" in r.st["log"][-1]["text"]


def test_rejected_buy_leaves_no_slot(rig):
    r = rig(w={"BTC": .3})
    real = r.b.order
    r.b.order = lambda c, dq, cloid=None: 0.0 if c == "BBB" else real(c, dq, cloid)
    r.step(r.sig("BBB", "CCC"))
    assert set(dip.slots(r.bk)) <= {"CCC"} and r.usd("BBB") == 0


def test_flatten_and_strategy_stop_clear_slots(rig):
    r = rig()
    r.step(r.sig("BBB"))
    live.close_all(r.st, r.b, "수동")
    live.reconcile(r.st, r.b, r.mids)
    assert not dip.slots(r.bk) and not r.b.positions()
    r.daily()
    r.t += timedelta(hours=1)
    r.step(r.sig("BBB"))
    r.bk["val"] = 100.0
    live.guard(r.st, r.b, r.mids)
    dip.sync(r.st)
    assert r.bk["off"] and not dip.slots(r.bk) and not r.b.positions()
    assert not dip.need(r.st, r.t + timedelta(hours=1))


def test_other_strategy_on_same_coin_is_untouched(rig):
    r = rig(w={"BTC": .3})
    r.st["cfg"]["regime"] = live.default_cfg(500.0)
    r.st["cfg"][K]["usd"] = 500.0
    r.st["book"] = {}
    r.st["last_day"] = ""
    live.rebalance(r.st, r.b, r.ctl, plans={"strats": {K: {"weights": {"BTC": .3}}, "regime": {"weights": {"BBB": .4}}}})
    r.step(r.sig("BBB"))
    assert r.usd("BBB") == pytest.approx(225, abs=1) and r.st["book"]["regime"]["hold"]["BBB"]["qty"] == pytest.approx(100, abs=.5)
    r.mids["BBB"] = 2.5
    r.step()
    assert r.usd("BBB") == pytest.approx(250, abs=1) and "BBB" not in r.bk["hold"]


def test_signal_cached_once_per_hour(rig, monkeypatch):
    r = rig()
    n = []
    monkeypatch.setattr(control.dip, "scan", lambda t: n.append(1) or r.sig("BBB"))
    control._DIP.clear()
    assert control._dip_signal(r.st)["coins"] and control._dip_signal(r.st) and len(n) == 1
    r.t += timedelta(minutes=30)
    assert control._dip_signal(r.st) is None
    control._DIP.clear()


def test_strategy_listed_with_combined_stats():
    e = multi.explain(K)
    assert e["groups"][-1]["parts"][0]["name"] == "폭락 되돌림" and len(e["groups"]) == len(multi.explain("d15")["groups"]) + 1
    d = dip.past_daily()
    ret = pd.Series(0.001, index=pd.date_range("2024-01-01", "2027-01-01", tz="UTC"))
    x = dip.with_dip(ret)
    assert x.index[-1] == d.index[-1] and x.sum() == pytest.approx(.001 * len(x) + dip.DIP_W * d["2024-01-01":].sum())


class Faulty:
    """가짜 거래소(order_fakes.Venue)로 응답 유실·일부 체결·늦은 조회·거절·장부 저장 전 꺼짐을 섞어 본다."""

    def __init__(self, tmp, mp, w):
        from tests import order_fakes as F
        self.F, self.tmp = F, tmp
        self.v = F.Venue()
        mp.setattr(live, "now", lambda: self.v.t())
        mp.setattr(live, "max_total", lambda: None)
        self.st = F.state(tmp, strat=K)
        self.mids = dict(F.MIDS)
        self.v.mids = lambda: dict(self.mids)
        self.w = w
        self.sig = None
        self.peak = {}

    def minute(self, m, crash=False):
        self.v.at(m)
        live.reconcile(self.st, self.v, self.mids, t=self.v.t())
        dip.step(self.st, self.v, {"mode": "run", "risk": 1.0}, self.mids, self.sig, self.v.t())
        if live.due(self.st, self.v.t()) and not live.blocked(self.st):
            live.rebalance(self.st, self.v, {"mode": "run", "risk": 1.0}, plans=self.F.plans(self.w, K))
        if crash:
            self.st = live.load_state(self.tmp / "live_state.json", account="paper")
        else:
            live.save_state(self.st, self.tmp / "live_state.json")
        for c, q in self.v.truth.items():
            self.peak[c] = max(self.peak.get(c, 0), q)


@pytest.mark.parametrize("seed", range(80))
def test_faults_never_double_buy_and_exit_returns_to_core(tmp_path, monkeypatch, seed):
    g = np.random.default_rng(seed)
    x = Faulty(tmp_path, monkeypatch, {"BTC": .3, "LINK": float(g.choice([-.1, 0.0, .1]))})
    for m in range(3):
        x.minute(m)
    core = x.v.truth.get("LINK", 0.0)
    knob = {"lose": {"lose": 1}, "frac": {"frac": [.4]}, "reject": {"reject": 1}, "garble": {"garble": 1},
            "lag": {"pos_lag": 2, "fills_lag": 2}, "none": {}}
    x.v.set(**knob[str(g.choice(list(knob)))])
    x.sig = {"hour": x.F.T0.isoformat(), "btc24": -.06, "coins": [{"coin": "LINK"}, {"coin": "ETH"}]}
    x.minute(3, crash=bool(g.random() < .3))
    for m in range(4, 15):
        x.minute(m)
    assert not live.blocked(x.st), x.st["log"][-3:]
    s = dip.slots(x.st["book"][K])
    for c, base in (("LINK", core), ("ETH", 0.0)):
        assert x.v.truth.get(c, 0.0) == pytest.approx(base + (s[c]["qty"] if c in s else 0), abs=.11 if c == "LINK" else .002)
        assert x.peak.get(c, 0) <= max(base, 0) + 50 / x.F.MIDS[c] + .11
    x.sig = None
    x.v.set(pos_lag=0, fills_lag=0, frac=[], **{k: 0 for k in ("lose", "reject", "garble")})
    x.v.set(**knob[str(g.choice(list(knob)))])
    x.mids.update(LINK=24.2, ETH=121.0)
    for m in range(20, 40):
        x.minute(m)
    assert not live.blocked(x.st), x.st["log"][-3:]
    assert not dip.slots(x.st["book"][K])
    # 전략5가 숏이던 코인은 정리 = 숏을 다시 늘리는 주문이라, 실패하면 덜 숏인 채 다음 하루 맞추기까지 기다린다(반대로 넘치지는 않음)
    assert core - .11 <= x.v.truth.get("LINK", 0.0) <= (core + .11 if core >= 0 else core + 2.6)
    assert x.v.truth.get("ETH", 0.0) == pytest.approx(0, abs=.002)


def test_swap_keeps_settings_and_trades_only_difference(tmp_path, monkeypatch):
    m = {"BTC": 50000.0, "AAA": 10.0}
    monkeypatch.setattr(live, "max_total", lambda: None)
    monkeypatch.setattr(live, "STATE", tmp_path / "live_state.json")
    monkeypatch.setattr(live, "account_key", lambda: "paper")
    monkeypatch.setattr(control, "state_lock", __import__("contextlib").nullcontext)
    P = {"strats": {k: {"weights": {"BTC": .3, "AAA": -.2}} for k in ("d15", K)}}
    b = live.PaperBroker(tmp_path / "p.json", mids=m, cash=1000.0)
    b.tradable = lambda: set(m)
    st = live.load_state()
    st["cfg"] = {"d15": {**live.default_cfg(600.0), "stop_pct": .2, "coin_cap": 500.0}, "tr_ma": live.default_cfg(0.0)}
    live.rebalance(st, b, {"mode": "run"}, plans=P)
    live.save_state(st)
    held, sent = b.positions(), []
    assert held
    msg = control.apply({"type": "strategies", "arg": [K]}, {}, None, None)
    assert "차이만" in msg
    st = live.load_state()
    assert set(st["cfg"]) == {K, "tr_ma"} and st["cfg"][K] == {**live.default_cfg(600.0), "stop_pct": .2, "coin_cap": 500.0}
    b.order = b.reduce = lambda c, dq, cloid=None: sent.append(c) or 0.0
    live.rebalance(st, b, {"mode": "run"}, plans=P)
    live.reconcile(st, b, m)
    assert not sent and b.positions() == held and "d15" not in st["book"] and st["history"][-1]["key"] == "d15"
    live.set_selected(st, [K, "tr_ma", "regime"])                      # 그냥 더하기는 기본 설정
    assert st["cfg"]["regime"] == live.default_cfg()
