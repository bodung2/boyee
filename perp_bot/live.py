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

import json
import logging
import math
import time
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from naver_autopost.config import ROOT as _ROOT, _load_dotenv

from . import hl, multi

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
    """고른 전략 목록만 바꾼다(남는 전략의 설정은 그대로, 새 전략은 기본 설정, 빠진 전략은 다음 맞추기에서 정리)."""
    st["cfg"] = {k: st["cfg"].get(k) or default_cfg() for k in keys if multi.known(k)}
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

    def order(self, coin: str, dq: float) -> float:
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
        f.append({"t": int(now().timestamp() * 1000), "coin": coin, "side": "B" if dq > 0 else "A",
                  "px": round(px, 8), "sz": round(abs(dq), 8), "fee": round(fee, 6), "m": self.d["seq"]})
        del f[:-300]
        return dq

    def reduce(self, coin: str, dq: float) -> float:
        """줄이기 전용: 들고 있는 방향의 반대로만, 들고 있는 양까지만. 줄일 포지션이 없으면 거래소처럼 거절."""
        have = self.d["qty"].get(coin, 0.0)
        if not have or have * dq >= 0:
            raise NoPosition(f"{coin} Reduce only order would increase position")
        return self.order(coin, math.copysign(min(abs(dq), abs(have)), dq))

    def fill_mark(self):
        """체결 기록 커서(이 뒤의 체결만 fills_after로 읽는다)."""
        return self.d.get("seq", 0)

    def fills_after(self, mark) -> list[dict]:
        return [{"coin": f["coin"], "sz": f["sz"] if f["side"] == "B" else -f["sz"], "m": f["m"]}
                for f in self.d.get("fills", []) if f.get("m", 0) > mark]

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
        self.info = Info(url, skip_ws=True)
        self.ex = Exchange(wallet, url, account_address=self.address)
        self.live = True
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

    def order(self, coin: str, dq: float) -> float:
        if coin not in self._lev_done:
            self.ex.update_leverage(EXCH_LEVERAGE, coin, is_cross=True)
            self._lev_done.add(coin)
        return _filled(coin, self.ex.market_open(coin, dq > 0, abs(dq), None, 0.01, self._cloid()), dq)

    def _cloid(self):
        """주문마다 고유 번호를 붙여 둔다(응답이 사라져도 order_filled로 그 주문의 최종 체결량을 확인)."""
        import secrets
        from hyperliquid.utils.types import Cloid
        self.last_ref = "0x" + secrets.token_hex(16)
        return Cloid.from_str(self.last_ref)

    def order_filled(self, ref: str) -> float | None:
        """고유 번호로 주문 최종 체결량(부호 포함). 아직 끝나지 않았거나 응답이 이상하면 None, 거래소에 없는 주문이면 0."""
        from hyperliquid.utils.types import Cloid
        r = self.info.query_order_by_cloid(self.address, Cloid.from_str(ref))
        if not isinstance(r, dict):
            return None
        if r.get("status") == "unknownOid":
            return 0.0
        o = (r.get("order") or {})
        if o.get("status") in (None, "open", "triggered"):
            return None
        od = o.get("order") or {}
        try:
            got = float(od["origSz"]) - float(od["sz"])
        except (KeyError, TypeError, ValueError):
            return None
        return got if od.get("side") == "B" else -got

    def reduce(self, coin: str, dq: float) -> float:
        """줄이기 전용(reduce-only IOC). 방향은 봇이 정한다(SDK market_close는 자기 조회로 방향을 정해 지연된 조회에 속을 수 있음).
        줄일 포지션이 없으면 거래소가 거절 → NoPosition."""
        px = self.ex._slippage_price(coin, dq > 0, 0.01)
        r = self.ex.order(coin, dq > 0, abs(dq), px, {"limit": {"tif": "Ioc"}}, reduce_only=True, cloid=self._cloid())
        return _filled(coin, r, dq)

    def fill_mark(self):
        return int(time.time() * 1000)

    def fills_after(self, mark) -> list[dict]:
        """mark(밀리초) 뒤 이 계좌의 모든 체결(내 주문·청산·자동 상계 포함). 실패하면 예외."""
        raw = self.info.user_fills_by_time(self.address, int(mark) + 1)
        if not isinstance(raw, list):
            raise RuntimeError("체결 기록 응답 형식 이상")
        return [{"coin": f["coin"], "sz": float(f["sz"]) * (1 if f["side"] == "B" else -1), "m": int(f["time"])}
                for f in raw if int(f["time"]) > mark]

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


