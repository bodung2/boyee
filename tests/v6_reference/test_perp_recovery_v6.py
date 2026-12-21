"""D15_LIVE_REVIEW 재검증용: 주문 거절·부분 체결·응답 유실·포지션 조회 실패·재시작·작은 잔여·전략 간 상계.
지켜야 할 것: 같은 수량을 두 번 내지 않는다 / 정리 중인 몫(pending·exit)이 사라지지 않는다 /
거래소 잔여가 0으로 확인된 뒤에만 장부에서 지운다 / 정리 확인 전에는 위험을 늘리는 주문을 내지 않는다."""
# 6차(옛 판정 방식) 참고용 테스트. 7차 주문 원장 재설계로 내부 구조(pending·settle·judge)와 처리 시점이 바뀌어
# 기본 실행에서는 건너뛴다. 차이와 이유는 묶음 README의 '옛 테스트 대조표'에 있다. 직접 보려면 RUN_V6=1.

import math
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.skipif(not __import__('os').environ.get('RUN_V6'), reason='6차 참고용(RUN_V6=1로 실행)')

from perp_bot import control as C
from perp_bot import live, multi

T0 = datetime(2026, 12, 21, 3, 0, tzinfo=timezone.utc)


class Broker(live.PaperBroker):
    """연습 장부 + 장애 흉내: reject[코인]=n번 거절, part[코인]=체결 비율, lost[코인]=n번 '체결됐지만 응답 유실',
    pos_fail=n번 포지션 조회 실패. sent에는 거래소에 실제로 닿은 주문만 남는다."""

    def __init__(self, path, mids, cash=1000.0, dec=None):
        super().__init__(path, mids=mids)
        self.d["cash"] = cash
        self.sent, self.reject, self.part, self.lost = [], {}, {}, {}
        self.pos_fail = 0
        self.dec = dec or {}

    def sz_decimals(self):
        return self.dec

    def positions(self):
        if self.pos_fail:
            self.pos_fail -= 1
            raise RuntimeError("조회 시간 초과")
        return super().positions()

    def _rec(self, cloid, coin, dq, filled, status="filled"):
        if cloid:      # 거래소처럼 주문 고유 번호별 최종 상태를 남긴다(응답이 사라져도 조회로 확인 가능)
            self.d.setdefault("orders", {})[cloid] = {"status": status, "coin": coin, "side": "B" if dq > 0 else "A",
                                                      "orig": abs(dq), "filled": abs(filled), "oid": self.d.get("seq")}

    def _go(self, coin, dq, fn, cloid=None):
        if self.reject.get(coin):
            self.reject[coin] -= 1
            self._rec(cloid, coin, dq, 0.0, "rejected")
            raise live.Rejected(f"{coin} 주문 거절: 증거금 부족")
        q = dq * self.part.get(coin, 1.0)
        got = fn(coin, q)
        self._rec(cloid, coin, dq, got)
        if got:
            self.sent.append((coin, round(got, 8)))
        if self.lost.get(coin):
            self.lost[coin] -= 1
            raise RuntimeError("응답 없음(연결 끊김)")
        return got

    def order(self, coin, dq, cloid=None):
        return self._go(coin, dq, lambda c, q: live.PaperBroker.order(self, c, q), cloid)

    def reduce(self, coin, dq, cloid=None):
        have = self.d["qty"].get(coin, 0.0)
        if not have or have * dq >= 0:
            self._rec(cloid, coin, dq, 0.0, "canceled")
            return 0.0
        return self._go(coin, dq, lambda c, q: live.PaperBroker.order(self, c, q if abs(q) <= abs(have) else -have), cloid)


