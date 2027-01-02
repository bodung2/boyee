"""하루 한 번 목표 비중으로 맞추는 실제 운용 프로그램(하이퍼리퀴드). 전략은 perp_bot/multi.py.

두 가지 모드:
- 연습(기본): 주문을 보내지 않는다. 같은 계산으로 연습 장부(data/perp/live_paper.json, 600달러)를 움직인다.
- 실거래: PC .env에 PERP_LIVE=1, HL_ACCOUNT_ADDRESS(내 지갑 공개 주소), HL_API_PRIVATE_KEY(하이퍼리퀴드에서 만든
  'API 지갑' 키 — 주문만 되고 출금은 안 됨)가 모두 있을 때만. 메인 지갑 개인키는 절대 넣지 않는다.
  HL_TESTNET=1이면 하이퍼리퀴드 테스트넷(가짜 돈)으로 주문한다 — 진짜 돈을 넣기 전에 먼저 이걸로 확인.

전략별 장부(book):
- 전략마다 운용 금액(cfg.usd, 비우면 '남은 돈을 똑같이 나눔')으로 '전략 가치'를 시작한다. 전략 가치는 들고 있는
  코인 값이 움직이는 만큼 1분마다 따라 움직인다(수수료·펀딩은 계좌 잔고에만 반영 — 전략 가치는 가격 손익만).
- 매일 한 번: 코인별 목표 금액 = 전략 비중 × 전략 가치 × 위험 크기(코인 하나 상한 cfg.coin_cap 달러). 전략들의 목표를
  더해 계좌 전체 주문을 만든다(같은 코인은 서로 상쇄).
- 전략 손절선(cfg.stop_pct): 전략 가치가 시작 금액의 (1 − stop_pct) 아래면 그 전략만 정리하고 멈춘다.
- 코인 손절·익절(cfg.coin_sl·coin_tp, 기본 꺼짐): 켜면 그 전략 몫의 코인이 진입가에서 그만큼 움직였을 때 그 몫만 정리
  (다음 날 다시 맞추기까지 쉼). 검증 성적은 이것 없이 낸 숫자라 '검증 안 된 설정'으로 보인다. PC가 켜져 있을 때만 작동한다.

안전장치(코드·PC .env에 고정, 웹앱에서 못 바꿈):
- PERP_MAX_TOTAL_USD(.env, 비우면 잔고): 전략 운용 금액 합의 상한. 웹앱은 그 안에서만 늘리고 줄일 수 있다.
- 전체 포지션 합 ≤ 계좌 잔고 × 10배(사용자 한도). 전략 쪽은 전략 가치의 3배, 코인 하나 1배까지. 거래소 레버리지 5배(교차).
- 잔고가 처음 잔고의 2/3 아래로 내려가면 전부 정리하고 영구 정지(손으로만 풀린다).
- 주문 하나 10달러 미만이거나 목표와 차이가 목표의 10%보다 작으면 건너뛴다(잔거래 줄이기). 목표가 0이면 남김없이 정리.

모의 운용(sims): 실험실에서 고른 전략 하나를 가상 1,000달러 장부로 실제 시세에 맞춰 매일 굴린다(data/perp/sims/).
"""
from __future__ import annotations

import copy
import json
import logging
import math
import time
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from naver_autopost.config import ROOT as _ROOT, _load_dotenv

from . import dip, hl, listing, multi, order_engine
from .order_store import LIVE_PHASES, LedgerError

# 어디서 불러도(python -c 등) 같은 .env를 본다 — 안 읽으면 '연습'으로 보고 실전 장부를 연습으로 바꿔 버린다
_load_dotenv(_ROOT / ".env")

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "data" / "perp" / "live_state.json"
PAPER = ROOT / "data" / "perp" / "live_paper.json"
SIMS = ROOT / "data" / "perp" / "sims"
MIN_ORDER = 10.0
# 실거래 시작(한국 시간 날짜). 매매 이력·누적 수익금은 이때부터만 센다(그 전 손으로 한 거래·연습 기록 제외). .env PERP_LIVE_SINCE로 바꿀 수 있다.
LIVE_SINCE_DEFAULT = "2026-12-20"


def live_since_ms() -> int:
    d = os.environ.get("PERP_LIVE_SINCE", "").strip() or LIVE_SINCE_DEFAULT
    try:
        t = datetime.fromisoformat(d)
    except ValueError:
        t = datetime.fromisoformat(LIVE_SINCE_DEFAULT)
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone(timedelta(hours=9)))
    return int(t.timestamp() * 1000)
BAND = 0.10                 # 목표의 10%보다 작은 차이는 건너뛴다
FEE, SLIP = 0.00045, 0.0005
EXCH_LEVERAGE = 5
HARD_LEV = 10.0             # 사용자 한도: 전체 포지션 합 ≤ 잔고 × 10
STOP_FRAC = 400 / 600       # 처음 잔고의 2/3
REBAL_AFTER_MIN = 10        # UTC 0시(한국 9시) + 10분 뒤부터 그날 다시 맞추기
KST = timezone(timedelta(hours=9))

STOP_DEFAULT = 0.35         # 전략 손절선 기본: 전략 가치가 시작의 65% 아래(검증 최대 낙폭 −30%보다 조금 넓게)
LIMITS = {"stop_pct": (0.05, 0.60), "coin_sl": (0.01, 0.50), "coin_tp": (0.01, 3.0)}
LIMIT_NAMES = {"stop_pct": "전략 손절선", "coin_sl": "코인 손절", "coin_tp": "코인 익절"}
SIM_USD = 1000.0
MAX_TRIES = 5               # 정리 주문 빠른 재시도(1·2·4·8분 간격) 한도. 넘으면 1시간마다 다시 시도하며 알림 유지
SLOW_RETRY_MIN = 60
REBAL_TRIES = 3             # 다시 맞추기 주문이 실패하면 10분 뒤 다시(하루 3번까지)


def now() -> datetime:
    return datetime.now(timezone.utc)


def default_cfg(usd: float | None = None) -> dict:
    return {"usd": usd, "coin_cap": None, "stop_pct": STOP_DEFAULT, "coin_sl": None, "coin_tp": None}


# ---------------------------------------------------------------- 상태
def account_key() -> str:
    """지금 .env가 가리키는 장부: 연습 / 테스트넷 지갑 / 실전 지갑."""
    ok, _ = live_ready()
    if not ok:
        return "paper"
    addr = os.environ.get("HL_ACCOUNT_ADDRESS", "").strip().lower()
    return ("testnet:" if os.environ.get("HL_TESTNET", "").strip() == "1" else "main:") + addr


def load_state(path: Path | None = None, account: str | None = None) -> dict:
    path = path or STATE
    st = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if "cfg" not in st:   # 예전 형식(고른 전략 목록만) → 전략별 설정
        st["cfg"] = {k: default_cfg() for k in st.get("selected", multi.DEFAULT) if multi.known(k)}
    st.setdefault("book", {})
    st.setdefault("last_day", "")
    st.setdefault("log", [])
    key = account or account_key()
    if st.get("account", "paper") != key:
        # 연습 → 실전처럼 장부가 바뀌면 시작 잔고·하한·정지·오늘 다시 맞추기·전략 장부를 새 계좌 기준으로 다시 잡는다
        # (예전 장부의 시작 잔고가 남으면 하한이 엉뚱해져 바로 전부 정리되거나 보호가 약해진다). 고른 전략·설정은 그대로.
        old = st.get("account", "paper")
        for k0, bk0 in (st.get("book") or {}).items():
            close_period(st, k0, bk0, f"장부 바뀜({_kind(old)} → {_kind(key)})")
        for k in ("start_equity", "floor", "killed", "last_day", "targets", "asof", "btc_up", "eq_hourly", "eq_daily",
                  "pending", "flatten", "orphan", "settle", "rebal_next", "rebal_try"):
            st.pop(k, None)
        st["book"] = {}
        st["last_day"] = ""
        st["account"] = key
        note(st, f"장부가 바뀜({_label(old)} → {_label(key)}): 시작 잔고·잔고 하한·전략 장부를 새 계좌로 다시 잡음")
    if st.get("killed") and (st.get("start_equity") or 0) < MIN_ORDER:
        # 입금 전 잔고 0으로 시작 잔고를 잡아 생긴 '정지'(예전 코드) — 지킬 돈이 없었으므로 저절로 푼다
        for k in ("killed", "start_equity", "floor"):
            st.pop(k, None)
        note(st, "입금 전 잔고 0 때문에 걸린 정지를 풀었음(입금되면 그 잔고를 시작 잔고로 잡음)")
    st["selected"] = list(st["cfg"])
    st["_file"] = str(path) if isinstance(path, Path) else None      # 주문 원장 위치(같은 폴더의 *.orders.sqlite)
    return st


def _label(key: str) -> str:
    if key == "paper":
        return "연습"
    kind, _, rest = key.partition(":")
    return {"testnet": "테스트넷", "main": "실전", "sim": "모의"}.get(kind, kind) + " " + rest[:6] + "…"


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


def set_selected(st: dict, keys: list[str]) -> None:
    """고른 전략 목록만 바꾼다(남는 전략의 설정은 그대로, 새 전략은 기본 설정, 빠진 전략은 다음 맞추기에서 정리).
    하나를 빼고 하나를 넣으면 '바꾸기'로 보고 설정(운용 금액·손절선·코인 상한)을 물려준다. 주문은 같은 맞추기에서 합쳐져 차이만 나간다."""
    old, new = st["cfg"], [k for k in keys if multi.known(k)]
    out, add = [k for k in old if k not in new], [k for k in new if k not in old]
    st["cfg"] = {k: old.get(k) or default_cfg() for k in new}
    if len(out) == len(add) == 1:
        st["cfg"][add[0]] = dict(old[out[0]])
    st["selected"] = list(st["cfg"])
    st["last_day"] = ""


def loosens(old: dict, new: dict) -> list[str]:
    """새 설정이 손절을 느슨하게 하는가(텔레그램 확인이 필요한 변경). 반환: 느슨해지는 항목 설명."""
    out = []
    o, n = old.get("stop_pct") or STOP_DEFAULT, new.get("stop_pct", old.get("stop_pct") or STOP_DEFAULT)
    if n is not None and n > o + 1e-9:
        out.append(f"전략 손절선 {o * 100:.0f}% → {n * 100:.0f}%")
    o = old.get("coin_sl")
    if o is not None and "coin_sl" in new:
        n = new["coin_sl"]
        if n is None or n > o + 1e-9:
            out.append(f"코인 손절 {o * 100:.0f}% → " + ("끔" if n is None else f"{n * 100:.0f}%"))
    return out


def check_cfg(new: dict) -> str:
    """범위 확인. 문제가 있으면 설명, 없으면 빈 글."""
    for k, (lo, hi) in LIMITS.items():
        if k not in new:
            continue
        v = new[k]
        if v is None:
            if k == "stop_pct":
                return "전략 손절선은 끌 수 없습니다(5~60%)"
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            return f"{LIMIT_NAMES[k]} 값이 숫자가 아닙니다"
        if not (lo <= v <= hi):
            return f"{LIMIT_NAMES[k]}은 {lo * 100:.0f}~{hi * 100:.0f}% 사이로만 정할 수 있습니다"
    for k in ("usd", "coin_cap"):
        v = new.get(k)
        if v is None:
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            return "금액은 숫자로만"
        if not math.isfinite(v) or v < 0:
            return "금액은 0 이상 숫자로만"
    return ""


