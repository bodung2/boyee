"""지연 실측 도구: 읽기 전용(info 요청만), 주문 경로 없음, 기록에 번호·주소·수량 없음, 예산·429 멈춤."""
import json
from pathlib import Path

from perp_bot import latency_probe as L


class R:
    def __init__(self, code, body):
        self.status_code, self.content = code, json.dumps(body).encode()


class Sess:
    """가짜 info 서버: 포지션은 lag번 조회 뒤에야 체결을 반영."""
    def __init__(self, lag=2, code=200):
        self.calls, self.lag, self.code, self.n = [], lag, code, 0
        self.fill = {"tid": 987654321, "time": 2_000, "oid": 55443322, "sz": "7.3125", "side": "B", "coin": "ZZQX"}

    def post(self, url, json=None, timeout=None, **kw):
        assert kw.get("allow_redirects") is False
        assert url == L.URL and url.endswith("/info")
        self.calls.append(json["type"])
        t = json["type"]
        if self.code != 200:
            return R(self.code, {})
        if t == "allMids":
            return R(200, {"BTC": "1"})
        if t == "l2Book":
            return R(200, {"time": 1, "levels": []})
        if t == "userFillsByTime":
            assert json["aggregateByTime"] is False
            return R(200, [self.fill, dict(self.fill)])          # 중복 수신
        if t == "orderStatus":
            return R(200, {"status": "order", "order": {"statusTimestamp": 2_001}})
        if t == "clearinghouseState":
            self.n += 1
            done = self.n > self.lag
            return R(200, {"time": 3_000 if done else 1_500,
                           "assetPositions": [{"position": {"coin": "ZZQX", "szi": "7.3125" if done else "0"}}]})
        raise AssertionError(t)


def _probe(tmp_path, s, addr="0xfeedbeef"):
    clk = {"t": 0}
    p = L.Probe(tmp_path, session_factory=lambda: s, mono=lambda: clk["t"],
                sleep=lambda w: clk.__setitem__("t", clk["t"] + int(w * 1e9) + 1_000_000), address=addr)
    p.budget.cap = 10_000
    return p


def test_only_info_requests_and_no_ids_written(tmp_path):
    s = Sess(lag=2)
    p = _probe(tmp_path, s)
    p.public(0), p.public(1)
    p.last_pos = {"t": 1_000, "pos": {}}
    new = p.fills()
    assert len(new) == 1                                          # 중복은 한 번만
    p.sample(new)
    txt = p.path.read_text(encoding="utf-8")
    for bad in ("987654321", "0xfeedbeef", "55443322", "7.3125", "ZZQX"):    # 시각 문자열과 겹치지 않는 고유 표식
        assert bad not in txt, bad
    allowed = {"run", "utc", "kind", "first_or_reconnect", "ms", "http", "ok", "parse_ms", "valid", "items", "error",
               "action", "book_age_ms_incl_clock", "time_backwards", "fills", "coins", "result", "why", "first_match",
               "last_miss", "status_minus_fill_ms", "status_after_notice_ms", "any_pos_older", "any_qty_bad",
               "any_backwards", "checks", "skipped", "n", "status", "misses", "miss_pos_older", "miss_qty",
               "miss_backwards"}
    for r in (json.loads(x) for x in txt.splitlines()):
        assert set(r) <= allowed, set(r) - allowed                       # 필드 허용 목록
    rows = [json.loads(x) for x in txt.splitlines()]
    smp = [r for r in rows if r["kind"] == "fill_sample"][0]
    assert smp["result"] == "match" and smp["last_miss"]["pos_older"] is True and smp["any_pos_older"]
    assert s.calls == [r["kind"] for r in rows if r["kind"] != "fill_sample"]   # 모든 요청이 정확히 한 번 기록됨
    assert set(s.calls) <= {"allMids", "l2Book", "userFillsByTime", "orderStatus", "clearinghouseState"}
    code = Path(L.__file__).read_text(encoding="utf-8").split('"""', 2)[2]     # 설명문 제외
    for bad in ("Exchange", "PRIVATE_KEY", "/exchange", "hyperliquid.exchange", "live.", "order_engine"):
        assert bad not in code, bad


def test_unconfirmed_after_60s_is_not_called_a_60s_delay(tmp_path):
    p = _probe(tmp_path, Sess(lag=99))
    p.last_pos = {"t": 1_000, "pos": {}}
    p.sample(p.fills())
    smp = [json.loads(x) for x in p.path.read_text(encoding="utf-8").splitlines() if "fill_sample" in x][0]
    assert smp["result"] == "unconfirmed_60s" and "first_match" not in smp
    res = L.summarize([p.path])
    assert res["fills"]["unconfirmed_60s"] == 1 and res["fills"]["match_windows_ms"] == []


def test_429_pauses_and_stops_account_watch(tmp_path):
    p = _probe(tmp_path, Sess(code=429))
    p.public(0)
    assert p.stopped_b and p.paused_until > 0
    assert p.call("allMids", {"type": "allMids"}) == (None, None)     # 멈춘 동안 보내지 않음
    res = L.summarize([p.path])
    assert res["api"]["allMids"]["429"] == 1


def test_budget_skips_instead_of_bursting(tmp_path):
    p = _probe(tmp_path, Sess())
    p.budget.cap = 60
    for _ in range(4):
        p.fills()                                                   # 20씩: 3번까지만
    res = L.summarize([p.path])
    assert res["api"]["userFillsByTime"]["tries"] == 3 and res["api"]["userFillsByTime"]["skipped_budget"] == 1


def test_ticking_clock_first_check_not_skipped_and_status_always_once(tmp_path):
    """단조 시계가 호출마다 1ms 흘러도 0초 포지션 확인은 바로, 첫 조회에서 일치해도 주문 상태는 한 번 관측."""
    s = Sess(lag=0)
    t = {"v": 0}

    def mono():
        t["v"] += 1_000_000
        return t["v"]
    p = L.Probe(tmp_path, session_factory=lambda: s, mono=mono, sleep=lambda w: t.__setitem__("v", t["v"] + int(w * 1e9)),
                address="0xfeedbeef")
    p.budget.cap = 10_000
    p.last_pos = {"t": 1_000, "pos": {}}
    p.sample(p.fills())
    assert s.calls == ["userFillsByTime", "clearinghouseState", "orderStatus"]
    smp = [json.loads(x) for x in p.path.read_text(encoding="utf-8").splitlines() if "fill_sample" in x][0]
    assert smp["result"] == "match" and smp["status"] == "observed" and smp["first_match"]["at_ms"] < 10


def test_returned_rows_cost_is_charged_and_blocks_next(tmp_path):
    """체결 1,000건 반환 → 추가 50이 기본 20과 합쳐 기록되고, 여유가 돌아올 때까지 다음 요청(공개 조회 포함)을 보내지 않음."""
    s = Sess()
    s.fill_rows = 1000
    orig = s.post

    def post(url, json=None, timeout=None, **kw):
        if json["type"] == "userFillsByTime":
            s.calls.append("userFillsByTime")
            return R(200, [dict(s.fill, tid=i) for i in range(1000)])
        return orig(url, json=json, timeout=timeout, **kw)
    s.post = post
    p = _probe(tmp_path, s)
    p.budget.cap = 60
    p.fills()
    assert sum(w for _, w in p.budget.used) == 70
    p.public(0)
    assert s.calls == ["userFillsByTime"]
