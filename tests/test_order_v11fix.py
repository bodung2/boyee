"""D15_V11_RELEASE_DECISION ①: 시작 대조 중 멈춘 뒤 옛 빈 조회로 전부 정리를 끝내지 않는다.
재현: 0분 빈 장부에서 전부 정리 요청(시작 대조 전) → 2분 외부 +3 → 3분 포지션 3·체결 기록 6분 지연 →
시작 대조 판정 중 실제 종료 → 4분 재시작에 1분 시점 빈 조회 → 최신 자료 복구."""
import pytest

from perp_bot import live, order_review
from tests.test_order_v10fix import _child
from tests.test_order_v8fix import env, Bot, Venue, state, open_store  # noqa: F401


def _active(st):
    s = open_store(st)
    n = len([x for x in s.exits() if x["phase"] != "DONE"])
    s.close()
    return n


def _setup(env, monkeypatch, point, frac=None):
    state(env)
    v = Venue(path=env / "venue.json")
    b = Bot(env, v, monkeypatch)
    v.set(pos_fail=1)
    live.close_all(b.st, v, "manual")                       # 0분: 조회 실패 → 시작 대조 전
    live.save_state(b.st, env / "live_state.json")
    s = open_store(b.st)
    assert s.state()["verified_at"] is None and b.st.get("flatten")
    s.close()
    v.at(2)
    v.external("LINK", 3.0)
    v.set(fills_lag=6)
    if frac:
        v.set(frac=list(frac))
    v.at(3)
    if point:
        r = _child(env, point)
        assert r.returncode == 77, (r.returncode, r.stderr[-300:])
        v._load()
    b = Bot(env, v, monkeypatch)
    b.crash()
    return v, b


@pytest.mark.parametrize("frac", [None, (0.5,)])
@pytest.mark.parametrize("point", ["baseline_judged", "baseline_precommit"])
def test_boot_crash_then_old_empty_read_never_completes_flatten(env, monkeypatch, point, frac):
    v, b = _setup(env, monkeypatch, point, frac)
    v.at(4)
    v.set(pos_lag=3)                                          # 1분 시점(빈 포지션) 조회
    b.tick(4)
    assert b.st.get("flatten") and _active(b.st) == 1 and v.truth == {"LINK": 3.0}
    b.restart()
    v.set(pos_lag=0)
    peak = 0.0
    for m in range(5, 16):
        b.tick(m)
        peak = max(peak, abs(v.truth.get("LINK", 0.0)))
        if v.truth:
            assert b.st.get("flatten") and _active(b.st) == 1, f"{m}분 잔량 {v.truth}인데 완료"
    sizes = [abs(x[1]) for x in v.reduces()]
    assert sizes == ([3.0] if frac is None else [3.0, 1.5]) and peak <= 3.0 and not v.opens()
    assert not v.truth
    # 실제 0이어도 시작 대조 중 멈춘 기록이 있어 완료하지 않음 — 운영자 대조 뒤에만
    assert b.st.get("flatten") and _active(b.st) == 1 and "LINK" not in str(v.truth)
    assert not any("전부 정리 확인(" in x["text"] for x in b.st["log"])
    live.save_state(b.st, env / "live_state.json")
    assert order_review.main(["--state", str(env / "live_state.json"), "accept", "LINK", "--qty", "0",
                              "--evidence", "거래소 LINK 0·미체결 없음 확인"]) == 0
    b.crash()
    b.run(16, 20)
    assert not b.st.get("flatten") and _active(b.st) == 0
    n = len(v.s["sent"])
    b.restart()
    b.run(20, 30)
    assert len(v.s["sent"]) == n and not v.truth                 # 다시 시작해도 추가 주문 없음


@pytest.mark.parametrize("case", ["no_crash", "no_fill_lag", "booted"])
def test_controls_complete_normally(env, monkeypatch, case):
    """대조군: 중단 없음 / 체결 지연 없음 / 정상 시작 대조 뒤 청산 → 3 줄이고 0 확인 뒤 자동 완료(운영자 불필요)."""
    if case == "booted":
        state(env)
        v = Venue()
        b = Bot(env, v, monkeypatch)
        b.tick(0)
        v.at(2)
        v.external("LINK", 3.0)
        v.set(fills_lag=6)
        b.run(2, 9)                                           # 8분에 체결 기록이 와서 외부 +3으로 설명됨
        live.close_all(b.st, v, "manual")
        b.run(9, 20)
    else:
        v, b = _setup(env, monkeypatch, None)
        if case == "no_fill_lag":
            v.set(fills_lag=0)
        b.run(4, 20)
    assert not v.truth and [abs(x[1]) for x in v.reduces()] == [3.0]
    assert not b.st.get("flatten") and _active(b.st) == 0


def test_missing_snapshot_time_or_failed_read_is_not_completion(env, monkeypatch):
    v, b = _setup(env, monkeypatch, "baseline_judged")
    v.set(fills_lag=0)
    b.run(4, 10)
    assert not v.truth
    monkeypatch.setattr(v, "snapshot_time", lambda: None)
    b.run(10, 13)
    assert b.st.get("flatten")
    monkeypatch.undo()
    b = Bot(env, v, monkeypatch)
    b.crash()
    v.set(pos_fail=2)
    b.run(13, 15)
    assert b.st.get("flatten") and _active(b.st) == 1