def apply_cfg(st: dict, key: str, new: dict) -> str:
    """전략 하나의 설정을 바꾼다. 운용 금액이 바뀌거나 손절선으로 멈춘 전략이면 다음 맞추기에서 새 금액으로 다시 시작."""
    old = st["cfg"].get(key) or default_cfg()
    cfg = {**old, **{k: (None if v is None else float(v)) for k, v in new.items() if k in default_cfg()}}
    st["cfg"][key] = cfg
    st["selected"] = list(st["cfg"])
    b = st["book"].get(key)
    restart = b is not None and (("usd" in new and cfg["usd"] != old.get("usd")) or b.get("off"))
    if restart:
        close_period(st, key, b, "손절선으로 멈춘 뒤 다시 시작" if b.get("off") else "운용 금액 바꿈")
        to_orphan(st, b)                 # 정리 중인 몫은 계좌 몫으로 넘겨 계속 추적
        st["book"].pop(key, None)
    st["last_day"] = ""
    return "바꿨습니다." + (" 이 전략은 새 금액으로 다시 시작합니다." if restart else "") + " 1~2분 안에 새 설정으로 다시 맞춥니다."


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


def max_total() -> float | None:
    """PC .env의 전략 운용 금액 합 상한(달러). 비우면 None(= 계좌 잔고)."""
    try:
        v = float(os.environ.get("PERP_MAX_TOTAL_USD", "").strip())
        return v if v > 0 and math.isfinite(v) else None
    except ValueError:
        return None


class PaperBroker:
    """연습 장부: 중간 가격 ± 미끄러짐으로 체결, 수수료를 뺀다."""

    def __init__(self, path: Path | None = None, mids=None, cash: float = 600.0):
        path = path or PAPER
        self.path = path
        self._mids = mids
        self.d = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"cash": cash, "qty": {}, "entry": {}}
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

    def order(self, coin: str, dq: float, cloid: str | None = None) -> float:
        px = self.mids()[coin] * (1 + SLIP * (1 if dq > 0 else -1))
        fee = abs(dq * px) * FEE
        self.d["cash"] -= dq * px + fee
        q = self.d["qty"].get(coin, 0.0) + dq
        if abs(q) < 1e-12:
            self.d["qty"].pop(coin, None)
            self.d["entry"].pop(coin, None)
        else:
            self.d["qty"][coin] = q
            self.d["entry"][coin] = px
        f = self.d.setdefault("fills", [])
        self.d["seq"] = self.d.get("seq", 0) + 1
        oid = self.d["seq"]
        f.append({"t": int(now().timestamp() * 1000), "coin": coin, "side": "B" if dq > 0 else "A",
                  "px": round(px, 8), "sz": round(abs(dq), 8), "fee": round(fee, 6), "m": oid, "oid": oid, "tid": oid})
        del f[:-300]
        self.last_oid = oid
        if cloid:
            o = self.d.setdefault("orders", {})
            o[cloid] = {"status": "filled", "coin": coin, "side": "B" if dq > 0 else "A", "orig": abs(dq),
                        "filled": abs(dq), "oid": oid}
            for k in list(o)[:-300]:
                o.pop(k)
        return dq

    def reduce(self, coin: str, dq: float, cloid: str | None = None) -> float:
        """줄이기 전용: 들고 있는 방향의 반대로만, 들고 있는 양까지만. 줄일 포지션이 없으면 거래소처럼 거절."""
        have = self.d["qty"].get(coin, 0.0)
        if not have or have * dq >= 0:
            if cloid:
                self.d.setdefault("orders", {})[cloid] = {"status": "reduceOnlyRejected", "coin": coin,
                                                          "side": "B" if dq > 0 else "A", "orig": abs(dq), "filled": 0.0}
            raise NoPosition(f"{coin} Reduce only order would increase position")
        got = math.copysign(min(abs(dq), abs(have)), dq)
        self.order(coin, got)
        if cloid:
            self.d.setdefault("orders", {})[cloid] = {"status": "filled", "coin": coin, "side": "B" if dq > 0 else "A",
                                                      "orig": abs(dq), "filled": abs(got), "oid": self.last_oid}
        return got

    def order_status(self, cloid: str):
        return dict(self.d.get("orders", {}).get(cloid) or {}) or None

    def fills_since(self, ms: int) -> list[dict]:
        """거래소(user_fills_by_time)와 같은 모양: 체결 시각은 time(ms)."""
        return [{**f, "time": f["t"]} for f in self.d.get("fills", []) if f.get("t", 0) >= ms and "tid" in f]

    def fills(self, n: int = 50, since: int = 0) -> list[dict]:
        return [f for f in self.d.get("fills", []) if f.get("t", 0) >= since][-n:][::-1]

    def pnl_since(self, since: int) -> dict | None:
        return None                       # 연습 장부는 잔고 − 시작 잔고로 본다

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.d, ensure_ascii=False, indent=1), encoding="utf-8")


def unified(mode: str) -> bool:
    return mode in ("unifiedAccount", "portfolioMargin")


def hl_equity(perp: dict, spot: dict | None = None) -> float:
    """계좌 가치. 보통 계정은 선물 accountValue. 통합 계정은 현물 USDC 합계가 곧 계좌 가치다
    (실계좌로 확인: 현물 USDC − 미실현 손익이 가격과 상관없이 '입금 − 수수료'로 일정 → 미실현 손익이 이미 들어 있음).
    선물 accountValue(통합 계정에선 쓰인 증거금 + 미실현 손익)는 더하지 않는다."""
    if spot is None:
        return float(perp["marginSummary"]["accountValue"])
    return sum(float(b.get("total", 0) or 0) for b in spot.get("balances", []) if b.get("coin") == "USDC")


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
        # 시간 제한(연결·읽기 각각, 초). SDK 기본값은 무제한이라 관리자 루프가 응답을 끝없이 기다릴 수 있다.
        # 주문 전송이 시간 초과로 끝나면 '거절'이 아니라 결과 모름(UNKNOWN) → 같은 cloid로 조회만 한다.
        tmo = (5.0, float(os.environ.get("HL_HTTP_TIMEOUT", "15") or 15))
        self.info = Info(url, skip_ws=True, timeout=tmo)
        self.ex = Exchange(wallet, url, account_address=self.address, timeout=tmo)
        self.live = True
        self._snap_t = None
        self._meta = self.info.meta()
        self._lev_done: set[str] = set()
        try:   # 통합 계정(unifiedAccount·portfolioMargin)이면 USDC가 현물 쪽에 있고 선물 accountValue는 0으로 나온다
            self.mode = str(self.info.post("/info", {"type": "userAbstraction", "user": self.address}) or "")
        except Exception:  # noqa: BLE001
            self.mode = ""

    def mids(self) -> dict[str, float]:
        return {k: float(v) for k, v in self.info.all_mids().items()}

    def _state(self) -> dict:
        return self.info.user_state(self.address)

    def equity(self) -> float:
        return hl_equity(self._state(), self.info.spot_user_state(self.address) if unified(self.mode) else None)

    def positions(self) -> dict[str, float]:
        """필드가 빠지거나 형식이 이상한 응답은 '빈 포지션'이 아니라 조회 실패로 본다."""
        s = self._state()
        self._snap_t = int(s["time"]) if isinstance(s, dict) and isinstance(s.get("time"), (int, float)) else None
        ap = s.get("assetPositions") if isinstance(s, dict) else None
        if not isinstance(ap, list):
            raise RuntimeError("포지션 응답 형식 이상(assetPositions 없음)")
        out = {}
        try:
            for p in ap:
                pos = p["position"]
                sz = float(pos["szi"])
                if sz:
                    out[str(pos["coin"])] = sz
        except (KeyError, TypeError, ValueError) as e:
            raise RuntimeError(f"포지션 응답 형식 이상: {e}") from e
        return out

    def sz_decimals(self) -> dict[str, int]:
        return {a["name"]: int(a["szDecimals"]) for a in self._meta["universe"]}

    def tradable(self) -> set[str]:
        return {a["name"] for a in self._meta["universe"] if not a.get("isDelisted")}

    def order(self, coin: str, dq: float, cloid: str | None = None) -> float:
        try:      # 주문 전 준비(레버리지 설정·시세 조회)가 실패하면 주문은 나가지 않았다
            if coin not in self._lev_done:
                top = next((int(a.get("maxLeverage") or EXCH_LEVERAGE) for a in self._meta["universe"] if a["name"] == coin), EXCH_LEVERAGE)
                lr = self.ex.update_leverage(min(EXCH_LEVERAGE, top), coin, is_cross=True)      # 작은 코인은 최대 3배(5를 보내면 거절)
                if not (isinstance(lr, dict) and lr.get("status") == "ok"):
                    raise RuntimeError(f"레버리지 설정 응답 이상: {str(lr)[:120]}")
                self._lev_done.add(coin)
            px = self.ex._slippage_price(coin, dq > 0, 0.01)
        except Exception as e:  # noqa: BLE001
            raise NotSent(f"{coin} 주문 준비 실패(주문 안 나감): {e}") from e
        r = self.ex.order(coin, dq > 0, abs(dq), px, {"limit": {"tif": "Ioc"}}, reduce_only=False, cloid=self._cl(cloid))
        return self._got(coin, r, dq)

    def reduce(self, coin: str, dq: float, cloid: str | None = None) -> float:
        """줄이기 전용(reduce-only IOC). 방향은 봇이 정한다(SDK market_close는 자기 조회로 방향을 정해 지연된 조회에 속을 수 있음).
        줄일 포지션이 없으면 거래소가 거절 → NoPosition."""
        try:
            px = self.ex._slippage_price(coin, dq > 0, 0.01)
        except Exception as e:  # noqa: BLE001
            raise NotSent(f"{coin} 주문 준비 실패(주문 안 나감): {e}") from e
        r = self.ex.order(coin, dq > 0, abs(dq), px, {"limit": {"tif": "Ioc"}}, reduce_only=True, cloid=self._cl(cloid))
        return self._got(coin, r, dq)

    @staticmethod
    def _cl(cloid):
        """실행기가 원장에 먼저 적어 둔 주문 고유 번호(SDK 자동 재시도는 쓰지 않는다)."""
        if not cloid:
            return None
        from hyperliquid.utils.types import Cloid
        return Cloid.from_str(cloid)

    def _got(self, coin, r, dq):
        try:
            st = r["response"]["data"]["statuses"][0]
            self.last_oid = (st.get("filled") or st.get("resting") or {}).get("oid")
        except (KeyError, IndexError, TypeError, AttributeError):
            self.last_oid = None
        return _filled(coin, r, dq, single=True)

    def order_status(self, cloid: str):
        """주문 고유 번호로 조회 → {status, coin, side, orig, filled, oid}. 거래소에 없으면 'unknownOid'(모름으로 판정)."""
        from hyperliquid.utils.types import Cloid
        r = self.info.query_order_by_cloid(self.address, Cloid.from_str(cloid))
        if not isinstance(r, dict):
            return None
        if r.get("status") == "unknownOid":
            return "unknownOid"
        if r.get("status") != "order":
            return None
        o = r.get("order") or {}
        od = o.get("order") or {}
        got = od.get("cloid")
        if got is not None and str(got).lower() != str(cloid).lower():
            return {"status": "mismatch", "coin": od.get("coin"), "side": od.get("side"), "orig": od.get("origSz"),
                    "filled": None, "oid": od.get("oid"), "cloid": got}      # 다른 주문이 돌아옴 → 이상 증거(격리)
        try:   # 최종 상태에서 sz는 남은(취소된) 수량 → 누적 체결 = origSz − sz
            return {"status": o.get("status"), "coin": od["coin"], "side": od["side"], "orig": od["origSz"],
                    "filled": float(od["origSz"]) - float(od["sz"]), "oid": od.get("oid"), "cloid": got,
                    "status_time": o.get("statusTimestamp")}
        except (KeyError, TypeError, ValueError):
            return None

    def snapshot_time(self):
        return self._snap_t

    def fills_since(self, ms: int) -> list[dict]:
        """ms(거래소 시각) 이후 이 계좌의 모든 체결(내 주문·수동 주문·강제 청산). 실패하면 예외."""
        out, seen, start = [], set(), int(ms)
        for _ in range(FILL_PAGES):
            raw = self.info.user_fills_by_time(self.address, start)
            if not isinstance(raw, list):
                raise RuntimeError("체결 기록 응답 형식 이상")
            for f in raw:
                k = (f.get("tid"), f.get("time"), f.get("oid"), f.get("sz")) if isinstance(f, dict) else None
                if k not in seen:
                    seen.add(k)
                    out.append(f)
            if len(raw) < FILL_PAGE:       # 마지막 쪽
                return out
            last = max(int(f.get("time", 0)) for f in raw if isinstance(f, dict))
            if last <= start:              # 같은 밀리초에 한 쪽을 넘는 체결 → 경계를 믿을 수 없음
                raise RuntimeError("체결 기록이 한 쪽(2,000개)을 넘어 같은 시각에 몰림 — 확인 필요")
            start = last                   # 같은 밀리초 체결이 잘리지 않게 겹쳐 읽고 tid로 중복 제거
        raise RuntimeError(f"체결 기록이 {FILL_PAGES}쪽을 넘음 — 확인 필요")

    def _fills_since(self, since: int) -> list[dict]:
        raw = self.info.user_fills_by_time(self.address, since) if since else self.info.user_fills(self.address)
        return sorted(raw or [], key=lambda f: -int(f.get("time", 0)))

    def fills(self, n: int = 50, since: int = 0) -> list[dict]:
        """거래소의 실제 체결 기록(최근 것부터, since 이후만)."""
        raw = [f for f in self._fills_since(since) if int(f.get("time", 0)) >= since]
        return [{"t": int(f.get("time", 0)), "coin": f.get("coin"), "side": f.get("side"),
                 "px": float(f.get("px", 0)), "sz": float(f.get("sz", 0)), "fee": float(f.get("fee", 0) or 0),
                 "pnl": float(f.get("closedPnl", 0) or 0)} for f in raw[:n]]

    def pnl_since(self, since: int) -> dict:
        """since 이후 매매로 번 돈(입출금과 상관없이): 실현 손익 − 수수료 + 펀딩 + 지금 들고 있는 포지션의 평가 손익."""
        fl = [f for f in self._fills_since(since) if int(f.get("time", 0)) >= since]
        fund = self.info.user_funding_history(self.address, since) or []
        unreal = sum(float(p.get("position", {}).get("unrealizedPnl", 0) or 0) for p in self._state().get("assetPositions", []))
        return pnl_sum(fl, fund, unreal)

    def save(self) -> None:
        pass


