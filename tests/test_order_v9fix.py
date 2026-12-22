"""D15_ORDER_REVIEW_V9 반례(Codex D15_extra9.py)와 회복 경로.
P0-1 최초 불일치 뒤 더 오래된 0 / P0-2 같은 시각 0 재응답 / 커서 경계 ±1ms / 같은 ms 일부 포함 / 주문 종결 시각."""
import pytest

from tests.test_order_v8fix import env, Bot, Venue, W3, state, live, open_store  # noqa: F401


def _settle(bot, v, a, b):
    v.set(pos_lag=0)
    bot.run(a, b)


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("flat", [False, True])
def test_P0_1_first_diff_then_older_zero(env, monkeypatch, restart, flat):
    """장부 0, 거래소 3으로 첫 대조 실패 → (재시작) → 2분 늦은 빈 조회. 매수 0·거짓 완료 0, 최신 조회 뒤에도 운영자 대조 전 증가 0."""
    state(env)
    v = Venue(pos={"LINK": 3})
    v.s["hist"].insert(0, [-1, {}])
    b = Bot(env, v, monkeypatch)
    b.tick(0)
    assert live.blocked(b.st)
    s = open_store(b.st)
    assert s.meta("snap_hwm") is not None and s.meta("diff_t") is not None   # 첫 대조 실패도 원장에 남음
    s.close()
    if restart:
        b.crash()
    v.at(1)
    v.set(pos_lag=2)
    assert not v.positions()                                   # 지연 직후 실제로 빈 포지션이 옴
    if flat:
        live.close_all(b.st, v, "manual")
        assert not v.truth or b.st.get("flatten")
    else:
        b.w = W3
        b.tick(1)
        assert not v.opens() and live.blocked(b.st)
    _settle(b, v, 2, 10)
    if flat:                                                   # 최신 조회로 3을 확인하고 3만 줄인 뒤 0 확인 후 완료
        assert not v.truth and not b.st.get("flatten") and [abs(x[1]) for x in v.reduces()] == [3.0]
    else:
        assert not v.opens() and live.blocked(b.st)            # 설명 안 되는 3은 운영자 대조 전까지 막음


@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_cursor_boundary_late_external_fill(env, monkeypatch, delta):
    """옛 0이 반복되는 중 외부 +3의 시각이 확인 커서 −1/0/+1ms → 어느 경우든 매수 0. 최신 조회 뒤에도 0(이미 3)."""
    state(env)
    v = Venue()
    b = Bot(env, v, monkeypatch)
    b.tick(0)
    cur = v.snapshot_time()
    v.at(1)
    v.external("LINK", 3)
    v.s["fills"][-1]["time"] = cur + delta
    v._save()
    v.set(pos_lag=1)
    b.w = W3
    b.tick(1)
    assert not v.opens()
    _settle(b, v, 2, 12)
    assert not v.opens() and v.truth == {"LINK": 3.0} and b.peak <= 3.0 + 1e-9


def test_same_ms_partly_in_previous_read(env, monkeypatch):
    """같은 ms 외부 +1은 최초 장부 1에 포함, 직후 같은 ms +2는 미포함, 체결 기록 2분 지연 → 부분 포함으로 설명돼 복구(원장 3)."""
    state(env, hold={"LINK": 1})
    v = Venue(fills_lag=2)
    v.at(0)
    v.external("LINK", 1)
    b = Bot(env, v, monkeypatch)
    b.tick(0)
    v.external("LINK", 2)
    b.run(1, 8)
    s = open_store(b.st)
    assert not live.blocked(b.st) and s.state()["verified"]["LINK"][0] == 30
    assert [f["applied"] for f in s.fills(coin="LINK")] == [1, 1]
    s.close()


@pytest.mark.parametrize("flat", [True, False])
def test_P0_2_same_clock_zero_replay(env, monkeypatch, flat):
    """T에 0 확인 → 같은 T에 외부 +3 → 같은 T의 0이 다시 옴. 매수 0·거짓 완료 0.
    최신 조회 복귀 뒤: 진입은 매수 0(이미 3), 정리는 3만 줄이고 0 확인 뒤 완료."""
    state(env)
    v = Venue()
    b = Bot(env, v, monkeypatch)
    b.tick(0)
    last = v.positions()
    if flat:
        v.set(pos_fail=1)
        live.close_all(b.st, v, "manual")
        assert b.st.get("flatten")
    else:
        b.w = W3
    v.external("LINK", 3)
    v.set(pos_lag=1)
    real = v.positions
    monkeypatch.setattr(v, "positions", lambda: dict(last))
    b.tick(1)
    if flat:
        assert not v.truth or b.st.get("flatten")
    else:
        assert not v.opens()
    monkeypatch.setattr(v, "positions", real)
    _settle(b, v, 2, 12)
    if flat:
        assert not v.truth and not b.st.get("flatten") and [abs(x[1]) for x in v.reduces()] == [3.0]
    else:
        assert not v.opens() and v.truth == {"LINK": 3.0}


def test_order_final_time_newer_than_read_holds(env, monkeypatch):
    """주문 상태 조회가 '체결 완료(시각 X)'를 줬는데 포지션 조회는 X보다 앞 → 그 조회로 확정하지 않음."""
    state(env)
    v = Venue(lose=1, fills_down=0)
    b = Bot(env, v, monkeypatch, W3)
    b.tick(0, rebal=False)
    real = v.order_status

    def st_late(cl):
        r = real(cl)
        if r:
            r = dict(r, status_time=v.snapshot_time() + 120_000)
        return r
    monkeypatch.setattr(v, "order_status", st_late)
    b.tick(1)                                                  # 매수 응답 유실 → 결과 모름
    assert len(v.opens()) == 1
    v.set(fills_down=1)                                        # 체결 기록이 안 와서 주문 상태만이 근거
    b.run(2, 4)
    s = open_store(b.st)
    assert s.meta("ft:LINK") is not None and live.blocked(b.st)
    s.close()