def _filled(coin: str, r, dq: float) -> float:
    """거래소 응답 → 실제 체결 수량(부호 포함). 거절·오류면 예외."""
    r = r or {}
    resp = r.get("response")
    st = resp.get("data", {}).get("statuses", []) if isinstance(resp, dict) else []
    if r.get("status") != "ok" or not st or any("error" in s for s in st):
        msg = f"{coin} 주문 거절: {st or resp}"
        raise NoPosition(msg) if "Reduce only" in msg else Rejected(msg)
    filled = sum(float(s.get("filled", {}).get("totalSz", 0)) for s in st)
    return math.copysign(filled, dq)


def broker():
    ok, _ = live_ready()
    return HLBroker() if ok else PaperBroker()


# ---------------------------------------------------------------- 다시 맞추기
def _trunc(q: float, nd: int) -> float:
    """거래소 소수 자리로 0 쪽으로 자른다(부동소수 오차 1e-9는 봐준다)."""
    return math.copysign(math.floor(abs(q) * 10 ** nd + 1e-9) / 10 ** nd, q)


def orders(weights: dict[str, float], equity: float, held: dict[str, float], mids: dict[str, float],
           tradable: set[str], decimals: dict[str, int]) -> list[tuple[str, float, str]]:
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
        if not d or abs(d * px) < MIN_ORDER or abs(d) < BAND * abs(want):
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
    return moved


def to_orphan(st: dict, bk: dict) -> None:
    """장부를 지우기 전에 정리 중인 몫을 계좌 몫(orphan)으로 넘긴다(잔여 추적이 끊기지 않게)."""
    orphan = st.setdefault("orphan", {})
    for c, e in (bk.get("exit") or {}).items():
        orphan[c] = orphan.get(c, 0.0) + float(e["qty"])
    st["orphan"] = {c: q for c, q in orphan.items() if q}


def start_flatten(st: dict, why: str) -> None:
    """계좌 전체 정리 시작: 모든 전략 몫을 '정리 중'으로, 새 진입 금지. 실제 0 확인 뒤에 끝난다."""
    for bk in st.get("book", {}).values():
        to_exit(st, bk, list(bk.get("hold") or {}), why)
    st["flatten"] = why
    s = st.get("settle")
    if s:
        _settle_cut(st, s)
    note(st, f"{why} — 전부 정리 시작(거래소에서 0이 확인될 때까지 계속 추적)")


def _settle_cut(st: dict, s: dict) -> None:
    """주문 결과 확인 대기(settle)를 끝내고 그 코인별 기록을 정리 추적(pending)으로 넘긴다."""
    t = now().isoformat(timespec="seconds")
    pend = st.setdefault("pending", {})
    for c, r in (s.get("recs") or {}).items():
        if r["lo"] or r["hi"] or r["unk"]:
            pend.setdefault(c, {"since": t, "tries": 0})["rec"] = r
    st.pop("settle", None)
    st.pop("settle_warned", None)


def blocked(st: dict) -> str:
    """새 진입·다시 맞추기를 막아야 하는 이유(없으면 빈 글)."""
    if st.get("settle"):
        return "지난 주문 결과(포지션) 확인 전"
    if st.get("flatten"):
        return "전부 정리 확인 전"
    pend = st.get("pending") or {}
    big = [c for c, p in pend.items() if p.get("usd") is None or p["usd"] >= MIN_ORDER]
    new = [c for c in exits(st) if c not in pend]
    if big or new:
        return "정리 확인 전: " + ", ".join(sorted(set(big + new))[:6])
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


# ---- 주문 결과와 거래소 조회 대조
# 코인마다 기록(rec): base=주문 전 수량, lo~hi=지금 있어야 할 수량 범위, unk=응답 없는 주문이 있음, inc=그 주문이 포지션을 늘리는 쪽,
# mark=주문 전 체결 기록 커서(브로커가 체결 기록을 주면), obs=같은 조회 값이 이어진 기록.
# 원칙: 체결 응답·분명한 거절로 정해진 수량은 조회 한두 번으로 뒤집지 않는다. 같은 값이 5분 넘게·3번 이상 이어질 때만
# 그 값을 따르고 알린다. 응답 없는 매수는 주문 전 값이 계속 보여도 '안 샀다'로 보지 않는다(체결 기록이 있으면 그것으로 확정).
CONFIRM_MIN, CONFIRM_N = 5, 3
WARN_MIN = (30, 120, 720)
FILL_LAG_MIN = 15                # 응답 없는 매수를 '안 채워짐'으로 볼 때: 체결 기록·조회가 모두 그대로인 채 지나야 하는 시간(분)        # 확인 대기 알림을 다시 보내는 경과 시간(분)


def _rec(base: float, mark=None) -> dict:
    return {"base": base, "lo": base, "hi": base, "unk": False, "inc": False, "mark": mark}