def _plans(w):
    return {"asof": "2026-12-20", "btc_up": True,
            "strats": {k: {"name": k, "stats": {}, "weights": v} for k, v in w.items()}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "STATE", tmp_path / "live_state.json")
    monkeypatch.setattr(live, "PAPER", tmp_path / "live_paper.json")
    monkeypatch.setattr(live, "SIMS", tmp_path / "sims")
    for k in ("PERP_LIVE", "HL_ACCOUNT_ADDRESS", "HL_API_PRIVATE_KEY", "PERP_MAX_TOTAL_USD", "PERP_TELEGRAM_BOT_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(live, "now", lambda: T0)
    return tmp_path


def _two(env, monkeypatch, w=None, **kw):
    """전략 2개(regime 500$: ETH, mom_long 500$: BTC)를 들고 있는 상태."""
    st = live.load_state()
    st["cfg"] = {"regime": live.default_cfg(500.0), "mom_long": live.default_cfg(500.0)}
    b = Broker(env / "p.json", {"BTC": 100.0, "ETH": 10.0}, **kw)
    monkeypatch.setattr(multi, "plans", lambda keys, ctx: _plans(w or {"regime": {"ETH": 1.0}, "mom_long": {"BTC": 0.5}}))
    live.rebalance(st, b, {"mode": "run", "risk": 1.0}, ctx=object())
    b.sent.clear()
    return st, b


def _pending(st):
    return set(st.get("pending") or {}) | set(live.exits(st))


def test_kill_with_reject_keeps_residual_until_confirmed(env, monkeypatch):
    st, b = _two(env, monkeypatch)
    assert b.positions() == pytest.approx({"ETH": 50.0, "BTC": 2.5})
    b.reject["BTC"] = 2
    st["start_equity"] = 2000.0                       # 하한 1333$ > 잔고 1000$ → 정지
    assert live.kill_check(st, b, b.equity())
    assert st["killed"] and st["flatten"]
    assert b.positions() == pytest.approx({"BTC": 2.5})           # ETH는 정리, BTC는 거절
    assert _pending(st) == {"BTC", "ETH"} and live.blocked(st)      # ETH도 0을 다시 읽어 확인하기 전까지는 대기
    assert any("정리 실패 1번째" in x["text"] for x in st["log"])
    # 같은 분에 다시 불러도(관리자 한 바퀴 안에서 여러 번) 다시 내지 않는다. ETH는 0이 확인돼 장부에서 지움
    assert live.reconcile(st, b, t=T0) == [] and b.reject["BTC"] == 1 and _pending(st) == {"BTC"}
    live.reconcile(st, b, t=T0 + timedelta(minutes=1))          # 2번째 거절
    assert _pending(st) == {"BTC"} and st["pending"]["BTC"]["tries"] == 2
    assert live.reconcile(st, b, t=T0 + timedelta(minutes=2)) == []   # 2분 뒤에 다시(1·2·4·8분)
    live.reconcile(st, b, t=T0 + timedelta(minutes=3))
    assert b.positions() == {} and sorted(b.sent) == [("BTC", -2.5), ("ETH", -50.0)]   # 겹친 주문 없음
    live.reconcile(st, b, t=T0 + timedelta(minutes=4))          # 0 확인 → 그제서야 장부에서 지움
    assert not _pending(st) and not st.get("flatten") and not live.blocked(st)
    assert any("전부 정리 확인" in x["text"] for x in st["log"])
    assert st["killed"]                                          # 정지는 그대로(새 진입 없음)


def test_partial_fill_on_strategy_stop_tracks_the_rest(env, monkeypatch):
    st, b = _two(env, monkeypatch)
    b.part["ETH"] = 0.5
    m = {"BTC": 100.0, "ETH": 6.0}
    b._mids = m
    live.mark(st, m)
    live.guard(st, b, m)                                          # regime 손절선 → ETH 50개 정리, 절반만 체결
    bk = st["book"]["regime"]
    assert bk["off"] and not bk["hold"] and b.positions()["ETH"] == pytest.approx(25.0)
    assert bk["exit"]["ETH"]["qty"] == pytest.approx(50.0)       # 확인 전이라 아직 그대로
    assert "일부 체결" in st["log"][-1]["text"] and live.blocked(st)
    live.reconcile(st, b, t=T0 + timedelta(minutes=1))           # 남은 25개만 다시(50개를 다시 내지 않음)
    assert b.sent == [("ETH", -25.0), ("ETH", -12.5)]
    assert bk["exit"]["ETH"]["qty"] == pytest.approx(25.0)
    b.part.pop("ETH")
    live.reconcile(st, b, t=T0 + timedelta(minutes=3))
    live.reconcile(st, b, t=T0 + timedelta(minutes=4))
    assert "ETH" not in b.positions() and not bk.get("exit") and not _pending(st)
    assert st["book"]["mom_long"]["hold"]["BTC"]["qty"] == pytest.approx(2.5)   # 다른 전략은 그대로


def test_lost_response_is_not_resent(env, monkeypatch):
    st, b = _two(env, monkeypatch)
    b.lost["ETH"] = 1
    live.close_all(st, b, "수동 전부 정리")
    assert b.positions() == {} and st["pending"]["ETH"].get("err")        # 체결됐지만 응답 유실 → 실패로 기록
    live.reconcile(st, b, t=T0 + timedelta(minutes=1))                   # 다시 읽으니 0 → 다시 내지 않고 확인
    assert sorted(b.sent) == [("BTC", -2.5), ("ETH", -50.0)] and not _pending(st) and not st.get("flatten")


def test_position_query_failure_after_orders_blocks_and_settles_later(env, monkeypatch):
    st = live.load_state()
    st["cfg"] = {"regime": live.default_cfg(500.0)}
    b = Broker(env / "p.json", {"BTC": 100.0, "ETH": 10.0})
    monkeypatch.setattr(multi, "plans", lambda keys, ctx: _plans({"regime": {"ETH": 1.0}}))
    real = b.positions
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] == 2:                                       # 주문 뒤 확인만 실패
            raise RuntimeError("조회 시간 초과")
        return real()
    monkeypatch.setattr(b, "positions", flaky)
    live.rebalance(st, b, {"mode": "run", "risk": 1.0}, ctx=object())
    assert b.positions() == pytest.approx({"ETH": 50.0})
    assert st.get("settle") and st["last_day"] == "" and live.blocked(st)
    assert st["book"]["regime"]["hold"] == {}                     # 확인 전에는 장부에 넣지 않는다(예전 보유로 착각 금지)
    assert not live.due(st, T0)                                   # 10분 뒤 다시
    live.reconcile(st, b, t=T0 + timedelta(minutes=1))            # 확인되면 장부를 맞춘다
    assert not st.get("settle") and st["book"]["regime"]["hold"]["ETH"]["qty"] == pytest.approx(50.0)
    assert not live.blocked(st) and live.due(st, T0 + timedelta(minutes=11))
    b.sent.clear()
    live.rebalance(st, b, {"mode": "run", "risk": 1.0}, ctx=object())      # 다시 맞춰도 이미 든 양은 다시 사지 않음
    assert b.sent == [] and st["last_day"] == T0.strftime("%Y-%m-%d")


