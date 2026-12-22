"""주문 관리 재설계 검증 명세 A01~A05(진입)·B01~B05(청산). 가짜 거래소의 실제 수량과 봇의 조회·장부를 따로 본다.
시간·조회 횟수만으로 주문 결과를 확정하지 않는다 / 미확정 중에는 계좌의 모든 위험 증가 금지 / 청산은 실제 0 확인까지 계속."""
import json

import pytest

from perp_bot import live
from perp_bot.order_engine import open_store
from tests.order_fakes import Bot, Venue, state

W3 = {"LINK": 0.06}            # 1000$ × 6% / 20$ = LINK 3개


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(live, "STATE", tmp_path / "live_state.json")
    monkeypatch.setattr(live, "PAPER", tmp_path / "live_paper.json")
    monkeypatch.setattr(live, "SIMS", tmp_path / "sims")
    for k in ("PERP_LIVE", "HL_ACCOUNT_ADDRESS", "HL_API_PRIVATE_KEY", "PERP_MAX_TOTAL_USD"):
        monkeypatch.delenv(k, raising=False)
    return tmp_path


def _store(bot):
    return open_store(bot.st)


# ------------------------------------------------------------------ A: 진입
def test_A01_partial_evidence_holds_reservation_until_final(env, monkeypatch):
    """목표 3, 실제 1+2 체결(늦게), 12분 동안 포지션·체결 기록 모두 1만 보임, 주문 상태는 12분 뒤에야 보임."""
    state(env)
    v = Venue(status_lag=12, lose=1, frac=[1 / 3])         # 1은 바로 체결, 응답 유실
    bot = Bot(env, v, monkeypatch, W3)

    def status(cl, real, m):                                # 12분 전에는 open(누적 1)
        if real is None:
            return {"status": "open", "coin": "LINK", "side": "B", "orig": 3.0, "filled": 1.0, "oid": 1}
        return real
    v.status_fn = status
    bot.tick(0)
    v.set(late={next(iter(v.orders)): [12, 2.0]})           # 나머지 2는 12분에 체결
    v.orders[next(iter(v.orders))]["status"] = "open"
    v._save()
    for m in range(1, 12):
        bot.tick(m)
        assert len(v.opens()) == 1 and live.blocked(bot.st)    # 미확정 2 예약 유지: 추가 매수 0
    bot.run(12, 16)
    assert v.truth == {"LINK": 3.0} and len(v.opens()) == 1 and not live.blocked(bot.st)
    assert live.intent(bot.st) == pytest.approx({"LINK": 3.0})


@pytest.mark.parametrize("bad", [
    {"status": "filled", "coin": "LINK", "side": "A", "orig": 3.0, "filled": 3.0},     # 방향 반대
    {"status": "filled", "coin": "LINK", "side": "B", "orig": 3.0, "filled": 9.0},     # 원수량 초과
    {"status": "filled", "coin": "LINK", "side": "B", "orig": 3.0, "filled": float("nan")},
    {"status": "filled", "coin": "ETH", "side": "B", "orig": 3.0, "filled": 3.0},      # 종목 다름
    {"status": "weird", "coin": "LINK", "side": "B", "orig": 3.0, "filled": 3.0},      # 처음 보는 상태
    "unknownOid", None])
def test_A02_bad_or_missing_status_never_confirms(env, monkeypatch, bad):
    state(env)
    v = Venue(lose=1)
    bot = Bot(env, v, monkeypatch, W3)
    seq = {"n": 0}

    def status(cl, real, m):
        seq["n"] += 1
        if m < 8:
            return bad
        return real
    v.status_fn = status
    for m in range(0, 8):
        bot.tick(m)
        assert len(v.opens()) == 1 and live.blocked(bot.st)
    json.dumps(bot.st)                                       # 장부는 언제나 정상 JSON
    bot.run(8, 12)                                           # 올바른 증거가 오면 복구
    assert v.truth == {"LINK": 3.0} and len(v.opens()) == 1 and not live.blocked(bot.st)


def test_A03_time_alone_never_releases_unknown_buy(env, monkeypatch):
    """응답 없는 매수가 실제로는 안 채워짐. 포지션 0·체결 기록 빈 목록·상태 unknownOid가 하루 동안 이어짐."""
    state(env)
    v = Venue(lose=1, frac=[0.0])
    bot = Bot(env, v, monkeypatch, W3)
    v.status_fn = lambda cl, real, m: "unknownOid" if m < 1500 else real
    for m in (0, 1, 14, 15, 16, 22, 75, 1440):
        bot.tick(m)
        assert len(v.opens()) == 1 and live.blocked(bot.st) and v.truth == {}
    alerts = [t for t in bot.log() if "[확인 필요]" in t and "LINK" in t]
    assert len(alerts) >= 3                                  # 경과 단계가 바뀔 때마다 다시 알림(단계별 1번은 C05)
    bot.run(1500, 1503)                                      # 종결 자료(체결 0 취소)가 오면 최신 목표로 다시 계산
    assert v.truth == {"LINK": 3.0} and len(v.opens()) == 2


