"""D15_HL_RELEASE_REVIEW_V7 필수 기준(P0-1~P0-5, P1-1·P1-2) 시험.
- 공식 SDK(hyperliquid-python-sdk) 어댑터 시험은 SDK의 HTTP 전송(requests.Session.post)만 가짜 응답으로 바꾼다.
  네트워크·실주문 없음. 키는 시험 안에서 만든 임시 키(실계좌와 무관)."""
import json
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
    for k in ("PERP_LIVE", "HL_ACCOUNT_ADDRESS", "HL_API_PRIVATE_KEY", "PERP_MAX_TOTAL_USD", order_engine.CRASH_ENV,
              "HL_TESTNET"):
        monkeypatch.delenv(k, raising=False)
    return tmp_path


def _child(tmp, code, point):
    env = {**os.environ, order_engine.CRASH_ENV: point,
           "PYTHONPATH": os.pathsep.join([str(ROOT), str(ROOT / "src"), os.environ.get("PYTHONPATH", "")])}
    for k in ("PERP_LIVE", "HL_ACCOUNT_ADDRESS", "HL_API_PRIVATE_KEY"):
        env.pop(k, None)
    head = (f"import sys\nsys.path[:0] = [{str(ROOT)!r}, {str(ROOT / 'src')!r}]\nfrom pathlib import Path\n"
            f"from perp_bot import live\nfrom tests.order_fakes import Venue\ntmp = Path({str(tmp)!r})\n"
            "v = Venue(path=tmp / 'venue.json')\nlive.STATE = tmp / 'live_state.json'\nlive.now = lambda: v.t()\n"
            "st = live.load_state(tmp / 'live_state.json', account='paper')\n")
    return subprocess.run([sys.executable, "-c", head + code], env=env, cwd=str(ROOT), capture_output=True, text=True,
                          timeout=60)


# ------------------------------------------------------------------ P0-1 손절 복구
@pytest.mark.parametrize("how", ["memory", "process"])
def test_P01_stop_survives_crash_before_json_save_no_rebuy(env, monkeypatch, how):
    """보유 3, 전략 손절 → 축소 주문 1.5만 체결된 직후 장부(JSON) 저장 전에 죽음 → 재시작, 가격 반등, 목표는 다시 3.
    원장에 남은 손절 결정으로 되살려 추가 매수 0, 남은 1.5만 줄인다."""
    state(env, hold={"LINK": 3.0})
    v = Venue(pos={"LINK": 3.0}, path=env / "venue.json")
    bot = Bot(env, v, monkeypatch)
    bot.st["last_day"] = v.t().strftime("%Y-%m-%d")
    bot.tick(0)
    v.set(frac=[0.5])
    if how == "memory":
        v.at(1)
        bk = bot.st["book"]["d15"]
        bk["off"] = "전략 손절선"
        live.to_exit(bot.st, bk, ["LINK"], "전략 손절선")
        live.reconcile(bot.st, v, v.mids(), t=v.t())          # 축소 주문 → 1.5 체결
        bot.crash()                                          # JSON은 손절 전 그대로
    else:
        v.at(1)
        code = ("bk = st['book']['d15']\nbk['off'] = '전략 손절선'\nlive.to_exit(st, bk, ['LINK'], '전략 손절선')\n"
                "live.reconcile(st, v, v.mids(), t=v.t())\nlive.save_state(st, tmp / 'live_state.json')\n")
        r = _child(env, code, "recorded")                    # 응답 기록 직후 강제 종료(장부 저장 전)
        assert r.returncode == 77, r.stderr
        v._load()
        bot.crash()
    assert v.truth == {"LINK": 1.5}
    assert bot.st["book"]["d15"].get("off") is None          # 정말로 JSON에는 손절이 없음
    bot.w, bot.st["last_day"] = W3, ""                       # 반등: 다음 다시 맞추기는 3개를 원함
    bot.run(2, 30)
    assert v.opens() == [] and not v.truth                   # 추가 매수 0, 남은 1.5까지 정리
    assert [abs(x[1]) for x in v.reduces()] == [3.0, 1.5]
    assert bot.st["book"]["d15"]["off"] and any("되살림" in t for t in bot.log())


