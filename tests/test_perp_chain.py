"""전략8(전략7 + 온체인): 검증과 봇 계산이 같은지, 자료 장애, 전략 바꾸기, 목표·근거 합치기. 네트워크 없음."""
import json
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from perp_bot import chainflow as X
from perp_bot import dip, listing, live, multi
from tests.test_perp_listing import Rig

K7, K8 = "d15_dip_list", "d15_dip_list_chain"
END = pd.Timestamp("2026-12-31", tz="UTC")


@pytest.fixture
def world():
    g, ix = np.random.default_rng(0), pd.date_range(end=END, periods=560)
    names = ["BTC"] + [f"C{i}" for i in range(24)]
    f = lambda c, s=1.0: pd.DataFrame(np.exp(g.normal(0, .5, (len(ix), len(c)))) * s, ix, c)      # noqa: E731
    e = f(["in", "out", "new"])
    return e, f(names[13:], 300), f(names[:13], 1e7), f(names), f(names, 5e6)


def test_daily_number_equals_backtest_and_ignores_last_day(world):
    """봇의 하루 계산 = 전체 기간 검증 계산. 마지막 날 온체인 자료는 아직 안 나온 것이라 바뀌어도 같다."""
    e, ad, dex, C, V = world
    w = X.usage(X.score(dex, ad, X.eligible(C, V))).shift(1) * X.USE_W
    b = X.BTC_W * (2 * X.dollar(e) - 1).shift(1)
    for asof in (END, END - pd.Timedelta(days=33)):
        full = w.loc[asof].copy()
        full["BTC"] += b[asof]
        got = X.compute(asof, e, ad, dex, C, V)
        assert not got["bad"]
        pd.testing.assert_series_equal(pd.Series(got["weights"]).reindex(full.index).fillna(0), full, check_names=False)
    cut = [pd.concat([x[x.index < END], x[x.index >= END] * 0 + 1e12]) for x in world]
    assert X.compute(END, *cut)["weights"] == X.compute(END, *world)["weights"]
    u = pd.Series(X.compute(END, *world)["usage"])
    assert abs(u.sum()) < 1e-9 and u.abs().sum() <= X.USE_W + 1e-9


def test_stale_or_missing_data_only_drops_its_own_part(world):
    e, ad, dex, C, V = world
    late = e[:-3]                                                     # 이틀 밀림: 있는 날로 계산
    assert X.compute(END, late, ad, dex, C, V)["dollar"] is not None
    r = X.compute(END, e[:-6], ad, dex, C, V)                          # 오래 밀림: 달러 몫만 뺀다
    assert r["dollar"] is None and len(r["bad"]) == 1 and r["usage"]
    r = X.compute(END, e, ad, dex, pd.DataFrame(), pd.DataFrame())
    assert not r["usage"] and list(r["weights"]) == ["BTC"]


def test_today_never_raises(monkeypatch, tmp_path):
    def boom(*a, **k):
        raise RuntimeError("막힘")
    monkeypatch.setattr(X, "STORE", tmp_path)
    monkeypatch.setattr(X, "_CACHE", {})
    for f in ("get_day", "_dex", "_market"):
        monkeypatch.setattr(X, f, boom)
    r = X.today(END + pd.Timedelta(days=9), datetime(2027, 1, 10, 1, tzinfo=timezone.utc))
    assert r["weights"] == {} and len(r["bad"]) >= 2


def test_saved_days_follow_seed_and_missing_is_newest_first(monkeypatch, tmp_path):
    monkeypatch.setattr(X, "STORE", tmp_path)
    last = X._days()[0].index[-1]
    t = (last + pd.Timedelta(days=4, hours=6)).to_pydatetime()
    want = [f"{last + pd.Timedelta(days=i):%Y-%m-%d}" for i in (3, 2, 1)]
    assert X.missing(t) == want
    assert X.missing(t.replace(hour=4)) == want[1:]                    # 전날 자료는 05시(UTC)부터
    X._save(tmp_path / "eth" / f"{want[1]}.json", {"in": 1, "out": 2, "new": 3, "LINK": 9})
    e, ad = X._days()
    assert e.iloc[-1].tolist() == [1, 2, 3] and ad["LINK"].iloc[-1] == 9 and len(e) == len(pd.date_range(e.index[0], e.index[-1]))
    assert X.missing(t) == [want[0], want[2]]


def test_map_has_no_lookalike_tokens():
    from perp_bot.lab.eth_flow import WRONG
    m = json.loads(X.MAP.read_text(encoding="utf-8"))
    assert not set(WRONG) & set(m["tokens"].values()) and {"USDT", "USDC"} <= set(m["tokens"].values()) and m["chains"]["Solana"] == "SOL"


def test_add_merges_targets_and_reasons():
    p = {"target": pd.DataFrame([[.3, -.1, 0.]], [END], ["BTC", "PEPE", "ETH"]), "ret": None, "why": {"BTC": [["tr_ma", 1, 1.0]], "PEPE": [["low", -1, 1.0]]}}
    got = {"weights": {"BTC": -.1, "kPEPE": .02, "SUI": .03}, "usage": {"kPEPE": .02, "SUI": .03}, "dollar": 1 / 3, "bad": []}
    r = X.add(p, got, {"PEPE": "kPEPE"})
    t = r["target"].iloc[-1]
    assert t.to_dict() == pytest.approx({"BTC": .2, "PEPE": -.08, "ETH": 0, "SUI": .03})
    assert r["why"] == {"BTC": [["tr_ma", 1, 1.0]], "PEPE": [["low", -1, 1.0]], "SUI": [["use", 1, 1.0]]}
    assert p["target"].iloc[-1].tolist() == [.3, -.1, 0]               # 전략5~7 목표는 그대로


def test_switch_7_to_8_keeps_dip_and_listing_slots(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch, key=K7)
    r.step(r.sig("BBB"))
    r.step()
    old, n = dict(r.bk["lst"]["BBB"]), r.usd("BBB")
    assert n < -50
    live.set_selected(r.st, [K8])
    r.key = K8
    r.daily()
    r.step()
    assert set(r.st["cfg"]) == {K8} and r.usd("BBB") == pytest.approx(n) and r.bk["lst"]["BBB"]["until"] == old["until"]
    assert K8 in dip.KEYS and K8 in listing.KEYS and r.bk["lst_seen"]


def test_screen_info_and_stats():
    assert "전략8" in multi.info(K8)["name"] and multi.explain(K8)["groups"][-1]["parts"][0]["name"] == "새 달러 유입"
    z = pd.Series(0.0, pd.date_range("2024-02-01", "2026-11-30", tz="UTC"))
    assert multi._add_ret(K8, z).sum() > multi._add_ret(K7, z).sum()
