"""봇 관리자(perp_bot/control.py): 웹앱·텔레그램 명령을 받아 모의투자 봇에 적용하고 상태를 올린다."""
import json
import time

import pandas as pd
import pytest

from perp_bot import control as C
from perp_bot import paper
from perp_bot.backtest import Position, Sim
from perp_bot.config import BotConfig


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "CONTROL", tmp_path / "control.json")
    monkeypatch.setattr(C, "LOCK", tmp_path / "state.lock")
    monkeypatch.setattr(C, "DIR", tmp_path)
    monkeypatch.setattr(C, "mids", lambda coins=None: {"BTC": 110.0, "ETH": 50.0})
    from perp_bot import live
    monkeypatch.setattr(live, "STATE", tmp_path / "live_state.json")
    monkeypatch.setattr(live, "PAPER", tmp_path / "live_paper.json")
    monkeypatch.setattr(live, "SIMS", tmp_path / "sims")
    # load_state/save_state의 기본 경로는 함수 정의 때 정해지므로 감싸서 tmp로
    real_load, real_save, real_lock = C.load_state, C.save_state, C.state_lock
    monkeypatch.setattr(C, "load_state", lambda path=None: real_load(path or tmp_path / "control.json"))
    monkeypatch.setattr(C, "save_state", lambda st, path=None: real_save(st, path or tmp_path / "control.json"))
    monkeypatch.setattr(C, "state_lock", lambda path=None, **k: real_lock(path or tmp_path / "state.lock", **k))
    c = BotConfig()
    sp = tmp_path / "paper_state.json"
    sim = Sim(c)
    sim.pos["BTC"] = Position("BTC", 1, 1.0, 100.0, "2026-12-01", 90.0, 10.0, 100.0, 1.0)
    sim.pending["ETH"] = ["enter", -1, 100.0, 1.0, 5.0]
    paper.save(sp, sim)
    return c, sp


def test_parse_text():
    assert C.parse_text("/pause") == {"type": "pause"}
    assert C.parse_text("/risk 50") == {"type": "risk", "arg": 0.5}
    assert C.parse_text("/risk 25%") == {"type": "risk", "arg": 0.25}
    assert C.parse_text("/closeall@my_bot") == {"type": "closeall"}
    assert C.parse_text("안녕") is None


def test_pause_resume_and_risk_only_reduce(env):
    c, sp = env
    st = C.load_state()
    C.handle([{"id": "a", "type": "pause"}], st, sp, c)
    assert st["mode"] == "pause" and not C.allow_entries(st)
    C.handle([{"id": "b", "type": "risk", "arg": 0.5}], st, sp, c)
    assert st["risk"] == 0.5
    e = C.effective(c, st)
    assert e.max_leverage == c.max_leverage * 0.5 and e.risk_per_trade == c.risk_per_trade * 0.5
    out = C.handle([{"id": "c", "type": "risk", "arg": 2.0}], st, sp, c)   # 늘리기는 안 된다
    assert st["risk"] == 0.5 and "100·50·25" in out[0][1]
    C.handle([{"id": "d", "type": "resume"}], st, sp, c)
    assert st["mode"] == "run"
    # 같은 id는 두 번 처리하지 않는다
    assert C.handle([{"id": "a", "type": "pause"}], st, sp, c) == [] and st["mode"] == "run"


def test_closeall_closes_at_mid_and_cancels_entries(env):
    c, sp = env
    st = C.load_state()
    (cmd, msg), = C.handle([{"id": "x", "type": "closeall"}], st, sp, c)
    sim = paper.load(sp, c)
    assert not sim.pos and "ETH" not in sim.pending
    assert sim.trades[-1]["reason"] == "수동 전부 정리" and sim.cash > c.start_equity  # 100 → 110 롱 이익
    assert st["mode"] == "pause" and "전부 정리" in msg
    assert not (C.DIR / "state.lock").exists()


def test_paper_tick_respects_pause(tmp_path):
    c = BotConfig()
    sp = tmp_path / "s.json"
    sim = Sim(c)
    sim.pending["ETH"] = ["enter", 1, 100.0, 1.0, 5.0]
    sim.last_bar = "2026-12-18 00:00:00+00:00"
    paper.save(sp, sim)
    idx = pd.date_range("2026-11-01", periods=300, freq="4h", tz="UTC")
    df = pd.DataFrame({"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1.0}, index=idx)
    data = {k: df for k in c.coins}
    sim2, msgs = paper.tick(sp, c, data, {k: pd.Series(dtype=float) for k in c.coins}, allow_entries=False)
    assert not sim2.pos and not any(o[0] == "enter" for o in sim2.pending.values())
    assert any("새 진입 멈춤" in m for m in msgs)


def test_old_web_commands_are_ignored_and_status_uploaded(env):
    c, sp = env

    class Link:
        pushed = None

        def commands(self):
            now = time.time() * 1000
            return [{"id": "old", "type": "closeall", "at": now - 11 * 60_000},
                    {"id": "new", "type": "pause", "at": now - 30_000}]

        def push_status(self, s):
            Link.pushed = s
    msgs = []
    s = C.once(sp, c, Link(), None, notify=msgs.append)
    assert s["mode"] == "pause" and paper.load(sp, c).pos          # 옛 '전부 정리'는 실행되지 않았다
    assert Link.pushed["mode"] == "pause" and Link.pushed["positions"][0]["coin"] == "BTC"
    assert msgs and "새 진입을 멈췄습니다" in msgs[0]


def test_drive_link_creates_command_file_once_then_reads(tmp_path):
    calls = []
    store = {}

    def send(url, body, ctype, method, token):
        calls.append((method, url))
        store["F"] = body
        return {"id": "F"}

    def fetch(fid, token):
        return json.dumps({"commands": [{"id": "w1", "type": "pause", "at": 1}]}).encode()
    link = C.DriveLink(tmp_path, token_fn=lambda: "T", send=send, fetch=fetch)
    assert link.commands() == []                     # 처음: 빈 명령 파일을 만든다
    assert b"bot_control.json" in store["F"] and calls[0][0] == "POST"
    assert link.commands()[0]["id"] == "w1"          # 그다음부터는 읽기만(덮어쓰지 않음)
    assert len(calls) == 1


def test_telegram_only_from_my_chat(tmp_path, monkeypatch):
    tg = C.Telegram("T", "42", tmp_path / "off.txt")
    said = []
    monkeypatch.setattr(tg, "say", said.append)
    monkeypatch.setattr(tg, "_call", lambda m, b, t=20: {"result": [
        {"update_id": 5, "message": {"chat": {"id": 999}, "text": "/closeall"}},
        {"update_id": 6, "message": {"chat": {"id": 42}, "text": "/pause"}},
        {"update_id": 7, "message": {"chat": {"id": 42}, "text": "뭐야"}}]})
    cmds = tg.poll(1)
    assert [c["type"] for c in cmds] == ["pause"] and cmds[0]["from"] == "텔레그램"
    assert said and "/pause" in said[0]                  # 모르는 글엔 도움말
    assert (tmp_path / "off.txt").read_text() == "8"


def test_webapp_names_match():
    from pathlib import Path
    gs = (Path(__file__).resolve().parents[1] / "webapp" / "Code.gs").read_text(encoding="utf-8")
    assert f"const BOT_CMD_FILE = '{C.CMD_FILE}';" in gs and f"const BOT_STATUS_FILE = '{C.STATUS_FILE}';" in gs
    assert "BOT_RISKS = [1, 0.5, 0.25]" in gs and tuple(C.RISKS) == (1.0, 0.5, 0.25)
