"""검증 명세 C01~C06: 강제 종료·동시 실행·원장 손상·체결 기록 이상·장기 미해결 경보·증거 복구.
C01은 자식 프로세스를 경계마다 실제로 끝내고(os._exit), 가짜 거래소 상태는 부모가 파일로 보관한다."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from perp_bot import live, order_engine, order_review
from perp_bot.order_store import Store
from tests.order_fakes import Bot, Venue, state

ROOT = Path(__file__).resolve().parents[1]
W3 = {"LINK": 0.06}

CHILD = r'''
import sys, json
sys.path[:0] = [{root!r}, {root!r} + '/src']
from pathlib import Path
from perp_bot import live
from tests.order_fakes import Venue, plans
tmp = Path({tmp!r})
v = Venue(path=tmp / "venue.json")
live.STATE = tmp / "live_state.json"
live.now = lambda: v.t()
st = live.load_state(tmp / "live_state.json", account="paper")
live.reconcile(st, v, v.mids(), t=v.t())
live.rebalance(st, v, {{"mode": "run", "risk": 1.0}}, plans=plans({w!r}))
live.save_state(st, tmp / "live_state.json")
'''


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "STATE", tmp_path / "live_state.json")
    monkeypatch.setattr(live, "PAPER", tmp_path / "live_paper.json")
    monkeypatch.setattr(live, "SIMS", tmp_path / "sims")
    for k in ("PERP_LIVE", "HL_ACCOUNT_ADDRESS", "HL_API_PRIVATE_KEY", "PERP_MAX_TOTAL_USD", order_engine.CRASH_ENV):
        monkeypatch.delenv(k, raising=False)
    return tmp_path


def _child(tmp, point):
    code = CHILD.format(root=str(ROOT), tmp=str(tmp), w=W3)
    env = {**os.environ, order_engine.CRASH_ENV: point or "", "PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "src"), os.environ.get("PYTHONPATH", "")])}
    for k in ("PERP_LIVE", "HL_ACCOUNT_ADDRESS", "HL_API_PRIVATE_KEY"):
        env.pop(k, None)
    return subprocess.run([sys.executable, "-c", code], env=env, cwd=str(ROOT), capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("point,venue_orders", [("prepared", 0), ("dispatching", 0), ("sent", 1), ("recorded", 1), ("", 1)])
def test_C01_crash_at_each_boundary_never_duplicates(env, monkeypatch, point, venue_orders):
    state(env)
    v = Venue(path=env / "venue.json")
    r = _child(env, point)
    assert r.returncode == (77 if point else 0), r.stderr[-2000:]
    v._load()
    assert len(v.opens()) == venue_orders                     # 거래소에 닿은 주문 수(경계별)
    bot = Bot(env, v, monkeypatch, W3)                        # 재시작
    bot.run(1, 14)
    if point == "dispatching":
        # 보내는 중 멈춤: 거래소가 받았는지 알 수 없음 → 다시 보내지 않고 막은 채 경보(상태 조회에 아무것도 없음)
        assert v.opens() == [] and live.blocked(bot.st)
        assert any("[확인 필요]" in t for t in bot.log())
        s = order_engine.open_store(bot.st)
        cl = s.orders(("UNKNOWN",))[0]["cloid"]
        s.close()
        assert order_review.main(["--state", str(env / "live_state.json"), "resolve", cl, "--filled", "0",
                                  "--evidence", "거래소 주문 내역에 이 번호 없음, 미결 주문 없음(테스트)"]) == 0
        bot.restart()
        bot.run(14, 28)
    assert len(v.opens()) == 1 and v.truth == {"LINK": 3.0}   # 같은 의도의 중복 전송 0, 최종 3
    assert not live.blocked(bot.st)


def test_C02_single_writer_duplicate_command_and_stale_epoch(env, monkeypatch, tmp_path):
    from perp_bot import control as C
    state(env)
    v = Venue()
    bot = Bot(env, v, monkeypatch, W3)
    bot.tick(0, rebal=False)
    other = Store(order_engine.ledger_path(bot.st), "paper")
    assert other.writer()                                     # 다른 실행기가 잠금을 쥐고 있음(시간이 지나도 빼앗지 않음)
    bot.tick(1)
    assert v.opens() == [] and any("다른 실행기" in t for t in bot.log())
    other.close()
    # 보내기 직전 세대가 바뀌면(정지·전부 정리) 그 주문은 로컬 취소
    real = order_engine._crash

    def hook(p):
        if p == "prepared":
            live.start_flatten(bot.st, "시험: 보내기 직전 전부 정리")
        real(p)
    monkeypatch.setattr(order_engine, "_crash", hook)
    bot.st["last_day"] = ""
    bot.st.pop("rebal_next", None)
    bot.tick(2)
    assert v.opens() == []
    monkeypatch.setattr(order_engine, "_crash", real)
    # 같은 명령 ID는 한 번만
    monkeypatch.setattr(C, "CONTROL", tmp_path / "control.json")
    live.save_state(bot.st, env / "live_state.json")
    ctl = {"mode": "run", "risk": 1.0, "done": [], "log": []}
    m1 = C.apply({"id": "cmd-1", "type": "closeall"}, ctl, tmp_path / "s.json", C.BotConfig(), broker=v)
    m2 = C.apply({"id": "cmd-1", "type": "closeall"}, ctl, tmp_path / "s.json", C.BotConfig(), broker=v)
    assert "이미 처리함" in m2 and "이미 처리함" not in m1 and ctl["mode"] == "pause"


def test_C03_corrupt_or_missing_ledger_never_starts_empty(env, monkeypatch):
    state(env, hold={"LINK": 3.0})
    v = Venue(pos={"LINK": 3.0})
    bot = Bot(env, v, monkeypatch, W3)
    bot.tick(0)
    p = order_engine.ledger_path(bot.st)
    p.write_bytes(b"not a database" * 100)                    # 손상
    bot.st["last_day"] = ""
    bot.tick(1)
    assert v.opens() == [] and live.blocked(bot.st) and any("원장" in t for t in bot.log())
    p.unlink()                                                # 누락(장부는 원장이 있었다고 함)
    bot.tick(2)
    assert v.opens() == [] and v.reduces() == [] and live.blocked(bot.st) and not p.exists()


def test_C03_position_failure_and_clock_change(env, monkeypatch):
    state(env, hold={"LINK": 3.0})
    v = Venue(pos={"LINK": 3.0})
    bot = Bot(env, v, monkeypatch)
    bot.tick(0)
    v.set(pos_fail=4)
    live.close_all(bot.st, v, "수동 전부 정리")              # 조회 실패 중에도 마지막 확인 수량을 줄이기 전용으로
    assert not v.truth and len(v.reduces()) == 1
    bot.tick(5)
    assert bot.st.get("flatten")                              # 조회 실패가 정지·정리 의도를 지우지 않음
    bot.tick(3)                                               # 시계가 거꾸로
    bot.run(6, 9)
    assert not bot.st.get("flatten") and not v.truth


def test_C04_duplicate_out_of_order_and_late_fills_count_once(env, monkeypatch):
    state(env, hold={"LINK": 3.0})
    v = Venue(pos={"LINK": 3.0}, fills_lag=3)
    bot = Bot(env, v, monkeypatch)
    bot.tick(0)
    v.at(1)
    v.external("LINK", 1.0)
    v.s["fills"].append(dict(v.s["fills"][-1]))               # 같은 체결 두 번
    v.s["fills"].insert(0, v.s["fills"].pop())                 # 순서 뒤집기
    v._save()
    bot.run(1, 3)
    assert live.blocked(bot.st)                               # 체결 기록이 오기 전: 설명 안 되는 차이 → 막음
    bot.run(4, 7)
    s = order_engine.open_store(bot.st)
    assert s.state()["verified"]["LINK"][0] == 40 and len(s.fills(coin="LINK")) == 1
    s.close()
    assert v.opens() == [] and v.reduces() == [] and not live.blocked(bot.st)


def test_C05_long_unresolved_alerts_once_per_stage_across_restarts(env, monkeypatch):
    state(env)
    v = Venue(lose=1)
    v.status_fn = lambda cl, real, m: None if m < 1500 else real
    bot = Bot(env, v, monkeypatch, W3)
    for m in range(0, 1441, 1 if False else 1):
        if m in (29, 119, 719):
            bot.restart()
        if m % 1 == 0 and (m < 40 or m % 5 == 0 or m in (119, 120, 719, 720)):
            bot.tick(m)
    al = [t for t in bot.log() if "[확인 필요]" in t and "LINK 주문 결과" in t]
    # 즉시 → 30분 → 120분 → 720분 → 1440분(12시간마다), 단계마다 한 번(재시작해도 중복 없음)
    s = order_engine.open_store(bot.st)
    stages = [a for a in s.alerts() if a["key"] == "coin:LINK:unknown"][0]["stage"]
    s.close()
    assert stages == 5 and live.blocked(bot.st) and len(v.opens()) == 1
    assert len([t for t in bot.log()[-40:] if "LINK 주문 결과" in t]) <= 5 and al


def test_C06_restored_evidence_resumes(env, monkeypatch):
    state(env)
    v = Venue(lose=1, pos_lag=0)
    v.status_fn = lambda cl, real, m: None if m < 30 else real
    bot = Bot(env, v, monkeypatch, W3)
    bot.run(0, 29)
    assert live.blocked(bot.st) and len(v.opens()) == 1
    bot.run(30, 32)
    assert not live.blocked(bot.st) and v.truth == {"LINK": 3.0} and len(v.opens()) == 1
    json.dumps(bot.st)