def _apply(rec: dict, q: float, got: float | None = None, err: Exception | None = None, reduce: bool = False,
           ref: str | None = None, t: datetime | None = None) -> None:
    """주문 하나의 결과를 기록에 더한다. ops=[고유 번호, 체결량(모르면 None)]."""
    rec.pop("obs", None)
    ops = rec.setdefault("ops", [])
    if err is None:
        rec.pop("viaf", None)                    # 체결 응답이 가장 확실: 체결 기록으로 정한 값보다 우선
        if reduce and abs(got) < 1e-12:
            rec["lo"] = rec["hi"] = 0.0           # 줄이기 전용이 하나도 안 채워짐 = 줄일 포지션이 없음
            rec["unk"] = False
            ops.clear()
        elif reduce and rec["hi"] - rec["lo"] > 1e-12:
            # 수량이 불확실한 채로 줄이기 전용을 냈고 응답이 옴: 0을 넘어 반대로 갈 수 없으니 남은 양은 0 ~ (최대 - 체결)
            sgn = -1.0 if q > 0 else 1.0
            lo, hi = sorted(v if v * sgn > 0 else 0.0 for v in (rec["lo"] + got, rec["hi"] + got))
            rec.update({"lo": lo, "hi": hi, "unk": False})
            ops.clear()
        else:
            rec["lo"] += got
            rec["hi"] += got
            ops.append([None, got])
    elif isinstance(err, NoPosition):
        rec["lo"] = rec["hi"] = 0.0
        rec["unk"] = False
        ops.clear()
    elif isinstance(err, (Rejected, ValueError)):
        pass                                     # 분명한 거절: 그대로
    else:                                        # 응답 없음: 0 ~ 주문량 사이 어딘가
        rec["lo"], rec["hi"] = min(rec["lo"], rec["lo"] + q), max(rec["hi"], rec["hi"] + q)
        rec["unk"] = True
        rec["inc"] = rec["inc"] or not reduce
        rec["at"] = (t or now()).isoformat(timespec="seconds")
        ops.append([ref, None])


def _ref(b):
    """방금 낸 주문의 고유 번호(브로커가 주면)."""
    return getattr(b, "last_ref", None)


def _send(b, fn, c: str, q: float):
    try:
        b.last_ref = None
    except Exception:  # noqa: BLE001
        pass
    return fn(c, q)


def _fills_of(b, coin: str, mark) -> float | None:
    """mark 뒤 체결 합계. 기록 API가 없거나 실패하면 None. 빈 목록은 0(= '체결 없음'의 증거가 아니라 '증거 없음'으로 쓴다)."""
    f = getattr(b, "fills_after", None)
    if f is None or mark is None:
        return None
    try:
        return sum(x["sz"] for x in f(mark) if x["coin"] == coin)
    except Exception:  # noqa: BLE001
        return None


def _status_of(b, rec: dict, t: datetime) -> float | None:
    """응답 없는 주문을 고유 번호로 조회해 모두 끝났으면 base + 체결 합계(1분 지난 뒤부터)."""
    f = getattr(b, "order_filled", None)
    ops = rec.get("ops") or []
    if f is None or not rec.get("at") or t - datetime.fromisoformat(rec["at"]) < timedelta(minutes=1):
        return None
    total = rec["base"]
    for ref, got in ops:
        if got is None:
            if not ref:
                return None
            try:
                got = f(ref)
            except Exception:  # noqa: BLE001
                return None
            if got is None:
                return None
        total += got
    return total


def _steady(rec: dict, a: float, t: datetime, lot: float) -> bool:
    """같은 조회 값이 CONFIRM_MIN분 넘게, CONFIRM_N번 이상 이어졌나(값이 바뀌면 처음부터)."""
    o = rec.get("obs")
    if o and abs(o[0] - a) < lot / 2:
        o[2] += 1
    else:
        o = rec["obs"] = [a, t.isoformat(timespec="seconds"), 1]
    return o[2] >= CONFIRM_N and t - datetime.fromisoformat(o[1]) > timedelta(minutes=CONFIRM_MIN)


def _pin(rec: dict, v: float, **kw) -> None:
    rec.update({"lo": v, "hi": v, "unk": False, **kw})
    rec["ops"] = []
    rec.pop("obs", None)