class Rejected(RuntimeError):
    """거래소가 주문을 분명히 거절했다(체결 없음). 그 밖의 예외(시간 초과·연결 끊김)는 체결됐을 수도 있는 '모름'."""


class NoPosition(Rejected):
    """줄이기 전용 주문을 거래소가 '줄일 포지션 없음'으로 거절(= 그 코인 포지션이 0이라는 거래소의 확답)."""


class NotSent(RuntimeError):
    """주문 전 준비 단계에서 실패해 거래소로 주문이 나가지 않았다(원장에서 CANCELLED_LOCAL)."""


class UnclearResult(RuntimeError):
    """응답이 왔지만 체결·거절을 입증하지 못함(형식 이상·JSON 해석 실패 등). 결과 모름(UNKNOWN)으로 남긴다."""


FILL_PAGE, FILL_PAGES = 2000, 5


def _filled(coin: str, r, dq: float, single: bool = False) -> float:
    """거래소 응답 → 실제 체결 수량(부호 포함).
    - 정상: {"status":"ok","response":{"type":"order","data":{"statuses":[{"filled":{"totalSz":..}}]}}}
    - 입증된 거절: 최상위 {"status":"err","response":"글"} 또는 주문 상태 {"error":"글"} → Rejected(체결 0)
    - 그 밖(SDK의 {"error":"Could not parse JSON…"}, 빈 응답, 항목 누락, resting 등) → UnclearResult(모름)"""
    if not isinstance(r, dict):
        raise UnclearResult(f"{coin} 주문 응답 형식 이상: {str(r)[:120]}")
    if r.get("status") == "err" and isinstance(r.get("response"), str):
        raise Rejected(f"{coin} 주문 거절: {r['response'][:200]}")
    resp = r.get("response")
    st = resp.get("data", {}).get("statuses") if isinstance(resp, dict) and isinstance(resp.get("data"), dict) else None
    if r.get("status") != "ok" or not isinstance(st, list) or not st or (single and len(st) != 1):
        raise UnclearResult(f"{coin} 주문 응답을 해석할 수 없음: {str(r)[:160]}")
    if all(isinstance(s, dict) and isinstance(s.get("error"), str) and len(s) == 1 for s in st):
        msg = f"{coin} 주문 거절: {st}"
        raise NoPosition(msg) if "Reduce only" in msg else Rejected(msg)
    filled = 0.0
    for s in st:
        f = s.get("filled") if isinstance(s, dict) else None
        if not isinstance(f, dict):
            raise UnclearResult(f"{coin} 주문 응답에 체결 정보 없음(IOC인데 대기·이상): {str(s)[:120]}")
        try:
            filled += float(f["totalSz"])
        except (KeyError, TypeError, ValueError) as e:
            raise UnclearResult(f"{coin} 체결 수량 해석 불가: {str(f)[:120]}") from e
    return math.copysign(filled, dq)


def broker():
    ok, _ = live_ready()
    return HLBroker() if ok else PaperBroker()


# ---------------------------------------------------------------- 다시 맞추기
def _trunc(q: float, nd: int) -> float:
    """거래소 소수 자리로 0 쪽으로 자른다(부동소수 오차 1e-9는 봐준다)."""
    return math.copysign(math.floor(abs(q) * 10 ** nd + 1e-9) / 10 ** nd, q)


def orders(weights: dict[str, float], equity: float, held: dict[str, float], mids: dict[str, float],
           tradable: set[str], decimals: dict[str, int], band: float = BAND) -> list[tuple[str, float, str]]:
    """(코인, 수량 변화(+ 사기), 이유). 목표 0이면 남김없이 정리(10달러 문턱 없음),
    그 밖엔 소수 자리로 자른 '실제 주문 수량'으로 10달러·10% 문턱을 본다."""
    out = []
    for c in sorted(set(weights) | set(held)):
        px = mids.get(c)
        if not px:
            continue
        want = weights.get(c, 0.0) * equity / px if c in tradable else 0.0
        have = held.get(c, 0.0)
        if want == 0.0:
            if have:
                out.append((c, -have, "정리"))
            continue
        d = _trunc(want - have, decimals.get(c, 6))
        if not d or abs(d * px) < MIN_ORDER or abs(d) < band * abs(want):
            continue
        out.append((c, d, "맞춤"))
    # 줄이는 주문 먼저(증거금 확보)
    return sorted(out, key=lambda x: 0 if abs(held.get(x[0], 0) + x[1]) < abs(held.get(x[0], 0)) else 1)


def due(st: dict, t: datetime | None = None) -> bool:
    t = t or now()
    day = t.strftime("%Y-%m-%d")
    nxt = st.get("rebal_next")
    if nxt and t < datetime.fromisoformat(nxt):
        return False
    return st.get("last_day") != day and (t.hour * 60 + t.minute) >= REBAL_AFTER_MIN


# ---------------------------------------------------------------- 정리 추적(거절·부분 체결·응답 유실에도 잔여를 놓치지 않는다)
# 원칙: 장부의 '들고 있음(hold)'은 전략이 원하는 포지션, '정리 중(exit)'은 닫기로 했지만 거래소에서 0이 확인되지 않은 몫.
# 정리 중인 몫은 거래소 포지션이 원하는 양(남은 전략들의 hold 합)까지 줄어든 것을 실제로 확인해야만 장부에서 지운다.
# 주문 수량은 매번 거래소 포지션을 새로 읽어 '원하는 양 − 실제'로 계산하므로, 응답을 못 받았거나 다시 켜져도 같은 양을 두 번 내지 않는다.
def intent(st: dict) -> dict[str, float]:
    """코인별로 계좌가 들고 있어야 할 양 = 살아 있는 전략 장부 hold의 합(전략끼리 상계)."""
    out: dict[str, float] = {}
    for bk in st.get("book", {}).values():
        for c, h in (bk.get("hold") or {}).items():
            out[c] = out.get(c, 0.0) + float(h["qty"])
    return out


def exits(st: dict) -> dict[str, float]:
    """코인별 정리 중인 양(전략 장부 exit + 주인 없는 잔여 orphan)."""
    out: dict[str, float] = {}
    for bk in st.get("book", {}).values():
        for c, e in (bk.get("exit") or {}).items():
            out[c] = out.get(c, 0.0) + float(e["qty"])
    for c, q in (st.get("orphan") or {}).items():
        out[c] = out.get(c, 0.0) + float(q)
    return {c: q for c, q in out.items() if q}


def to_exit(st: dict, bk: dict, coins, why: str) -> list[str]:
    """전략 장부의 코인 몫을 '정리 중'으로 옮긴다(지우지 않음). 실제 주문은 reconcile이 낸다."""
    moved = []
    ex = bk.setdefault("exit", {})
    for c in list(coins):
        (bk.get("dip") or {}).pop(c, None)         # 되돌림 몫(전략6)도 같이 끝난다
        if (bk.get("lst") or {}).pop(c, None):     # 상장 숏 몫(전략7): 짝인 BTC 롱도 줄여야 한다
            bk["lst_btc"] = 0
        h = (bk.get("hold") or {}).pop(c, None)
        if not h or not h.get("qty"):
            continue
        e = ex.get(c)
        if e:
            e["qty"] += h["qty"]
        else:
            e = ex[c] = {**h, "why": why, "since": now().isoformat(timespec="seconds")}
        if st.get("settle"):
            # 주문 결과 확인 전에 생긴 정리: 확인 때 이 몫을 실제 수량으로 다시 계산하고 정리 의도는 그대로 둔다
            e["late"] = e.get("late", 0.0) + h["qty"]
        if not e["qty"]:
            ex.pop(c)
        moved.append(c)
    if moved:
        persist_book(st)
    return moved


def persist_book(st: dict) -> None:
    """정리 결정(손절·정지·전부 정리)을 주문보다 먼저 주문 원장에 남긴다. JSON 저장 전에 꺼져도 되살아난다."""
    if not st.get("ledger_id"):
        return                      # 원장을 아직 안 쓴 장부(첫 대조 전)
    try:
        s = order_engine.open_store(st)
        try:
            with s.tx() as db:
                st["book_seq"] = int(st.get("book_seq") or 0) + 1
                s.set_state(db, book_json=order_engine.book_snapshot(st))
        finally:
            s.close()
    except Exception as e:  # noqa: BLE001  (원장 이상은 reconcile이 막고 알린다)
        log.warning("장부를 원장에 남기지 못함: %s", e)


HIST_MAX = 500


