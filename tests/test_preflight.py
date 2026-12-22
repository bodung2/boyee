"""실전 전환 전 대조(읽기 전용): 미결이 있거나 확인할 수 없으면 전환 보류, 출력에 번호·주소·수량 없음."""
import json

from perp_bot import live, preflight
from tests.test_order_v8fix import env, Bot, Venue, W3, state  # noqa: F401


def _run(env, monkeypatch, capsys, venue):
    monkeypatch.setattr(preflight, "venue_check", lambda st, led: venue)
    live.save_state(_run.bot.st, env / "live_state.json")
    before = (env / "live_state.orders.sqlite").read_bytes()
    rc = preflight.main(["--state", str(env / "live_state.json")])
    out = capsys.readouterr().out
    assert (env / "live_state.orders.sqlite").read_bytes() == before       # 원장을 바꾸지 않음
    return rc, json.loads(out), out


def test_clean_ledger_and_matching_venue_is_go(env, monkeypatch, capsys):
    state(env)
    v = Venue()
    _run.bot = Bot(env, v, monkeypatch, W3)
    _run.bot.run(0, 5)
    rc, r, out = _run(env, monkeypatch, capsys, {"ok": True, "open_orders": 0, "coins": 1, "mismatch_coins": 0})
    assert rc == 0 and r["verdict"] == "전환 가능" and r["reasons"] == [], r["reasons"]
    assert "0x" not in out and "LINK" not in out and "3.0" not in out


def test_unconfirmed_venue_or_open_items_hold(env, monkeypatch, capsys):
    state(env)
    v = Venue(lose=1)
    v.status_fn = lambda cl, real, m: None
    _run.bot = Bot(env, v, monkeypatch, W3)
    _run.bot.run(0, 3)
    rc, r, _ = _run(env, monkeypatch, capsys, None)
    assert rc == 1 and r["verdict"] == "전환 보류"
    assert "거래소 미확인" in r["reasons"] and any("미해결 주문" in x for x in r["reasons"])


def test_old_marks_in_book_hold(env, monkeypatch, capsys):
    state(env)
    v = Venue()
    _run.bot = Bot(env, v, monkeypatch)
    _run.bot.tick(0)
    _run.bot.st["pending"] = {"LINK": {"since": "x", "tries": 1}}
    rc, r, _ = _run(env, monkeypatch, capsys, {"ok": True, "open_orders": 0, "coins": 0, "mismatch_coins": 0})
    assert rc == 1 and any("pending" in x for x in r["reasons"])