def judge(st: dict, rec: dict, coin: str, a: float, lot: float, b, t: datetime) -> tuple[float, bool]:
    """(믿을 수량, 조회 값을 믿어도 되나). 못 믿으면 믿을 수량은 기록의 범위 중 포지션이 가장 큰 쪽(정리는 줄이기 전용이라 안전).
    확정 순서: 주문 고유 번호 조회(최종 상태) > 체결 응답 > 체결 기록(0이 아닌 값만) > 같은 조회 값이 5분·3번 이어짐.
    빈 체결 기록은 '안 채워짐'의 증거로 쓰지 않는다(기록이 늦게 올라올 수 있음)."""
    if rec["unk"]:
        v = _status_of(b, rec, t)
        if v is not None:
            _pin(rec, v, viaf=True)              # 주문 최종 상태로 확정: 옛 조회로 뒤집지 않는다
    f = _fills_of(b, coin, rec.get("mark"))
    fv = rec["base"] + f if f is not None and abs(f) >= lot / 2 else None
    if fv is not None and (rec["unk"] or rec.get("viaf")) and rec["lo"] - lot / 2 <= fv <= rec["hi"] + lot / 2:
        _pin(rec, fv, viaf=True)                 # 응답 없는 주문을 체결 기록으로 확정(조회가 옛 값이어도 이 값을 지킨다)
    point = not rec["unk"] and rec["hi"] - rec["lo"] < lot / 2
    if point and abs(a - rec["lo"]) < lot / 2:
        rec.pop("obs", None)
        return a, True
    if fv is not None and abs(a - fv) < lot / 2:
        _pin(rec, a, base=a)                     # 조회와 체결 기록이 같은 값(수동 주문·강제 청산 등도 여기서 반영)
        return a, True
    if rec["unk"] and abs(a - rec["base"]) < lot / 2:
        rec.pop("obs", None)
        if rec["inc"] and f is not None and abs(f) < lot / 2:
            # 응답 없는 매수: 체결 기록(작동 중)도 비어 있고 조회도 주문 전 값 — 두 가지가 주문 뒤 FILL_LAG_MIN분 넘게, 3번 이상 같으면 안 채워짐
            q = rec["quiet"] = (rec.get("quiet") or 0) + 1
            if q >= CONFIRM_N and t - datetime.fromisoformat(rec["at"]) >= timedelta(minutes=FILL_LAG_MIN):
                note(st, f"{coin} 응답 없던 주문: {FILL_LAG_MIN}분 넘게 체결 기록·포지션 조회 모두 변화 없음 — 안 채워진 것으로 봄")
                _pin(rec, rec["base"])
                return a, True
            return max(rec["lo"], rec["hi"], key=abs), False
        rec.pop("quiet", None)
        if not rec["inc"]:                       # 응답 없는 '줄이기' 뒤 주문 전 값 그대로: 안 줄었다고 보고 다시 줄인다(줄이기 전용이라 안전)
            _pin(rec, rec["base"])
            return rec["base"], False
        return max(rec["lo"], rec["hi"], key=abs), False
    rec.pop("quiet", None)
    if _steady(rec, a, t, lot):
        if point and (f is not None or rec.get("viaf")):
            # 체결 응답·체결 기록으로 확정된 수량과 조회가 계속 다름: 조회를 따르지 않고(옛 조회일 수 있음) 알리고 계속 막는다
            if not rec.get("warned"):
                rec["warned"] = True
                note(st, f"{coin} 거래소 조회({a:g})가 확정된 주문 결과({rec['lo']:g})와 {CONFIRM_MIN}분 넘게 다름 — 새 진입을 막고 계속 확인. 직접 확인 필요")
            return rec["lo"], False
        if not (rec["lo"] - lot / 2 <= a <= rec["hi"] + lot / 2):
            note(st, f"{coin} 거래소 조회({a:g})가 주문 결과({rec['lo']:g}~{rec['hi']:g})와 {CONFIRM_MIN}분 넘게 다르게 이어져 그 값을 따름 — 직접 확인 필요")
        _pin(rec, a, base=a)
        return a, True
    return max(rec["lo"], rec["hi"], key=abs), False


def _retry_at(t: datetime, tries: int) -> str:
    mins = SLOW_RETRY_MIN if tries >= MAX_TRIES else 2 ** (tries - 1)
    return (t + timedelta(minutes=mins)).isoformat(timespec="seconds")


def _mark(b):
    f = getattr(b, "fill_mark", None)
    try:
        return f() if f else None
    except Exception:  # noqa: BLE001
        return None


def settle_now(st: dict, b, t: datetime | None = None) -> bool:
    """주문 뒤 포지션 확인이 밀려 있으면 지금 확인해서 장부를 맞춘다(모든 코인이 주문 결과와 맞아야). 성공하면 True."""
    if not st.get("settle"):
        return True
    t = t or now()
    s = st["settle"]
    try:
        snap = b.positions()
    except Exception as e:  # noqa: BLE001
        if not st.get("settle_warned"):
            st["settle_warned"] = True
            note(st, f"주문 뒤 포지션 확인 실패 — 확인될 때까지 새 진입을 막음: {e}")
        return False
    after, bad = {}, []
    for c in set(s.get("recs", {})) | set(snap):
        lot = 10 ** -s.get("dec", {}).get(c, 6)
        rec = s.setdefault("recs", {}).setdefault(c, _rec(0.0))
        v, ok = judge(st, rec, c, snap.get(c, 0.0), lot, b, t)
        after[c] = v
        if not ok:
            bad.append(f"{c} 조회 {snap.get(c, 0.0):g} / 주문 결과 {rec['lo']:g}~{rec['hi']:g}")
    if bad:
        age = t - datetime.fromisoformat(s.get("at") or t.isoformat())
        lvl = 1 + sum(age >= timedelta(minutes=m) for m in WARN_MIN)
        if lvl > int(st.get("settle_warned") or 0):
            st["settle_warned"] = lvl
            when = f"{int(age.total_seconds() // 60)}분째 " if lvl > 1 else ""
            note(st, f"{when}주문 뒤 포지션 조회가 주문 결과와 다름 — 맞을 때까지 장부를 바꾸지 않고 새 진입을 막음: " + "; ".join(bad)[:300]
                 + (" · 거래소 화면에서 직접 확인 필요(풀려면 '전부 정리': 줄이기 전용으로 확인하며 닫음)" if lvl > 1 else ""))
        return False
    _settle(st, {c: v for c, v in after.items() if v})
    return True