def test_pending_survives_restart(env, monkeypatch):
    st, b = _two(env, monkeypatch)
    b.reject["BTC"] = 1
    live.close_all(st, b, "수동 전부 정리")
    b.save()
    live.save_state(st)
    st2 = live.load_state()                                       # 관리자를 껐다 켬
    b2 = Broker(env / "p.json", {"BTC": 100.0, "ETH": 10.0})
    assert "BTC" in _pending(st2) and st2["flatten"] and live.blocked(st2)
    live.reconcile(st2, b2, t=T0 + timedelta(minutes=1))
    assert b2.sent == [("BTC", -2.5)] and b2.positions() == {}
    live.reconcile(st2, b2, t=T0 + timedelta(minutes=2))
    assert not _pending(st2) and not st2.get("flatten")


def test_small_residual_closes_without_ten_dollar_rule_and_dust_below_lot_is_done(env, monkeypatch):
    st, b = _two(env, monkeypatch)
    b.dec = {"ETH": 2, "BTC": 4}
    b.d["qty"]["ETH"] = 0.6                                       # 6달러짜리 잔여(10달러 미만)
    st["book"]["regime"]["hold"]["ETH"]["qty"] = 0.6
    live.to_exit(st, st["book"]["regime"], ["ETH"], "시험")
    live.reconcile(st, b, t=T0)
    assert ("ETH", -0.6) in b.sent and "ETH" not in b.positions()
    live.reconcile(st, b, t=T0 + timedelta(minutes=1))
    assert not _pending(st)
    b.d["qty"]["ETH"] = 0.004                                     # 한 단위(0.01) 미만 먼지 → 주문 없이 끝
    st["orphan"] = {"ETH": 0.004}
    b.sent.clear()
    live.reconcile(st, b, t=T0 + timedelta(minutes=2))
    assert b.sent == [] and not _pending(st)                # 한 단위 미만은 주문할 수 없는 먼지라 바로 끝


def test_strategy_close_nets_against_remaining_strategies(env, monkeypatch):
    # 같은 방향: A(regime) BTC 2.5 손절, B(mom_long) BTC 2.5 유지 → 2.5만 판다
    st, b = _two(env, monkeypatch, w={"regime": {"BTC": 0.5}, "mom_long": {"BTC": 0.5}})
    assert b.positions() == pytest.approx({"BTC": 5.0})
    st["book"]["regime"]["val"] = 100.0
    live.guard(st, b, {"BTC": 100.0})
    assert b.sent == [("BTC", -2.5)] and b.positions() == pytest.approx({"BTC": 2.5})
    live.reconcile(st, b, t=T0 + timedelta(minutes=1))
    assert not _pending(st) and st["book"]["mom_long"]["hold"]["BTC"]["qty"] == pytest.approx(2.5)


def test_opposite_strategies_close_only_to_zero_never_open(env, monkeypatch):
    # 반대 방향: A 롱 5, B 숏 2.5 → 계좌 +2.5. A 손절 → 줄이기 전용으로 0까지만, B 숏을 새로 열지 않고 장부를 실제에 맞춤
    st, b = _two(env, monkeypatch, w={"regime": {"BTC": 1.0}, "mom_long": {"BTC": -0.5}})
    assert b.positions() == pytest.approx({"BTC": 2.5})
    st["book"]["regime"]["val"] = 100.0
    live.guard(st, b, {"BTC": 100.0})
    assert b.sent == [("BTC", -2.5)] and b.positions() == {}
    live.reconcile(st, b, t=T0 + timedelta(minutes=1))
    assert b.sent == [("BTC", -2.5)] and not _pending(st)
    assert "BTC" not in st["book"]["mom_long"]["hold"]


def test_rebalance_close_reject_becomes_tracked_exit_and_blocks_new_risk(env, monkeypatch):
    st, b = _two(env, monkeypatch)
    monkeypatch.setattr(multi, "plans", lambda keys, ctx: _plans({"regime": {"ETH": 1.0}, "mom_long": {"SOL": 0.5}}))
    b._mids["SOL"] = 50.0
    b.reject["BTC"] = 2                                               # 맞추기 주문 + 바로 이어진 정리 확인 둘 다 거절
    st["last_day"] = ""
    live.rebalance(st, b, {"mode": "run", "risk": 1.0}, ctx=object())
    assert b.positions()["BTC"] == pytest.approx(2.5)                 # 빠진 코인 정리가 거절됨
    assert st["book"]["mom_long"]["exit"]["BTC"]["qty"] == pytest.approx(2.5)
    assert st["last_day"] == "" and st.get("rebal_next")             # 오늘 다 맞추지 못함 → 10분 뒤 다시
    live.reconcile(st, b, t=T0 + timedelta(minutes=1))
    live.reconcile(st, b, t=T0 + timedelta(minutes=2))
    assert "BTC" not in b.positions() and not live.exits(st)
    # 정리 중일 때는 다시 맞추기 자체를 미룬다(위험을 늘리는 새 주문 없음)
    st2, b2 = _two(env, monkeypatch)
    b2.reject["ETH"] = 9
    live.close_all(st2, b2, "수동 전부 정리")
    b2.sent.clear()
    st2["last_day"] = ""
    live.rebalance(st2, b2, {"mode": "run", "risk": 1.0}, ctx=object())
    assert all(q < 0 for _, q in b2.sent) and "다시 맞추기를 미룸" in st2["log"][-1]["text"]