def _kind(key: str) -> str:
    """계좌 종류만(주소는 남기지 않음)."""
    return "연습" if key == "paper" else {"testnet": "테스트넷", "main": "실전", "sim": "모의"}.get(key.partition(":")[0], "기타")


def close_period(st: dict, key: str, bk: dict | None, why: str) -> None:
    """전략 장부를 지우기 전에 그 운용 기간(시작·끝·시작 금액·끝 가치·손익)을 투자기록에 남긴다.
    전략 가치 = 시작 금액 + 그 전략 몫 코인의 가격 손익(수수료·펀딩 제외) — 🤖 탭 전략 카드와 같은 기준."""
    if not bk or bk.get("start") is None or bk.get("val") is None:
        return
    start, val = float(bk["start"]), float(bk["val"])
    h = st.setdefault("history", [])
    h.append({"key": key, "name": multi.info(key)["name"], "account": _kind(st.get("account", "paper")),
              "since": bk.get("since"), "until": now().isoformat(timespec="seconds"),
              "start": round(start, 2), "end": round(val, 2), "pnl": round(val - start, 2),
              "ret": round(val / start - 1, 4) if start else None, "why": why, "off": bk.get("off")})
    del h[:-HIST_MAX]


def to_orphan(st: dict, bk: dict) -> None:
    """장부를 지우기 전에 정리 중인 몫을 계좌 몫(orphan)으로 넘긴다(잔여 추적이 끊기지 않게)."""
    orphan = st.setdefault("orphan", {})
    for c, e in (bk.get("exit") or {}).items():
        orphan[c] = orphan.get(c, 0.0) + float(e["qty"])
    st["orphan"] = {c: q for c, q in orphan.items() if q}


def start_flatten(st: dict, why: str, cmd_id: str | None = None) -> str | None:
    """계좌 전체 정리 시작: 명령 번호·새 진입 금지·세대 증가·청산 요청을 주문 원장에 한 트랜잭션으로 먼저 기록하고,
    그다음 모든 전략 몫을 '정리 중'으로 옮긴다. 실제 0이 확인되기 전에는 끝나지 않는다.
    같은 명령 번호가 이미 끝났으면 그 결과(글)를 돌려주고 아무것도 바꾸지 않는다. 처리 중이던 번호는 이어서 정리한다."""
    try:
        s = order_engine.open_store(st)
        t = now().isoformat(timespec="seconds")
        try:
            with s.tx() as db:
                if cmd_id:
                    r = db.execute("SELECT outcome FROM commands WHERE account=? AND cmd_id=?",
                                   (s.account, cmd_id)).fetchone()
                    if r and r[0]:
                        return r[0]
                    if not r:
                        db.execute("INSERT INTO commands VALUES(?,?,?,?,NULL)", (s.account, cmd_id, "closeall", t))
                cur = s.state()
                if not (cur["flatten"] and s.exits()):         # 이미 정리 중이면 세대를 다시 올리지 않음
                    ep = cur["epoch"] + 1
                    s.set_state(db, flatten=why, epoch=ep, killed=st.get("killed"))
                    db.execute("INSERT OR IGNORE INTO exits(account, exit_id, scope, phase, origin_epoch, reason, "
                               "created_at) VALUES(?,?,?,?,?,?,?)", (s.account, f"flat:{ep}", "account", "ACTIVE", ep,
                                                                    why[:200], t))
                    s.event(db, None, "flatten_requested", t, cause=why[:200])
        finally:
            s.close()
    except LedgerError as e:
        note(st, f"주문 원장에 전부 정리 요청을 적지 못함({e}) — 장부에는 적음, 계속 정리")
    order_engine._crash("flatten")
    st["flatten"] = st.get("flatten") or why
    for bk in st.get("book", {}).values():
        if bk.get("dip"):
            bk["dip"] = {}
        if bk.get("lst"):
            bk["lst"] = {}
        to_exit(st, bk, list(bk.get("hold") or {}), why)
    note(st, f"{why} — 전부 정리 시작(거래소에서 0이 확인될 때까지 계속 추적)")
    return None


def blocked(st: dict) -> str:
    """새 진입·다시 맞추기를 막아야 하는 이유(없으면 빈 글). 작은 잔여도 예외 없이 막는다."""
    if st.get("settle"):
        return "지난 주문 결과(포지션) 확인 전"
    if st.get("flatten"):
        return "전부 정리 확인 전"
    if st.get("ledger_block"):
        return st["ledger_block"]
    pend = st.get("pending") or {}
    left = sorted(set(pend) | set(exits(st)))
    if left:
        return "정리 확인 전: " + ", ".join(left[:6])
    return ""


def _scale_exit(st: dict, c: str, f: float) -> None:
    """코인 c의 정리 중인 몫을 f배로(일부 체결된 만큼 줄임)."""
    for bk in st.get("book", {}).values():
        e = (bk.get("exit") or {}).get(c)
        if e:
            e["qty"] *= f
    if c in (st.get("orphan") or {}):
        st["orphan"][c] *= f


def _drop_exit(st: dict, c: str) -> None:
    for bk in st.get("book", {}).values():
        (bk.get("exit") or {}).pop(c, None)
    (st.get("orphan") or {}).pop(c, None)


def _retry_at(t: datetime, tries: int) -> str:
    mins = SLOW_RETRY_MIN if tries >= MAX_TRIES else 2 ** (tries - 1)
    return (t + timedelta(minutes=mins)).isoformat(timespec="seconds")


def _engine(st: dict, b, t: datetime | None = None):
    """주문 원장 실행기. 원장에 남은 정지·전부 정리 의도가 장부(JSON)에 없으면 되살린다(JSON을 잃어도 풀리지 않게)."""
    e = order_engine.Engine(st, b, t or now(), note)
    ast = e.store.state()
    _restore_book(st, ast)
    if ast["killed"] and not st.get("killed"):
        st["killed"] = ast["killed"]
        note(st, "주문 원장에 정지가 남아 있어 장부에 되살림")
    if ast["flatten"] and not st.get("flatten"):
        st["flatten"] = ast["flatten"]
        for bk in st.get("book", {}).values():
            to_exit(st, bk, list(bk.get("hold") or {}), ast["flatten"])
        note(st, "주문 원장에 전부 정리 요청이 남아 있어 장부에 되살림")
    return e


def _restore_book(st: dict, ast: dict) -> None:
    """주문을 보낸 뒤 장부(JSON)를 저장하기 전에 꺼졌으면, 주문과 함께 원장에 남긴 장부(손절·정리 결정)로 되살린다."""
    raw = ast.get("book_json")
    if not raw:
        return
    try:
        snap = json.loads(raw)
    except ValueError:
        return
    if int(snap.get("book_seq") or 0) <= int(st.get("book_seq") or 0):
        return
    for k in order_engine.BOOK_KEYS:
        if k in snap:
            st[k] = snap[k]
        else:
            st.pop(k, None)
    note(st, "장부 저장 전에 멈춘 기록이 있어 주문 원장에 남긴 장부(손절·정리 결정)로 되살림")


def _block_reason(e) -> str:
    why = e.clear()
    return "" if why in ("정지", "전부 정리 확인 전") else why


def settle_now(st: dict, b, t: datetime | None = None, e=None) -> bool:
    """다시 맞추기 주문들이 모두 장부 반영(RECONCILED)되고 어떤 코인에도 미확정·불일치가 없으면 전략 장부를 실제 수량으로 나눈다."""
    s = st.get("settle")
    if not s:
        return True
    if e is None:
        e = _engine(st, b, t)
        if not e.refresh():
            return False
    rev = s.get("rev")
    if rev is None or any(k not in s for k in ("wq", "mids", "touched")):
        # 옛 형식(7차 이전) 확인 기록: 원장의 확정 수량이 기준이므로 정산하지 않고 버린다(운영자 대조를 거친 뒤에만 여기 옴)
        st.pop("settle", None)
        note(st, "이전 방식의 주문 뒤 확인 기록은 주문 원장 대조로 대신함 — 정산 없이 지움")
        return True
    mine = [o for o in e.store.orders() if o["intent_id"].startswith(f"r{rev}:")]
    if any(o["phase"] in LIVE_PHASES for o in mine) or e.unresolved or e.waiting or e.diff:
        return False
    _settle(st, e.positions())
    return True


def _flat_done(st: dict, e) -> bool:
    if e.live_orders() or e.unresolved or e.waiting or e.diff or e.snap is None or getattr(e, "stale", ""):
        return False
    # 계좌 전체의 시작 대조가 끝났다는 근거가 있어야 한다: 시작 대조 전·시작 대조 중 멈춘 기록·옛 원장 검토 미해결이면
    # 빈 조회만으로 끝내지 않는다(옛 빈 조회는 코인별 불일치를 만들지 않으므로 위 검사로는 못 막음)
    if e.store.state()["verified_at"] is None or e.store.meta("boot_crash") or e.store.meta("legacy_review"):
        return False
    if any(v for v in e.verified().values()) or any(abs(q) > 0 for q in e.snap.values()):
        return False
    if getattr(e.b, "fills_since", None) is not None and not e.fills_ok:
        return False                 # 체결 기록을 못 읽으면 늦게 들어온 체결을 놓칠 수 있음
    if getattr(e.b, "snapshot_time", None) is not None and e.snap_time is None:
        return False                 # 거래소 조회 시각이 없는 0은 완료 근거가 아님(로컬 시각으로 채우지 않음)
    # 전부 정리 요청 뒤에 찍힌 조회여야 한다(지연된 옛 조회의 0으로 끝내지 않음)
    seen = e.snap_time if e.snap_time is not None else int(e.t.timestamp() * 1000)
    for x in e.store.exits():
        try:
            asked = int(datetime.fromisoformat(x["created_at"]).timestamp() * 1000)
        except (TypeError, ValueError):
            return False
        if seen < asked:
            return False
    return True