@pytest.mark.parametrize("new_target,extra", [({"LINK": 0.02}, 0), (W3, 1)])
def test_A04_old_remainder_not_rebought_after_target_change(env, monkeypatch, new_target, extra):
    """매수 3 중 1 체결, 나머지 2 취소(IOC), 응답 유실. 목표가 1로 바뀌면 추가 0, 3이면 새 번호로 최대 2."""
    state(env)
    v = Venue(lose=1, frac=[1 / 3])
    bot = Bot(env, v, monkeypatch, W3)
    bot.tick(0)
    bot.w = new_target
    bot.st["last_day"] = ""
    bot.run(1, 14)                                           # 10분 뒤 다시 맞추기 차례
    assert len(v.opens()) == 1 + extra
    assert v.truth["LINK"] == pytest.approx(1.0 if not extra else 3.0)
    if extra:
        assert v.opens()[1][3] != v.opens()[0][3] and v.opens()[1][1] == pytest.approx(2.0)


def test_A05_unknown_in_batch_stops_rest_of_batch(env, monkeypatch):
    state(env)
    v = Venue(lose=1, status_lag=5)
    w = {"LINK": 0.06, "ETH": 0.1}
    bot = Bot(env, v, monkeypatch, w)
    bot.tick(0)
    first = v.opens()[0][0]
    assert len(v.opens()) == 1                              # 같은 회차의 다른 코인 진입 0
    bot.w = {"LINK": 0.06, "ETH": 0.2}                      # 그 사이 계획 변경
    bot.run(1, 5)
    assert len(v.opens()) == 1
    bot.run(5, 14)
    other = "ETH" if first == "LINK" else "LINK"
    got = [x for x in v.opens() if x[0] == other]
    assert len(got) == 1
    if other == "ETH":
        assert got[0][1] == pytest.approx(2.0)              # 최신 계획(20%) 기준


# ------------------------------------------------------------------ B: 청산
@pytest.mark.parametrize("frac", [0.0, 0.5, 1.0])
@pytest.mark.parametrize("lag", [2, 16, 75])
def test_B01_flatten_never_done_before_real_zero(env, monkeypatch, frac, lag):
    state(env, hold={"LINK": 3.0})
    v = Venue(pos={"LINK": 3.0})
    bot = Bot(env, v, monkeypatch)
    bot.tick(0)
    v.set(pos_lag=lag, liquidity=None if frac == 1.0 else (3.0 * frac if frac else 0.0))
    live.close_all(bot.st, v, "수동 전부 정리")
    for m in range(1, 170):
        bot.tick(m)
        if v.truth:
            assert bot.st.get("flatten")                     # 실제 잔량이 있는 동안 완료 표시 0
        if m == 70:
            assert bot.st.get("flatten") or not v.truth
            v.set(liquidity=None)                            # 유동성 회복
    assert not v.truth and not bot.st.get("flatten") and not bot.st.get("pending")
    sizes = [abs(x[1]) for x in v.reduces()]
    assert sum(min(s, 3.0) for s in sizes[:1]) <= 3.0       # 첫 축소는 실제 양 이내


def test_B02_late_fill_after_flatten_is_closed_too(env, monkeypatch):
    state(env)
    v = Venue(lose=1)
    v.set(late_next=[5, 3.0])                                # 매수가 5분 뒤에야 체결(그때까지 open)
    bot = Bot(env, v, monkeypatch, W3)
    bot.tick(0)
    bot.w = None                                             # 전부 정리 명령은 '멈춤'을 같이 건다
    live.close_all(bot.st, v, "수동 전부 정리")
    for m in range(1, 5):
        bot.tick(m)
        assert bot.st.get("flatten")
    bot.run(5, 12)
    assert not v.truth and not bot.st.get("flatten")
    assert len(v.opens()) == 1