def test_retry_limit_alerts_and_keeps_pending(env, monkeypatch):
    st, b = _two(env, monkeypatch)
    b.reject["BTC"] = 99
    live.close_all(st, b, "수동 전부 정리")
    t = T0
    for _ in range(6):
        t += timedelta(minutes=61)
        live.reconcile(st, b, t=t)
    p = st["pending"]["BTC"]
    assert p["tries"] == 7 and "BTC" in live.exits(st) and live.blocked(st)
    assert any("직접 확인 필요" in x["text"] for x in st["log"])
    assert datetime.fromisoformat(p["next"]) - t == timedelta(minutes=live.SLOW_RETRY_MIN)
    b.reject["BTC"] = 0
    live.close_all(st, b, "수동 전부 정리")                             # 수동 명령은 기다리지 않고 바로 다시
    assert b.positions() == {}


def test_orders_checks_ten_dollars_after_truncation():
    # 9.69$짜리: 자르기 전 1.9개(18$)라 통과하던 주문이 실제로는 1개(9.69$)로 나가 거절되던 문제
    assert live.orders({"ZEC": 1.9 * 9.69 / 1000}, 1000.0, {}, {"ZEC": 9.69}, {"ZEC"}, {"ZEC": 0}) == []
    assert live.orders({"ZEC": 2.9 * 9.69 / 1000}, 1000.0, {}, {"ZEC": 9.69}, {"ZEC"}, {"ZEC": 0}) == [("ZEC", 2.0, "맞춤")]
    # 목표 0 정리는 10달러 미만이어도 남김없이
    assert live.orders({}, 1000.0, {"ZEC": 0.5}, {"ZEC": 9.69}, {"ZEC"}, {"ZEC": 2}) == [("ZEC", -0.5, "정리")]


def test_tick_reconciles_even_when_killed(env, tmp_path, monkeypatch):
    monkeypatch.setattr(C, "LOCK", tmp_path / "state.lock")
    real_lock = C.state_lock
    monkeypatch.setattr(C, "state_lock", lambda path=None, **k: real_lock(path or tmp_path / "state.lock", **k))
    st, b = _two(env, monkeypatch)
    b.reject["BTC"] = 1
    st["start_equity"] = 2000.0
    live.kill_check(st, b, b.equity())
    live.save_state(st)
    monkeypatch.setattr(live, "now", lambda: T0 + timedelta(minutes=2))
    C.live_tick({"mode": "run"}, b, sim_mids={})
    assert b.positions() == {}
    C.live_tick({"mode": "run"}, b, sim_mids={})
    st = live.load_state()
    assert st["killed"] and not _pending(st) and not st.get("flatten")


def test_plans_keep_raw_weights_for_orders(monkeypatch):
    import pandas as pd
    t = pd.DataFrame({"BTC": [0.1234567891], "ETH": [4e-7]}, index=pd.to_datetime(["2026-12-20"], utc=True))
    monkeypatch.setattr(multi, "parts", lambda ctx, keys=None: (pd.DataFrame(index=t.index), {}))
    monkeypatch.setattr(multi, "stats", lambda r: {})
    monkeypatch.setattr(multi, "_d15", lambda ctx, live: {"ret": pd.Series(dtype=float), "target": t})
    monkeypatch.setattr(multi, "plan", lambda key, R, W, btc: {"ret": pd.Series([0.0], index=t.index), "target": t})

    class Ctx:
        def bars(self, *a):
            return {"BTC": pd.DataFrame({"close": [1.0]}, index=t.index)}
    out = multi.plans([k for k in multi.STRATS if k != "d15"], Ctx())
    k = next(k for k in multi.STRATS if k != "d15")
    assert out["strats"][k]["weights"] == {"BTC": 0.1234567891, "ETH": 4e-7}


# ---- 2차 재검증(D15_REVIEW_V3): 확인 지연 중 손절 / 같은 맞추기 안의 정리 실패 뒤 새 진입
def _settle_pending(env, monkeypatch):
    """LINK 5개(20$)를 들고 있다가 목표가 2개 줄어 3개가 됐는데, 주문 뒤 조회가 실패해 settle이 남은 상태."""
    st = live.load_state()
    st["cfg"] = {"regime": live.default_cfg(500.0)}
    b = Broker(env / "p.json", {"LINK": 20.0})
    monkeypatch.setattr(multi, "plans", lambda keys, ctx: _plans({"regime": {"LINK": 0.2}}))
    live.rebalance(st, b, {"mode": "run", "risk": 1.0}, ctx=object())
    assert b.positions() == pytest.approx({"LINK": 5.0})
    monkeypatch.setattr(multi, "plans", lambda keys, ctx: _plans({"regime": {"LINK": 0.12}}))
    st["last_day"] = ""
    st.pop("rebal_next", None)
    b.sent.clear()
    real = live.PaperBroker.positions
    calls = {"n": 0}

    def flaky(self=b):
        calls["n"] += 1
        if calls["n"] >= 2:                     # 주문 뒤 확인부터 실패
            raise RuntimeError("조회 시간 초과")
        return real(b)
    monkeypatch.setattr(b, "positions", flaky)
    live.rebalance(st, b, {"mode": "run", "risk": 1.0}, ctx=object())
    assert real(b) == pytest.approx({"LINK": 3.0}) and st.get("settle")
    live.save_state(st)
    st = live.load_state()                      # 재시작
    return st, b, real, monkeypatch


