"""D15_ORDER_REVIEW_V10 지적(P0-A·B·C, P1) 시험. 시작 대조(원장 최초 대조)가 끝나기 전의 경로."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from perp_bot import live, order_engine, order_review
from tests.test_order_v8fix import env, Bot, Venue, W3, state, open_store  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]

CHILD = r'''
import sys
sys.path[:0] = [{root!r}, {root!r} + '/src']
from pathlib import Path
from perp_bot import live
from tests.order_fakes import Venue
tmp = Path({tmp!r})
v = Venue(path=tmp / "venue.json")
live.STATE = tmp / "live_state.json"
live.now = lambda: v.t()
st = live.load_state(tmp / "live_state.json", account="paper")
live.reconcile(st, v, v.mids(), t=v.t())
live.save_state(st, tmp / "live_state.json")
'''


def _child(tmp, point):
    e = {**os.environ, order_engine.CRASH_ENV: point,
         "PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "src"), os.environ.get("PYTHONPATH", "")])}
    for k in ("PERP_LIVE", "HL_ACCOUNT_ADDRESS", "HL_API_PRIVATE_KEY"):
        e.pop(k, None)
    return subprocess.run([sys.executable, "-c", CHILD.format(root=str(ROOT), tmp=str(tmp))], env=e, cwd=str(ROOT),
                          capture_output=True, text=True, timeout=60)


# ------------------------------------------------------------------ P0-A
@pytest.mark.parametrize("replay", ["older", "same_time"])
@pytest.mark.parametrize("point", ["baseline_judged", "baseline_precommit"])
def test_P0A_crash_while_recording_first_diff(env, monkeypatch, point, replay):
    """장부 0, 실제 3, 목표 3. 첫 불일치 판정을 쓰기 전에 실제 종료(77) → 다음 실행에 옛 빈 조회 또는 같은 시각 빈 조회.
    증가 0. 시작 시도 중 멈춘 기록이 남아 최신 조회로도 자동 시작하지 않고 운영자 대조(accept) 뒤에만 풀림 → 그 뒤에도 매수 0."""
    state(env)
    v = Venue(pos={"LINK": 3}, path=env / "venue.json")
    v.s["hist"].insert(0, [-1, {}])
    v._save()
    r = _child(env, point)
    assert r.returncode == 77, (r.returncode, r.stderr[-300:])
    v._load()
    b = Bot(env, v, monkeypatch, W3)
    b.crash()
    if replay == "older":
        v.at(1)
        v.set(pos_lag=2)
    else:
        last_t = v.snapshot_time()
        monkeypatch.setattr(v, "positions", lambda: {})
        monkeypatch.setattr(v, "snapshot_time", lambda: last_t)
    b.tick(1)
    assert not v.opens() and live.blocked(b.st)
    monkeypatch.undo()
    b = Bot(env, v, monkeypatch, W3)
    b.crash()
    v.set(pos_lag=0)
    b.run(2, 10)
    assert not v.opens() and live.blocked(b.st)                # 최신 조회 3도 자동 시작 근거가 아님
    s = open_store(b.st)
    assert s.meta("boot_crash") == "1"
    s.close()
    live.save_state(b.st, env / "live_state.json")
    assert order_review.main(["--state", str(env / "live_state.json"), "accept", "LINK", "--qty", "3",
                              "--evidence", "거래소 포지션 3 확인"]) == 0
    b.crash()
    b.st["last_day"] = ""
    b.run(10, 20)
    assert not v.opens() and v.truth == {"LINK": 3}


# ------------------------------------------------------------------ P0-B
@pytest.mark.parametrize("case", ["reject", "partial_reject"])
@pytest.mark.parametrize("booted", [False, True])
def test_P0B_rejected_reduce_is_retried_until_zero(env, monkeypatch, case, booted):
    """전부 정리 중 줄이기 전용 주문이 명시적으로 거절(체결 0 확정) → 새 시도로 남은 양만 다시 줄이고 0 확인 뒤 완료.
    시작 대조 전(장부 0·실제 3 불일치)과 후 모두."""
    state(env, hold=None if not booted else {"LINK": 3.0})
    v = Venue(pos={"LINK": 3})
    b = Bot(env, v, monkeypatch)
    b.tick(0)
    assert bool(live.blocked(b.st)) != booted or booted
    if case == "reject":
        v.set(reject=1)
    else:
        v.set(frac=[0.5], reject=0)
    live.close_all(b.st, v, "manual")
    if case == "partial_reject":
        v.set(reject=1)
    b.run(1, 15)
    sizes = [abs(x[1]) for x in v.reduces()]
    assert not v.truth and not b.st.get("flatten"), (v.truth, sizes, live.blocked(b.st))
    # 요청마다 그때 남은 양만: 거절 → 같은 양 다시 / 절반 체결 → 남은 1.5만(거절된 시도 1번만 더)
    assert sizes in ([3.0, 3.0],) if case == "reject" else sizes in ([3.0, 3.0, 1.5], [3.0, 1.5, 1.5])
    assert not any(q > 0 for q in v.truth.values())


# ------------------------------------------------------------------ P0-C
LEGACY = {
    "pending": lambda st: st.__setitem__("pending", {"LINK": {"since": "2026-12-20T00:00:00+00:00", "tries": 1}}),
    "settle": lambda st: st.__setitem__("settle", {"wq": {}, "mids": {}, "touched": ["LINK"]}),
    "exit": lambda st: st["book"]["d15"].__setitem__("exit", {"LINK": {"qty": 3.0, "why": "손절"}}),
}


@pytest.mark.parametrize("hold", [False, True])
@pytest.mark.parametrize("kind", ["pending", "settle", "exit"])
@pytest.mark.parametrize("first", ["no_time", "other_coin_same_ms"])
def test_P0C_legacy_marks_survive_held_first_read(env, monkeypatch, kind, first, hold):
    """옛 미결(pending·rev 없는 settle·exit)이 있는 최초 기동 + 첫 조회가 최신성 보류.
    재시작 뒤에도 옛 미결 판정이 남아 운영자 대조 전 증가 0, 정리 몫·보유 장부를 지우지 않음."""
    real = {"LINK": 3.0} if (hold or kind == "exit") else {}
    state(env, hold={"LINK": 3.0} if hold else None)
    st = json.loads((env / "live_state.json").read_text(encoding="utf-8"))
    LEGACY[kind](st)
    (env / "live_state.json").write_text(json.dumps(st), encoding="utf-8")
    v = Venue(pos=real)
    b = Bot(env, v, monkeypatch, W3)
    b.crash()
    if first == "no_time":
        monkeypatch.setattr(v, "snapshot_time", lambda: None)
    else:
        v.s["fills"].append({"tid": "e1", "oid": 77, "coin": "ETH", "side": "B", "sz": 1.0, "time": v._ms(), "minute": 0})
        v.s["fills"].append({"tid": "e2", "oid": 78, "coin": "ETH", "side": "A", "sz": 1.0, "time": v._ms(), "minute": 0})
        v._save()
    b.tick(0)
    book0 = json.dumps(b.st["book"], sort_keys=True)
    monkeypatch.undo()
    b = Bot(env, v, monkeypatch, W3)
    b.restart()
    b.st["last_day"] = ""
    b.run(1, 12)
    assert not v.opens() and live.blocked(b.st)
    assert json.dumps(b.st["book"], sort_keys=True) == book0                  # 장부·정리 몫 그대로
    s = open_store(b.st)
    assert json.loads(s.meta("legacy_old"))
    s.close()


# ------------------------------------------------------------------ P1
def test_P1_hold_then_first_action_flatten(env, monkeypatch):
    """기존 hold 3(실제 3)에서 첫 동작이 전부 정리 → 이 원장이 만든 exit를 옛 미결로 보지 않음 → 3 줄이고 0 확인 뒤 완료."""
    state(env, hold={"LINK": 3.0})
    v = Venue(pos={"LINK": 3.0})
    b = Bot(env, v, monkeypatch)
    live.close_all(b.st, v, "manual")
    b.run(1, 10)
    assert not v.truth and not b.st.get("flatten") and [abs(x[1]) for x in v.reduces()] == [3.0]


def test_P1_recent_external_fill_before_ledger_start(env, monkeypatch):
    """원장 시작 1분 전의 외부 +3이 장부 3·포지션 3에 이미 들어 있음 → 시작 대조 뒤 그 체결을 다시 기대하지 않음."""
    state(env, hold={"LINK": 3.0})
    v = Venue()
    v.at(0)
    v.external("LINK", 3.0)
    v.at(1)
    b = Bot(env, v, monkeypatch)
    b.run(1, 10)
    assert not live.blocked(b.st) and not v.opens()
    s = open_store(b.st)
    assert all(f["applied"] for f in s.fills(coin="LINK"))
    s.close()


@pytest.mark.parametrize("prior", [0, 13])
def test_P1_thirteen_same_ms_fills(env, monkeypatch, prior):
    """같은 ms 0.1×13건: 전부 신규(prior 0) 또는 전부 지난 조회에 포함(prior 13)이면 12건 한도와 무관하게 복구."""
    state(env)
    v = Venue(fills_lag=2)
    b = Bot(env, v, monkeypatch)
    b.tick(0)
    cur = open_store(b.st).state()["last_verified_cursor"]
    v.at(1)
    for i in range(13):
        v.s["truth"]["LINK"] = round(v.s["truth"].get("LINK", 0.0) + 0.1, 8)
        v.s["fills"].append({"tid": f"z{i}", "oid": 900 + i, "coin": "LINK", "side": "B", "sz": 0.1, "time": cur,
                             "minute": 1})
    v.s["hist"].append([0 if prior else 1, dict(v.s["truth"])])
    v.s["hist"].sort(key=lambda h: h[0])
    v._save()
    b.run(1, 10)
    s = open_store(b.st)
    assert s.state()["verified"]["LINK"][0] == 13 and not live.blocked(b.st)
    s.close()
