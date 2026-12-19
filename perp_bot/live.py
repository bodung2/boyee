"""하루 한 번 목표 비중으로 맞추는 실제 운용 프로그램(하이퍼리퀴드). 전략은 perp_bot/multi.py.

두 가지 모드:
- 연습(기본): 주문을 보내지 않는다. 같은 계산으로 연습 장부(data/perp/live_paper.json, 600달러)를 움직인다.
- 실거래: PC .env에 PERP_LIVE=1, HL_ACCOUNT_ADDRESS(내 지갑 공개 주소), HL_API_PRIVATE_KEY(하이퍼리퀴드에서 만든
  'API 지갑' 키 — 주문만 되고 출금은 안 됨)가 모두 있을 때만. 메인 지갑 개인키는 절대 넣지 않는다.
  HL_TESTNET=1이면 하이퍼리퀴드 테스트넷(가짜 돈)으로 주문한다 — 진짜 돈을 넣기 전에 먼저 이걸로 확인.

안전장치(코드에 고정):
- 전체 배율 3배, 코인 하나 1배까지(전략 쪽), 거래소 레버리지 설정은 코인마다 5배(교차) — 사용자 한도 10배보다 낮다.
- 잔고가 처음 잔고의 2/3(600달러 시작이면 400달러) 아래로 내려가면 전부 정리하고 영구 정지(손으로만 풀린다).
- 조작판: 새 진입 멈춤 = 다시 맞추기를 쉰다(들고 있는 것은 그대로), 전부 정리 = 모두 정리 후 멈춤, 위험 크기 = 목표 비중에 곱한다.
- 주문 하나 10달러 미만이거나 목표와 차이가 목표의 10%보다 작으면 건너뛴다(잔거래 줄이기). 목표가 0이면 남김없이 정리.
"""
from __future__ import annotations

import json
import logging
import math
import os
from datetime import datetime, timezone
from pathlib import Path

from . import hl, multi

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "data" / "perp" / "live_state.json"
PAPER = ROOT / "data" / "perp" / "live_paper.json"
MIN_ORDER = 10.0
BAND = 0.10                 # 목표의 10%보다 작은 차이는 건너뛴다
FEE, SLIP = 0.00045, 0.0005
EXCH_LEVERAGE = 5
STOP_FRAC = 400 / 600       # 처음 잔고의 2/3
REBAL_AFTER_MIN = 10        # UTC 0시(한국 9시) + 10분 뒤부터 그날 다시 맞추기


def now() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- 상태
def account_key() -> str:
    """지금 .env가 가리키는 장부: 연습 / 테스트넷 지갑 / 실전 지갑."""
    ok, _ = live_ready()
    if not ok:
        return "paper"
    addr = os.environ.get("HL_ACCOUNT_ADDRESS", "").strip().lower()
    return ("testnet:" if os.environ.get("HL_TESTNET", "").strip() == "1" else "main:") + addr


def load_state(path: Path | None = None) -> dict:
    path = path or STATE
    st = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    st.setdefault("selected", list(multi.DEFAULT))
    st.setdefault("last_day", "")
    st.setdefault("log", [])
    key = account_key()
    if st.get("account", "paper") != key:
        # 연습 → 실전처럼 장부가 바뀌면 시작 잔고·하한·정지·오늘 다시 맞추기를 새 계좌 기준으로 다시 잡는다
        # (예전 장부의 시작 잔고가 남으면 하한이 엉뚱해져 바로 전부 정리되거나 보호가 약해진다). 고른 전략은 그대로.
        old = st.get("account", "paper")
        for k in ("start_equity", "floor", "killed", "last_day", "targets", "asof", "btc_up"):
            st.pop(k, None)
        st["last_day"] = ""
        st["account"] = key
        note(st, f"장부가 바뀜({_label(old)} → {_label(key)}): 시작 잔고·잔고 하한을 새 계좌로 다시 잡음")
    return st


def _label(key: str) -> str:
    return "연습" if key == "paper" else ("테스트넷" if key.startswith("testnet:") else "실전") + " " + key.split(":", 1)[1][:6] + "…"


def save_state(st: dict, path: Path | None = None) -> None:
    path = path or STATE
    path.parent.mkdir(parents=True, exist_ok=True)
    st["log"] = st.get("log", [])[-40:]
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def note(st: dict, text: str) -> None:
    st.setdefault("log", []).append({"at": now().isoformat(timespec="seconds"), "text": text})
    log.info(text)


# ---------------------------------------------------------------- 거래소
def live_wanted() -> bool:
    return os.environ.get("PERP_LIVE", "").strip() == "1"


def live_ready() -> tuple[bool, str]:
    if not live_wanted():
        return False, "연습 모드(PERP_LIVE=1이 아님)"
    if not os.environ.get("HL_ACCOUNT_ADDRESS", "").strip() or not os.environ.get("HL_API_PRIVATE_KEY", "").strip():
        return False, "연습 모드(.env에 HL_ACCOUNT_ADDRESS·HL_API_PRIVATE_KEY가 없음)"
    if os.environ.get("HL_TESTNET", "").strip() == "1":
        return True, "실거래(테스트넷 — 가짜 돈)"
    return True, "실거래"