@pytest.mark.parametrize("kind", ["strategy", "coin", "floor"])
def test_stop_while_settle_pending_closes_actual_residual(env, monkeypatch, kind):
    st, b, real, mp = _settle_pending(env, monkeypatch)
    if kind == "strategy":
        st["book"]["regime"]["val"] = 100.0
        live.guard(st, b, {"LINK": 20.0})           # 조회 실패 중 손절: 의도는 저장
    elif kind == "coin":
        st["cfg"]["regime"]["coin_sl"] = 0.1
        live.guard(st, b, {"LINK": 15.0})
    else:
        st["start_equity"] = 5000.0
        live.kill_check(st, b, 1000.0)
    live.save_state(st)
    st = live.load_state()
    mp.setattr(b, "positions", lambda: real(b))     # 조회 복구
    b.sent.clear()
    for i in range(1, 4):
        live.reconcile(st, b, {"LINK": 20.0}, t=T0 + timedelta(minutes=i * 2))
    assert b.sent == [("LINK", -3.0)] and real(b) == {}
    bk = st["book"]["regime"]
    assert not bk["hold"] and not bk.get("exit") and not st.get("pending") and not st.get("orphan")
    assert not live.blocked(st) and not st.get("flatten")


@pytest.mark.parametrize("fault", ["reject", "half"])
def test_failed_reduce_holds_back_new_entries_in_same_rebalance(env, monkeypatch, fault):
    st = live.load_state()
    st["cfg"] = {"regime": live.default_cfg(600.0)}
    b = Broker(env / "p.json", {"LINK": 20.0, "ETH": 100.0})
    monkeypatch.setattr(multi, "plans", lambda keys, ctx: _plans({"regime": {"LINK": 1 / 6}}))
    live.rebalance(st, b, {"mode": "run", "risk": 1.0}, ctx=object())
    assert b.positions() == pytest.approx({"LINK": 5.0})
    monkeypatch.setattr(multi, "plans", lambda keys, ctx: _plans({"regime": {"ETH": 0.2}}))
    if fault == "reject":
        b.reject["LINK"] = 2
    else:
        b.part["LINK"] = 0.5
    st["last_day"] = ""
    b.sent.clear()
    live.rebalance(st, b, {"mode": "run", "risk": 1.0}, ctx=object())
    assert "ETH" not in b.positions() and all(c == "LINK" for c, _ in b.sent)      # 정리 확인 전 새 진입 0건
    assert "LINK" in live.exits(st) and live.blocked(st) and st["last_day"] == ""
    b.reject.clear()
    b.part.clear()
    for i in range(1, 4):
        live.reconcile(st, b, t=T0 + timedelta(minutes=i * 2))
    assert "LINK" not in b.positions() and not live.blocked(st)
    live.rebalance(st, b, {"mode": "run", "risk": 1.0}, ctx=object(), force=True)  # 확인 뒤에만 최신 목표로 새 주문
    assert b.positions() == pytest.approx({"ETH": 1.2}, rel=1e-3)


def test_stop_while_settle_pending_then_lost_response_and_restart(env, monkeypatch):
    st, b, real, mp = _settle_pending(env, monkeypatch)
    st["book"]["regime"]["val"] = 100.0
    live.guard(st, b, {"LINK": 20.0})
    mp.setattr(b, "positions", lambda: real(b))
    b.lost["LINK"] = 1                                  # 체결은 됐는데 응답 유실
    b.sent.clear()
    live.reconcile(st, b, {"LINK": 20.0}, t=T0 + timedelta(minutes=2))
    assert real(b) == {} and st["pending"]["LINK"].get("err")
    b.save()
    live.save_state(st)
    st = live.load_state()                              # 재시작
    b2 = Broker(env / "p.json", {"LINK": 20.0})
    live.reconcile(st, b2, {"LINK": 20.0}, t=T0 + timedelta(minutes=4))
    assert b.sent == [("LINK", -3.0)] and b2.sent == []   # 다시 내지 않음
    assert not live.exits(st) and not st.get("pending") and not st["book"]["regime"]["hold"]


# ---- 3차 재검증(D15_REVIEW_V4): 거래소 조회가 주문 결과와 어긋날 때
def test_empty_snapshot_after_reject_is_not_trusted(env, monkeypatch):
    st, b = _two(env, monkeypatch)
    b.reject["BTC"] = 1
    st["start_equity"] = 2000.0
    live.kill_check(st, b, b.equity())                       # BTC 거절 → 거래소에 2.5 남음
    real = live.PaperBroker.positions
    monkeypatch.setattr(b, "positions", lambda: {})          # 한 번 빈 목록(지연된 응답)
    live.reconcile(st, b, t=T0 + timedelta(minutes=1))
    assert "BTC" in live.exits(st) and st["flatten"]         # 주문 결과(거절 = 그대로 2.5)와 다르므로 끝난 것으로 보지 않음
    monkeypatch.setattr(b, "positions", lambda: real(b))
    live.reconcile(st, b, t=T0 + timedelta(minutes=3))
    assert real(b) == {}
    live.reconcile(st, b, t=T0 + timedelta(minutes=5))
    assert not _pending(st) and not st.get("flatten")