def test_P01_stop_keeps_other_strategy_share_after_crash(env, monkeypatch):
    state(env, hold={"LINK": 3.0}, extra={"mom": (1000.0, {"LINK": 2.0})})
    v = Venue(pos={"LINK": 5.0}, frac=[0.5])
    bot = Bot(env, v, monkeypatch)
    bot.tick(0)
    v.at(1)
    bk = bot.st["book"]["d15"]
    bk["off"] = "전략 손절선"
    live.to_exit(bot.st, bk, ["LINK"], "전략 손절선")
    live.reconcile(bot.st, v, v.mids(), t=v.t())
    bot.crash()
    bot.run(2, 20)
    assert v.truth == {"LINK": 2.0} and v.opens() == [] and live.intent(bot.st) == {"LINK": 2.0}


# ------------------------------------------------------------------ P0-2 전부 정리 명령
@pytest.mark.parametrize("point", ["flatten", "prepared", "recorded"])
def test_P02_closeall_crash_resumes_with_same_id_or_restart(env, monkeypatch, tmp_path, point):
    """명령 접수 직후(flatten)·첫 주문 직전(prepared)·첫 주문 직후(recorded)에 강제 종료.
    같은 ID 재전달 또는 관리자 재시작만으로 정리를 이어 가고, 중복 축소 0, 실제 0 확인 전 완료 표시 0."""
    from perp_bot import control as C
    state(env, hold={"LINK": 3.0, "ETH": 1.0})
    v = Venue(pos={"LINK": 3.0, "ETH": 1.0}, path=env / "venue.json")
    bot = Bot(env, v, monkeypatch)
    bot.tick(0)
    code = (f"from perp_bot import control as C\nC.CONTROL = Path({str(tmp_path / 'control.json')!r})\n"
            f"C.LOCK = Path({str(tmp_path / 'state.lock')!r})\n"
            "ctl = {'mode': 'run', 'risk': 1.0, 'done': [], 'log': []}\n"
            f"C.apply({{'id': 'cmd-9', 'type': 'closeall'}}, ctl, Path({str(tmp_path / 's.json')!r}), C.BotConfig(), "
            "broker=v)\n")
    v.at(1)
    r = _child(env, code, point)
    assert r.returncode == 77, r.stderr
    v._load()
    bot.crash()
    # 관리자 재시작만으로(명령 재전달 없이) 이어지는지 + 같은 ID를 다시 받아도 중복 없음
    monkeypatch.setattr(C, "CONTROL", tmp_path / "control.json")
    monkeypatch.setattr(C, "LOCK", tmp_path / "state.lock")          # 강제 종료한 자식이 남긴 잠금(죽은 번호) → 바로 지움
    ctl = {"mode": "run", "risk": 1.0, "done": [], "log": []}
    for m in range(2, 12):
        bot.tick(m)
        if m == 3:
            live.save_state(bot.st, env / "live_state.json")
            C.apply({"id": "cmd-9", "type": "closeall"}, ctl, tmp_path / "s.json", C.BotConfig(), broker=v)
            bot.crash()
        if v.truth:
            assert bot.st.get("flatten")
    assert not v.truth and not bot.st.get("flatten") and v.opens() == []
    for c in ("LINK", "ETH"):
        assert len(v.reduces(c)) == 1, v.reduces()


# ------------------------------------------------------------------ P0-3 주문 증거(가짜 거래소 + 실제 파서)
@pytest.mark.parametrize("lag", [0, 1, 11])
def test_P03_parse_failure_is_unknown_never_zero(env, monkeypatch, lag):
    """첫 매수 3개가 실제로는 다 체결됐는데 응답 본문이 깨짐(SDK가 {'error': 'Could not parse JSON…'} 반환).
    포지션·체결 기록이 lag분 늦어도 0으로 확정하지 않고, 주문 상태로 3을 확인한다. 최대 보유 3."""
    state(env)
    v = Venue(garble=1, pos_lag=lag, fills_lag=lag)
    bot = Bot(env, v, monkeypatch, W3)
    bot.run(0, 40)
    s = open_store(bot.st)
    first = s.orders()[0]
    assert first["confirmed_lots"] == 30 and bot.peak <= 3.0 + 1e-9 and v.truth == {"LINK": 3.0}
    assert len(v.opens()) == 1


def test_P03_status_lost_too_stays_unknown_and_blocks(env, monkeypatch):
    """응답이 깨지고 주문 상태도 계속 안 보이면(unknownOid) 끝까지 모름 → 새 진입 0(운영자 대조 대기)."""
    state(env)
    v = Venue(garble=1, pos_lag=11, fills_lag=11)
    v.status_fn = lambda cl, real, m: "unknownOid"
    bot = Bot(env, v, monkeypatch, W3)
    bot.run(0, 60)
    assert len(v.opens()) == 1 and bot.peak <= 3.0 + 1e-9
    assert open_store(bot.st).orders()[0]["phase"] == "UNKNOWN" and live.blocked(bot.st)


