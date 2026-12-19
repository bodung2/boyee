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


@pytest.fixture
def paths(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "STATE", tmp_path / "live_state.json")
    monkeypatch.setattr(live, "PAPER", tmp_path / "live_paper.json")
    for k in ("PERP_LIVE", "HL_ACCOUNT_ADDRESS", "HL_API_PRIVATE_KEY"):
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
    monkeypatch.setattr(multi, "targets", lambda sel, ctx: {"asof": "2026-12-18", "btc_up": True,
                                                            "weights": {"BTC": 0.5, "ETH": -0.25}, "strats": {}})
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
    assert b.sent == [] and "쉼" in st["log"][-1]["text"]
    # 잔고가 처음의 2/3 아래 → 전부 정리, 영구 정지
    b._mids = {"BTC": 1.0, "ETH": 80.0}
    st["last_day"] = ""
    live.rebalance(st, b, {"mode": "run", "risk": 1.0}, ctx=object())
    assert st["killed"] and b.positions() == {} and "잔고 하한" in st["log"][-1]["text"]


def test_strategies_command_and_closeall_reach_live(paths, tmp_path, monkeypatch):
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
