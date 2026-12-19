"""봇 관리자: 휴대폰(인생 대시보드 웹앱의 🤖 봇 탭)과 텔레그램에서 보낸 명령을 받아 봇에 적용하고, 봇 상태를 올린다.

집 PC에서 늘 돈다(예약 작업 PerpBotControl이 매시간 58분짜리로 띄우고, 이미 돌고 있으면 바로 끝난다).

  명령이 오는 길
  - 웹앱: 🤖 봇 탭 버튼 → Code.gs가 내 드라이브의 bot_control.json에 명령을 적는다 → 여기서 1분마다 읽는다.
  - 텔레그램(선택, 몇 초 안): 매매 전용 봇(PERP_TELEGRAM_BOT_TOKEN)에 /status /pause /resume /closeall /risk 50.
    다른 자동화가 쓰는 알림 봇과 메시지를 서로 가져가지 않게 봇을 따로 둔다. PERP_TELEGRAM_CHAT_ID(없으면
    TELEGRAM_CHAT_ID)에서 온 메시지만 듣는다.
  상태가 가는 길
  - 1분마다 내 드라이브의 bot_status.json(공유 안 함)에 잔고·포지션·모드·마지막 응답 시각을 쓴다 → 웹앱이 보여 준다.

할 수 있는 것은 일부러 '줄이는 쪽'만이다: 새 진입 멈춤, 다시 시작, 전부 정리, 위험 크기 100·50·25%.
배율 상한(10배)·잔고 하한(400달러)·API 키·출금은 여기서 바꿀 수 없다.

조작하는 대상은 둘이다(모드·위험 크기는 함께 적용):
  - 4시간 추세 봇(모의투자, paper).
  - 전략 운용(perp_bot/live.py): 하루 한 번(한국 9시 10분쯤) 고른 전략들의 목표 비중으로 맞춘다. 웹앱에서 전략을
    여러 개 고를 수 있다(strategies 명령). 실거래는 .env의 PERP_LIVE=1과 API 지갑 키가 있을 때만, 없으면 연습 장부.
"""
from __future__ import annotations

import json
import logging
import os
import time
import uuid
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pandas as pd

from . import hl, live, multi, paper
from .config import BotConfig

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "data" / "perp"
CONTROL = DIR / "control.json"          # 지금 모드·위험 크기·처리한 명령(이 PC에만)
LOCK = DIR / "state.lock"               # 모의투자 상태 파일을 두 곳에서 동시에 고치지 않게
CMD_FILE, STATUS_FILE = "bot_control.json", "bot_status.json"   # webapp/Code.gs와 같은 이름
RISKS = (1.0, 0.5, 0.25)
WEB_TTL_MIN = 10
MODES = {"run": "운용 중", "pause": "새 진입 멈춤"}
HELP = ("명령: /status 상태 · /pause 새 진입 멈춤 · /resume 다시 시작 · /closeall 전부 정리하고 멈춤 · "
        "/risk 100|50|25 위험 크기(%) · /strategies regime,mom_long 운용할 전략 고르기")


# ---------------------------------------------------------------- 상태

def load_state(path: Path = CONTROL) -> dict:
    try:
        st = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    st.setdefault("mode", "run")
    st.setdefault("risk", 1.0)
    st.setdefault("done", [])      # 처리한 명령 id(웹앱 명령을 두 번 하지 않게)
    st.setdefault("log", [])       # 최근 처리 결과(웹앱에 보임)
    if st["mode"] not in MODES:
        st["mode"] = "pause"
    if st["risk"] not in RISKS:
        st["risk"] = min(RISKS, key=lambda r: abs(r - float(st["risk"] or 0)))
    return st


def save_state(st: dict, path: Path = CONTROL) -> None:
    st["done"] = st["done"][-200:]
    st["log"] = st["log"][-30:]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def effective(c: BotConfig, st: dict) -> BotConfig:
    """위험 크기를 줄이면 한 번에 거는 위험·배율 상한이 같은 비율로 줄어든다(늘리지는 못한다)."""
    r = min(float(st.get("risk", 1.0)), 1.0)
    if r >= 1.0:
        return c
    return replace(c, risk_per_trade=c.risk_per_trade * r, max_leverage=c.max_leverage * r,
                   max_coin_leverage=c.max_coin_leverage * r)


def allow_entries(st: dict) -> bool:
    return st.get("mode", "run") == "run"