class PaperBroker:
    """연습 장부: 중간 가격 ± 미끄러짐으로 체결, 수수료를 뺀다. 펀딩은 하루 한 번 근사."""

    def __init__(self, path: Path | None = None, mids=None):
        path = path or PAPER
        self.path = path
        self._mids = mids
        self.d = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"cash": 600.0, "qty": {}, "entry": {}}
        self.live = False

    def mids(self) -> dict[str, float]:
        if self._mids is None:
            self._mids = {k: float(v) for k, v in hl._post({"type": "allMids"}).items()}
        return self._mids

    def positions(self) -> dict[str, float]:
        return {k: float(v) for k, v in self.d["qty"].items() if abs(v) > 0}

    def equity(self) -> float:
        m = self.mids()
        return self.d["cash"] + sum(q * m.get(k, self.d["entry"].get(k, 0)) for k, q in self.d["qty"].items())

    def sz_decimals(self) -> dict[str, int]:
        return {}

    def tradable(self) -> set[str]:
        return set(self.mids())

    def order(self, coin: str, dq: float) -> float:
        px = self.mids()[coin] * (1 + SLIP * (1 if dq > 0 else -1))
        self.d["cash"] -= dq * px + abs(dq * px) * FEE
        q = self.d["qty"].get(coin, 0.0) + dq
        if abs(q) < 1e-12:
            self.d["qty"].pop(coin, None)
            self.d["entry"].pop(coin, None)
        else:
            self.d["qty"][coin] = q
            self.d["entry"][coin] = px
        return dq

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.d, ensure_ascii=False, indent=1), encoding="utf-8")


class HLBroker:
    """하이퍼리퀴드 실거래(공식 파이썬 SDK). API 지갑으로 서명하고, 잔고·포지션은 내 지갑 주소로 읽는다."""

    def __init__(self):
        from eth_account import Account
        from hyperliquid.exchange import Exchange
        from hyperliquid.info import Info
        from hyperliquid.utils import constants
        self.address = os.environ["HL_ACCOUNT_ADDRESS"].strip()
        wallet = Account.from_key(os.environ["HL_API_PRIVATE_KEY"].strip())
        self.testnet = os.environ.get("HL_TESTNET", "").strip() == "1"
        url = constants.TESTNET_API_URL if self.testnet else constants.MAINNET_API_URL
        self.info = Info(url, skip_ws=True)
        self.ex = Exchange(wallet, url, account_address=self.address)
        self.live = True
        self._meta = self.info.meta()
        self._lev_done: set[str] = set()

    def mids(self) -> dict[str, float]:
        return {k: float(v) for k, v in self.info.all_mids().items()}

    def _state(self) -> dict:
        return self.info.user_state(self.address)

    def equity(self) -> float:
        return float(self._state()["marginSummary"]["accountValue"])

    def positions(self) -> dict[str, float]:
        out = {}
        for p in self._state().get("assetPositions", []):
            pos = p.get("position", {})
            sz = float(pos.get("szi", 0) or 0)
            if sz:
                out[pos["coin"]] = sz
        return out

    def sz_decimals(self) -> dict[str, int]:
        return {a["name"]: int(a["szDecimals"]) for a in self._meta["universe"]}

    def tradable(self) -> set[str]:
        return {a["name"] for a in self._meta["universe"] if not a.get("isDelisted")}

    def order(self, coin: str, dq: float) -> float:
        if coin not in self._lev_done:
            self.ex.update_leverage(EXCH_LEVERAGE, coin, is_cross=True)
            self._lev_done.add(coin)
        r = self.ex.market_open(coin, dq > 0, abs(dq), None, 0.01) or {}
        resp = r.get("response")
        st = resp.get("data", {}).get("statuses", []) if isinstance(resp, dict) else []
        if r.get("status") != "ok" or not st or any("error" in s for s in st):
            raise RuntimeError(f"{coin} 주문 거절: {st or resp}")
        filled = sum(float(s.get("filled", {}).get("totalSz", 0)) for s in st)
        return math.copysign(filled, dq)

    def save(self) -> None:
        pass


def broker():
    ok, _ = live_ready()
    return HLBroker() if ok else PaperBroker()