def reconcile(st: dict, b, mids: dict | None = None, t: datetime | None = None, force: bool = False) -> list[str]:
    """매 분(정지·멈춤 중에도): 주문 원장 대조 → 다시 맞추기 장부 반영 → 정리 요청 처리. 반환: 주문 낸 코인.
    - 주문 결과를 모르는 코인은 같은 주문을 다시 내지 않는다(주문 번호로 조회만). 전부 정리 중이면 가능한 최대 수량을
      줄이기 전용으로 한 번만 낸다(실제 양까지만 체결, 반대 포지션 없음).
    - 전략 하나 정리: 새 축소량 = min(정리 몫 E, 실제 Q − 다른 전략 몫 K) (진행 중인 축소가 있으면 0). 늘리는 주문은 없다.
    - 끝났다고 보는 것은 원장 대조가 끝나고(미확정 없음) 마지막 확인 수량이 0(또는 남은 전략 몫)일 때뿐이다. 작은 잔여도 계속 추적."""
    t = t or now()
    try:
        e = _engine(st, b, t)
    except LedgerError as err:
        st["ledger_block"] = f"주문 원장 이상: {err}"
        if st.get("ledger_err") != str(err):
            st["ledger_err"] = str(err)
            note(st, f"[확인 필요] 주문 원장을 믿을 수 없음 — 주문을 내지 않음: {err}")
        return []
    st.pop("ledger_err", None)
    if not e.refresh():
        st["ledger_block"] = "포지션 조회 실패"
        sent = []
        if st.get("flatten"):
            # 포지션 조회가 안 돼도 전부 정리는 멈추지 않는다: 마지막 확인 수량을 줄이기 전용으로 세대마다 한 번(반대 포지션 불가)
            ep = e.store.state()["epoch"]
            for c, n in e.verified().items():
                if n and not e.live_orders(c) and e.send(c, -n * e.lot(c), True, f"flat:{ep}:{c}:blind:{n}", "flatten",
                                                         reason=st["flatten"]):
                    sent.append(c)
        e.store.close()
        return sent
    boot = e.store.state()["verified_at"] is None
    if boot and not st.get("flatten"):
        # 시작 대조 전: 확인 안 된 수량으로 정산·장부 축소·정리 몫 삭제를 하지 않는다(옛 미결·장부를 그대로 보존).
        # 위험 축소가 필요하면 전부 정리(closeall)가 확인된 거래소 수량으로 줄이기 전용 주문을 낸다.
        st["ledger_block"] = _block_reason(e)
        e.store.close()
        return []
    if not boot:
        settle_now(st, b, t, e)
    sent = _exits(st, e, mids, t, force)
    if sent:                                   # 보낸 결과를 바로 다시 대조(거래소가 이미 반영했으면 이번 분에 끝난다)
        e.store.close()
        e = _engine(st, b, t)
        if e.refresh():
            if e.store.state()["verified_at"] is not None:
                settle_now(st, b, t, e)
            _exits(st, e, mids, t, force, send=False)
    if st.get("flatten") and _flat_done(st, e):
        for bk in st.get("book", {}).values():
            bk["exit"] = {}
        st.pop("flatten", None)
        st.pop("orphan", None)
        st["pending"] = {}
        with e.store.tx() as db:
            e.store.set_state(db, flatten=None)
            db.execute("UPDATE exits SET phase='DONE', done_at=? WHERE account=? AND scope='account' AND phase!='DONE'",
                       (t.isoformat(timespec="seconds"), e.store.account))
            e.store.event(db, None, "flatten_done", t.isoformat(timespec="seconds"), cause="원장 대조 끝, 모든 포지션 0")
        note(st, "전부 정리 확인(거래소 포지션 0, 미확정 주문 없음)")
    st["ledger_block"] = _block_reason(e)
    for k in [k for k, bk in st.get("book", {}).items() if bk.get("drop") and not bk.get("exit") and not bk.get("hold")]:
        close_period(st, k, st["book"][k], "전략에서 뺌(정리 확인)")
        st["book"].pop(k)
    e.store.close()
    if sent:
        b.save()
    return sent


def _exits(st: dict, e, mids: dict | None, t: datetime, force: bool, send: bool = True) -> list[str]:
    flat = st.get("flatten")
    ver = e.verified()
    snap = e.snap or {}
    want = {} if flat else intent(st)
    ex = exits(st)
    pend = st.setdefault("pending", {})
    epoch = e.store.state()["epoch"]
    coins = set(ex) | set(pend)
    if flat:
        coins |= set(ver) | {c for c, q in snap.items() if q} | set(e.unresolved) | set(e.diff) \
            | {o["coin"] for o in e.live_orders()}
    sent = []
    for c in sorted(coins):
        lot = e.lot(c)
        live_c = e.live_orders(c)
        if c in e.unresolved or c in e.diff:
            if c in e.unresolved:
                lo, hi = e.unresolved[c]
            else:
                lo = hi = e.diff[c][0]
            if flat and send and not any(o["reduce_only"] for o in live_c if o["phase"] != "FINAL_PENDING") and lo * hi >= 0:
                n = hi if hi > 0 else lo                      # 방향이 확실할 때만: 가능한 최대 수량을 줄이기 전용으로 한 번
                if n and e.send(c, -n * lot, True, f"flat:{epoch}:{c}:max:{n}", "flatten", reason=flat):
                    sent.append(c)
            elif flat and lo * hi < 0:
                e.alert(f"coin:{c}:dir", f"{c} 가능한 수량이 롱·숏 양쪽에 걸침({lo * lot:g}~{hi * lot:g}) — 추정 주문 금지, 직접 확인 필요")
            pend.setdefault(c, {"since": t.isoformat(timespec="seconds"), "tries": 0})
            continue
        if c in e.waiting or live_c:
            pend.setdefault(c, {"since": t.isoformat(timespec="seconds"), "tries": 0})
            continue
        v = ver.get(c, 0)
        i = round(want.get(c, 0.0) / lot)
        sides = {math.copysign(1, h["qty"]) for bk in st.get("book", {}).values()
                 for part in ("hold", "exit") for cc, h in (bk.get(part) or {}).items() if cc == c and h["qty"]}
        if flat:
            n = v
        elif len(sides) > 1:
            # 서로 반대 방향 전략이 상계된 코인: 어느 쪽 몫인지 분명하지 않아 자동 정리하지 않는다(다른 전략 몫 보호)
            e.alert(f"coin:{c}:net", f"{c} 서로 반대 방향 전략이 상계돼 있어 전략 정리량을 정할 수 없음 — 자동 정리하지 않음, 대조 필요")
            pend.setdefault(c, {"since": t.isoformat(timespec="seconds"), "tries": 0})
            continue
        else:
            E = round(ex.get(c, 0.0) / lot)
            K = i if i * v > 0 else 0
            room = abs(v) - abs(K)
            n = 0
            if v and E and E * v > 0 and room > 0:
                n = int(math.copysign(min(abs(E), room), v))
                if abs(E) > room:
                    _scale_exit(st, c, room / abs(E))        # 실제로 남은 것보다 큰 정리 몫은 실제에 맞춰 줄인다
            if i and (v * i <= 0 or abs(v) < abs(i)):
                f = max(0.0, v / i) if v * i > 0 else 0.0     # 남은 전략 몫이 실제보다 크면 장부를 실제에 맞춰 줄인다
                for bk in st.get("book", {}).values():
                    h = (bk.get("hold") or {}).get(c)
                    if h:
                        h["qty"] *= f
                        if abs(h["qty"]) < 1e-12:
                            bk["hold"].pop(c)
        if not n:
            if c in ex or c in pend:
                note(st, f"{c} 정리 확인(마지막 확인 수량 {v * lot:g}, 원하는 양 {i * lot:g})")
            _drop_exit(st, c)
            pend.pop(c, None)
            continue
        p = pend.setdefault(c, {"since": t.isoformat(timespec="seconds"), "tries": 0})
        p.update({"qty": n * lot, "usd": round(abs(n * lot * mids[c]), 2) if mids and mids.get(c) else None})
        if not send or (not force and p.get("next") and t < datetime.fromisoformat(p["next"])):
            continue
        p["tries"] = 0 if force else p["tries"]
        p["tries"] += 1
        p["next"] = _retry_at(t, p["tries"])
        r = e.send(c, -n * lot, True, f"exit:{epoch}:{c}:{v}:{p['tries']}:{t.isoformat(timespec='minutes')}",
                   "flatten" if flat else "exit", reason=flat or "전략 정리")
        if r is None:
            continue
        sent.append(c)
        if r["err"] is not None or r["got"] is None:
            p["err"] = str(r["err"])[:200]
            if p["tries"] <= MAX_TRIES or p["tries"] % 6 == 0:
                note(st, f"{c} 정리 주문 {p['tries']}번째 — 결과 {r['state']}: {r['err']}"
                         + (" (결과를 모름: 같은 주문을 다시 내지 않고 주문 번호로 확인)" if r["state"] == "UNKNOWN" else ""))
        else:
            p.pop("err", None)
            if abs(r["got"]) < abs(n * lot) - lot / 2:
                note(st, f"{c} 정리 일부 체결 {abs(r['got']):g}/{abs(n * lot):g} — 남은 양 계속 추적")
    return sent


def kill_check(st: dict, b, eq: float) -> bool:
    """처음 잔고의 2/3 아래면 전부 정리(줄이기 전용, 0 확인까지 추적)하고 영구 정지. 이미 정지면 True."""
    if st.get("killed"):
        return True
    if not st.get("start_equity") and eq < MIN_ORDER:
        # 아직 입금 전(잔고 0): 시작 잔고를 0으로 잡으면 하한도 0이 되어 바로 '정지'된다 → 돈이 들어올 때까지 기다리기만
        if not st.get("waiting_fund"):
            st["waiting_fund"] = True
            note(st, f"계좌 잔고가 {eq:.2f}달러라 입금을 기다림(들어오면 그 잔고를 시작 잔고로 잡음)")
        return True
    st.pop("waiting_fund", None)
    st.setdefault("start_equity", round(eq, 2))
    floor = st["start_equity"] * STOP_FRAC
    st["floor"] = round(floor, 2)
    if eq > floor:
        return False
    st["killed"] = now().isoformat(timespec="seconds")
    start_flatten(st, f"잔고 하한 도달({eq:.0f}$ ≤ {floor:.0f}$)")
    reconcile(st, b, force=True)
    return True


def close_all(st: dict, b, why: str, cmd_id: str | None = None):
    """수동 전부 정리: 모든 포지션을 줄이기 전용으로 닫기 시작. 0이 확인될 때까지 매 분 추적한다.
    반환: 주문 낸 코인 목록. 같은 명령 번호가 이미 끝났으면 그때 결과(글)."""
    seen = start_flatten(st, why, cmd_id)
    if seen is not None:
        return seen
    return reconcile(st, b, force=True)


def allocate(st: dict, eq: float) -> dict[str, float]:
    """전략별 운용 금액(달러). 정한 금액 먼저, 남은 돈은 '자동' 전략끼리 똑같이. 합은 잔고와 PC 상한을 넘지 않는다."""
    cap = max_total()
    budget = max(min(eq, cap) if cap else eq, 0.0)
    fixed = {k: float(c["usd"]) for k, c in st["cfg"].items() if c.get("usd") is not None}
    auto = [k for k, c in st["cfg"].items() if c.get("usd") is None]
    tot = sum(fixed.values())
    if tot > budget and tot > 0:
        fixed = {k: v * budget / tot for k, v in fixed.items()}
        tot = budget
    share = (budget - tot) / len(auto) if auto else 0.0
    return {**fixed, **{k: share for k in auto}}


def mark(st: dict, mids: dict) -> None:
    """전략 가치를 지금 시세로(들고 있는 몫 + 정리 중인 몫의 가격 손익. 수수료·펀딩·실제 체결가는 넣지 않음)."""
    for bk in st.get("book", {}).values():
        for part in ("hold", "exit"):
            for c, h in (bk.get(part) or {}).items():
                m = mids.get(c)
                if m:
                    bk["val"] += h["qty"] * (m - h["px"])
                    h["px"] = m
        bk["peak"] = max(bk.get("peak", bk["val"]), bk["val"])


def guard(st: dict, b, mids: dict) -> list[str]:
    """1분마다: 전략 손절선, (켠 경우) 코인 손절·익절. 반환: 한 일. 정리는 '정리 중'으로 옮긴 뒤 reconcile이 확인까지 맡는다."""
    done = []
    for k, bk in st.get("book", {}).items():
        cfg = st["cfg"].get(k)
        if cfg is None or bk.get("off"):
            continue
        name = multi.info(k)["name"]
        stop_val = bk["start"] * (1 - float(cfg.get("stop_pct") or STOP_DEFAULT))
        if bk["start"] > 0 and bk["val"] <= stop_val:
            bk["off"] = f"전략 손절선 도달({bk['val']:.0f}$ ≤ {stop_val:.0f}$)"
            to_exit(st, bk, list(bk["hold"]), bk["off"])
            done.append(f"{name}: {bk['off']} — 이 전략만 정리하고 멈춤(설정을 다시 저장하면 새 금액으로 다시 시작)")
            continue
        sl, tp = cfg.get("coin_sl"), cfg.get("coin_tp")
        if not sl and not tp:
            continue
        for c, h in list(bk["hold"].items()):
            m = mids.get(c)
            if not m or not h.get("entry") or not h["qty"]:
                continue
            r = math.copysign(1, h["qty"]) * (m / h["entry"] - 1)
            why = "코인 손절" if sl and r <= -sl else "코인 익절" if tp and r >= tp else ""
            if why:
                to_exit(st, bk, [c], why)
                bk.setdefault("cut", {})[c] = why
                done.append(f"{name}: {c} {why}({r * 100:+.1f}%) — 그 몫만 정리, 다음 다시 맞추기까지 쉼")
    if done:
        for t in done:
            note(st, t)
        reconcile(st, b, mids)
    return done