def test_P03_explicit_reject_is_zero_and_retried_once(env, monkeypatch):
    state(env)
    v = Venue(reject=1)
    bot = Bot(env, v, monkeypatch, W3)
    bot.run(0, 30)
    assert v.truth == {"LINK": 3.0} and len(v.opens()) == 2 and bot.peak <= 3.0


@pytest.mark.parametrize("raw,kind", [
    ({"error": "Could not parse JSON: <html>"}, "unclear"),
    ({}, "unclear"),
    (None, "unclear"),
    ({"status": "ok", "response": {"type": "order", "data": {"statuses": []}}}, "unclear"),
    ({"status": "ok", "response": {"type": "order", "data": {"statuses": [{"resting": {"oid": 1}}]}}}, "unclear"),
    ({"status": "ok", "response": {"type": "order", "data": {"statuses": [{"filled": {"totalSz": "x"}}]}}}, "unclear"),
    ({"status": "err", "response": "User or API Wallet 0x0 does not exist."}, "reject"),
    ({"status": "ok", "response": {"type": "order", "data": {"statuses": [{"error": "Insufficient margin"}]}}}, "reject"),
    ({"status": "ok", "response": {"type": "order", "data": {"statuses": [
        {"error": "Reduce only order would increase position."}]}}}, "nopos"),
    ({"status": "ok", "response": {"type": "order", "data": {"statuses": [
        {"filled": {"totalSz": "1.5", "avgPx": "20", "oid": 7}}]}}}, "fill"),
])
def test_P03_filled_parser_separates_fill_reject_unclear(raw, kind):
    if kind == "fill":
        assert live._filled("LINK", raw, 3.0, single=True) == 1.5
        return
    exc = {"unclear": live.UnclearResult, "reject": live.Rejected, "nopos": live.NoPosition}[kind]
    with pytest.raises(exc) as ei:
        live._filled("LINK", raw, 3.0, single=True)
    if kind == "reject":
        assert not isinstance(ei.value, live.NoPosition)
    assert not (kind == "unclear" and isinstance(ei.value, live.Rejected))


# ------------------------------------------------------------------ P0-3 공식 SDK 어댑터(전송 계층만 가짜)
hl = pytest.importorskip("hyperliquid", reason="공식 SDK가 없으면 건너뜀(운영 PC·검증 환경에서 실행)")


class _Resp:
    def __init__(self, code, body):
        import requests
        self.r = requests.Response()
        self.r.status_code = code
        self.r._content = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.r.headers["Content-Type"] = "application/json"


class FakeHL:
    """/info·/exchange 요청을 type별로 답한다. exchange_order: 주문 응답(코드, 본문) 또는 예외."""

    def __init__(self):
        self.pos, self.fills, self.status, self.time = {}, [], {}, 1_766_286_000_000
        self.exchange_order = (200, None)
        self.sent = []

    def post(self, sess, url, json=None, timeout=None, **kw):
        assert timeout is not None, "시간 제한 없이 요청함"
        p = json or {}
        if url.endswith("/exchange"):
            a = p.get("action", {})
            if a.get("type") == "updateLeverage":
                return _Resp(200, {"status": "ok", "response": {"type": "default"}}).r
            self.sent.append(a)
            x = self.exchange_order
            if isinstance(x, BaseException):
                raise x
            return _Resp(*x).r
        t = p.get("type")
        if t == "meta":
            return _Resp(200, {"universe": [{"name": "LINK", "szDecimals": 1}]}).r
        if t == "spotMeta":
            return _Resp(200, {"universe": [], "tokens": []}).r
        if t == "userAbstraction":
            return _Resp(200, "default").r
        if t == "allMids":
            return _Resp(200, {"LINK": "20.0"}).r
        if t == "clearinghouseState":
            ap = [{"position": {"coin": c, "szi": str(q)}} for c, q in self.pos.items()]
            body = {"assetPositions": ap, "marginSummary": {"accountValue": "1000"}}
            if self.time is not None:
                body["time"] = self.time
            return _Resp(200, body).r
        if t == "orderStatus":
            return _Resp(200, self.status.get(str(p.get("oid")).lower(), {"status": "unknownOid"})).r
        if t == "userFillsByTime":
            return _Resp(200, [f for f in self.fills if f["time"] >= p.get("startTime", 0)][:2000]).r
        raise AssertionError(f"예상 못 한 요청 {url} {p}")