# ---------------------------------------------------------------- 다시 맞추기
def orders(weights: dict[str, float], equity: float, held: dict[str, float], mids: dict[str, float],
           tradable: set[str], decimals: dict[str, int]) -> list[tuple[str, float, str]]:
    """(코인, 수량 변화(+ 사기), 이유). 목표 0이면 남김없이 정리, 그 밖엔 10달러·10% 문턱."""
    out = []
    for c in sorted(set(weights) | set(held)):
        px = mids.get(c)
        if not px:
            continue
        want = weights.get(c, 0.0) * equity / px if c in tradable else 0.0
        have = held.get(c, 0.0)
        d = want - have
        nd = decimals.get(c, 6)
        if want == 0.0:
            if have:
                out.append((c, -have, "정리"))
            continue
        if abs(d * px) < MIN_ORDER or abs(d) < BAND * abs(want):
            continue
        d = math.copysign(math.floor(abs(d) * 10 ** nd) / 10 ** nd, d)
        if d:
            out.append((c, d, "맞춤"))
    # 줄이는 주문 먼저(증거금 확보)
    return sorted(out, key=lambda x: 0 if abs(held.get(x[0], 0) + x[1]) < abs(held.get(x[0], 0)) else 1)


def due(st: dict, t: datetime | None = None) -> bool:
    t = t or now()
    day = t.strftime("%Y-%m-%d")
    return st.get("last_day") != day and (t.hour * 60 + t.minute) >= REBAL_AFTER_MIN


def kill_check(st: dict, b, eq: float) -> bool:
    """처음 잔고의 2/3 아래면 전부 정리하고 영구 정지. 이미 정지면 True."""
    if st.get("killed"):
        return True
    st.setdefault("start_equity", round(eq, 2))
    floor = st["start_equity"] * STOP_FRAC
    st["floor"] = round(floor, 2)
    if eq > floor:
        return False
    close_all(st, b, f"잔고 하한 도달({eq:.0f}$ ≤ {floor:.0f}$)")
    st["killed"] = now().isoformat(timespec="seconds")
    return True


def close_all(st: dict, b, why: str) -> list:
    done = []
    for c, q in b.positions().items():
        try:
            b.order(c, -q)
            done.append(c)
        except Exception as e:  # noqa: BLE001
            note(st, f"{c} 정리 실패: {e}")
    b.save()
    note(st, f"{why} — 전부 정리({', '.join(done) or '들고 있던 것 없음'})")
    return done


def rebalance(st: dict, b, ctl: dict, ctx=None, force: bool = False) -> dict:
    """하루 한 번: 목표 비중 계산 → 주문. ctl = 조작판 상태(mode, risk)."""
    eq = b.equity()
    if kill_check(st, b, eq):
        return st
    if ctl.get("mode") == "pause" and not force:
        st["last_day"] = now().strftime("%Y-%m-%d")
        note(st, "새 진입 멈춤 중이라 오늘 다시 맞추기를 쉼(들고 있는 것은 그대로)")
        return st
    if ctx is None:
        from .lab.hl_ctx import HLCtx
        ctx = HLCtx(refresh=True, fund_days=400)
    plan = multi.targets(st.get("selected", []), ctx)
    risk = float(ctl.get("risk", 1.0))
    w = {c: v * risk for c, v in plan["weights"].items()}
    mids, held = b.mids(), b.positions()
    todo = orders(w, eq, held, mids, b.tradable(), b.sz_decimals())
    fails = []
    for c, dq, why in todo:
        try:
            b.order(c, dq)
        except Exception as e:  # noqa: BLE001
            fails.append(f"{c}: {e}")
    b.save()
    st.update({"last_day": now().strftime("%Y-%m-%d"), "asof": plan["asof"], "btc_up": plan["btc_up"],
               "targets": w, "strats": plan["strats"]})
    note(st, f"다시 맞춤({'실거래' if b.live else '연습'}): 주문 {len(todo) - len(fails)}건"
             + (f", 실패 {len(fails)}건 — {'; '.join(fails)[:300]}" if fails else "")
             + f" · 잔고 {eq:.0f}$ · {'BTC 상승장' if plan['btc_up'] else 'BTC 하락장'}")
    return st


def status(st: dict, b) -> dict:
    """웹앱 🤖 탭에 보일 요약."""
    ok, mode = live_ready()
    try:
        eq, held, mids = b.equity(), b.positions(), b.mids()
    except Exception as e:  # noqa: BLE001
        return {"mode": mode, "error": str(e)[:200], "selected": st.get("selected", [])}
    pos = [{"coin": c, "qty": q, "usd": round(q * mids.get(c, 0), 2), "target": round(st.get("targets", {}).get(c, 0) * eq, 2)}
           for c, q in sorted(held.items(), key=lambda x: -abs(x[1] * mids.get(x[0], 0)))]
    return {"mode": mode, "live": ok, "equity": round(eq, 2), "start": st.get("start_equity"), "floor": st.get("floor"),
            "killed": st.get("killed"), "selected": st.get("selected", []), "last_day": st.get("last_day"),
            "asof": st.get("asof"), "btc_up": st.get("btc_up"), "positions": pos[:40],
            "gross": round(sum(abs(p["usd"]) for p in pos) / eq, 2) if eq else None,
            "strats": [{"key": k, "name": s.name, "desc": s.desc, "stats": (st.get("strats") or {}).get(k, {}).get("stats", {})}
                       for k, s in multi.STRATS.items()],
            "log": st.get("log", [])[-8:][::-1]}