def _settle(st: dict, after: dict[str, float]) -> None:
    """다시 맞추기 주문 뒤 실제 포지션으로 전략 장부를 맞춘다.
    목표까지 든 양은 전략별 목표 비율로 나눠 hold에, 목표를 넘어 남은 양(정리 거절·부분 체결)은 예전에 들고 있던 전략의
    '정리 중' 몫으로(없으면 계좌 몫) 남겨 reconcile이 계속 줄인다."""
    s = st.pop("settle")
    st.pop("settle_warned", None)
    wq, mids, touched, dec = s["wq"], s["mids"], set(s["touched"]), s.get("dec", {})
    skip = set(s.get("skip", []))               # 작은 잔여 정리 중이라 이번에 건드리지 않은 코인: 장부 그대로
    tq: dict[str, float] = {}
    for tgt in wq.values():
        for c, q in tgt.items():
            tq[c] = tq.get(c, 0.0) + q
    for bk in st["book"].values():                # 확인 전에 '정리 중'으로 옮긴 몫은 예전 보유로 되돌려 실제 수량으로 다시 나눈다
        for c, e in list((bk.get("exit") or {}).items()):
            late = e.pop("late", 0.0)
            if not late:
                continue
            h = bk["hold"].get(c)
            if h:
                h["qty"] += late
            else:
                bk["hold"][c] = {"qty": late, "px": e["px"], "entry": e["entry"]}
            e["qty"] -= late
            if abs(e["qty"]) < 1e-12:
                bk["exit"].pop(c)
    old = {k: dict(bk.get("hold") or {}) for k, bk in st["book"].items()}
    ratio, excess = {}, {}
    for c in (set(tq) | set(after) | {c for h in old.values() for c in h}) - skip:
        a, q = after.get(c, 0.0), tq.get(c, 0.0)
        r = a / q if q and a * q > 0 else 0.0
        if c in touched:
            r = min(r, 1.0)                     # 주문을 낸 코인: 목표를 넘은 양은 남은 잔여(정리 실패·부분 체결)
        ratio[c] = r
        x = a - q * r
        if abs(x) >= 10 ** -dec.get(c, 6) and (c in touched or not q):
            excess[c] = x
    for k, bk in st["book"].items():
        new = {}
        aim = got = 0.0
        for c, q in (wq.get(k) or {}).items():
            m = mids.get(c)
            if not m:
                continue
            aim += abs(q * m)
            qq = q * ratio.get(c, 0.0)
            got += abs(qq * m)
            if not qq:
                continue
            h = old[k].get(c)
            if h and h["qty"] and math.copysign(1, h["qty"]) == math.copysign(1, qq):
                entry = h["entry"] if abs(qq) <= abs(h["qty"]) else \
                    (h["entry"] * abs(h["qty"]) + m * (abs(qq) - abs(h["qty"]))) / abs(qq)
            else:
                entry = m
            new[c] = {"qty": qq, "px": m, "entry": entry}
        for c in skip & set(old[k]):
            new[c] = old[k][c]
        bk["hold"] = new
        if k in wq and not s.get("part"):
            bk["reach"] = round(min(got / aim, 1.0), 3) if aim else None   # 목표 중 실제로 든 비율(작은 계좌면 낮다)
            bk["aim"] = round(aim, 2)
    for c, x in excess.items():
        owners = {k: h[c]["qty"] for k, h in old.items() if c in h and h[c]["qty"] * x > 0}
        tot = sum(owners.values())
        left = x
        for k, q in owners.items():
            part = x * q / tot if abs(tot) >= abs(x) else q
            bk = st["book"][k]
            e = bk.setdefault("exit", {})
            h = old[k][c]
            if c in e:
                e[c]["qty"] += part
            else:
                e[c] = {"qty": part, "px": mids.get(c, h["px"]), "entry": h["entry"], "why": "정리 주문 미체결분",
                        "since": now().isoformat(timespec="seconds")}
            left -= part
        if abs(left) >= 10 ** -dec.get(c, 6):
            orphan = st.setdefault("orphan", {})
            orphan[c] = orphan.get(c, 0.0) + left
        note(st, f"{c} 목표보다 {abs(x):g} 더 남음(주문 거절·부분 체결) — 정리 중으로 추적")
    # 확인을 기다리는 동안 확정된 정리 의도가 우선(옛 목표로 hold를 되살리지 않는다)
    for k, bk in st["book"].items():
        if st.get("flatten") or bk.get("off"):
            to_exit(st, bk, list(bk["hold"]), st.get("flatten") or bk["off"])
        else:
            for c, why in (bk.get("cut") or {}).items():
                to_exit(st, bk, [c], why)
    for k in [k for k in st["book"] if k not in st["cfg"]]:
        bk = st["book"][k]
        if bk.get("exit"):
            bk["drop"] = True                    # 고른 목록에서 빠진 전략: 정리가 확인될 때까지 장부를 남긴다
        else:
            close_period(st, k, bk, "전략에서 뺌")
            st["book"].pop(k)


def needs_display(st: dict) -> bool:
    """고른 전략의 화면용 정보(코인별 매수 근거, 전략5의 오늘 상태)가 장부에 없고, 지난 1시간 안에 시도하지 않았으면 참."""
    cur = st.get("strats") or {}
    need = [k for k in st.get("cfg", {}) if "why" not in (cur.get(k) or {}) or (k in ("d15", *dip.KEYS) and not (cur.get(k) or {}).get("state"))]
    if not need:
        return False
    tried = st.get("disp_try")
    return not tried or now() - datetime.fromisoformat(tried) >= timedelta(hours=1)


def set_display(st: dict, plans: dict) -> None:
    """화면용 전략 정보(이름·성적·몫·오늘 상태)만 바꾼다. 목표 비중·기준일·주문은 그대로."""
    cur = st.setdefault("strats", {})
    for k, v in (plans.get("strats") or {}).items():
        cur[k] = {**(cur.get(k) or {}), "name": v.get("name"), "stats": v.get("stats", {}), "mix": v.get("mix", {}),
                  "gross": v.get("gross"), "state": v.get("state"), "why": v.get("why", {})}


def defer(st: dict, why: str) -> None:
    """정리가 확인되기 전에는 위험을 늘리는 주문을 내지 않는다. 오늘을 '했음'으로 적지 않아 확인되면 바로 다시 맞춘다."""
    day = now().strftime("%Y-%m-%d")
    if why and st.get("blocked_day") != day:
        st["blocked_day"] = day
        note(st, f"다시 맞추기를 미룸: {why}")


def cap_scale(st: dict) -> float:
    """PC 상한(PERP_MAX_TOTAL_USD)이 전략 가치 합보다 작으면 그만큼 줄이는 배수."""
    cap = max_total()
    vals = sum(max(bk["val"], 0.0) for k, bk in st["book"].items() if k in st["cfg"] and not bk.get("off"))
    return min(1.0, cap / vals) if cap and vals > cap else 1.0


def rebalance(st: dict, b, ctl: dict, ctx=None, force: bool = False, plans: dict | None = None,
              only: dict | None = None) -> dict | None:
    """하루 한 번: 전략별 목표 금액 계산 → 합쳐서 주문. ctl = 조작판 상태(mode, risk).
    only({key, qty: {코인: 그 전략의 새 목표 수량}, text}): 그 코인들만 맞춘다(전략6의 폭락 되돌림·전략7의 상장 숏, 하루 중 아무 때나).
    다른 전략·다른 코인·'오늘 맞춤' 기록은 건드리지 않고, 주문을 시작하지 못했으면 None을 돌려준다."""
    eq = b.equity()
    if kill_check(st, b, eq):
        return None if only else st
    if only:
        reconcile(st, b)
        if blocked(st):
            return None
        mids = b.mids()
        want = {k: {c: bk["hold"][c]["qty"] * mids[c] for c in only["qty"] if c in bk.get("hold", {}) and mids.get(c)}
                for k, bk in st["book"].items() if k in st["cfg"]}
        want[only["key"]] = {c: q * mids[c] for c, q in only["qty"].items() if mids.get(c)}
        return _trade(st, b, eq, mids, want, 1.0, None, only)
    if ctl.get("mode") == "pause" and not force:
        # 오늘을 '했음'으로 적지 않는다 → 멈춤을 풀면 그날 바로 다시 맞춘다(알림은 하루 한 번만)
        day = now().strftime("%Y-%m-%d")
        if st.get("paused_day") != day:
            st["paused_day"] = day
            note(st, "새 진입 멈춤 중이라 다시 맞추기를 미룸(들고 있는 것은 그대로, 풀면 바로 다시 맞춤)")
        return st
    st.pop("paused_day", None)
    reconcile(st, b)
    why = blocked(st)
    if why:
        defer(st, why)
        return st
    st.pop("blocked_day", None)
    if plans is None:
        if ctx is None:
            from .lab.hl_ctx import HLCtx
            ctx = HLCtx(refresh=True, fund_days=400)
        plans = multi.plans(list(st["cfg"]), ctx)
    risk = float(ctl.get("risk", 1.0))
    mids = b.mids()
    alloc = allocate(st, eq)
    dip.sync(st)
    listing.sync(st)
    want: dict[str, dict[str, float]] = {}            # 전략 → 코인 → 목표 달러
    core: dict[str, dict[str, float]] = {}            # 되돌림 몫을 얹기 전 목표(전략6)
    for k, cfg in st["cfg"].items():
        bk = st["book"].get(k)
        if bk is None:
            a = round(alloc.get(k, 0.0), 2)
            bk = st["book"][k] = {"val": a, "start": a, "peak": a, "hold": {}, "off": None,
                                  "since": now().isoformat(timespec="seconds")}
            prev = next((o for x, o in st["book"].items() if x not in st["cfg"] and x in dip.KEYS and not o.get("off")), None)
            if prev and k in dip.KEYS:                # 전략6 ↔ 7 ↔ 8 바꾸기: 들고 있던 되돌림·상장 숏 몫(진입가·만기)을 이어받는다
                bk["dip"], bk["dip_hour"] = copy.deepcopy(prev.get("dip") or {}), prev.get("dip_hour")
                if k in listing.KEYS and "lst" in prev:
                    bk.update({x: copy.deepcopy(prev[x]) for x in ("lst", "lst_seen", "lst_hour", "lst_btc") if x in prev})
        bk.pop("cut", None)
        if bk.get("off"):
            want[k] = {}
            continue
        for x in (plans["strats"].get(k) or {}).get("chain_bad") or []:
            note(st, f"[온체인] 오늘은 일부 자료 없이 맞춤 — {x}")
        cap = cfg.get("coin_cap")
        tgt = {}
        for c, x in ((plans["strats"].get(k) or {}).get("weights") or {}).items():
            usd = x * max(bk["val"], 0.0) * risk
            if cap is not None:
                usd = max(-cap, min(cap, usd))
            if usd:
                tgt[c] = usd
        want[k] = tgt
    scale = cap_scale(st)                             # PC 상한(전략 가치 합)
    for k in dip.KEYS:                                # 전략6: 들고 있는 되돌림 몫을 전략5 목표에 더해 한 목표로
        bk = st["book"].get(k)
        if k not in want or bk.get("off"):
            continue
        core[k], tgt, cap = dict(want[k]), want[k], st["cfg"][k].get("coin_cap")
        add = listing.parts(bk)
        for c, s in dip.slots(bk).items():
            add[c] = add.get(c, 0.0) + s["qty"]
        for c, q in add.items():
            if mids.get(c):
                usd = tgt.get(c, 0.0) + q * mids[c] / scale
                tgt[c] = usd if cap is None else max(-cap, min(cap, usd))
    return _trade(st, b, eq, mids, want, scale, plans, None, core)