def test_delayed_snapshot_after_buy_keeps_settle_until_it_matches(env, monkeypatch):
    st = live.load_state()
    st["cfg"] = {"regime": live.default_cfg(600.0)}
    b = Broker(env / "p.json", {"LINK": 20.0})
    monkeypatch.setattr(multi, "plans", lambda keys, ctx: _plans({"regime": {"LINK": 0.1}}))
    real = live.PaperBroker.positions
    calls = {"n": 0}

    def stale():
        calls["n"] += 1
        return {} if calls["n"] == 2 else real(b)            # 산 직후 첫 조회만 예전(빈) 값
    monkeypatch.setattr(b, "positions", stale)
    live.rebalance(st, b, {"mode": "run", "risk": 1.0}, ctx=object())
    assert real(b) == pytest.approx({"LINK": 3.0}) and st.get("settle") and live.blocked(st) and st["last_day"] == ""
    live.save_state(st)
    st = live.load_state()
    live.reconcile(st, b, t=T0 + timedelta(minutes=2))
    assert st["book"]["regime"]["hold"]["LINK"]["qty"] == pytest.approx(3.0) and not live.blocked(st)
    assert b.sent == [("LINK", 3.0)]                          # 더 사지 않음


def test_stale_snapshot_after_reduce_holds_back_entries(env, monkeypatch):
    st = live.load_state()
    st["cfg"] = {"regime": live.default_cfg(600.0)}
    b = Broker(env / "p.json", {"LINK": 20.0, "ETH": 100.0})
    monkeypatch.setattr(multi, "plans", lambda keys, ctx: _plans({"regime": {"LINK": 1 / 6}}))
    live.rebalance(st, b, {"mode": "run", "risk": 1.0}, ctx=object())
    monkeypatch.setattr(multi, "plans", lambda keys, ctx: _plans({"regime": {"ETH": 0.2}}))
    real = live.PaperBroker.positions
    calls = {"n": 0}

    def stale():
        calls["n"] += 1
        return {"LINK": 5.0} if calls["n"] == 2 else real(b)  # 다 판 뒤 첫 조회에 예전 5개가 보임
    monkeypatch.setattr(b, "positions", stale)
    st["last_day"] = ""
    b.sent.clear()
    live.rebalance(st, b, {"mode": "run", "risk": 1.0}, ctx=object())
    assert b.sent == [("LINK", -5.0)] and "ETH" not in real(b)


def test_one_lot_partial_counts_as_unfinished(env, monkeypatch):
    st = live.load_state()
    st["cfg"] = {"regime": live.default_cfg(600.0)}
    b = Broker(env / "p.json", {"BTC": 45000.0, "ETH": 100.0}, dec={"BTC": 5, "ETH": 3})
    b.d["qty"]["BTC"] = 0.02
    monkeypatch.setattr(multi, "plans", lambda keys, ctx: _plans({"regime": {"ETH": 0.2}}))
    b.part["BTC"] = 0.9995                                    # 0.02 중 0.01999만 → 0.00001(한 단위) 남음
    b.reject["BTC"] = 0
    live.rebalance(st, b, {"mode": "run", "risk": 1.0}, ctx=object())
    assert "ETH" not in b.positions() and all(c == "BTC" for c, _ in b.sent)


def test_killed_account_rechecks_leftovers_every_ten_minutes(env, monkeypatch):
    st, b = _two(env, monkeypatch)
    st["start_equity"] = 2000.0
    live.kill_check(st, b, b.equity())
    for i in (1, 3):
        live.reconcile(st, b, t=T0 + timedelta(minutes=i))
    assert not st.get("flatten") and b.positions() == {}
    b.d["qty"]["ETH"] = 5.0                                   # 정지 뒤에 포지션이 다시 보임
    live.reconcile(st, b, t=T0 + timedelta(minutes=20))
    assert "ETH" not in b.positions() and st.get("flatten")


# ---- 4차 재검증(D15_REVIEW_V5): 체결 기록이 없는 거래소 흉내(Codex B와 같은 방식)에서도 안전해야 한다
class Bare:
    """positions 조회 순서별로 다른(옛) 값을 줄 수 있는 최소 브로커. 체결 기록·커서 없음."""
    live = False

    def __init__(self, p, events=(), poll=None):
        self.p, self.events, self.poll, self.n, self.calls = dict(p), list(events), poll or {}, 0, []

    def equity(self):
        return 600.0

    def save(self):
        pass

    def mids(self):
        return {"LINK": 20.0, "ETH": 100.0}

    def tradable(self):
        return set(self.mids())

    def sz_decimals(self):
        return {"LINK": 2, "ETH": 3}

    def positions(self):
        self.n += 1
        x = self.poll.get(self.n, self.p)
        if x == "timeout":
            raise TimeoutError()
        return dict(x)

    def reduce(self, k, q):
        self.calls.append(("reduce", k, q))
        e = self.events.pop(0) if self.events else 1
        if e == "reject":
            raise live.Rejected("거절")
        if not self.p.get(k) or self.p[k] * q >= 0:
            return 0.0
        got = math.copysign(min(abs(self.p[k]), abs(q) * (1 if e == "lost" else e)), q)
        self.p[k] = round(self.p[k] + got, 8)
        if not self.p[k]:
            del self.p[k]
        if e == "lost":
            raise TimeoutError()
        return got

    def order(self, k, q):
        self.calls.append(("open", k, q))
        self.p[k] = self.p.get(k, 0) + q
        if self.events and self.events[0] == "lost_buy":
            self.events.pop(0)
            raise TimeoutError()
        return q