@pytest.fixture
def sdk(env, monkeypatch):
    import requests
    from eth_account import Account
    fake = FakeHL()
    monkeypatch.setattr(requests.Session, "post", lambda self, url, **kw: fake.post(self, url, **kw))
    monkeypatch.setenv("HL_ACCOUNT_ADDRESS", "0x" + "0" * 39 + "1")
    monkeypatch.setenv("HL_API_PRIVATE_KEY", Account.create().key.hex())     # 시험용 임시 키
    b = live.HLBroker()
    st = state(env)
    st["account"] = "paper"
    return fake, b, st


def _ok_fill(sz, oid=77):
    return (200, {"status": "ok", "response": {"type": "order", "data": {"statuses": [
        {"filled": {"totalSz": str(sz), "avgPx": "20.0", "oid": oid}}]}}})


@pytest.mark.parametrize("reply,phase,lots", [
    ("full", "FINAL_PENDING", 30),
    ("partial", "FINAL_PENDING", 15),
    ("reject", "FINAL_PENDING", 0),
    ("top_err", "FINAL_PENDING", 0),
    ("html200", "UNKNOWN", None),
    ("empty200", "UNKNOWN", None),
    ("http500", "UNKNOWN", None),
    ("conn", "UNKNOWN", None),
    ("timeout", "UNKNOWN", None),
])
def test_P03_sdk_adapter_order_replies(sdk, reply, phase, lots):
    import requests
    fake, b, st = sdk
    fake.exchange_order = {
        "full": _ok_fill(3.0), "partial": _ok_fill(1.5),
        "reject": (200, {"status": "ok", "response": {"type": "order", "data": {"statuses": [
            {"error": "Insufficient margin to place order."}]}}}),
        "top_err": (200, {"status": "err", "response": "Order has invalid size."}),
        "html200": (200, b"<html>bad gateway</html>"), "empty200": (200, b""),
        "http500": (500, b"oops"), "conn": requests.ConnectionError("끊김"),
        "timeout": requests.ReadTimeout("읽기 시간 초과"),
    }[reply]
    e = live._engine(st, b)
    assert e.refresh()
    r = e.send("LINK", 3.0, False, "t:inc", "rebal")
    o = e.store.order(r["cloid"])
    assert o["phase"] == phase and o["confirmed_lots"] == lots
    assert len(fake.sent) == 1 and fake.sent[0]["orders"][0]["t"] == {"limit": {"tif": "Ioc"}}
    assert fake.sent[0]["orders"][0]["c"] == r["cloid"]                  # 원장의 cloid 그대로


@pytest.mark.parametrize("status,phase", [("filled", "RECONCILED"), ("unknown", "UNKNOWN"), ("mismatch", "UNKNOWN")])
def test_P03_sdk_unknown_then_order_status(sdk, status, phase):
    """응답 본문이 깨진 매수(실제 3 체결) → cloid 주문 상태로만 확정. 다른 주문 번호가 오면 격리(확정 안 함)."""
    fake, b, st = sdk
    fake.exchange_order = (200, b"<html>")
    e = live._engine(st, b)
    e.refresh()
    cl = e.send("LINK", 3.0, False, "t:inc", "rebal")["cloid"]
    fake.pos = {"LINK": 3.0}
    fake.time += 60_000
    fake.fills = [{"tid": 9001, "oid": 77, "coin": "LINK", "side": "B", "sz": "3.0", "time": fake.time - 30_000,
                   "px": "20", "cloid": cl}]
    order = {"coin": "LINK", "side": "B", "origSz": "3.0", "sz": "0.0", "oid": 77, "cloid": cl}
    if status == "filled":
        fake.status[cl] = {"status": "order", "order": {"order": order, "status": "filled", "statusTimestamp": 1}}
    elif status == "mismatch":
        fake.status[cl] = {"status": "order", "order": {"order": {**order, "cloid": "0x" + "ab" * 16},
                                                         "status": "filled", "statusTimestamp": 1}}
    e = live._engine(st, b)
    e.refresh()
    o = e.store.order(cl)
    assert o["phase"] == phase
    assert bool(e.clear()) == (status != "filled")                          # 확정 전엔 계좌 전체 새 진입 금지


