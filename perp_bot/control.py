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
import math
import os
import random
import re
import time
import uuid
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pandas as pd

from . import chainflow, dip, hl, listing, live, multi, paper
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
        "/risk 100|50|25 위험 크기(%) · /strategies regime,mom_long 운용할 전략 고르기 · /ok 숫자 손절 완화 확인")
CONFIRM_MIN = 10
KEY_RE = re.compile(r"^[a-z0-9_]{2,24}$")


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


def _pid_alive(pid: int) -> bool:
    """그 번호의 프로그램이 아직 살아 있나(모르면 살아 있다고 본다)."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)            # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return k.GetLastError() == 5                 # 권한 없음 = 살아 있음
        try:
            code = ctypes.c_ulong()
            return not k.GetExitCodeProcess(h, ctypes.byref(code)) or code.value == 259   # STILL_ACTIVE
        finally:
            k.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


@contextmanager
def state_lock(path: Path | None = None, wait: float = 120.0, stale: float = 600.0):
    """모의투자 상태 파일을 고치는 동안 다른 쪽(4시간 봇·관리자)이 기다리게 한다.
    살아 있는 프로그램의 잠금은 시간이 지나도 빼앗지 않는다. 잠금을 남기고 죽은 프로그램의 잠금만 지운다."""
    path = Path(path or LOCK)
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
                raw = path.read_text().strip()
                pid = int(raw) if raw.isdigit() else None
                if (pid is not None and pid != os.getpid() and not _pid_alive(pid)) or \
                        (pid is None and time.time() - path.stat().st_mtime > stale):   # 번호도 못 적고 죽은 잠금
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
             "strategies": "strategies", "전략": "strategies", "ok": "ok", "확인": "ok"}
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
    if kind == "ok":
        cmd["arg"] = w[1] if len(w) > 1 else ""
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
        return "다시 시작했습니다. 자동 투자는 다음 다시 맞추기(매일 한국 9시 10분쯤)부터, 4시간 봉 봇(모의)은 다음 봉부터 새 진입을 판단합니다."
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
            keep = [k for k in lst["cfg"] if k not in multi.STRATS]       # 채택한 실험실 전략은 그대로 둔다
            out, add = [k for k in lst["cfg"] if k not in sel + keep], [k for k in sel if k not in lst["cfg"]]
            swap = f"{multi.info(out[0])['name']} → {multi.info(add[0])['name']}" if len(out) == len(add) == 1 else ""
            live.set_selected(lst, sel + keep)
            if swap:
                live.note(lst, f"전략 바꿈: {swap}(설정은 그대로)")
            live.save_state(lst)
            sel = list(lst["cfg"])
        if swap:
            return f"전략을 바꿨습니다: {swap}. 운용 금액·손절선 같은 설정은 그대로 두고, 1~2분 안에 지금 포지션과의 차이만 주문합니다."
        if not sel:
            return "운용할 전략을 모두 껐습니다. 다음 다시 맞추기(1분 안)에서 전략 운용 포지션을 모두 정리합니다."
        return ("운용할 전략: " + ", ".join(multi.info(k)["name"] for k in sel)
                + (" (계좌를 똑같이 나눕니다)" if len(sel) > 1 else "") + ". 1~2분 안에 새 목표로 다시 맞춥니다.")
    if kind == "closeall":
        st["mode"] = "pause"
        try:
            save_state(st, CONTROL)        # 멈춤을 먼저 저장(정리 중에 프로세스가 멈춰도 새 진입이 다시 시작되지 않게)
        except Exception:  # noqa: BLE001
            pass
        multi_msg = ""
        if broker is not None:
            with state_lock():
                lst = live.load_state()
                cid = str(cmd.get("id") or "")
                # 명령 번호·진입 금지·세대·청산 요청을 원장 한 트랜잭션에 기록(처리 중이던 같은 번호는 이어서 정리)
                done = live.close_all(lst, broker, "수동 전부 정리", cmd_id=cid or None)
                if isinstance(done, str):
                    multi_msg = f" 전략 운용: 같은 명령을 이미 처리함({done})."
                    done = []
                elif cid:
                    try:
                        from .order_engine import open_store
                        s_ = open_store(lst)
                        s_.command_done(cid, "전부 정리 시작: " + (", ".join(done) or "보낸 주문 없음"))
                        s_.close()
                    except Exception:  # noqa: BLE001
                        pass
                live.save_state(lst)
            multi_msg = multi_msg or f" 전략 운용: {', '.join(done) or '정리할 포지션 없음'}."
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
    if kind in ("adopt", "drop", "set", "ok"):
        return _strategy_cmd(kind, cmd, st)
    if kind in ("sim_start", "sim_stop", "sim_remove"):
        arg = cmd.get("arg")
        key = str((arg or {}).get("key") if isinstance(arg, dict) else arg or "")
        if not KEY_RE.match(key):
            return "전략 이름이 이상합니다"
        with state_lock():
            if kind == "sim_start":
                usd = (arg or {}).get("usd") if isinstance(arg, dict) else None
                usd = live.SIM_USD if usd in (None, "") else float(usd)
                if not (100 <= usd <= 1_000_000):
                    return "모의 금액은 100~1,000,000달러로만"
                return live.sim_start(key, usd)
            if kind == "sim_stop":
                return live.sim_stop(key, mids())
            return live.sim_remove(key)
    if kind in ("status", "help"):
        return ""
    return "모르는 명령입니다. " + HELP


def _num(x):
    if x is None or x == "":
        return None
    v = float(x)
    if not math.isfinite(v):
        raise ValueError("숫자가 아닙니다")
    return v


def _strategy_cmd(kind: str, cmd: dict, st: dict) -> str:
    """자동 투자 전략 목록·설정: 채택(adopt)·빼기(drop)·설정 바꾸기(set)·손절 완화 확인(ok, 텔레그램만)."""
    arg = cmd.get("arg")
    if kind == "ok":
        if cmd.get("from") != "텔레그램":
            return "손절 완화 확인은 텔레그램에서만 할 수 있습니다."
        cf = st.get("confirm") or {}
        if not cf or str(arg) != cf.get("code") or time.time() - cf.get("at", 0) > CONFIRM_MIN * 60:
            return "확인 번호가 맞지 않거나 10분이 지났습니다. 웹앱에서 다시 저장해 주세요."
        st.pop("confirm", None)
        with state_lock():
            lst = live.load_state()
            if cf["key"] not in lst["cfg"]:
                return "그 전략은 이제 목록에 없습니다."
            msg = live.apply_cfg(lst, cf["key"], cf["new"])
            live.note(lst, f"{multi.info(cf['key'])['name']} 설정 바꿈(텔레그램 확인): {cf['what']}")
            live.save_state(lst)
        return "확인했습니다. " + msg
    key = str((arg or {}).get("key") if isinstance(arg, dict) else arg or "")
    if not KEY_RE.match(key):
        return "전략 이름이 이상합니다"
    name = multi.info(key)["name"]
    if kind == "adopt":
        if not multi.known(key):
            return f"{name}: {multi.why_not(key)}"
        try:
            usd = _num((arg or {}).get("usd") if isinstance(arg, dict) else None)
        except (TypeError, ValueError):
            return "금액은 숫자로만"
        if usd is not None and usd < 0:
            return "금액은 0 이상으로만"
        with state_lock():
            lst = live.load_state()
            if key in lst["cfg"]:
                return f"{name}은 이미 자동 투자 목록에 있습니다."
            if len(lst["cfg"]) >= 8:
                return "자동 투자 전략은 8개까지만 둘 수 있습니다."
            lst["cfg"][key] = live.default_cfg(usd)
            lst["selected"] = list(lst["cfg"])
            lst["last_day"] = ""
            live.note(lst, f"채택: {name}(" + (f"{usd:,.0f}달러" if usd is not None else "남은 돈 나눔") + ")")
            live.save_state(lst)
        return (f"{name}을 자동 투자 전략으로 채택했습니다(운용 금액 "
                + (f"{usd:,.0f}달러" if usd is not None else "자동: 남은 돈을 똑같이 나눔")
                + "). 1~2분 안에 맞춥니다. 금액 합은 잔고와 PC 상한을 넘지 않게 자동으로 줄어듭니다.")
    if kind == "drop":
        with state_lock():
            lst = live.load_state()
            if key not in lst["cfg"]:
                return f"{name}은 자동 투자 목록에 없습니다."
            live.set_selected(lst, [k for k in lst["cfg"] if k != key])
            live.note(lst, f"뺌: {name}")
            live.save_state(lst)
        return f"{name}을 자동 투자에서 뺐습니다. 1~2분 안에 그 몫을 정리합니다."
    # set: 운용 금액·코인 상한·전략 손절선·코인 손절·익절
    if not isinstance(arg, dict):
        return "설정 값이 이상합니다"
    new = {}
    try:
        for k in ("usd", "coin_cap", "stop_pct", "coin_sl", "coin_tp"):
            if k in arg:
                new[k] = _num(arg[k])
    except (TypeError, ValueError):
        return "설정 값은 숫자로만"
    bad = live.check_cfg(new)
    if bad:
        return bad
    with state_lock():
        lst = live.load_state()
        if key not in lst["cfg"]:
            return f"{name}은 자동 투자 목록에 없습니다(먼저 채택)."
        loose = live.loosens(lst["cfg"][key], new)
        if loose:
            if not os.environ.get("PERP_TELEGRAM_BOT_TOKEN", "").strip():
                return ("손절을 느슨하게 하는 변경(" + ", ".join(loose) + ")은 텔레그램 확인이 필요한데, 텔레그램 매매 봇이 "
                        "설정돼 있지 않습니다(PC .env PERP_TELEGRAM_BOT_TOKEN). 손절을 조이거나 금액을 바꾸는 것은 바로 됩니다.")
            code = f"{random.randint(0, 9999):04d}"
            st["confirm"] = {"code": code, "key": key, "new": new, "what": ", ".join(loose), "at": time.time()}
            st["confirm_say"] = (f"[손절 완화 확인] {name}: {', '.join(loose)}\n"
                                 f"맞으면 10분 안에 /ok {code} 를 보내 주세요. 모르는 요청이면 무시하세요.")
            return "손절을 느슨하게 하는 변경이라 텔레그램 확인이 필요합니다. 텔레그램 매매 봇에 온 /ok 번호를 보내 주세요(10분 안)."
        msg = live.apply_cfg(lst, key, new)
        live.note(lst, f"{name} 설정 바꿈: " + ", ".join(f"{k}={v}" for k, v in new.items()))
        live.save_state(lst)
    return msg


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


def multi_line(m: dict | None) -> list[str]:
    """자동 투자(전략 운용) 요약 — 실거래면 진짜 돈이므로 텔레그램 상태 맨 위에 둔다."""
    if not m:
        return []
    kind = "실거래" if m.get("live") else "연습"
    if m.get("error"):
        return [f"[자동 투자·{kind}] 상태를 읽지 못함: {m['error']}"]
    names = {x.get("key"): x.get("name") for x in m.get("strategies") or []}
    head = f"[자동 투자·{kind}] 잔고 {m.get('equity') or 0:,.2f}$"
    if m.get("start"):
        head += f" (시작 {m['start']:,.0f}$, 하한 {m.get('floor') or 0:,.0f}$)"
    out = [head, "  전략: " + (", ".join(names.get(k) or k for k in m.get("selected") or []) or "없음")]
    pos = m.get("positions") or []
    if pos:
        out.append(f"  포지션 {len(pos)}개 · 합계 {m.get('gross') or 0:.2f}배")
        out += [f"  {p['coin']} {'롱' if p['qty'] > 0 else '숏'} {abs(p['usd']):,.0f}$" for p in pos[:6]]
    else:
        out.append("  보유 포지션 없음")
    out.append(f"  마지막 다시 맞추기: {m.get('last_day') or '아직(다음 다시 맞추기 때 첫 주문)'}")
    if m.get("killed"):
        out.append(f"  잔고 하한으로 멈춤: {m['killed']}")
    return out


def status_line(s: dict) -> str:
    lines = multi_line(s.get("multi"))
    lines += [f"[4시간 봉 봇·모의(실험실)] {s['mode_name']} · 위험 {s['risk'] * 100:.0f}% · 잔고 {s['equity']:.2f}$ "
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

def live_tick(st: dict, broker, notify=None, ctx=None, sim_mids=None) -> None:
    """전략 운용: 전략 가치·손절선(매번), 잔고 하한(매번), 하루 한 번 다시 맞추기. 모의 운용도 같이.
    실패해도 관리자는 계속 돈다."""
    plans = None
    if any(k in chainflow.KEYS for k in [*live.sim_keys(), *(live.load_state().get("cfg") or {} if broker is not None else {})]):
        chainflow.start(live.now())                  # 전략8: 온체인 전송 기록은 뒤에서 미리 받아 둔다
    if broker is not None:
        try:
            with state_lock():
                lst = live.load_state()
                mark_ = (lst.get("log") or [None])[-1]
                try:
                    eq, bm = broker.equity(), broker.mids()
                except Exception as e:  # noqa: BLE001
                    eq = bm = None           # 잔고·시세 조회 실패: 손절 판단은 못 해도 원장 대조와 진행 중인 정리는 계속
                    log.warning("잔고·시세 조회 실패(원장 대조·정리는 계속): %s", e)
                if bm is not None:
                    live.mark(lst, bm)
                    if not live.kill_check(lst, broker, eq):
                        live.guard(lst, broker, bm)
                live.reconcile(lst, broker, bm)      # 정지·멈춤 중에도 정리 중인 잔여는 매 분 확인
                if bm is not None and not lst.get("killed"):
                    dip.step(lst, broker, st, bm, None, live.now())       # 전략6: 되돌림 익절·72시간 정리
                    listing.step(lst, broker, st, bm, None, live.now())   # 전략7: 상장 숏 만기·손절, BTC 짝 맞추기
                live.save_state(lst)
            if eq is None:
                raise RuntimeError("잔고·시세 조회 실패 — 이번 분은 다시 맞추기·기록을 건너뜀")
            if not lst.get("killed") and live.due(lst) and st.get("mode") == "pause":
                with state_lock():          # 멈춤 중: 자료를 받지 않고 '미룸'만 적는다
                    lst = live.load_state()
                    live.rebalance(lst, broker, st, plans={"strats": {}})
                    live.save_state(lst)
            elif not lst.get("killed") and live.due(lst) and not live.blocked(lst):
                # 다시 맞추기는 자료 받느라 1~2분 걸린다 → 계산은 잠금 밖에서, 주문·저장만 잠금 안에서
                keys = list(dict.fromkeys(list(lst["cfg"]) + live.sims_due()))
                plans = multi.plans(keys, ctx) if ctx is not None else _plans(keys)
                with state_lock():
                    lst = live.load_state()
                    # 계산하는 동안 바뀌었을 수 있는 것: 정지·이미 맞춤·정리 대기·고른 전략·멈춤 → 다시 확인
                    why = ("정지" if lst.get("killed") else "이미 맞춤" if not live.due(lst)
                           else live.blocked(lst) or ("고른 전략이 바뀜" if any(k not in plans["strats"] for k in lst["cfg"])
                                                      else "멈춤" if st.get("mode") == "pause" else ""))
                    if why:
                        log.info("다시 맞추기 건너뜀(계산 중 상태 바뀜): %s", why)
                    else:
                        live.rebalance(lst, broker, st, plans=plans)
                    live.save_state(lst)
            elif not lst.get("killed") and live.due(lst):
                with state_lock():          # 정리 확인 전: 자료를 받지 않고 '미룸'만 적는다(하루 한 번 알림)
                    lst = live.load_state()
                    live.defer(lst, live.blocked(lst))
                    live.save_state(lst)
            if plans is None and live.needs_display(lst):
                # 화면용 오늘 상태가 없으면(새 코드 첫 실행 등) 다음 맞추기를 기다리지 않고 한 번 계산(주문·목표는 건드리지 않음)
                with state_lock():
                    lst = live.load_state()
                    lst["disp_try"] = live.now().isoformat(timespec="seconds")
                    live.save_state(lst)
                keys = list(lst["cfg"])
                try:
                    p2 = multi.plans(keys, ctx) if ctx is not None else _plans(keys)
                    with state_lock():
                        lst = live.load_state()
                        live.set_display(lst, p2)
                        live.save_state(lst)
                except Exception as e:  # noqa: BLE001
                    log.warning("화면용 오늘 상태 계산 실패(1시간 뒤 다시): %s", e)
            sig = _dip_signal(lst, st.get("mode", "run"))        # 전략6: 정시 신호(BTC가 급락 중이면 1~2분 걸려 잠금 밖에서)
            if sig:
                with state_lock():
                    lst = live.load_state()
                    dip.step(lst, broker, st, broker.mids(), sig, live.now())
                    live.save_state(lst)
            sig = _lst_signal(lst, st.get("mode", "run"))        # 전략7: 한 시간에 한 번 빗썸 새 상장 확인
            if sig:
                with state_lock():
                    lst = live.load_state()
                    listing.step(lst, broker, st, broker.mids(), sig, live.now())
                    live.save_state(lst)
            with state_lock():
                lst = live.load_state()
                live.record(lst, broker.equity())
                logs = lst.get("log", [])
                new = logs[logs.index(mark_) + 1:] if mark_ in logs else logs
                live.save_state(lst)
            if notify:
                for x in new:
                    notify(f"[전략 운용] {x['text']}")
        except Exception as e:  # noqa: BLE001
            log.warning("전략 운용 실패: %s", e)
    try:
        sm = sim_mids if sim_mids is not None else mids()
        if sm:
            due = live.sims_due()
            if due and (plans is None or any(k not in plans["strats"] for k in due)):
                plans = multi.plans(due, ctx) if ctx is not None else _plans(due)
            sig = lsig = None
            for k in live.sim_keys():
                sig = sig or (_dip_signal(live._sim_state(k)) if k in dip.KEYS else None)
                lsig = lsig or (_lst_signal(live._sim_state(k)) if k in listing.KEYS else None)
            with state_lock():
                msgs = live.sims_tick(sm, plans if due else None, sig, lsig)
            if notify:
                for t in msgs:
                    notify(t)
    except Exception as e:  # noqa: BLE001
        log.warning("모의 운용 실패: %s", e)


_DIP: dict = {}


def _dip_signal(lst: dict, mode: str = "run") -> dict | None:
    """이번 정시의 폭락 되돌림 신호(한 시간에 한 번만 받아 둔다). 볼 필요가 없거나 자료를 못 받으면 None(다음 분에 다시)."""
    t = live.now()
    if not dip.need(lst, t, mode):
        return None
    hour = t.replace(minute=0, second=0, microsecond=0).isoformat()
    if _DIP.get("hour") != hour:
        try:
            sig = dip.scan(t)
        except Exception as e:  # noqa: BLE001
            log.warning("폭락 되돌림 신호 받기 실패(다음 분에 다시): %s", e)
            return None
        _DIP.clear()
        _DIP.update(sig)
        if sig["coins"] or sig["bad"]:
            log.info("폭락 되돌림 신호: %s", sig)
    return dict(_DIP)


_LST: dict = {}


def _lst_signal(lst: dict, mode: str = "run") -> dict | None:
    """이번 시간의 빗썸 새 상장 후보(한 시간에 한 번만 받는다). 실패하면 10분 뒤 다시."""
    t = live.now()
    if not listing.need(lst, t, mode):
        return None
    hour = t.replace(minute=0, second=0, microsecond=0).isoformat()
    if _LST.get("hour") != hour:
        if _LST.get("retry") and t < _LST["retry"]:
            return None
        try:
            sig = listing.scan(t)
        except Exception as e:  # noqa: BLE001
            log.warning("원화 상장 확인 실패(10분 뒤 다시): %s", e)
            _LST["retry"] = t + timedelta(minutes=10)
            return None
        _LST.clear()
        _LST.update(sig)
        if sig["coins"]:
            log.info("원화 상장 숏 후보: %s", sig)
    return dict(_LST)


def _plans(keys):
    from .lab.hl_ctx import HLCtx
    return multi.plans(keys, HLCtx(refresh=True, fund_days=400))


def once(state_path: Path, c: BotConfig, link: DriveLink | None, tg: Telegram | None, tg_wait: int = 0,
         notify=None, broker=None, ctx=None, sim_mids=None) -> dict:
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
    say = st.pop("confirm_say", None)
    save_state(st)
    if say:
        if tg is not None:
            tg.say(say)
        elif notify:
            notify(say)
    sm = sim_mids if sim_mids is not None else mids()
    live_tick(st, broker, notify, ctx, sim_mids=sm)
    s = status(st, state_path, c)
    if broker is not None:
        try:
            s["multi"] = live.status(live.load_state(), broker)
        except Exception as e:  # noqa: BLE001
            s["multi"] = {"error": str(e)[:200]}
    try:
        from . import gapwatch
        s["gapwatch"] = gapwatch.read_summary()             # 표시가격 틈 수집기 요약(없으면 None)
    except Exception:  # noqa: BLE001
        s["gapwatch"] = None
    try:
        from . import us200
        say_us = tg.say if tg is not None else notify
        s["us200"] = us200.summary(notify=say_us)           # 미국 200일선 2배 알림판(주문 없음, 6시간마다 갱신)
    except Exception:  # noqa: BLE001
        s["us200"] = None
    try:
        s["sims"] = live.sims_status(sm)
    except Exception as e:  # noqa: BLE001
        s["sims"] = []
        log.warning("모의 운용 상태 실패: %s", e)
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