@contextmanager
def state_lock(path: Path = LOCK, wait: float = 120.0, stale: float = 600.0):
    """모의투자 상태 파일을 고치는 동안 다른 쪽(4시간 봇·관리자)이 기다리게 한다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    while True:
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            break
        except FileExistsError:
            try:
                if time.time() - path.stat().st_mtime > stale:   # 꺼진 프로그램이 남긴 잠금
                    path.unlink()
                    continue
            except OSError:
                continue
            if time.time() - t0 > wait:
                raise TimeoutError("다른 작업이 봇 상태를 고치는 중입니다")
            time.sleep(0.5)
    try:
        yield
    finally:
        try:
            path.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------- 명령

def parse_text(text: str) -> dict | None:
    """텔레그램 글 → 명령. 모르는 글이면 None."""
    w = (text or "").strip().lower().replace("@", " ").split()
    if not w:
        return None
    head = w[0].lstrip("/")
    alias = {"status": "status", "상태": "status", "pause": "pause", "멈춤": "pause", "resume": "resume",
             "시작": "resume", "closeall": "closeall", "정리": "closeall", "risk": "risk", "위험": "risk", "help": "help",
             "strategies": "strategies", "전략": "strategies"}
    kind = alias.get(head)
    if kind is None:
        return None
    cmd = {"type": kind}
    if kind == "risk":
        try:
            v = float(w[1].rstrip("%"))
            cmd["arg"] = v / 100 if v > 1 else v
        except (IndexError, ValueError):
            cmd["arg"] = None
    if kind == "strategies":
        cmd["arg"] = [x for x in " ".join(w[1:]).replace(",", " ").split() if x and x != "none"]
    return cmd


def apply(cmd: dict, st: dict, state_path: Path, c: BotConfig, prices=None, broker=None) -> str:
    """명령 하나를 적용하고 결과 문장을 돌려준다. st는 그 자리에서 바뀐다(저장은 부르는 쪽)."""
    kind = cmd.get("type")
    if kind == "pause":
        st["mode"] = "pause"
        return "새 진입을 멈췄습니다. 들고 있는 포지션은 손절·정리 규칙대로 계속 관리합니다."
    if kind == "resume":
        if live.load_state().get("killed"):
            return "전략 운용이 잔고 하한으로 멈춘 상태라 다시 시작할 수 없습니다(PC에서 손으로만 풀 수 있습니다)."
        sim = paper.load(state_path, c)
        if sim.killed_at:
            return f"잔고 하한으로 운용이 끝난 상태({sim.killed_at})라 다시 시작할 수 없습니다."
        st["mode"] = "run"
        return "다시 시작했습니다. 다음 4시간 봉부터 새 진입을 판단합니다."
    if kind == "risk":
        r = cmd.get("arg")
        if r not in RISKS:
            return "위험 크기는 100·50·25% 중에서만 고를 수 있습니다."
        st["risk"] = r
        if r >= 1.0:
            return "위험 크기를 기본(100%)으로 되돌렸습니다."
        return f"위험 크기를 {r * 100:.0f}%로 줄였습니다(한 번에 거는 위험·배율 상한이 같은 비율로 줄어듭니다)."
    if kind == "strategies":
        arg = cmd.get("arg")
        if not isinstance(arg, list) or len(arg) > len(multi.STRATS) or any(k not in multi.STRATS for k in arg):
            return "모르는 전략입니다. 고를 수 있는 것: " + ", ".join(f"{k}({v.name})" for k, v in multi.STRATS.items())
        sel = [k for k in multi.STRATS if k in arg]
        with state_lock():
            lst = live.load_state()
            lst["selected"] = sel
            lst["last_day"] = ""            # 바뀐 전략으로 바로 다시 맞춘다(오늘 이미 맞췄어도)
            live.save_state(lst)
        if not sel:
            return "운용할 전략을 모두 껐습니다. 다음 다시 맞추기(1분 안)에서 전략 운용 포지션을 모두 정리합니다."
        return ("운용할 전략: " + ", ".join(multi.STRATS[k].name for k in sel)
                + (" (계좌를 똑같이 나눕니다)" if len(sel) > 1 else "") + ". 1~2분 안에 새 목표로 다시 맞춥니다.")
    if kind == "closeall":
        st["mode"] = "pause"
        multi_msg = ""
        if broker is not None:
            with state_lock():
                lst = live.load_state()
                done = live.close_all(lst, broker, "수동 전부 정리")
                live.save_state(lst)
            multi_msg = f" 전략 운용: {', '.join(done) or '정리할 포지션 없음'}."
        with state_lock():
            sim = paper.load(state_path, c)
            px = prices() if callable(prices) else (prices or mids(list(sim.pos)))
            now = pd.Timestamp.now(tz="UTC").floor("min")
            sim.events = []
            for k in list(sim.pos):
                if k in px:
                    sim._close(k, px[k], now, "수동 전부 정리")
            sim.pending = {k: o for k, o in sim.pending.items() if o[0] != "enter"}
            left = [k for k in sim.pos]
            paper.save(state_path, sim)
        done = "; ".join(sim.events) or "정리할 포지션이 없었습니다"
        return f"전부 정리하고 새 진입을 멈췄습니다. 4시간 봇: {done}.{multi_msg}" + (f" (시세가 없어 못 정리: {', '.join(left)})" if left else "")
    if kind in ("status", "help"):
        return ""
    return "모르는 명령입니다. " + HELP


def mids(coins: list[str] | None = None) -> dict[str, float]:
    try:
        allm = hl._post({"type": "allMids"}) or {}
    except Exception as e:  # noqa: BLE001
        log.warning("시세 받기 실패: %s", e)
        return {}
    return {k: float(v) for k, v in allm.items() if coins is None or k in coins}


def status(st: dict, state_path: Path, c: BotConfig, prices: dict[str, float] | None = None) -> dict:
    """웹앱·텔레그램에 보여 줄 상태."""
    sim = paper.load(state_path, c)
    prices = prices if prices is not None else mids(list(sim.pos) or list(c.coins))
    have = all(k in prices for k in sim.pos)
    eq = sim.equity(prices) if have else sim.cash
    pos = []
    for k, p in sim.pos.items():
        now = prices.get(k)
        pos.append({"coin": k, "side": "롱" if p.side > 0 else "숏", "qty": round(p.qty, 6), "entry": p.entry,
                    "price": now, "pnl": round(p.side * p.qty * (now - p.entry), 2) if now else None,
                    "stop": round(p.stop, 6), "lev": round(p.leverage, 2), "since": p.entry_time})
    return {
        "at": pd.Timestamp.now(tz="Asia/Seoul").isoformat(timespec="seconds"),
        "paper": True, "bot": "4시간 추세 봇(BTC·ETH·SOL)",
        "mode": st["mode"], "mode_name": MODES[st["mode"]], "risk": st["risk"],
        "equity": round(eq, 2), "cash": round(sim.cash, 2), "start": c.start_equity, "floor": c.stop_equity,
        "killed": sim.killed_at, "last_bar": sim.last_bar, "positions": pos,
        "pending": [{"coin": k, "kind": "진입" if o[0] == "enter" else "정리"} for k, o in sim.pending.items()],
        "trades": [{k: t.get(k) for k in ("coin", "side", "exit_time", "pnl", "reason")} for t in sim.trades[-8:]][::-1],
        "log": st["log"][-10:][::-1],
        "limits": {"max_leverage": c.max_leverage, "risk_per_trade": c.risk_per_trade},
        "telegram": bool(os.environ.get("PERP_TELEGRAM_BOT_TOKEN", "").strip()),
    }


def status_line(s: dict) -> str:
    lines = [f"[봇 상태·모의] {s['mode_name']} · 위험 {s['risk'] * 100:.0f}% · 잔고 {s['equity']:.2f}$ "
             f"(시작 {s['start']:.0f}$, 하한 {s['floor']:.0f}$)"]
    for p in s["positions"]:
        pnl = f" {p['pnl']:+.2f}$" if p["pnl"] is not None else ""
        lines.append(f"  {p['coin']} {p['side']} 진입 {p['entry']:,.2f} → {p['price'] or 0:,.2f}{pnl} 손절 {p['stop']:,.2f}")
    if not s["positions"]:
        lines.append("  보유 포지션 없음")
    if s["killed"]:
        lines.append(f"운용 종료: {s['killed']}")
    return "\n".join(lines)


def handle(cmds: list[dict], st: dict, state_path: Path, c: BotConfig, prices=None, broker=None) -> list[tuple[dict, str]]:
    """아직 처리하지 않은 명령들을 차례로 적용한다. 반환: [(명령, 결과 문장)]."""
    out = []
    for cmd in cmds:
        cid = str(cmd.get("id") or "")
        if cid and cid in st["done"]:
            continue
        try:
            msg = apply(cmd, st, state_path, c, prices, broker)
        except Exception as e:  # noqa: BLE001
            msg = f"처리하지 못했습니다: {e}"
        if cid:
            st["done"].append(cid)
        if cmd.get("type") not in ("status", "help"):
            st["log"].append({"id": cid, "at": pd.Timestamp.now(tz="Asia/Seoul").isoformat(timespec="seconds"),
                              "type": cmd.get("type"), "arg": cmd.get("arg"), "from": cmd.get("from", "웹"), "result": msg})
        out.append((cmd, msg))
    return out


# ---------------------------------------------------------------- 드라이브(웹앱과 주고받기)

class DriveLink:
    """bot_control.json(웹앱이 명령을 적는 곳)과 bot_status.json(PC가 상태를 쓰는 곳). 둘 다 이 PC가 만든다
    (드라이브 권한이 '이 앱이 만든 파일만'이라서). 공유 설정은 건드리지 않는다."""

    def __init__(self, state_dir: Path = DIR, token_fn=None, send=None, fetch=None):
        from quest_board import drive
        self.drive = drive
        self.dir = state_dir
        self.token_fn = token_fn or drive._token
        self.send = send or drive._send
        self.fetch = fetch

    def _cmd_id(self) -> str:
        try:
            return json.loads((self.dir / "drive_control.json").read_text(encoding="utf-8")).get("id", "")
        except (OSError, ValueError):
            return ""

    def commands(self) -> list[dict]:
        tok = self.token_fn()
        fid = self._cmd_id()
        if fid:
            try:
                raw = self.drive.read(fid, tok, self.fetch)
                data = json.loads(raw.decode("utf-8") or "{}")
                return [x for x in data.get("commands", []) if isinstance(x, dict)]
            except FileNotFoundError:
                (self.dir / "drive_control.json").unlink(missing_ok=True)
            except ValueError:
                return []
        # 처음(또는 드라이브에서 지웠으면): 빈 명령 파일을 만든다. 이후 이 파일은 웹앱만 고친다.
        self.drive.put(json.dumps({"commands": []}).encode(), CMD_FILE, "application/json",
                       self.dir / "drive_control.json", tok, self.send)
        return []

    def push_status(self, s: dict) -> None:
        self.drive.put(json.dumps(s, ensure_ascii=False).encode("utf-8"), STATUS_FILE, "application/json",
                       self.dir / "drive_status.json", self.token_fn(), self.send)


# ---------------------------------------------------------------- 텔레그램(선택)

class Telegram:
    def __init__(self, token: str, chat_id: str, offset_file: Path = DIR / "tg_offset.txt"):
        self.token, self.chat, self.offset_file = token, str(chat_id), offset_file

    @classmethod
    def from_env(cls) -> "Telegram | None":
        tok = os.environ.get("PERP_TELEGRAM_BOT_TOKEN", "").strip()
        chat = (os.environ.get("PERP_TELEGRAM_CHAT_ID") or os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
        return cls(tok, chat) if tok and chat else None

    def _call(self, method: str, body: dict, timeout: float = 20):
        import urllib.request
        req = urllib.request.Request(f"https://api.telegram.org/bot{self.token}/{method}",
                                     data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())

    def poll(self, wait: int) -> list[dict]:
        try:
            off = int(self.offset_file.read_text().strip())
        except (OSError, ValueError):
            off = 0
        try:
            res = self._call("getUpdates", {"offset": off, "timeout": wait, "allowed_updates": ["message"]}, wait + 15)
        except Exception as e:  # noqa: BLE001
            log.warning("텔레그램 받기 실패: %s", e)
            time.sleep(min(wait, 10))
            return []
        cmds = []
        for u in res.get("result", []):
            off = max(off, u["update_id"] + 1)
            m = u.get("message") or {}
            if str((m.get("chat") or {}).get("id")) != self.chat:   # 내 채팅이 아닌 곳의 글은 무시
                continue
            cmd = parse_text(m.get("text", ""))
            if cmd:
                cmd.update(id=f"tg{u['update_id']}", **{"from": "텔레그램"})
                cmds.append(cmd)
            else:
                self.say(HELP)
        self.offset_file.parent.mkdir(parents=True, exist_ok=True)
        self.offset_file.write_text(str(off))
        return cmds

    def say(self, text: str) -> None:
        try:
            self._call("sendMessage", {"chat_id": self.chat, "text": text})
        except Exception as e:  # noqa: BLE001
            log.warning("텔레그램 보내기 실패: %s", e)


# ---------------------------------------------------------------- 한 번 / 계속

def live_tick(st: dict, broker, notify=None, ctx=None) -> None:
    """전략 운용: 잔고 하한 확인(매번), 하루 한 번 다시 맞추기. 실패해도 관리자는 계속 돈다."""
    if broker is None:
        return
    try:
        # 4시간 봇과는 다른 파일(live_state.json)이라 잠금 없이(다시 맞추기는 자료 받느라 1~2분 걸릴 수 있다)
        lst = live.load_state()
        was = len(lst.get("log", []))
        if not lst.get("killed") and not live.kill_check(lst, broker, broker.equity()) and live.due(lst):
            live.rebalance(lst, broker, st, ctx=ctx)
        new = lst.get("log", [])[was:]
        live.save_state(lst)
        if notify:
            for x in new:
                notify(f"[전략 운용] {x['text']}")
    except Exception as e:  # noqa: BLE001
        log.warning("전략 운용 실패: %s", e)


def once(state_path: Path, c: BotConfig, link: DriveLink | None, tg: Telegram | None, tg_wait: int = 0,
         notify=None, broker=None, ctx=None) -> dict:
    st = load_state()
    cmds = []
    if link is not None:
        try:
            now_ms = time.time() * 1000
            # 10분이 지난 명령은 버린다(PC가 꺼져 있다 켜졌을 때 옛 버튼이 뒤늦게 실행되지 않게)
            cmds += [dict(x, **{"from": "웹"}) for x in link.commands()
                     if now_ms - float(x.get("at") or 0) < WEB_TTL_MIN * 60_000]
        except Exception as e:  # noqa: BLE001
            log.warning("웹앱 명령 읽기 실패: %s", e)
    if tg is not None:
        cmds += tg.poll(tg_wait)
    done = handle(cmds, st, state_path, c, broker=broker)
    save_state(st)
    live_tick(st, broker, notify, ctx)
    s = status(st, state_path, c)
    if broker is not None:
        try:
            s["multi"] = live.status(live.load_state(), broker)
        except Exception as e:  # noqa: BLE001
            s["multi"] = {"error": str(e)[:200]}
    for cmd, msg in done:
        if cmd.get("from") == "텔레그램" and tg is not None:
            tg.say((msg + "\n" if msg else "") + status_line(s))
        elif msg and notify:
            notify(f"[봇 조작·웹] {msg}")
    if link is not None:
        try:
            link.push_status(s)
        except Exception as e:  # noqa: BLE001
            log.warning("상태 올리기 실패: %s", e)
    return s


@contextmanager
def single_instance(path: Path = DIR / "control.pid"):
    """관리자는 하나만. 이미 돌고 있으면 False를 준다(예약 작업이 매시간 띄워도 겹치지 않게)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if time.time() - path.stat().st_mtime < 150:     # 다른 관리자가 2분 반 안에 살아 있다고 적었다
            yield False
            return
    except OSError:
        pass
    token = uuid.uuid4().hex
    path.write_text(token)
    try:
        yield True
    finally:
        try:
            if path.read_text() == token:
                path.unlink()
        except OSError:
            pass