def _scan_due(st: dict, t: datetime) -> bool:
    """정지 중(계속)·최근 정리한 코인(1시간)은 10분마다 실제 잔량을 대조한다. 조회 실패면 다음 분에 다시."""
    st["audit"] = {c: u for c, u in (st.get("audit") or {}).items() if t < datetime.fromisoformat(u)}
    if not st.get("killed") and not st["audit"]:
        return False
    last = st.get("kill_scan")
    return not last or t >= datetime.fromisoformat(last) + timedelta(minutes=10)


def reconcile(st: dict, b, mids: dict | None = None, t: datetime | None = None, force: bool = False) -> list[str]:
    """매 분(정지 중에도): 정리 중인 코인을 거래소 포지션과 맞춘다. 반환: 주문 낸 코인.
    - 계좌 전체 정리(잔고 하한·수동 전부 정리): 모든 포지션을 0으로(줄이기 전용). 주문 결과 확인 대기 중이어도 바로 한다.
    - 전략 하나 정리: 남은 전략 hold 합까지만 줄인다(상계). 포지션을 늘리는 주문은 내지 않는다.
    - 조회 값이 주문 결과와 다르면 믿지 않는다(judge). 정리는 주문 결과 쪽 수량으로 줄이기 전용을 내고(없으면 거래소가 거절 = 0 확답),
      장부에서 지우는 것은 조회와 주문 결과가 맞을 때만.
    - 실패·부분 체결은 남은 양을 그대로 들고 1·2·4·8분 뒤 다시, 5번 넘으면 1시간마다(알림 유지)."""
    t = t or now()
    if not st.get("flatten") and not settle_now(st, b, t):
        return []
    ex = exits(st)
    flat = st.get("flatten")
    pend = st.setdefault("pending", {})
    if not ex and not flat and not pend:
        if not _scan_due(st, t):
            return []
        try:
            held, dec = b.positions(), b.sz_decimals()
        except Exception:  # noqa: BLE001
            return []                                         # 실패: 주기를 갱신하지 않아 다음 분에 다시
        st["kill_scan"] = t.isoformat(timespec="seconds")
        want = {} if st.get("killed") else intent(st)
        left = []
        for c, q in held.items():
            if c not in (st.get("audit") or {}) and not st.get("killed"):
                continue
            i = want.get(c, 0.0)
            x = q - i if (i and q * i > 0 and abs(q) > abs(i)) else (q if not (i and q * i > 0) else 0.0)
            if abs(x) >= 10 ** -dec.get(c, 6):
                left.append(c)
                st.setdefault("orphan", {})[c] = x
        if not left:
            return []
        if st.get("killed"):
            start_flatten(st, f"정지 중인데 거래소에 포지션이 남아 있음({', '.join(left)})")
        else:
            note(st, f"정리했던 코인에 포지션이 다시 보임({', '.join(left)}) — 다시 정리")
        ex, flat = exits(st), st.get("flatten")
    try:
        held = b.positions()
        mids = mids or b.mids()
        dec = b.sz_decimals()
    except Exception as e:  # noqa: BLE001
        if not st.get("pos_fail"):
            st["pos_fail"] = t.isoformat(timespec="seconds")
            note(st, f"포지션 조회 실패 — 정리 확인을 미루고 새 진입을 막음: {e}")
        return []
    st.pop("pos_fail", None)
    want = {} if flat else intent(st)
    sent = []
    for c in sorted(set(ex) | set(pend) | (set(held) if flat else set())):
        nd = dec.get(c, 6)
        lot = 10 ** -nd
        i = want.get(c, 0.0)
        p = pend.get(c)
        snap = held.get(c, 0.0)
        if p and p.get("rec"):
            a, trusted = judge(st, p["rec"], c, snap, lot, b, t)
        else:
            a, trusted = snap, True
            if c in ex and not flat and p is None and abs(snap) < lot and abs(ex[c]) >= lot:
                trusted = False                               # 주문 전인데 이미 0으로 보임: 확인 주문(줄이기 전용)으로 확답을 받는다
                a = ex[c] + i
        if a and i and a * i > 0:
            excess = a - i if abs(a) > abs(i) else 0.0
        else:
            excess = a                                  # 원하는 양이 0이거나 반대 방향이면 0까지만(줄이기 전용)
        e = ex.get(c, 0.0)
        if not flat:                                   # 전략 정리는 정리 중인 몫까지만(설명 안 되는 포지션은 다시 맞추기가 다룬다)
            excess = math.copysign(min(abs(excess), abs(e)), excess) if e and e * excess > 0 else 0.0
        if abs(excess) < lot:
            if not trusted:                            # 주문 결과로는 끝났지만 조회가 아직 다름: 지우지 않고 다시 확인
                continue
            if i and (a * i <= 0 or abs(a) < abs(i) - lot):
                f = max(0.0, a / i) if a * i > 0 else 0.0    # 남은 전략 몫이 실제보다 크면 장부를 실제에 맞춰 줄인다(늘리는 주문 대신)
                for bk in st.get("book", {}).values():
                    h = (bk.get("hold") or {}).get(c)
                    if h:
                        h["qty"] *= f
                        if abs(h["qty"]) < 1e-12:
                            bk["hold"].pop(c)
            if c in ex or c in pend:
                note(st, f"{c} 정리 확인(거래소 남은 양 {a:g}, 원하는 양 {i:g})")
                if not st.get("killed"):
                    st.setdefault("audit", {})[c] = (t + timedelta(hours=1)).isoformat(timespec="seconds")
            _drop_exit(st, c)
            pend.pop(c, None)
            continue
        if e and e * excess > 0 and abs(excess) < abs(e):
            _scale_exit(st, c, excess / e)             # 일부 체결된 만큼 정리 중인 몫을 줄인다(남은 몫은 계속 추적)
        elif not e:
            st.setdefault("orphan", {})[c] = excess    # 장부에 없던 포지션도 추적
        p = pend.setdefault(c, {"since": t.isoformat(timespec="seconds"), "tries": 0})
        p.update({"qty": excess, "usd": round(abs(excess * mids.get(c, 0.0)), 2) if mids.get(c) else None})
        if p.get("rec") and p["rec"]["unk"] and not (flat and p["rec"]["inc"]):
            continue                                   # 응답 없는 주문의 결과를 모르는 동안 다시 내지 않는다(응답 없는 매수 뒤 전부 정리는 줄이기 전용으로 바로)
        if p.get("wait") and t < datetime.fromisoformat(p["wait"]):
            continue                                   # 불확실한 양을 줄이기 전용으로 이미 냄: 조회로 확인될 때까지 잠깐 기다림
        if not force and p.get("next") and t < datetime.fromisoformat(p["next"]):
            continue
        q = _trunc(-excess, nd)
        if not q:
            continue
        p["tries"] = 0 if force else p["tries"]
        p["tries"] += 1
        p["next"] = _retry_at(t, p["tries"])
        sent.append(c)
        # 믿을 수 있으면 새 기록, 아니면 기존 기록(범위·체결 기록 커서)을 그대로 이어 쓴다(옛 주문의 체결을 놓치지 않게)
        rec = p["rec"] = _rec(a, _mark(b)) if trusted or not p.get("rec") else p["rec"]
        p.pop("wait", None)
        try:
            got = _send(b, b.reduce, c, q)
            _apply(rec, q, got, reduce=True, t=t)
            if rec["hi"] - rec["lo"] >= lot / 2:
                p["wait"] = (t + timedelta(minutes=CONFIRM_MIN + 3)).isoformat(timespec="seconds")
            p.pop("err", None)
            if abs(got) < abs(q) - lot / 2 and abs(got) > 1e-12:
                note(st, f"{c} 정리 일부 체결 {abs(got):g}/{abs(q):g} — 남은 양 계속 추적({p['tries']}번째)")
        except Exception as err:  # noqa: BLE001
            _apply(rec, q, err=err, reduce=True, ref=_ref(b), t=t)
            p["err"] = str(err)[:200]
            if isinstance(err, NoPosition):
                continue
            if p["tries"] <= MAX_TRIES or p["tries"] % 6 == 0:
                tail = (f" — 자동 재시도 {MAX_TRIES}번 넘음, 1시간마다 다시 시도. 직접 확인 필요"
                        if p["tries"] >= MAX_TRIES else f" — {_retry_at(t, p['tries'])[11:16]}(UTC)에 다시")
                note(st, f"{c} 정리 실패 {p['tries']}번째(남은 {abs(excess):g}, 약 {p['usd'] or 0:.0f}$): {err}{tail}")
    if sent:
        b.save()
    if flat and not pend and not exits(st):
        st.pop("flatten", None)
        st.pop("orphan", None)
        note(st, "전부 정리 확인(거래소 포지션 0)")
    for k in [k for k, bk in st.get("book", {}).items() if bk.get("drop") and not bk.get("exit") and not bk.get("hold")]:
        st["book"].pop(k)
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


