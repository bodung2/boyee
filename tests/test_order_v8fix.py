"""D15_V8_FIX_AND_HL_LATENCY 필수 수정 ①·② 시험.
① 주문 대조(RECONCILED)·외부 체결 반영·확정 수량·확인 커서가 한 트랜잭션: 중간에 죽으면 전부 이전 상태.
② 이미 받은 체결보다 오래된 포지션 조회·시각이 역행한 조회로 진입하거나 전부 정리를 끝내지 않는다."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from perp_bot import live, order_engine
from perp_bot.order_engine import open_store
from tests.order_fakes import Bot, Venue, state

ROOT = Path(__file__).resolve().parents[1]
W3 = {"LINK": 0.06}            # 1000$ × 6% / 20$ = LINK 3개


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "STATE", tmp_path / "live_state.json")
    monkeypatch.setattr(live, "PAPER", tmp_path / "live_paper.json")
    monkeypatch.setattr(live, "SIMS", tmp_path / "sims")
    for k in ("PERP_LIVE", "HL_ACCOUNT_ADDRESS", "HL_API_PRIVATE_KEY", "PERP_MAX_TOTAL_USD", order_engine.CRASH_ENV):
        monkeypatch.delenv(k, raising=False)
    return tmp_path


class TimedVenue(Venue):
    """거래소 시각을 주는 가짜 거래소(실거래 HLBroker처럼 snapshot_time이 있음). 기본 Venue도 같지만 이름으로 분명히."""


CHILD = r'''
import sys
sys.path[:0] = [{root!r}, {root!r} + '/src']
from pathlib import Path
from perp_bot import live, order_engine
from tests.order_fakes import Venue, plans
tmp = Path({tmp!r})
v = Venue(path=tmp / "venue.json")
live.STATE = tmp / "live_state.json"
live.now = lambda: v.t()
st = live.load_state(tmp / "live_state.json", account="paper")
live.reconcile(st, v, v.mids(), t=v.t())
live.rebalance(st, v, {{"mode": "run", "risk": 1.0}}, plans=plans({w!r}))
v.at(2)                       # 체결보다 뒤의 조회(같은 ms 조회는 체결이 들어 있다고 보지 않음)
live.now = lambda: v.t()
live.reconcile(st, v, v.mids(), t=v.t())
order_engine._crash("json_save")
live.save_state(st, tmp / "live_state.json")
'''


def _child(tmp, point):
    env = {**os.environ, order_engine.CRASH_ENV: point,
           "PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "src"), os.environ.get("PYTHONPATH", "")])}
    for k in ("PERP_LIVE", "HL_ACCOUNT_ADDRESS", "HL_API_PRIVATE_KEY"):
        env.pop(k, None)
    code = CHILD.format(root=str(ROOT), tmp=str(tmp), w=W3)
    return subprocess.run([sys.executable, "-c", code], env=env, cwd=str(ROOT), capture_output=True, text=True,
                          timeout=60)


def _consistent(st):
    """RECONCILED 주문이 있으면 그 체결이 확정 수량에 들어 있어야 한다(한쪽만 남은 원장 없음)."""
    s = open_store(st)
    rec = sum(o["side"] * o["qty_lots"] if o["confirmed_lots"] is None else o["confirmed_lots"]
              for o in s.orders(("RECONCILED",)) if o["coin"] == "LINK")
    ver = s.state()["verified"].get("LINK", [0, 0.1])[0]
    s.close()
    return rec == ver, rec, ver


# ------------------------------------------------------------------ ① 한 트랜잭션
@pytest.mark.parametrize("lag", [0, 2])
@pytest.mark.parametrize("point", ["status_recorded", "reconcile_moved", "reconcile_precommit", "reconcile_committed",
                                   "json_save"])
def test_V8_1_crash_inside_reconcile_is_all_or_nothing(env, monkeypatch, point, lag):
    """매수 3 → 대조 중 각 지점에서 실제 강제 종료(종료 코드 77 확인) → 재시작 뒤 정상·지연 조회.
    매수 요청 총 1회, 최대 보유 3, 최신 근거가 오면 추가 주문 없이 거래소·원장·장부 모두 3."""
    state(env)
    v = Venue(path=env / "venue.json", lose=1 if point == "status_recorded" else 0)
    bot = Bot(env, v, monkeypatch, W3)
    bot.tick(0, rebal=False)                                  # 원장 시작 대조
    v.at(1)
    r = _child(env, point)
    assert r.returncode == 77, (r.returncode, r.stderr[-400:])
    v._load()
    assert v.truth == {"LINK": 3.0}
    st = live.load_state(env / "live_state.json", account="paper")
    ok, rec, ver = _consistent(st)
    assert ok, f"RECONCILED {rec} lots인데 확정 {ver} lots"
    v.set(pos_lag=lag)                                        # 재시작 뒤 조회가 늦게 오는 경우도
    bot.crash()
    bot.run(3, 20)
    v.set(pos_lag=0)
    bot.run(20, 40)
    assert len(v.opens()) == 1 and bot.peak <= 3.0 + 1e-9
    s = open_store(bot.st)
    assert v.truth == {"LINK": 3.0} and s.state()["verified"]["LINK"][0] == 30
    assert live.intent(bot.st) == {"LINK": 3.0} and not live.blocked(bot.st)


def test_V8_1_changed_ledger_during_reconcile_discards_result(env, monkeypatch):
    """대조 결과를 쓰기 직전 다른 경로가 원장을 바꾸면 이번 결과는 통째로 버리고 다음 조회에서 다시."""
    state(env)
    v = Venue()
    bot = Bot(env, v, monkeypatch, W3)
    bot.tick(0, rebal=False)
    real = open_store(bot.st).state

    calls = {"n": 0}
    orig = order_engine.Store.state

    def flaky(self):
        r = orig(self)
        calls["n"] += 1
        if calls["n"] == 3:
            r = dict(r, version=r["version"] - 1)             # 계산 시작 때 본 버전이 낡았던 것처럼
        return r
    monkeypatch.setattr(order_engine.Store, "state", flaky)
    bot.tick(1)
    monkeypatch.setattr(order_engine.Store, "state", orig)
    bot.run(2, 20)
    assert v.truth == {"LINK": 3.0} and len(v.opens()) == 1
    assert real()["verified"]["LINK"][0] == 30


# ------------------------------------------------------------------ ② 최신 체결과 조회의 순서
def test_V8_2_new_fill_before_stale_zero_read_no_rebuy(env, monkeypatch):
    """이미 보유 3(외부 체결 +3, 2분), 목표 3. 체결 기록은 바로 왔는데 포지션은 1분 시점의 0.
    옛 0으로 대조하지 않고 기다렸다가, 최신 조회가 오면 체결로 설명 → 매수 추가 0, 최대 보유 3."""
    state(env)
    v = TimedVenue()
    bot = Bot(env, v, monkeypatch)
    bot.run(0, 2)
    v.set(pos_lag=1)
    v.at(2)
    v.external("LINK", 3.0)
    bot.w = W3
    bot.st["last_day"] = ""
    bot.run(2, 12)                                            # 포지션은 계속 1분 늦음(체결보다 오래됨)
    v.set(pos_lag=0)
    bot.run(12, 30)
    assert v.opens() == [] and bot.peak <= 3.0 + 1e-9 and v.truth == {"LINK": 3.0}
    assert open_store(bot.st).state()["verified"]["LINK"][0] == 30


def test_V8_2_flatten_request_then_external_fill_then_old_zero_never_false_done(env, monkeypatch):
    """전부 정리 요청 → 조회 실패 → 외부 +2 체결 → 요청 시점의 0 조회. 거짓 완료 0건,
    최신 증거가 오면 남은 2만 축소하고 0 확인 뒤 완료."""
    state(env)
    v = TimedVenue()
    bot = Bot(env, v, monkeypatch)
    bot.run(0, 2)
    v.set(pos_fail=1)
    live.close_all(bot.st, v, "수동 전부 정리")              # 2분: 조회 실패
    v.at(3)
    v.external("LINK", 2.0)                                   # 3분: 외부 +2
    v.set(pos_lag=1)                                          # 조회는 2분(요청 시점) 상태 = 0
    for m in range(3, 10):
        bot.tick(m)
        if v.truth:
            assert bot.st.get("flatten"), f"{m}분: 실제 {v.truth}인데 완료"
    v.set(pos_lag=0)
    bot.run(10, 20)
    assert not v.truth and not bot.st.get("flatten")
    assert [abs(x[1]) for x in v.reduces()] == [2.0]


@pytest.mark.parametrize("start", ["bootstrap", "running"])
def test_V8_2_diff_then_older_zero_never_unblocks(env, monkeypatch, start):
    """불일치(최초 대조 또는 운용 중) 뒤 더 오래된 0 조회가 와도 증가 0. 최신 증거로 설명될 때만 풀림."""
    state(env, hold={"LINK": 3.0} if start == "bootstrap" else None)
    v = TimedVenue(pos={"LINK": 1.0} if start == "bootstrap" else None)
    bot = Bot(env, v, monkeypatch)
    bot.run(0, 3)
    if start == "running":
        v.at(3)
        v.s["truth"]["LINK"] = 1.0                            # 기록 없이 바뀐 포지션(설명 안 되는 불일치)
        v.s["hist"].append([3, {"LINK": 1.0}])
        bot.tick(4)
        assert live.blocked(bot.st)
    v.set(pos_lag=10)                                         # 시각이 역행한 옛 조회(0)
    bot.w = W3
    bot.st["last_day"] = ""
    bot.run(5, 15)
    assert v.opens() == [] and live.blocked(bot.st)
    s = open_store(bot.st)
    from perp_bot import order_review
    v.set(pos_lag=0)
    bot.run(15, 17)
    assert v.opens() == []
    live.save_state(bot.st, env / "live_state.json")
    assert order_review.main(["--state", str(env / "live_state.json"), "accept", "LINK", "--qty", "1.0",
                              "--evidence", "거래소 포지션 화면 1.0 확인(03:17)"]) == 0
    s.close()
    bot.crash()
    bot.st["last_day"] = ""
    bot.st.pop("rebal_next", None)
    bot.run(17, 40)
    assert v.truth == {"LINK": 3.0} and bot.peak <= 3.0 + 1e-9    # 설명된 뒤에야 목표까지(2개만 더)


def test_V8_2_same_ms_and_1ms_fills_duplicates_reversed_count_once(env, monkeypatch):
    """지난 확인 조회와 같은 밀리초 체결(그 조회에 들었는지 시각만으로 모름), 1ms 뒤 체결, 중복·역순 수신 → 한 번씩만."""
    state(env)
    v = TimedVenue(fills_lag=2)
    bot = Bot(env, v, monkeypatch)
    bot.run(0, 2)                                             # 확인 커서 = 1분
    cur = open_store(bot.st).state()["last_verified_cursor"]
    v.at(2)
    for tid, q, t in (("x1", 1.0, cur), ("x2", 0.5, cur), ("x3", 0.5, cur + 1)):
        v.s["truth"]["LINK"] = round(v.s["truth"].get("LINK", 0.0) + q, 8)
        v.s["fills"].append({"tid": tid, "oid": 9, "coin": "LINK", "side": "B", "sz": q, "time": t, "minute": 2})
    v.s["hist"].append([2, dict(v.s["truth"])])
    v.s["fills"] += list(reversed(v.s["fills"][-3:]))         # 중복·역순
    v._save()
    bot.run(2, 4)
    assert live.blocked(bot.st)                               # 체결 기록 지연 중: 설명 안 됨
    bot.run(4, 10)
    s = open_store(bot.st)
    assert s.state()["verified"]["LINK"][0] == 20 and not live.blocked(bot.st)
    assert sorted(f["tid"] for f in s.fills(coin="LINK")) == ["x1", "x2", "x3"]


def test_V8_2_same_ms_fill_already_in_previous_read_not_double_counted(env, monkeypatch):
    """같은 밀리초 체결이 지난 확인 조회에 이미 들어 있던 경우(체결 기록만 늦게 옴) → 다시 더하지 않음."""
    state(env)
    v = TimedVenue(fills_lag=3)
    bot = Bot(env, v, monkeypatch)
    bot.tick(0)
    cur = open_store(bot.st).state()["last_verified_cursor"]
    v.at(1)
    v.s["truth"]["LINK"] = 1.0
    v.s["hist"].append([1, {"LINK": 1.0}])
    v.s["fills"].append({"tid": "y1", "oid": 9, "coin": "LINK", "side": "B", "sz": 1.0, "time": cur + 60_000,
                         "minute": 1})
    v._save()
    bot.run(1, 3)
    assert live.blocked(bot.st)                               # 체결 기록이 아직 안 옴 → 불일치(대기)
    bot.run(3, 8)
    s = open_store(bot.st)
    assert s.state()["verified"]["LINK"][0] == 10 and not live.blocked(bot.st)


def test_V8_1_legacy_ledger_with_reconciled_orders_goes_to_review(env, monkeypatch):
    """8차 이전 원장(대조와 확정 수량이 따로 커밋)에 대조된 주문이 있으면 운영자 대조 전 새 진입 0."""
    state(env)
    v = Venue()
    bot = Bot(env, v, monkeypatch, W3)
    bot.run(0, 5)
    assert v.truth == {"LINK": 3.0}
    s = open_store(bot.st)
    with s.tx() as db:
        db.execute("DELETE FROM meta WHERE k='atomic_reconcile'")
    s.close()
    bot.w = {"LINK": 0.12}
    bot.st["last_day"] = ""
    bot.run(5, 15)
    assert len(v.opens()) == 1 and "이전 판" in live.blocked(bot.st)
    from perp_bot import order_review
    live.save_state(bot.st, env / "live_state.json")
    assert order_review.main(["--state", str(env / "live_state.json"), "review-ok",
                              "--evidence", "거래소 포지션 3.0·원장 확정 3.0 일치 확인(03:15)"]) == 0
    bot.crash()
    bot.st["last_day"] = ""
    bot.run(15, 30)
    assert v.truth == {"LINK": 6.0}