def _bare_state(b):
    st = live.load_state()
    st.update(start_equity=600.0, last_day="", cfg={"d15": live.default_cfg(600.0)},
              book={"d15": {"start": 600.0, "val": 600.0, "peak": 600.0, "off": None,
                            "hold": {k: {"qty": q, "entry": b.mids()[k], "px": b.mids()[k]} for k, q in b.p.items()}}})
    return st


def _reb(st, b, w):
    live.rebalance(st, b, {}, plans={"strats": {"d15": {"weights": w}}})


def _at(sec):
    return T0 + timedelta(seconds=sec)


def test_lost_buy_with_stale_empty_reads_never_buys_twice(env, monkeypatch):
    b = Bare({}, ["lost_buy"], {2: {}, 3: {}})
    st = _bare_state(b)
    _reb(st, b, {"LINK": 0.1})                                  # 3개 체결, 응답 유실, 조회는 옛 빈 값
    assert live.blocked(st)
    for i in range(1, 15):
        monkeypatch.setattr(live, "now", lambda i=i: _at(i * 60))
        live.reconcile(st, b, t=_at(i * 60))
        if live.due(st, _at(i * 60)) and not live.blocked(st):
            _reb(st, b, {"LINK": 0.1})
        assert b.p.get("LINK", 0) <= 3.0                         # 어느 순간에도 3개 초과 없음
    assert [c for c in b.calls if c[0] == "open"] == [("open", "LINK", 3.0)]
    assert live.intent(st) == b.p == {"LINK": 3.0}


def test_repeated_stale_empty_after_reject_keeps_tracking_and_closes(env):
    b = Bare({"LINK": 5}, ["reject"], {2: {}, 3: {}})
    st = _bare_state(b)
    live.close_all(st, b, "수동 전부 정리")
    for sec in (1, 62):                                          # 1초·62초에 같은 빈 값 → 그래도 지우지 않음
        live.reconcile(st, b, t=_at(sec))
    assert not b.p or live.exits(st) or live.blocked(st)
    for sec in (125, 190, 260):
        live.reconcile(st, b, t=_at(sec))
    assert not b.p and not live.exits(st) and not st.get("flatten")


def test_lost_close_with_one_stale_empty_read_is_not_done(env):
    b = Bare({"LINK": 5}, ["lost_nofill"], {2: {}})
    b.reduce = lambda k, q: (b.calls.append(("reduce", k, q)), (_ for _ in ()).throw(TimeoutError()))[1]
    st = _bare_state(b)
    live.close_all(st, b, "수동 전부 정리")
    live.reconcile(st, b, t=_at(1))
    live.reconcile(st, b, t=_at(65))
    assert b.p == {"LINK": 5} and live.exits(st) and live.blocked(st)


def test_kill_does_not_wait_behind_unstable_settle(env):
    b = Bare({}, [], {i: ({"LINK": 1} if i % 2 else {}) for i in range(2, 16)})
    st = _bare_state(b)
    _reb(st, b, {"LINK": 0.1})
    live.kill_check(st, b, 390.0)
    for i in range(1, 11):
        live.reconcile(st, b, t=_at(i * 60))
    assert not b.p


def test_untouched_coin_missing_from_last_read_stays_in_books(env):
    b = Bare({"LINK": 3}, [], {2: {"ETH": 0.6}})
    st = _bare_state(b)
    _reb(st, b, {"LINK": 0.1, "ETH": 0.1})
    live.reconcile(st, b, t=_at(65))
    assert live.intent(st) == b.p or live.blocked(st)
    assert live.intent(st).get("LINK") == pytest.approx(3.0)


def test_killed_scan_retries_next_minute_after_timeout(env):
    b = Bare({}, [], {2: "timeout"})
    st = _bare_state(b)
    st["killed"] = "test"
    live.reconcile(st, b, t=_at(0))
    b.p = {"LINK": 5}
    for sec in (600, 660):
        live.reconcile(st, b, t=_at(sec))
    assert not b.p and len(b.calls) == 1