def loop(state_path: Path, c: BotConfig, minutes: float = 58, every: int = 60, notify=None) -> int:
    with single_instance() as ok:
        if not ok:
            print("봇 관리자가 이미 돌고 있습니다.")
            return 0
        try:
            link = DriveLink()
            link.token_fn()
        except Exception as e:  # noqa: BLE001
            log.warning("드라이브 연결 없음(웹앱 조작 꺼짐): %s", e)
            link = None
        tg = Telegram.from_env()
        try:
            broker = live.broker()
        except Exception as e:  # noqa: BLE001
            log.warning("거래소 연결 실패(전략 운용 꺼짐): %s", e)
            broker = None
            if notify:
                notify(f"[전략 운용] 거래소 연결 실패: {e}")
        end = time.time() + minutes * 60
        pid = DIR / "control.pid"
        while time.time() < end:
            t0 = time.time()
            pid.touch()
            if isinstance(broker, live.PaperBroker):
                broker._mids = None          # 연습 장부: 시세를 매번 새로
            once(state_path, c, link, tg, tg_wait=max(1, min(every - 5, int(end - time.time()))) if tg else 0,
                 notify=notify, broker=broker)
            if tg is None:
                time.sleep(max(0.0, min(every - (time.time() - t0), end - time.time())))
    return 0