def close_all(st: dict, b, why: str) -> list:
    """수동 전부 정리: 모든 포지션을 줄이기 전용으로 닫기 시작. 0이 확인될 때까지 매 분 추적한다."""
    start_flatten(st, why)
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
        if k in wq:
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
            st["book"].pop(k)


def defer(st: dict, why: str) -> None:
    """정리가 확인되기 전에는 위험을 늘리는 주문을 내지 않는다. 오늘을 '했음'으로 적지 않아 확인되면 바로 다시 맞춘다."""
    day = now().strftime("%Y-%m-%d")
    if why and st.get("blocked_day") != day:
        st["blocked_day"] = day
        note(st, f"다시 맞추기를 미룸: {why}")


def rebalance(st: dict, b, ctl: dict, ctx=None, force: bool = False, plans: dict | None = None) -> dict:
    """하루 한 번: 전략별 목표 금액 계산 → 합쳐서 주문. ctl = 조작판 상태(mode, risk)."""
    eq = b.equity()
    if kill_check(st, b, eq):
        return st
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
    want: dict[str, dict[str, float]] = {}            # 전략 → 코인 → 목표 달러
    for k, cfg in st["cfg"].items():
        bk = st["book"].get(k)
        if bk is None:
            a = round(alloc.get(k, 0.0), 2)
            bk = st["book"][k] = {"val": a, "start": a, "peak": a, "hold": {}, "off": None,
                                  "since": now().isoformat(timespec="seconds")}
        bk.pop("cut", None)
        if bk.get("off"):
            want[k] = {}
            continue
        cap = cfg.get("coin_cap")
        tgt = {}
        for c, x in ((plans["strats"].get(k) or {}).get("weights") or {}).items():
            usd = x * max(bk["val"], 0.0) * risk
            if cap is not None:
                usd = max(-cap, min(cap, usd))
            if usd:
                tgt[c] = usd
        want[k] = tgt
    # PC 상한(전략 가치 합)과 사용자 한도(전체 포지션 ≤ 잔고 × 10)
    cap_total = max_total()
    vals = sum(max(st["book"][k]["val"], 0.0) for k in st["cfg"] if not st["book"][k].get("off"))
    scale = min(1.0, cap_total / vals) if cap_total and vals > cap_total else 1.0
    total: dict[str, float] = {}
    for tgt in want.values():
        for c, usd in tgt.items():
            total[c] = total.get(c, 0.0) + usd * scale
    gross = sum(abs(v) for v in total.values())
    if eq > 0 and gross > HARD_LEV * eq:
        f = HARD_LEV * eq / gross
        total = {c: v * f for c, v in total.items()}
        scale *= f
    weights = {c: v / eq for c, v in total.items() if eq > 0 and abs(v) > 1e-9}
    held = b.positions()
    mk = _mark(b)
    dec = b.sz_decimals()
    pend = st.get("pending") or {}
    # 작은 잔여(10달러 미만)가 정리 중인 코인은 이번 맞추기에서 건드리지 않는다(reconcile이 맡음)
    skip = set(pend)
    todo = [x for x in orders(weights, eq, held, mids, b.tradable(), dec) if x[0] not in skip]
    wq = {k: {c: usd * scale / mids[c] for c, usd in tgt.items() if mids.get(c) and c not in skip}
          for k, tgt in want.items()}
    st["settle"] = {"wq": wq, "mids": {c: mids[c] for c in set(total) | set(held) if c in mids},
                    "touched": [c for c, _, _ in todo], "skip": sorted(skip), "dec": {c: dec.get(c, 6) for c in set(total) | set(held)},
                    "at": now().isoformat(timespec="seconds")}
    fails, part = [], []
    # 주문하지 않는 코인까지 모든 보유 코인의 '있어야 할 수량'을 기록(조회에서 한 코인이 빠져도 장부에서 사라지지 않게)
    recs = st["settle"]["recs"] = {c: _rec(held.get(c, 0.0), mk) for c in set(held) | set(total)}

    def lot(c):
        return 10 ** -dec.get(c, 6)

    def send(lst, fn):
        for c, dq in lst:
            try:
                got = _send(b, fn, c, dq)
                _apply(recs[c], dq, got, reduce=fn == b.reduce)
                if abs(abs(dq) - abs(got)) >= lot(c) / 2:      # 거래소 수량 단위로 비교(한 단위라도 남으면 부분 체결)
                    part.append(f"{c} {abs(got):g}/{abs(dq):g}")
            except Exception as e:  # noqa: BLE001
                _apply(recs[c], dq, err=e, reduce=fn == b.reduce, ref=_ref(b))
                fails.append(f"{c}: {e}")
    # 1단계: 줄이는 몫만(방향 반전은 0까지), 줄이기 전용
    red = []
    for c, dq, _ in todo:
        have = held.get(c, 0.0)
        if have and dq * have < 0:
            red.append((c, -have if abs(dq) > abs(have) else dq))
    send(red, b.reduce)
    held2 = held
    if red:
        try:
            held2 = b.positions()
        except Exception as e:  # noqa: BLE001
            held2 = None
            fails.append(f"줄인 뒤 포지션 확인 실패: {e}")
        else:
            for c, dq in red:                      # 줄인 코인은 이 단계의 끝 수량(줄인 뒤 목표)이어야 다음 단계로
                if abs(held2.get(c, 0.0) - (held.get(c, 0.0) + dq)) >= lot(c) / 2:
                    fails.append(f"{c}: 줄인 뒤 조회 {held2.get(c, 0.0):g}, 기대 {held.get(c, 0.0) + dq:g}")
            for c, r in recs.items():              # 모든 코인이 주문 결과와 맞아야(옛 조회·빠진 코인이면 새 진입 없음)
                if r["unk"] or abs(held2.get(c, 0.0) - r["lo"]) >= lot(c) / 2:
                    fails.append(f"{c}: 조회 {held2.get(c, 0.0):g}가 주문 결과 {r['lo']:g}와 다름")
            for c in set(held2) - set(recs):
                recs[c] = _rec(held2[c], mk)
    # 2단계: 줄이기가 모두 확인됐을 때만, 지금 포지션 기준으로 새로·더 들어가는 주문(정리 실패·부분 체결이면 이번엔 새 진입 없음)
    held_back = bool(fails or part)
    inc = []
    if not held_back:
        for c, dq, _ in orders(weights, eq, held2, mids, b.tradable(), dec):
            have = held2.get(c, 0.0)
            if c not in skip and not (have and dq * have < 0):
                inc.append((c, dq))
        st["settle"]["touched"] = sorted(set(st["settle"]["touched"]) | {c for c, _ in inc})
        for c, _ in inc:
            recs.setdefault(c, _rec(held2.get(c, 0.0), mk))
        send(inc, b.order)
    b.save()
    sent_n = len(red) + len(inc)
    for c in skip & (set(weights) | set(held)):
        if pend[c].get("usd") is not None:
            note(st, f"{c}: 작은 잔여 정리 중이라 이번 맞추기에서 뺌")
    # 전략 장부의 코인 몫 = 목표 × (실제로 든 양 / 합친 목표). 못 산 몫은 장부에 넣지 않고, 못 판 몫은 '정리 중'으로 남긴다.
    settled = settle_now(st, b)
    t = now()
    day = t.strftime("%Y-%m-%d")
    rt = st.get("rebal_try") or {}
    rt = rt if rt.get("day") == day else {"day": day, "n": 0}
    st.update({"asof": plans.get("asof"), "btc_up": plans.get("btc_up"),
               "targets": {c: round(v, 5) for c, v in weights.items()},
               "strats": {k: {"name": v.get("name"), "stats": v.get("stats", {}), "mix": v.get("mix", {}),
                              "gross": v.get("gross")} for k, v in plans["strats"].items()}})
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
    if settled:
        reconcile(st, b, mids)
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
        rows.append({"key": k, "name": inf["name"], "desc": inf["desc"], "lab": inf.get("lab", False),
                     "cfg": cfg, "auto": cfg.get("usd") is None, "start": start,
                     "val": None if val is None else round(val, 2),
                     "pnl": None if val is None or start is None else round(val - start, 2),
                     "pnl_pct": round(val / start - 1, 4) if val is not None and start else None,
                     "stop_val": round(start * (1 - stop_pct), 2) if start else None, "off": bk.get("off"),
                     "since": bk.get("since"), "holds": holds, "cut": bk.get("cut", {}),
                     "stats": ((st.get("strats") or {}).get(k) or {}).get("stats", {}),
                     "mix": ((st.get("strats") or {}).get(k) or {}).get("mix", {}),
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
    return {"mode": mode, "live": ok, "equity": round(eq, 2), "start": st.get("start_equity"), "floor": st.get("floor"),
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
            "choices": [{"key": k, **multi.info(k)} for k in list(multi.STRATS) + list(multi.LAB_OK)],
            "strats": [{"key": k, "name": s.name, "desc": s.desc, "explain": multi.explain(k),
                        "mix": ((st.get("strats") or {}).get(k) or {}).get("mix", {}),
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


def sims_tick(mids: dict, plans: dict | None = None) -> list[str]:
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