def _trade(st: dict, b, eq: float, mids: dict, want: dict, scale: float, plans: dict | None, only: dict | None,
           core: dict | None = None) -> dict | None:
    """전략별 목표 금액(want)을 합쳐 주문하고 장부에 반영(사용자 한도: 전체 포지션 ≤ 잔고 × 10)."""
    total: dict[str, float] = {}
    for tgt in want.values():
        for c, usd in tgt.items():
            total[c] = total.get(c, 0.0) + usd * scale
    gross = sum(abs(v) for v in total.values())
    if eq > 0 and gross > HARD_LEV * eq:
        f = HARD_LEV * eq / gross
        total = {c: v * f for c, v in total.items()}
        scale *= f
        for k in core or {}:
            for x in dip.slots(st["book"][k]).values():
                x["qty"] *= f
            listing.scale(st["book"][k], f)
    weights = {c: v / eq for c, v in total.items() if eq > 0 and abs(v) > 1e-9}
    try:
        e = _engine(st, b)
    except LedgerError as err:
        if only:
            return None
        defer(st, f"주문 원장 이상: {err}")
        return st
    if not e.refresh() or e.clear():
        why = e.clear() if e.snap is not None else "포지션 조회 실패"
        e.store.close()
        if only:
            return None
        defer(st, why)
        return st
    held = e.positions()
    dec = dict(e.dec)
    pend: dict = {}
    skip: set = set()
    pick = set(only["qty"]) if only else None         # 일부 코인만 맞출 때: 나머지는 주문도 장부도 그대로
    if only:
        skip = {c for bk in st["book"].values() for c in bk.get("hold") or {}} | set(held)
        skip -= pick
    band = 0.0 if only and only.get("exact") else BAND          # 상장 숏·BTC 짝은 10% 문턱 없이 맞춘다
    todo = [x for x in orders(weights, eq, held, mids, b.tradable(), dec, band) if pick is None or x[0] in pick]
    wq = {k: {c: usd * scale / mids[c] for c, usd in tgt.items() if mids.get(c)} for k, tgt in want.items()}
    for k, x in (core or {}).items():
        st["book"][k]["core"] = {c: usd * scale / mids[c] for c, usd in x.items() if mids.get(c)}
    with e.store.tx() as db:
        rev = e.store.state()["plan_rev"] + 1
        e.store.set_state(db, plan_rev=rev)
    st["settle"] = {"wq": wq, "mids": {c: mids[c] for c in set(total) | set(held) if c in mids},
                    "touched": [c for c, _, _ in todo], "skip": sorted(skip), "part": bool(only), "dec": {c: dec.get(c, 6) for c in set(total) | set(held)},
                    "rev": rev, "at": now().isoformat(timespec="seconds")}
    if st.get("_file"):
        save_state(st, Path(st["_file"]))      # 보내기 전에 계획을 먼저 저장(중간에 멈춰도 장부 반영이 이어지게)
    fails, part, nsent = [], [], []

    def lot(c):
        return 10 ** -dec.get(c, 6)

    def send(eng, c, dq, red, base=None):
        r = eng.send(c, dq, red, f"r{rev}:{c}:{'red' if red else 'inc'}", "rebal", leg="red" if red else "inc",
                     plan_rev=None if red else rev, base=base)
        if r is None:
            return None
        nsent.append(c)
        if r["got"] is None:
            fails.append(f"{c}: {r['err']}")
        elif abs(abs(dq) - abs(r["got"])) >= lot(c) / 2:
            part.append(f"{c} {abs(r['got']):g}/{abs(dq):g}")
        return r
    # 1단계: 줄이는 몫만(방향 반전은 0까지), 줄이기 전용
    red = []
    for c, dq, _ in todo:
        have = held.get(c, 0.0)
        if have and dq * have < 0:
            red.append((c, -have if abs(dq) > abs(have) else dq))
    for c, dq in red:
        send(e, c, dq, True)
    e.store.close()
    e = _engine(st, b)
    ok = e.refresh()
    # 2단계: 줄이기가 모두 장부 반영되고 계좌에 미확정·불일치가 없을 때만 새로·더 들어가는 주문. 주문마다 직전에 다시 확인하고,
    # 결과를 모르는 주문이 하나라도 생기면 같은 묶음의 나머지도 멈춘다.
    held_back = bool(fails or part) or not ok or bool(e.clear())
    inc = []
    if not held_back:
        held2 = e.positions()
        base = {c: v[0] for c, v in e.store.state()["verified"].items()}   # 계획 때 확정 수량(보내기 직전 다시 비교)
        for c, dq, _ in orders(weights, eq, held2, mids, b.tradable(), dec, band):
            if pick is not None and c not in pick:
                continue
            have = held2.get(c, 0.0)
            if not (have and dq * have < 0):
                inc.append((c, dq))
        st["settle"]["touched"] = sorted(set(st["settle"]["touched"]) | {c for c, _ in inc})
        for c, dq in inc:
            if e.store.orders(("DISPATCHING", "UNKNOWN", "REVIEW")) or e.unresolved or e.diff or st.get("killed") \
                    or st.get("flatten"):
                fails.append(f"{c}: 앞 주문 결과를 몰라 이번 묶음의 남은 진입을 멈춤")
                break
            r = send(e, c, dq, False, base=base.get(c, 0))
            if r is None:
                continue                                   # 보낼 것이 없음(수량 0·이미 보낸 의도)
            if r["state"] != "FINAL_PENDING":
                why = "보내기 직전 확인에서 취소(계획·정지·수량 변경)" if r["state"] == "CANCELLED_LOCAL" else "결과를 몰라"
                fails.append(f"{c}: {why} — 남은 진입 멈춤")
                break
        e.store.close()
        e = _engine(st, b)
        e.refresh()
    b.save()
    sent_n = len(nsent) + len([f for f in fails if "멈춤" in f])
    settled = settle_now(st, b, e=e) if e.snap is not None else False
    st["ledger_block"] = _block_reason(e)
    e.store.close()
    if only:
        st.setdefault("targets", {}).update({c: round(weights.get(c, 0.0), 5) for c in pick})
        note(st, only["text"] + (f" · 실패 {'; '.join(fails)[:200]}" if fails else "")
             + (f" · 일부 체결 {', '.join(part)[:200]}" if part else ""))
        return st
    t = now()
    day = t.strftime("%Y-%m-%d")
    rt = st.get("rebal_try") or {}
    rt = rt if rt.get("day") == day else {"day": day, "n": 0}
    st.update({"asof": plans.get("asof"), "btc_up": plans.get("btc_up"),
               "targets": {c: round(v, 5) for c, v in weights.items()},
               "strats": {k: {"name": v.get("name"), "stats": v.get("stats", {}), "mix": v.get("mix", {}),
                              "gross": v.get("gross"), "state": v.get("state"), "why": v.get("why", {})}
                       for k, v in plans["strats"].items()}})
    retry = ""
    if not settled or fails or part:
        rt["n"] += 1
        if rt["n"] < REBAL_TRIES:
            st["rebal_next"] = (t + timedelta(minutes=10)).isoformat(timespec="seconds")
            retry = f" — 10분 뒤 다시 맞춤({rt['n']}/{REBAL_TRIES})"
        else:
            st["last_day"] = day
            st.pop("rebal_next", None)
            retry = f" — 오늘 {REBAL_TRIES}번 모두 다 맞추지 못함, 직접 확인 필요(남은 정리는 계속 추적)"
    else:
        st["last_day"] = day
        st.pop("rebal_next", None)
    st["rebal_try"] = rt
    note(st, f"다시 맞춤({'실거래' if b.live else '연습'}): 주문 {sent_n - len(fails)}건"
             + (f", 실패 {len(fails)}건 — {'; '.join(fails)[:300]}" if fails else "")
             + (f", 일부 체결 {len(part)}건({', '.join(part)[:200]})" if part else "")
             + ("" if settled else ", 주문 뒤 포지션 확인 실패(확인될 때까지 새 진입 막음)")
             + (", 정리가 확인되지 않아 새 진입은 보류" if held_back else "")
             + f" · 잔고 {eq:.0f}$ · {'BTC 상승장' if plans.get('btc_up') else 'BTC 하락장'}"
             + (f" · PC 상한·10배 한도로 목표의 {scale * 100:.0f}%만" if scale < 0.999 else "") + retry)
    return st


# ---------------------------------------------------------------- 잔고 기록·화면
def record(st: dict, eq: float, t: datetime | None = None) -> None:
    """잔고 기록: 1시간마다 한 점(2주), 하루 한 점(한국 날짜, 1년 남짓)."""
    t = t or now()
    hourly = st.setdefault("eq_hourly", [])
    stamp = t.replace(minute=0, second=0, microsecond=0).isoformat(timespec="minutes")
    if hourly and hourly[-1][0] == stamp:
        hourly[-1][1] = round(eq, 2)
    else:
        hourly.append([stamp, round(eq, 2)])
    del hourly[:-24 * 14]
    daily = st.setdefault("eq_daily", [])
    day = t.astimezone(KST).strftime("%Y-%m-%d")
    if daily and daily[-1][0] == day:
        daily[-1][1] = round(eq, 2)
    else:
        daily.append([day, round(eq, 2)])
    del daily[:-400]


def pnl_sum(fills: list[dict], funding: list[dict], unreal: float) -> dict:
    """거래소 기록으로 누적 수익금. 펀딩은 받으면 +, 내면 −(거래소 delta.usdc 그대로)."""
    realized = sum(float(f.get("closedPnl", 0) or 0) for f in fills)
    fees = sum(float(f.get("fee", 0) or 0) for f in fills)
    fnd = sum(float((x.get("delta") or {}).get("usdc", 0) or 0) for x in funding)
    out = {"realized": realized, "fees": fees, "funding": fnd, "unreal": float(unreal)}
    out["total"] = realized - fees + fnd + unreal
    return {k: round(v, 2) for k, v in out.items()}


def returns(st: dict, eq: float) -> dict:
    """오늘(어제 마감 대비)·7일·30일·시작 이후 수익률. 입출금이 있으면 그 날 수익률에 섞인다."""
    daily = st.get("eq_daily", [])
    out = {}
    if len(daily) >= 2 and daily[-2][1]:
        out["d1"] = eq / daily[-2][1] - 1
    for n, k in ((7, "d7"), (30, "d30")):
        if len(daily) > n and daily[-1 - n][1]:
            out[k] = eq / daily[-1 - n][1] - 1
    if st.get("start_equity"):
        out["all"] = eq / st["start_equity"] - 1
    return {k: round(v, 4) for k, v in out.items()}


