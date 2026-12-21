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
        self.fill = {"tid": 777, "time": 2_000, "oid": 55, "sz": "3.0", "side": "B", "coin": "LINK"}

    def post(self, url, json=None, timeout=None):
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
                           "assetPositions": [{"position": {"coin": "LINK", "szi": "3.0" if done else "0"}}]})
        raise AssertionError(t)


def _probe(tmp_path, s, addr="0xabc"):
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
    for bad in ("777", "0xabc", '"55"', "3.0", "LINK"):
        assert bad not in txt, bad
    rows = [json.loads(x) for x in txt.splitlines()]
    smp = [r for r in rows if r["kind"] == "fill_sample"][0]
    assert smp["result"] == "match" and smp["last_miss"]["pos_older"] is True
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