# ---- 5차 재검증(D15_REVIEW_V6): 체결 기록이 늦게 올라오는 거래소 흉내
class Tape(Bare):
    """조회는 lag분 동안 옛 빈 값, 체결 기록(fills)은 mode에 따라 정상(ok)·빈 목록(empty)·장애(down). 첫 매수는 frac만 채워지고 응답 유실."""

    def __init__(self, mode, lag, frac=0.5, p=None):
        super().__init__(p or {})
        self.mode, self.lag, self.frac, self.tape, self.peak, self.clock = mode, lag, frac, [], 0.0, 0

    def positions(self):
        return {} if self.clock < self.lag else dict(self.p)

    def fill_mark(self):
        return len(self.tape)

    def fills_after(self, m):
        if self.mode == "down":
            raise TimeoutError()
        return [] if self.mode == "empty" else self.tape[m:]

    def order(self, k, q):
        first = not self.calls
        self.calls.append(("open", k, q))
        z = q * self.frac if first else q
        if z:
            self.p[k] = self.p.get(k, 0) + z
            self.tape.append({"coin": k, "sz": z})
            self.peak = max(self.peak, abs(self.p[k]))
        if first:
            raise TimeoutError("lost")
        return z

    def reduce(self, k, q):
        x = self.p.get(k, 0)
        try:
            return super().reduce(k, q)
        finally:
            if self.p.get(k, 0) != x:
                self.tape.append({"coin": k, "sz": self.p.get(k, 0) - x})


def _run_entry(monkeypatch, b, minutes=19):
    st = _bare_state(b)
    for i in range(minutes):
        b.clock = i
        monkeypatch.setattr(live, "now", lambda i=i: _at(i * 60))
        if live.due(st, _at(i * 60)) and not live.blocked(st):
            _reb(st, b, {"LINK": 0.1})
        live.reconcile(st, b, t=_at(i * 60))
    return st


@pytest.mark.parametrize("mode,lag,frac", [("empty", 11, 0.5), ("empty", 11, 1.0), ("ok", 11, 0.5), ("ok", 11, 1.0)])
def test_lost_buy_with_lagging_fills_and_stale_positions_never_overbuys(env, monkeypatch, mode, lag, frac):
    b = Tape(mode, lag, frac)
    if mode == "empty":
        b.fills_after = lambda m: [] if b.clock < 12 else b.tape[m:]      # 체결 기록이 12분 늦게 올라옴
    st = _run_entry(monkeypatch, b)
    assert b.peak <= 3.0 + 1e-9                                            # 빈 체결 기록·옛 0 조회로 다시 사지 않는다
    assert b.p == {"LINK": 3.0} and not live.blocked(st)


def test_lost_buy_not_filled_resumes_only_when_fills_and_positions_agree(env, monkeypatch):
    b = Tape("ok", 0, 0.0)                                                 # 실제로 안 채워짐, 체결 기록 정상(빈 목록)
    st = _run_entry(monkeypatch, b, minutes=30)
    assert b.p == {"LINK": 3.0} and b.peak <= 3.0 and not live.blocked(st)
    b2 = Tape("down", 0, 0.0)                                              # 체결 기록 장애: 시간만으로는 풀지 않는다
    st2 = _run_entry(monkeypatch, b2, minutes=150)
    assert live.blocked(st2) and b2.p == {}
    assert any("분째" in x["text"] for x in st2["log"])                    # 오래 막히면 경과 시간과 함께 다시 알림


def test_lost_buy_resolved_by_order_status(env, monkeypatch):
    b = Tape("down", 30, 0.5)
    b.order_filled = lambda ref: 1.5 if ref == "R1" else None             # 고유 번호 조회로 최종 체결량 확인
    real = b.order
    def order(k, q):
        b.last_ref = "R1" if not b.calls else "R2"
        return real(k, q)
    b.order = order
    st = _run_entry(monkeypatch, b, minutes=3)
    r = st["settle"]["recs"]["LINK"]
    assert (r["lo"], r["hi"], r["unk"]) == (1.5, 1.5, False)               # 1분 뒤 주문 상태로 1.5 확정(옛 0 조회와 무관)
    assert b.peak <= 1.5 and live.blocked(st)                              # 조회가 맞을 때까지 새 진입은 없음


@pytest.mark.parametrize("mode", ["empty", "down", "ok"])
def test_flatten_after_lost_buy_closes_at_once_with_one_reduce(env, monkeypatch, mode):
    b = Tape(mode, 16)
    st = _bare_state(b)
    _reb(st, b, {"LINK": 0.1})
    live.close_all(st, b, "수동 전부 정리")
    assert b.p == {}                                                       # 결과를 모르는 매수여도 바로 줄이기 전용으로 닫음
    for i in range(1, 32):
        b.clock = i
        live.reconcile(st, b, t=_at(i * 60))
    assert len([c for c in b.calls if c[0] == "reduce"]) == 1             # 확인용 추가 주문 없음
    assert not st.get("flatten") and not st.get("pending")


def test_empty_fills_do_not_undo_known_partial_strategy_close(env):
    b = Tape("empty", 0, p={"LINK": 5.0})
    st = _bare_state(b)
    st["cfg"]["mom"] = live.default_cfg(600.0)
    st["book"]["mom"] = {**st["book"]["d15"], "hold": {"LINK": {"qty": 2.0, "entry": 20.0, "px": 20.0}}}
    st["book"]["d15"]["hold"]["LINK"]["qty"] = 3.0
    live.to_exit(st, st["book"]["d15"], ["LINK"], "손절")
    for i in range(12):
        live.reconcile(st, b, t=_at(i * 60))
    assert b.p == {"LINK": 2.0} and len(b.calls) == 1 and live.intent(st) == {"LINK": 2.0}
