"""전략 운용(perp_bot/live.py·multi.py): 목표 비중 계산, 주문 만들기, 안전장치, 조작판 명령."""
import json
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from perp_bot import control as C
from perp_bot import live, multi
from perp_bot.config import BotConfig


class FakeBroker(live.PaperBroker):
    def __init__(self, path, mids, cash=1000.0):
        super().__init__(path, mids=mids)
        self.d["cash"] = cash
        self.sent = []

    def order(self, coin, dq):
        self.sent.append((coin, dq))
        return super().order(coin, dq)


def _plans(w: dict) -> dict:
    return {"asof": "2026-12-18", "btc_up": True,
            "strats": {k: {"name": k, "stats": {}, "weights": v} for k, v in w.items()}}


@pytest.fixture
def paths(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "STATE", tmp_path / "live_state.json")
    monkeypatch.setattr(live, "PAPER", tmp_path / "live_paper.json")
    monkeypatch.setattr(live, "SIMS", tmp_path / "sims")
    for k in ("PERP_LIVE", "HL_ACCOUNT_ADDRESS", "HL_API_PRIVATE_KEY", "PERP_MAX_TOTAL_USD", "PERP_TELEGRAM_BOT_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    return tmp_path


def test_live_only_when_flag_and_keys(paths, monkeypatch):
    assert live.live_ready()[0] is False and isinstance(live.broker(), live.PaperBroker)
    monkeypatch.setenv("PERP_LIVE", "1")
    assert live.live_ready() == (False, "연습 모드(.env에 HL_ACCOUNT_ADDRESS·HL_API_PRIVATE_KEY가 없음)")
    monkeypatch.setenv("HL_ACCOUNT_ADDRESS", "0xabc")
    monkeypatch.setenv("HL_API_PRIVATE_KEY", "0x" + "1" * 64)
    assert live.live_ready() == (True, "실거래")


def test_orders_threshold_close_and_reduce_first():
    mids = {"BTC": 100.0, "ETH": 10.0, "SOL": 1.0, "OLD": 5.0}
    held = {"BTC": 2.0, "ETH": -5.0, "OLD": 3.0}
    w = {"BTC": 0.205, "ETH": 0.5, "SOL": 0.004}             # 계좌 1000달러
    od = live.orders(w, 1000.0, held, mids, tradable={"BTC", "ETH", "SOL"}, decimals={"BTC": 3, "ETH": 2, "SOL": 0})
    got = {c: (round(q, 6), why) for c, q, why in od}
    assert "BTC" not in got                                   # 200 → 205달러: 10달러 미만 차이라 건너뜀
    assert "SOL" not in got                                   # 4달러짜리 새 주문은 최소 주문 미만
    assert got["ETH"] == (55.0, "맞춤")                       # −5 → +50개
    assert got["OLD"] == (-3.0, "정리")                       # 거래 안 되는 코인(목표 0)은 남김없이 정리
    assert od[0][0] == "OLD"                                  # 줄이는 주문 먼저


def test_rebalance_once_a_day_respects_pause_risk_and_kill(paths, monkeypatch):
    monkeypatch.setattr(multi, "plans", lambda keys, ctx: _plans({"regime": {"BTC": 0.5, "ETH": -0.25}}))
    b = FakeBroker(paths / "p.json", {"BTC": 100.0, "ETH": 10.0})
    st = live.load_state()
    assert st["selected"] == ["regime"]
    t = datetime(2026, 12, 19, 0, 5, tzinfo=timezone.utc)
    assert not live.due(st, t) and live.due(st, t.replace(minute=11))
    live.rebalance(st, b, {"mode": "run", "risk": 0.5}, ctx=object())
    assert dict(b.sent) == {"BTC": 2.5, "ETH": -12.5}         # 위험 50% → 비중 절반(250달러, −125달러)
    assert not live.due(st)                                   # 오늘은 끝
    st["last_day"] = ""
    b.sent.clear()
    live.rebalance(st, b, {"mode": "pause", "risk": 1.0}, ctx=object())
    assert b.sent == [] and "미룸" in st["log"][-1]["text"]
    n = len(st["log"])
    live.rebalance(st, b, {"mode": "pause", "risk": 1.0}, ctx=object())
    assert len(st["log"]) == n and live.due(st, live.now().replace(hour=12))   # 알림은 한 번, 오늘 차례는 남아 있음(시각 고정: 00:10 UTC 전에 돌려도 같게)
    live.rebalance(st, b, {"mode": "run", "risk": 1.0}, ctx=object())
    assert b.sent and not live.due(st) and "paused_day" not in st   # 풀면 그날 바로 다시 맞춤
    # 잔고가 처음의 2/3 아래 → 전부 정리, 영구 정지
    b._mids = {"BTC": 1.0, "ETH": 80.0}
    st["last_day"] = ""
    live.rebalance(st, b, {"mode": "run", "risk": 1.0}, ctx=object())
    assert st["killed"] and b.positions() == {} and any("잔고 하한" in x["text"] for x in st["log"][-4:])


def test_strategies_command_and_closeall_reach_live(paths, tmp_path, monkeypatch):
    monkeypatch.setattr(C, "CONTROL", tmp_path / "control.json")
    monkeypatch.setattr(C, "LOCK", tmp_path / "state.lock")
    real_lock = C.state_lock
    monkeypatch.setattr(C, "state_lock", lambda path=None, **k: real_lock(path or tmp_path / "state.lock", **k))
    from perp_bot import paper
    from perp_bot.backtest import Sim
    sp = tmp_path / "paper.json"
    paper.save(sp, Sim(BotConfig()))
    monkeypatch.setattr(C, "mids", lambda coins=None: {})
    st = C.load_state(tmp_path / "control.json")
    assert C.parse_text("/strategies regime, mom_long") == {"type": "strategies", "arg": ["regime", "mom_long"]}
    msg = C.apply({"type": "strategies", "arg": ["mom_long", "regime"]}, st, sp, BotConfig())
    assert "계좌를 똑같이" in msg and live.load_state()["selected"] == ["regime", "mom_long"]
    assert "모르는 전략" in C.apply({"type": "strategies", "arg": ["hack"]}, st, sp, BotConfig())
    assert "모두 껐" in C.apply({"type": "strategies", "arg": []}, st, sp, BotConfig())
    b = FakeBroker(paths / "p.json", {"BTC": 100.0})
    b.order("BTC", 1.0)
    msg = C.apply({"type": "closeall"}, st, sp, BotConfig(), broker=b)
    assert b.positions() == {} and "전략 운용: BTC" in msg and st["mode"] == "pause"


def test_plan_uses_only_known_values():
    """마지막 날 수익을 바꿔도 그 전날까지의 목표 비중·수익은 그대로(미래를 안 본다). 위험 상한도 지킨다."""
    rng = np.random.default_rng(1)
    idx = pd.date_range("2024-01-01", periods=300, freq="D", tz="UTC")
    coins = ["A", "B", "C"]
    R = pd.DataFrame(rng.normal(0.001, 0.02, (300, len(multi.PARTS))), index=idx, columns=list(multi.PARTS))
    W = {k: pd.DataFrame(rng.uniform(-0.4, 0.4, (300, 3)), index=idx, columns=coins) for k in multi.PARTS}
    btc = pd.Series(np.r_[np.linspace(100, 200, 150), np.linspace(200, 100, 150)], index=idx)
    for key in multi.STRATS:
        if key in ("d15", "d15_dip", "d15_dip_list"):                       # 전략5는 시세 자료로 따로 계산(tests/test_perp_dfinal.py)
            continue
        a = multi.plan(key, R, W, btc)
        R2 = R.copy()
        R2.iloc[-1] = 0.3
        b = multi.plan(key, R2, W, btc)
        pd.testing.assert_series_equal(a["ret"].iloc[:-1], b["ret"].iloc[:-1])
        pd.testing.assert_frame_equal(a["target"].iloc[:-1], b["target"].iloc[:-1])
        assert (a["target"].abs().sum(axis=1) <= multi.MAX_GROSS + 1e-9).all()
        assert (a["target"].abs() <= multi.MAX_COIN + 1e-9).all().all()


def test_switching_paper_to_live_resets_floor(paths, monkeypatch):
    """연습 장부의 시작 잔고(600달러)가 실전 계좌로 넘어가면 하한이 엉뚱해진다 → 장부가 바뀌면 새로 잡는다."""
    st = live.load_state()
    st.update(start_equity=600.0, floor=400.0, last_day="2026-12-19", targets={"BTC": 0.5})
    live.save_state(st)
    assert live.load_state()["start_equity"] == 600.0          # 같은 장부면 그대로
    monkeypatch.setenv("PERP_LIVE", "1")
    monkeypatch.setenv("HL_ACCOUNT_ADDRESS", "0xAbC123")
    monkeypatch.setenv("HL_API_PRIVATE_KEY", "0x" + "1" * 64)
    st = live.load_state()
    assert "start_equity" not in st and "floor" not in st and st["last_day"] == "" and "targets" not in st
    assert st["account"] == "main:0xabc123" and st["selected"] == ["regime"] and "실전" in st["log"][-1]["text"]
    live.save_state(st)
    st = live.load_state()
    live.kill_check(st, FakeBroker(paths / "q.json", {"BTC": 1.0}), 1500.0)
    assert st["start_equity"] == 1500.0 and st["floor"] == 1000.0
    live.save_state(st)
    assert live.load_state()["start_equity"] == 1500.0         # 다시 읽어도 유지


def test_empty_account_waits_for_deposit_instead_of_killing(paths):
    st = live.load_state()
    b = FakeBroker(paths / "q.json", {"BTC": 1.0}, cash=0.0)
    assert live.kill_check(st, b, 0.0) is True                 # 주문은 안 하지만
    assert not st.get("killed") and "start_equity" not in st and st["waiting_fund"]
    assert live.kill_check(st, b, 600.0) is False              # 입금되면 그 잔고가 시작 잔고
    assert st["start_equity"] == 600.0 and st["floor"] == 400.0 and "waiting_fund" not in st
    # 예전 코드로 잔고 0에서 걸린 정지는 다음에 읽을 때 저절로 풀린다
    live.save_state({**st, "start_equity": 0.0, "floor": 0.0, "killed": "2026-12-19T09:03:06+00:00"})
    st = live.load_state()
    assert not st.get("killed") and "start_equity" not in st and "정지를 풀었음" in st["log"][-1]["text"]
    # 진짜 하한 정지(시작 잔고가 있던 것)는 그대로
    live.save_state({**st, "start_equity": 600.0, "floor": 400.0, "killed": "x"})
    assert live.load_state()["killed"] == "x"


def _ctl_env(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "LOCK", tmp_path / "state.lock")
    real_lock = C.state_lock
    monkeypatch.setattr(C, "state_lock", lambda path=None, **k: real_lock(path or tmp_path / "state.lock", **k))
    monkeypatch.setattr(C, "mids", lambda coins=None: {"BTC": 100.0, "ETH": 10.0})


def test_strategy_books_allocation_cap_and_coin_cap(paths, monkeypatch):
    """전략별 운용 금액: 정한 금액 먼저, 나머지는 자동 전략끼리. PC 상한을 넘지 않고 코인 하나 상한을 지킨다."""
    st = live.load_state()
    st["cfg"] = {"regime": live.default_cfg(300.0), "tr_tsmom": live.default_cfg()}
    assert live.allocate(st, 1000.0) == {"regime": 300.0, "tr_tsmom": 700.0}
    monkeypatch.setenv("PERP_MAX_TOTAL_USD", "500")
    assert live.allocate(st, 1000.0) == {"regime": 300.0, "tr_tsmom": 200.0}
    st["cfg"]["regime"]["usd"] = 800.0                         # 정한 금액이 상한보다 크면 비율대로 줄인다
    assert live.allocate(st, 1000.0) == {"regime": 500.0, "tr_tsmom": 0.0}
    monkeypatch.delenv("PERP_MAX_TOTAL_USD")
    st["cfg"]["regime"].update(usd=400.0, coin_cap=100.0)
    b = FakeBroker(paths / "p.json", {"BTC": 100.0, "ETH": 10.0})
    monkeypatch.setattr(multi, "plans", lambda keys, ctx: _plans({"regime": {"BTC": 0.5, "ETH": -0.2},
                                                                   "tr_tsmom": {"BTC": 0.5}}))
    live.rebalance(st, b, {"mode": "run", "risk": 1.0}, ctx=object())
    # regime 400달러: BTC 200 → 코인 상한 100, ETH −80 · tr_tsmom 600달러: BTC 300 → 합 BTC 400달러(4개), ETH −8개
    assert b.positions() == pytest.approx({"BTC": 4.0, "ETH": -8.0})
    rows = {r["key"]: r for r in live.strat_rows(st, b.mids())}
    assert rows["regime"]["holds"][0]["usd"] == pytest.approx(100.0) and rows["regime"]["stop_val"] == pytest.approx(260.0)
    assert rows["tr_tsmom"]["val"] == pytest.approx(600.0) and rows["tr_tsmom"]["lab"] is True


def test_strategy_stop_and_optional_coin_stops(paths, monkeypatch):
    st = live.load_state()
    st["cfg"] = {"regime": live.default_cfg(500.0), "mom_long": {**live.default_cfg(500.0), "coin_sl": 0.10, "coin_tp": 0.5}}
    b = FakeBroker(paths / "p.json", {"BTC": 100.0, "ETH": 10.0})
    monkeypatch.setattr(multi, "plans", lambda keys, ctx: _plans({"regime": {"ETH": 1.0}, "mom_long": {"BTC": 0.5}}))
    live.rebalance(st, b, {"mode": "run", "risk": 1.0}, ctx=object())
    assert b.positions() == pytest.approx({"ETH": 50.0, "BTC": 2.5})
    # ETH −40%: regime 전략 가치 500 → 300(손절선 325 아래) → 그 전략만 정리 / BTC −12%: mom_long 코인 손절(10%)
    m = {"BTC": 88.0, "ETH": 6.0}
    b._mids = m
    live.mark(st, m)
    done = live.guard(st, b, m)
    assert any("전략 손절선" in t for t in done) and any("코인 손절" in t for t in done)
    assert b.positions() == {} and st["book"]["regime"]["off"] and "BTC" in st["book"]["mom_long"]["cut"]
    rows = {r["key"]: r for r in live.strat_rows(st, m)}
    assert rows["mom_long"]["unverified"] and not rows["regime"]["unverified"]
    # 다음 맞추기: 멈춘 전략은 쉬고, 다른 전략은 다시 들어간다. 설정을 다시 저장하면 멈춘 전략이 새 금액으로 다시 시작
    st["last_day"] = ""
    live.rebalance(st, b, {"mode": "run", "risk": 1.0}, ctx=object())
    assert set(b.positions()) == {"BTC"}
    live.apply_cfg(st, "regime", {"usd": 200.0})
    assert "regime" not in st["book"] and st["last_day"] == ""
    # 투자기록: 멈춘 뒤 다시 시작한 기간이 남는다(시작 500 → 300, 계좌 종류만, 주소 없음)
    h = st["history"][-1]
    assert h["key"] == "regime" and h["start"] == 500 and h["end"] == pytest.approx(300) and h["pnl"] == pytest.approx(-200)
    assert h["ret"] == pytest.approx(-0.4) and "손절선" in h["why"] and h["account"] == "연습" and h["since"] and h["until"]
    # 전략에서 빼면(정리할 몫이 없을 때) 그 기간도 남고, 상태에 실린다
    st["cfg"].pop("mom_long")
    st["last_day"] = ""
    live.rebalance(st, b, {"mode": "run", "risk": 1.0}, ctx=object())
    assert "mom_long" not in st["book"] or st["book"]["mom_long"].get("drop")
    live.reconcile(st, b, m)
    assert [x["key"] for x in st["history"]] == ["regime", "mom_long"] and "뺌" in st["history"][-1]["why"]
    assert live.status(st, b)["history"][-1]["key"] == "mom_long"


def test_adopt_set_and_loosen_needs_telegram(paths, tmp_path, monkeypatch):
    _ctl_env(tmp_path, monkeypatch)
    st = C.load_state(tmp_path / "control.json")
    assert "자동 투자 전략으로 채택" in C.apply({"type": "adopt", "arg": {"key": "tr_tsmom", "usd": 300}}, st, None, None)
    assert live.load_state()["cfg"]["tr_tsmom"]["usd"] == 300.0
    assert "선물만으로는" in C.apply({"type": "adopt", "arg": {"key": "fd_carry"}}, st, None, None)
    assert "봉 매매법" in C.apply({"type": "adopt", "arg": {"key": "dt_orb"}}, st, None, None)
    # 조이기·금액은 바로
    assert "바꿨습니다" in C.apply({"type": "set", "arg": {"key": "tr_tsmom", "stop_pct": 0.2, "usd": 500}}, st, None, None)
    assert live.load_state()["cfg"]["tr_tsmom"]["stop_pct"] == 0.2
    assert "5~60%" in C.apply({"type": "set", "arg": {"key": "tr_tsmom", "stop_pct": 0.9}}, st, None, None)
    # 느슨하게: 텔레그램이 없으면 거절, 있으면 번호로 확인(웹에서 보낸 /ok는 무시)
    assert "텔레그램" in C.apply({"type": "set", "arg": {"key": "tr_tsmom", "stop_pct": 0.4}}, st, None, None)
    assert live.load_state()["cfg"]["tr_tsmom"]["stop_pct"] == 0.2
    monkeypatch.setenv("PERP_TELEGRAM_BOT_TOKEN", "x")
    C.apply({"type": "set", "arg": {"key": "tr_tsmom", "stop_pct": 0.4}}, st, None, None)
    code = st["confirm"]["code"]
    assert code in st["confirm_say"]
    assert "텔레그램에서만" in C.apply({"type": "ok", "arg": code}, st, None, None)
    assert "맞지 않거나" in C.apply({"type": "ok", "arg": "x", "from": "텔레그램"}, st, None, None)
    assert "확인했습니다" in C.apply({"type": "ok", "arg": code, "from": "텔레그램"}, st, None, None)
    assert live.load_state()["cfg"]["tr_tsmom"]["stop_pct"] == 0.4
    assert "뺐습니다" in C.apply({"type": "drop", "arg": "tr_tsmom"}, st, None, None)
    assert "tr_tsmom" not in live.load_state()["cfg"]
    assert C.parse_text("/ok 0042") == {"type": "ok", "arg": "0042"}


def test_sims_run_from_lab(paths, tmp_path, monkeypatch):
    _ctl_env(tmp_path, monkeypatch)
    st = C.load_state(tmp_path / "control.json")
    assert "모의 운용을 시작" in C.apply({"type": "sim_start", "arg": {"key": "xs_mom_long"}}, st, None, None)
    assert live.sim_keys() == ["xs_mom_long"] and live.sims_due(datetime(2026, 12, 19, 1, 0, tzinfo=timezone.utc))
    m = {"BTC": 100.0, "ETH": 10.0}
    monkeypatch.setattr(live, "due", lambda st_, t=None: not st_.get("last_day"))
    live.sims_tick(m, _plans({"xs_mom_long": {"BTC": 0.5}}))
    s = live.sims_status({"BTC": 110.0})
    assert s[0]["holds"][0]["coin"] == "BTC" and s[0]["equity"] > 1000 and s[0]["eq_daily"]
    assert "멈췄습니다" in C.apply({"type": "sim_stop", "arg": "xs_mom_long"}, st, None, None)
    s = live.sims_status({"BTC": 120.0})
    assert s[0]["stopped"] and s[0]["holds"] == []
    assert "지웠습니다" in C.apply({"type": "sim_remove", "arg": "xs_mom_long"}, st, None, None) and live.sim_keys() == []


def test_status_has_history_returns_and_fills(paths, monkeypatch):
    st = live.load_state()
    b = FakeBroker(paths / "p.json", {"BTC": 100.0})
    b.order("BTC", 1.0)
    t = datetime(2026, 12, 1, 3, tzinfo=timezone.utc)
    for i, eq in enumerate([1000.0, 1010.0, 990.0, 1020.0, 1030.0, 1040.0, 1050.0, 1060.0, 1070.0]):
        live.record(st, eq, t + pd.Timedelta(days=i))
    st["start_equity"] = 1000.0
    r = live.returns(st, 1070.0)
    assert r["all"] == pytest.approx(0.07) and r["d1"] == pytest.approx(1070 / 1060 - 1, abs=1e-4)
    assert r["d7"] == pytest.approx(1070 / 1010 - 1, abs=1e-4)
    s = live.status(st, b)
    assert s["fills"][0]["coin"] == "BTC" and s["fills"][0]["side"] == "B" and len(s["eq_daily"]) == 9
    assert {"strategies", "choices", "limits", "alloc", "budget"} <= set(s)


def test_once_runs_live_book_and_sims_together(paths, tmp_path, monkeypatch):
    """관리자 한 바퀴: 전략 운용 다시 맞추기 + 모의 운용 + 상태(전략별 장부·모의 결과)를 함께 올린다."""
    _ctl_env(tmp_path, monkeypatch)
    monkeypatch.setattr(C, "CONTROL", tmp_path / "control.json")
    monkeypatch.setattr(C, "DIR", tmp_path)
    real_load, real_save = C.load_state, C.save_state
    monkeypatch.setattr(C, "load_state", lambda path=None: real_load(path or tmp_path / "control.json"))
    monkeypatch.setattr(C, "save_state", lambda st, path=None: real_save(st, path or tmp_path / "control.json"))
    from perp_bot import paper
    from perp_bot.backtest import Sim
    sp = tmp_path / "paper.json"
    paper.save(sp, Sim(BotConfig()))
    calls = []

    def fake_plans(keys, ctx=None):
        calls.append(list(keys))
        return _plans({k: {"BTC": 0.5} for k in keys})
    monkeypatch.setattr(C, "_plans", fake_plans)
    monkeypatch.setattr(live, "due", lambda st_, t=None: not st_.get("last_day"))
    live.sim_start("tr_ma")
    b = FakeBroker(paths / "p.json", {"BTC": 100.0, "ETH": 10.0})
    s = C.once(sp, BotConfig(), None, None, broker=b, sim_mids={"BTC": 100.0})
    assert calls == [["regime", "tr_ma"]]                       # 실전·모의 계산을 한 번에
    assert b.positions() == pytest.approx({"BTC": 5.0})          # 1000달러 × 0.5
    assert s["multi"]["strategies"][0]["key"] == "regime" and s["multi"]["eq_daily"]
    assert s["sims"][0]["key"] == "tr_ma" and s["sims"][0]["holds"][0]["usd"] == pytest.approx(500.0)
    C.once(sp, BotConfig(), None, None, broker=b, sim_mids={"BTC": 100.0})
    assert len(calls) == 1                                       # 하루 한 번만


def test_small_account_book_holds_only_what_was_bought(paths, monkeypatch):
    """최소 주문(10달러)에 못 미쳐 못 산 몫은 전략 장부에도 넣지 않고, 목표 중 실제로 든 비율을 남긴다."""
    monkeypatch.setattr(multi, "plans", lambda keys, ctx: _plans({"regime": {"BTC": 0.5, "ETH": 0.004}}))
    b = FakeBroker(paths / "p.json", {"BTC": 100.0, "ETH": 10.0}, cash=1000.0)
    st = live.load_state()
    live.rebalance(st, b, {"mode": "run", "risk": 1.0}, ctx=object())
    bk = st["book"]["regime"]
    assert set(bk["hold"]) == {"BTC"} and "ETH" not in b.positions()     # ETH 4달러는 주문도 장부도 없음
    assert bk["reach"] == pytest.approx(500 / 504, abs=1e-3) and bk["aim"] == pytest.approx(504)
    row = live.status(st, b)["strategies"][0]
    assert row["reach"] == bk["reach"] and row["explain"]["groups"][0]["parts"][0]["rule"]


def test_builtin_strategies_explain_every_part():
    for k in multi.STRATS:
        e = multi.explain(k)
        assert e["how"] and e["sizing"] and e["guard"]
        for g in e["groups"]:
            for p in g["parts"]:
                assert p["name"] and p["setting"] and p["rule"], (k, p)
    assert [p["key"] for p in multi.explain("regime")["groups"][0]["parts"]] == list(multi.TREND)


def test_minvar_weights_cut_duplicates_and_respect_cap():
    """최소 분산 몫: 거의 같은 매매법 둘은 합쳐 한 몫쯤, 따로 움직이는 것은 더. 몫 ≥ 0, 합 1, 하나 ≤ cap."""
    import numpy as np
    S = np.array([[1.0, 0.9, 0.0], [0.9, 1.0, 0.0], [0.0, 0.0, 1.0]])
    w = multi._minvar_w(S)
    assert w.sum() == pytest.approx(1.0) and (w >= 0).all()
    assert w[2] > w[0] + w[1] - 0.1 and w[0] == pytest.approx(w[1])
    w = multi._minvar_w(np.diag([0.01, 1.0, 1.0, 1.0]), cap=0.5)
    assert w.max() <= 0.5 + 1e-9 and w.sum() == pytest.approx(1.0)
    w = multi._minvar_w(np.array([[1.0, 2.0], [2.0, 9.0]]))       # 둘째를 음수로 들고 싶어 하면 빼고 첫째만
    assert w == pytest.approx([1.0, 0.0])


def test_regime_mv_uses_same_parts_and_reports_mix():
    import numpy as np
    import pandas as pd
    idx = pd.date_range("2023-01-01", periods=400, freq="D", tz="UTC")
    rng = np.random.default_rng(0)
    R = pd.DataFrame(rng.normal(0.0005, 0.01, (400, len(multi.PARTS))), index=idx, columns=list(multi.PARTS))
    W = {k: pd.DataFrame(rng.choice([-0.1, 0.0, 0.1], (400, 3)), index=idx, columns=["BTC", "ETH", "SOL"]) for k in multi.PARTS}
    btc = pd.Series(np.exp(np.cumsum(rng.normal(0, 0.02, 400))), index=idx)
    p = multi.plan("regime_mv", R, W, btc)
    assert set(p["mix"]) in (set(multi.TREND), set(multi.CALM))
    assert sum(p["mix"].values()) == pytest.approx(1.0, abs=1e-2) and max(p["mix"].values()) <= 0.5 + 1e-3
    assert p["target"].abs().sum(axis=1).max() <= multi.MAX_GROSS + 1e-9


def test_hl_equity_counts_unified_account_spot_usdc():
    perp0 = {"marginSummary": {"accountValue": "0.0"}, "assetPositions": []}
    spot = {"balances": [{"coin": "USDC", "total": "585.73"}, {"coin": "HYPE", "total": "3"}]}
    assert live.hl_equity(perp0) == 0.0                              # 보통 계정처럼 읽으면 0
    assert live.hl_equity(perp0, spot) == pytest.approx(585.73)       # 통합 계정: 현물 USDC가 담보
    perp1 = {"marginSummary": {"accountValue": "87.1"},
             "assetPositions": [{"position": {"coin": "BTC", "unrealizedPnl": "-7.5"}},
                                {"position": {"coin": "ETH", "unrealizedPnl": "2.5"}}]}
    assert live.hl_equity(perp1, spot) == pytest.approx(585.73)       # 현물 USDC에 미실현 손익이 이미 들어 있음 — 겹쳐 세지 않음
    assert live.unified("unifiedAccount") and live.unified("portfolioMargin") and not live.unified("default")


def test_telegram_status_shows_real_money_first():
    s = {"mode_name": "운용 중", "risk": 1.0, "equity": 880.22, "start": 600, "floor": 400, "positions": [], "killed": None,
         "multi": {"live": True, "equity": 585.73, "start": 585.73, "floor": 390.49, "selected": ["regime_mv"],
                   "strategies": [{"key": "regime_mv", "name": "전략4"}], "last_day": "2026-12-19", "gross": 0.8,
                   "positions": [{"coin": "BTC", "qty": -0.001, "usd": -90.0}], "killed": None}}
    txt = C.status_line(s)
    assert txt.startswith("[자동 투자·실거래] 잔고 585.73$") and "전략4" in txt and "BTC 숏 90$" in txt
    assert "[4시간 봉 봇·모의(실험실)]" in txt
    assert C.status_line({**s, "multi": None}).startswith("[4시간 봉 봇·모의(실험실)]")


def test_profit_counts_only_trading_since_live_start(paths, monkeypatch):
    """누적 수익금 = 실현 손익 − 수수료 + 펀딩 + 평가 손익(입출금 무관). 매매 이력·수익금은 실거래 시작일 이후만."""
    monkeypatch.setenv("PERP_LIVE_SINCE", "2026-12-20")
    since = live.live_since_ms()
    assert since == int(datetime(2026, 12, 19, 15, tzinfo=timezone.utc).timestamp() * 1000)   # 한국 0시
    old, new = since - 3_600_000, since + 3_600_000
    fills = [{"time": old, "coin": "ETH", "side": "B", "px": "3000", "sz": "1", "fee": "5", "closedPnl": "100"},
             {"time": new, "coin": "BTC", "side": "B", "px": "100", "sz": "1", "fee": "0.05", "closedPnl": "0"},
             {"time": new + 1, "coin": "SOL", "side": "A", "px": "10", "sz": "2", "fee": "0.01", "closedPnl": "1.5"}]

    class Info:
        def user_fills_by_time(self, a, t):
            return [f for f in fills if f["time"] >= t]

        def user_fills(self, a):
            return fills

        def user_funding_history(self, a, t):
            return [{"time": new, "delta": {"type": "funding", "coin": "BTC", "usdc": "-0.2"}}]

        def user_state(self, a):
            return {"assetPositions": [{"position": {"coin": "BTC", "szi": "1", "unrealizedPnl": "2.0"}}]}

    b = live.HLBroker.__new__(live.HLBroker)
    b.info, b.address = Info(), "0x0"
    p = b.pnl_since(since)
    assert p == {"realized": 1.5, "fees": 0.06, "funding": -0.2, "unreal": 2.0, "total": 3.24}
    assert [f["coin"] for f in b.fills(50, since=since)] == ["SOL", "BTC"]
    pb = FakeBroker(paths / "p.json", {"BTC": 100.0})
    pb.d["fills"] = [{"t": old, "coin": "ETH"}, {"t": new, "coin": "BTC"}]
    assert [f["coin"] for f in pb.fills(50, since=since)] == ["BTC"] and pb.pnl_since(since) is None


def test_history_kept_when_account_switches(paths):
    st = live.load_state()
    st["cfg"] = {"regime": live.default_cfg()}
    st["book"] = {"regime": {"val": 650.0, "start": 600.0, "peak": 650.0, "hold": {}, "off": None, "since": "2026-12-01T00:10:00+00:00"}}
    live.save_state(st)
    st = live.load_state(account="main:0xabcdef0123")
    h = st["history"][-1]
    assert st["book"] == {} and h["key"] == "regime" and h["pnl"] == 50.0 and h["account"] == "연습" and "장부 바뀜" in h["why"]
    assert "0xabc" not in json.dumps(st["history"])


def test_today_state_shows_without_waiting_for_rebalance(paths, tmp_path, monkeypatch):
    """전략5를 골랐는데 화면용 오늘 상태가 없으면 한 번 계산해 싣는다. 주문·목표는 그대로, 실패·성공 모두 1시간에 한 번만."""
    _ctl_env(tmp_path, monkeypatch)
    b = FakeBroker(tmp_path / "paper.json", {"BTC": 100.0, "ETH": 10.0})
    st = live.load_state()
    st["cfg"] = {"d15": live.default_cfg()}
    st["last_day"] = live.now().strftime("%Y-%m-%d")               # 오늘은 이미 맞춤
    st["targets"] = {"ETH": 0.1}
    st["strats"] = {"d15": {"name": "전략5", "mix": {"fd_xs": 1.0}}}
    live.save_state(st)
    calls = []

    def fake_plans(keys, ctx):
        calls.append(list(keys))
        return {"asof": "x", "btc_up": False, "strats": {"d15": {"name": "전략5", "stats": {}, "mix": {"low": 0.2},
                "gross": 1.0, "weights": {"BTC": 0.3}, "state": {"mode": "ALL", "names": ["BTC"]}}}}
    monkeypatch.setattr(multi, "plans", fake_plans)
    C.live_tick({"mode": "run", "risk": 1.0}, b, ctx=object(), sim_mids={})
    after = live.load_state()
    assert calls == [["d15"]] and after["strats"]["d15"]["state"]["mode"] == "ALL" and after["strats"]["d15"]["mix"] == {"low": 0.2}
    assert after["targets"] == {"ETH": 0.1} and b.sent == []
    C.live_tick({"mode": "run", "risk": 1.0}, b, ctx=object(), sim_mids={})
    assert len(calls) == 1                                        # 이미 있으면 다시 계산하지 않음
    s = live.status(after, b)["strategies"][0]
    assert s["state"]["names"] == ["BTC"]