def test_P11_sdk_timeouts_are_finite(sdk):
    fake, b, st = sdk
    assert b.info.timeout and b.ex.timeout and all(x > 0 for x in b.ex.timeout)


def test_P11_leverage_failure_is_not_sent(sdk, monkeypatch):
    """레버리지 설정이 실패하면 주문은 나가지 않았다 → CANCELLED_LOCAL(UNKNOWN으로 영원히 막히지 않음)."""
    import requests
    fake, b, st = sdk
    orig = fake.post

    def post(sess, url, json=None, **kw):
        if url.endswith("/exchange") and (json or {}).get("action", {}).get("type") == "updateLeverage":
            raise requests.ConnectTimeout("연결 시간 초과")
        return orig(sess, url, json=json, **kw)
    monkeypatch.setattr(requests.Session, "post", lambda self, url, **kw: post(self, url, **kw))
    e = live._engine(st, b)
    e.refresh()
    r = e.send("LINK", 3.0, False, "t:inc", "rebal")
    assert r["state"] == "CANCELLED_LOCAL" and fake.sent == [] and not e.store.orders(("UNKNOWN",))


def test_P12_fill_pages_same_ms_and_duplicates(sdk):
    """한 쪽 2,000개를 넘는 체결: 마지막 시각부터 겹쳐 다시 읽고 tid로 중복 제거. 같은 밀리초 체결도 빠짐없이."""
    fake, b, st = sdk
    t0 = 1_766_200_000_000
    fake.fills = [{"tid": i, "oid": 5, "coin": "LINK", "side": "B", "sz": "0.1", "time": t0 + i // 3}
                  for i in range(2500)]
    got = b.fills_since(t0)
    assert len(got) == 2500 and len({f["tid"] for f in got}) == 2500


def test_P12_fill_page_all_same_ms_is_review(sdk):
    fake, b, st = sdk
    fake.fills = [{"tid": i, "oid": 5, "coin": "LINK", "side": "B", "sz": "0.1", "time": 5} for i in range(2001)]
    with pytest.raises(RuntimeError, match="확인 필요"):
        b.fills_since(0)


def test_P05_snapshot_without_time_never_completes_flatten(sdk):
    fake, b, st = sdk
    fake.time = None
    e = live._engine(st, b)
    e.refresh()
    live.start_flatten(st, "시험")
    live.reconcile(st, b)
    assert st.get("flatten")                                    # 시각 없는 0으로 완료하지 않음
    fake.time = int(live.now().timestamp() * 1000) + 60_000      # 요청 뒤에 찍힌 조회
    live.reconcile(st, b)
    assert not st.get("flatten")


# ------------------------------------------------------------------ P0-4 계획 교차
def test_P04_stale_plan_is_discarded_before_send(env, monkeypatch):
    """계획을 세운 뒤 다른 실행 주기가 새 계획을 세웠거나(plan_rev) 확정 수량이 바뀌었으면 보내기 직전에 버린다."""
    state(env)
    v = Venue()
    bot = Bot(env, v, monkeypatch, W3)
    bot.tick(0, rebal=False)
    real = order_engine._crash

    def hook(p):
        if p == "prepared":
            s = open_store(bot.st)
            with s.tx() as db:
                s.set_state(db, plan_rev=s.state()["plan_rev"] + 1)   # 두 번째 계획(예: 정지 계획)이 먼저 들어옴
            s.close()
        real(p)
    monkeypatch.setattr(order_engine, "_crash", hook)
    bot.tick(1)
    assert v.opens() == []
    monkeypatch.setattr(order_engine, "_crash", real)
    bot.st["last_day"] = ""
    bot.st.pop("rebal_next", None)
    bot.run(2, 30)
    assert v.truth == {"LINK": 3.0} and len(v.opens()) == 1                # 목표 3에 총 3 이하


def test_P04_live_writer_lock_is_not_stolen_by_time(env, monkeypatch):
    from perp_bot.order_store import Store
    state(env)
    v = Venue()
    bot = Bot(env, v, monkeypatch, W3)
    bot.tick(0, rebal=False)
    other = Store(order_engine.ledger_path(bot.st), "paper")
    assert other.writer()
    bot.run(1, 200)                                                      # 오래 지나도
    assert v.opens() == []
    other.close()
    bot.st["last_day"] = ""
    bot.st.pop("rebal_next", None)
    bot.run(200, 215)
    assert v.truth == {"LINK": 3.0}


# ------------------------------------------------------------------ P0-5 이관·최신성
@pytest.mark.parametrize("legacy", ["pending", "settle", "exit"])
def test_P05_legacy_unfinished_state_goes_to_review(env, monkeypatch, legacy):
    """6차 이전 장부에 미결(pending·옛 settle·exit)이 남아 있으면 거래소 조회가 우연히 맞아도 운영자 대조 전 새 진입 0."""
    st = state(env, hold={"LINK": 3.0})
    if legacy == "pending":
        st["pending"] = {"LINK": {"qty": 1.0, "tries": 1}}
    elif legacy == "settle":
        st["settle"] = {"recs": {"LINK": {"lo": 0, "hi": 3}}}
    else:
        st["book"]["d15"]["exit"] = {"LINK": {"qty": 0.0, "entry": 20.0, "px": 20.0}}
    live.save_state(st, env / "live_state.json")
    v = Venue(pos={"LINK": 3.0})
    bot = Bot(env, v, monkeypatch, {"LINK": 0.12})
    bot.run(0, 15)
    assert v.opens() == [] and live.blocked(bot.st) and any("이전 방식의 미결" in t for t in bot.log())
    from perp_bot import order_review
    bot.st.pop("pending", None)
    if legacy == "settle":
        bot.st.pop("settle", None)
    live.save_state(bot.st, env / "live_state.json")
    assert order_review.main(["--state", str(env / "live_state.json"), "accept", "LINK", "--qty", "3.0",
                              "--evidence", "거래소 포지션 화면 3.0, 미결 주문 없음 확인(03:20)"]) == 0
    bot.crash()


def test_P05_fills_down_with_stale_position_blocks_increase(env, monkeypatch):
    """응답 유실 매수(실제 3) + 체결 기록 장애 + 옛 0 조회 + 주문 상태도 늦음 → 추가 매수 0."""
    state(env)
    v = Venue(lose=1, pos_lag=30, status_lag=20)
    bot = Bot(env, v, monkeypatch, W3)
    bot.tick(0)
    v.set(fills_down=True)
    bot.run(1, 25)
    assert len(v.opens()) == 1 and bot.peak <= 3.0 + 1e-9


def test_P05_fills_down_alone_blocks_new_entries_until_recovered(env, monkeypatch):
    state(env)
    v = Venue(fills_down=True)
    bot = Bot(env, v, monkeypatch, W3)
    bot.run(0, 5)
    assert v.opens() == [] and "체결 기록" in live.blocked(bot.st)
    v.set(fills_down=False)
    bot.st.pop("rebal_next", None)
    bot.run(5, 30)
    assert v.truth == {"LINK": 3.0}                                     # 증거가 정상화되면 풀림


# ------------------------------------------------------------------ P1-2 체결 증거
def test_P12_null_fill_id_is_quarantined_and_blocks(env, monkeypatch):
    state(env)
    v = Venue()
    bot = Bot(env, v, monkeypatch, W3)
    bot.tick(0, rebal=False)
    v.s["fills"].append({"tid": None, "oid": 1, "coin": "LINK", "side": "B", "sz": 1.0, "time": v._ms(), "minute": 0})
    bot.run(1, 5)
    assert v.opens() == [] and any("식별할 수 없는" in t for t in bot.log())


def test_P12_duplicate_and_out_of_order_fills_once(env, monkeypatch):
    state(env)
    v = Venue(fills_lag=3)
    bot = Bot(env, v, monkeypatch, W3)
    bot.run(0, 3)
    v.s["fills"] = v.s["fills"] + list(reversed(v.s["fills"]))            # 같은 체결이 두 번, 순서도 뒤바뀜
    bot.run(3, 20)
    assert v.truth == {"LINK": 3.0} and len(v.opens()) == 1 and not live.blocked(bot.st)


def test_P11_corrupt_ledger_file_released_without_gc(env, monkeypatch):
    """손상 원장을 연 실패가 파일을 붙잡고 있지 않음(윈도우에서 삭제·교체 가능해야 함). gc 강제 호출 없이."""
    from perp_bot.order_store import LedgerError, Store
    p = env / "bad.orders.sqlite"
    p.write_bytes(b"not a database" * 100)
    for _ in range(3):
        with pytest.raises(LedgerError):
            Store(p, "paper")
    p.unlink()
    assert not p.exists()