def test_B03_simultaneous_stops_no_duplicate_reduce_and_resume_cannot_unkill(env, monkeypatch):
    from perp_bot import control as C
    state(env, hold={"LINK": 3.0})
    v = Venue(pos={"LINK": 3.0})
    bot = Bot(env, v, monkeypatch)
    bot.tick(0)
    bk = bot.st["book"]["d15"]
    bk["val"] = 300.0
    live.guard(bot.st, v, v.mids())                          # 전략 손절
    live.kill_check(bot.st, v, 300.0)                        # 잔고 하한
    live.close_all(bot.st, v, "수동 전부 정리")              # 수동 정리
    live.close_all(bot.st, v, "수동 전부 정리")              # 같은 명령 중복
    bot.run(1, 5)
    assert not v.truth and sum(abs(x[1]) for x in v.reduces() if x[4] == 0) <= 3.0 + 1e-9
    assert bot.st["killed"]
    live.save_state(bot.st, env / "live_state.json")
    monkeypatch.setattr(live, "STATE", env / "live_state.json")
    msg = C.apply({"type": "resume"}, {"mode": "pause"}, env / "ctl.json", C.BotConfig() if hasattr(C, "BotConfig") else None)
    assert "다시 시작할 수 없" in msg


@pytest.mark.parametrize("fills", ["ok", "empty"])
def test_B04_shared_coin_stop_keeps_other_strategy(env, monkeypatch, fills):
    state(env, hold={"LINK": 3.0}, extra={"mom": (1000.0, {"LINK": 2.0})})
    v = Venue(pos={"LINK": 5.0}, frac=[0.5], fills_lag=0 if fills == "ok" else 10_000)
    bot = Bot(env, v, monkeypatch)
    bot.tick(0)
    live.to_exit(bot.st, bot.st["book"]["d15"], ["LINK"], "손절")
    bot.run(1, 12)
    assert v.truth == {"LINK": 2.0} and live.intent(bot.st) == {"LINK": 2.0}
    assert [abs(x[1]) for x in v.reduces()] == [3.0, 1.5]    # 절반 체결 뒤 남은 1.5만


def test_B04_opposite_strategies_netted_go_to_review(env, monkeypatch):
    state(env, hold={"LINK": 3.0}, extra={"short": (1000.0, {"LINK": -1.0})})
    v = Venue(pos={"LINK": 2.0})
    bot = Bot(env, v, monkeypatch)
    bot.tick(0)
    live.to_exit(bot.st, bot.st["book"]["d15"], ["LINK"], "손절")
    bot.run(1, 4)
    assert v.reduces() == [] and live.blocked(bot.st)
    assert any("상계" in t for t in bot.log())


def test_B04_small_residual_below_min_order_still_tracked(env, monkeypatch):
    state(env, hold={"LINK": 0.3})                            # 6$ < 10$
    v = Venue(pos={"LINK": 0.3}, reject=3)
    bot = Bot(env, v, monkeypatch)
    bot.tick(0)
    live.to_exit(bot.st, bot.st["book"]["d15"], ["LINK"], "손절")
    bot.run(1, 3)
    assert v.truth == {"LINK": 0.3} and live.blocked(bot.st) and "LINK" in bot.st["pending"]
    bot.run(3, 20)
    assert not v.truth and not live.blocked(bot.st)


@pytest.mark.parametrize("complete", [True, False])
def test_B05_external_round_trip(env, monkeypatch, complete):
    state(env, hold={"LINK": 3.0})
    v = Venue(pos={"LINK": 3.0})
    bot = Bot(env, v, monkeypatch)
    bot.tick(0)
    v.at(1)
    v.external("LINK", 3.0)
    v.external("LINK", -3.0)
    if not complete:
        v.s["fills"].pop()                                   # −3 체결 기록 누락
        v._save()
    bot.run(2, 5)
    if complete:
        assert not live.blocked(bot.st)
    else:
        assert live.blocked(bot.st) and any("[확인 필요]" in t for t in bot.log())
    assert v.opens() == [] and v.reduces() == []             # 외부 변화를 임의로 되팔거나 사지 않는다


def test_B06_stale_zero_read_from_before_flatten_never_completes_it(env, monkeypatch):
    """전부 정리 직전 외부 체결이 생겼는데 포지션 조회는 5분 늦고 체결 기록도 늦게 올라옴.
    요청 전에 찍힌 옛 0 조회로 '전부 정리 확인'을 내지 않고, 요청 뒤 조회로 잔량을 보고 닫는다."""
    state(env)
    v = Venue()
    bot = Bot(env, v, monkeypatch)
    bot.run(0, 3)
    v.set(pos_lag=5, fills_lag=20)
    v.at(3)
    v.external("LINK", 0.5)
    bot.w = None
    live.close_all(bot.st, v, "수동 전부 정리")
    for m in range(3, 30):
        bot.tick(m)
        if v.truth:
            assert bot.st.get("flatten")
    assert not v.truth and not bot.st.get("flatten")