def strat_rows(st: dict, mids: dict) -> list[dict]:
    """전략별: 설정·전략 가치·손절선·코인별 몫(진입가·손절가·익절가)."""
    rows = []
    for k, cfg in st["cfg"].items():
        bk = st["book"].get(k) or {}
        inf = multi.info(k)
        start, val = bk.get("start"), bk.get("val")
        stop_pct = float(cfg.get("stop_pct") or STOP_DEFAULT)
        sl, tp = cfg.get("coin_sl"), cfg.get("coin_tp")
        holds = []
        for c, h in sorted((bk.get("hold") or {}).items(), key=lambda x: -abs(x[1]["qty"] * x[1]["px"])):
            m = mids.get(c, h["px"])
            side = 1 if h["qty"] > 0 else -1
            holds.append({"coin": c, "side": "롱" if side > 0 else "숏", "qty": round(h["qty"], 6),
                          "usd": round(h["qty"] * m, 2), "entry": h["entry"], "price": m,
                          "pnl": round(h["qty"] * (m - h["entry"]), 2),
                          "sl": h["entry"] * (1 - side * sl) if sl else None,
                          "tp": h["entry"] * (1 + side * tp) if tp else None})
        why = dict(((st.get("strats") or {}).get(k) or {}).get("why") or {})
        for c in bk.get("dip") or {}:
            why[c] = [*[x for x in why.get(c, []) if x[1] > 0], ["dip", 1, 1.0]]
        for c in bk.get("lst") or {}:
            why[c] = [*[x for x in why.get(c, []) if x[1] < 0], ["lst", -1, 1.0]]
        rows.append({"key": k, "dip": dip.rows(bk, mids) if k in dip.KEYS else None, "lst": listing.rows(bk, mids) if k in listing.KEYS else None, "name": inf["name"], "desc": inf["desc"], "lab": inf.get("lab", False),
                     "cfg": cfg, "auto": cfg.get("usd") is None, "start": start,
                     "val": None if val is None else round(val, 2),
                     "pnl": None if val is None or start is None else round(val - start, 2),
                     "pnl_pct": round(val / start - 1, 4) if val is not None and start else None,
                     "stop_val": round(start * (1 - stop_pct), 2) if start else None, "off": bk.get("off"),
                     "since": bk.get("since"), "holds": holds, "cut": bk.get("cut", {}),
                     "stats": ((st.get("strats") or {}).get(k) or {}).get("stats", {}),
                     "mix": ((st.get("strats") or {}).get(k) or {}).get("mix", {}),
                     "state": ((st.get("strats") or {}).get(k) or {}).get("state"),
                     "why": why,
                     "parts": {p: multi.PART_SHORT.get(p) or multi.info(p)["name"].replace("실험실 · ", "")
                               for v in why.values() for p, *_ in v},
                     "explain": multi.explain(k), "reach": bk.get("reach"), "aim": bk.get("aim"),
                     "exits": [{"coin": c, "qty": round(e["qty"], 6), "why": e.get("why"), "since": e.get("since")}
                               for c, e in (bk.get("exit") or {}).items()],
                     "unverified": bool(sl or tp)})
    return rows


def status(st: dict, b) -> dict:
    """웹앱 🤖 탭에 보일 요약."""
    ok, mode = live_ready()
    try:
        eq, held, mids = b.equity(), b.positions(), b.mids()
    except Exception as e:  # noqa: BLE001
        return {"mode": mode, "error": str(e)[:200], "selected": list(st.get("cfg", {}))}
    since = live_since_ms()
    try:
        fills = b.fills(50, since=since)
    except Exception as e:  # noqa: BLE001
        fills = []
        log.warning("체결 기록 실패: %s", e)
    try:
        pnl = b.pnl_since(since) if hasattr(b, "pnl_since") else None
    except Exception as e:  # noqa: BLE001
        pnl = None
        log.warning("누적 수익금 계산 실패: %s", e)
    pos = [{"coin": c, "qty": q, "usd": round(q * mids.get(c, 0), 2), "price": mids.get(c),
            "target": round(st.get("targets", {}).get(c, 0) * eq, 2)}
           for c, q in sorted(held.items(), key=lambda x: -abs(x[1] * mids.get(x[0], 0)))]
    cap = max_total()
    return {"mode": mode, "live": ok, "swap": True, "equity": round(eq, 2), "start": st.get("start_equity"), "floor": st.get("floor"),
            "killed": st.get("killed"), "selected": list(st["cfg"]), "last_day": st.get("last_day"),
            "asof": st.get("asof"), "btc_up": st.get("btc_up"), "positions": pos[:40],
            "gross": round(sum(abs(p["usd"]) for p in pos) / eq, 2) if eq else None,
            "returns": returns(st, eq), "eq_daily": st.get("eq_daily", [])[-365:],
            "eq_hourly": st.get("eq_hourly", [])[-24 * 7:],
            "fills": fills, "fees": round(sum(f.get("fee", 0) for f in fills), 2),
            "pnl": pnl, "since": datetime.fromtimestamp(since / 1000, timezone(timedelta(hours=9))).strftime("%Y-%m-%d"),
            "max_total": cap, "budget": round(max(min(eq, cap) if cap else eq, 0.0), 2),
            "alloc": {k: round(v, 2) for k, v in allocate(st, eq).items()},
            "strategies": strat_rows(st, mids),
            "history": (st.get("history") or [])[-HIST_MAX:],
            "choices": [{"key": k, **multi.info(k)} for k in list(multi.STRATS) + list(multi.LAB_OK)],
            "strats": [{"key": k, "name": s.name, "desc": s.desc, "explain": multi.explain(k),
                        "mix": ((st.get("strats") or {}).get(k) or {}).get("mix", {}),
                        "state": ((st.get("strats") or {}).get(k) or {}).get("state"),
                        "stats": ((st.get("strats") or {}).get(k) or {}).get("stats", {})}
                       for k, s in multi.STRATS.items()],
            "pending": [{"coin": c, **{k: p.get(k) for k in ("qty", "usd", "tries", "since", "next", "err")}}
                        for c, p in (st.get("pending") or {}).items()],
            "flatten": st.get("flatten"), "blocked": blocked(st),
            # 장부 대조: 전략 가치(시세 손익만, 수수료·펀딩·실제 체결가 제외) 합 vs 거래소 계좌 가치
            "book_total": round(sum(bk.get("val", 0.0) for bk in st.get("book", {}).values()), 2),
            "min_order": MIN_ORDER, "limits": {"stop_default": STOP_DEFAULT, **{k: list(v) for k, v in LIMITS.items()}, "hard_lev": HARD_LEV},
            "log": st.get("log", [])[-8:][::-1]}


# ---------------------------------------------------------------- 모의 운용(실험실에서 시작)
def _sim_paths(key: str) -> tuple[Path, Path]:
    return SIMS / f"{key}.json", SIMS / f"{key}_paper.json"


def sim_keys() -> list[str]:
    if not SIMS.exists():
        return []
    return sorted(p.stem for p in SIMS.glob("*.json") if not p.stem.endswith("_paper"))


def _sim_state(key: str) -> dict:
    return load_state(_sim_paths(key)[0], account="sim:" + key)


def sim_start(key: str, usd: float = SIM_USD) -> str:
    if not multi.known(key):
        return multi.why_not(key) or "모르는 전략입니다"
    sp, pp = _sim_paths(key)
    for p in (sp, pp):
        p.unlink(missing_ok=True)
    st = _sim_state(key)
    st["log"] = []
    st["cfg"] = {key: default_cfg(usd)}
    st["selected"] = [key]
    st["started"] = now().isoformat(timespec="seconds")
    st["start_equity"] = usd
    note(st, f"모의 운용 시작: 가상 {usd:,.0f}달러")
    save_state(st, sp)
    PaperBroker(pp, mids={}, cash=usd).save()
    return f"{multi.info(key)['name']} 모의 운용을 시작했습니다(가상 {usd:,.0f}달러). 1~2분 안에 첫 목표로 맞춥니다."


def sim_stop(key: str, mids: dict | None = None) -> str:
    sp, pp = _sim_paths(key)
    if not sp.exists():
        return "돌고 있는 모의 운용이 아닙니다"
    st = _sim_state(key)
    if st.get("stopped"):
        return "이미 멈춘 모의 운용입니다"
    if mids:
        b = PaperBroker(pp, mids=mids)
        for c, q in b.positions().items():
            if c in mids:
                b.order(c, -q)
        b.save()
        st["final"] = round(b.equity(), 2)
        record(st, st["final"])
    for bk in st["book"].values():
        bk["hold"] = {}
    st["stopped"] = now().isoformat(timespec="seconds")
    note(st, "모의 운용 멈춤(결과는 남겨 둠)")
    save_state(st, sp)
    return f"{multi.info(key)['name']} 모의 운용을 멈췄습니다. 결과는 실험실 탭에 남아 있습니다."


def sim_remove(key: str) -> str:
    sp, pp = _sim_paths(key)
    if not sp.exists():
        return "그런 모의 운용 기록이 없습니다"
    for p in (sp, pp):
        p.unlink(missing_ok=True)
    return "모의 운용 기록을 지웠습니다."


def sims_due(t: datetime | None = None) -> list[str]:
    out = []
    for k in sim_keys():
        st = _sim_state(k)
        if not st.get("stopped") and due(st, t):
            out.append(k)
    return out


def sims_tick(mids: dict, plans: dict | None = None, sig: dict | None = None, lsig: dict | None = None) -> list[str]:
    """모의 운용들: 시세로 전략 가치 맞추기, 손절선 확인, (plans가 있으면) 그날 다시 맞추기, 잔고 기록."""
    msgs = []
    for k in sim_keys():
        sp, pp = _sim_paths(k)
        st = _sim_state(k)
        if st.get("stopped"):
            continue
        b = PaperBroker(pp, mids=mids)
        mark(st, mids)
        msgs += [f"[모의 {multi.info(k)['name']}] {t}" for t in guard(st, b, mids)]
        if plans is not None and due(st) and k in plans.get("strats", {}):
            rebalance(st, b, {"mode": "run", "risk": 1.0}, plans=plans)
        msgs += [f"[모의 {multi.info(k)['name']}] {t}" for t in dip.step(st, b, {"mode": "run", "risk": 1.0}, mids, sig, now())]
        msgs += [f"[모의 {multi.info(k)['name']}] {t}" for t in listing.step(st, b, {"mode": "run", "risk": 1.0}, mids, lsig, now())]
        record(st, b.equity())
        save_state(st, sp)
    return msgs


def sims_status(mids: dict | None = None) -> list[dict]:
    out = []
    for k in sim_keys():
        sp, pp = _sim_paths(k)
        st = _sim_state(k)
        b = PaperBroker(pp, mids=mids or {})
        if st.get("stopped") or not mids:
            eq = st.get("final") or (st.get("eq_daily") or [[None, st.get("start_equity") or SIM_USD]])[-1][1]
        else:
            eq = b.equity()
        start = st.get("start_equity") or SIM_USD
        rows = strat_rows(st, mids or {})
        out.append({"key": k, "name": multi.info(k)["name"], "started": st.get("started"), "stopped": st.get("stopped"),
                    "equity": round(eq, 2), "start": start, "ret": round(eq / start - 1, 4) if start else None,
                    "returns": returns(st, eq), "eq_daily": st.get("eq_daily", [])[-365:],
                    "eq_hourly": st.get("eq_hourly", [])[-24 * 7:], "holds": rows[0]["holds"] if rows else [],
                    "fills": b.fills(15), "log": st.get("log", [])[-5:][::-1],
                    "stats": rows[0]["stats"] if rows else {}})
    return out
