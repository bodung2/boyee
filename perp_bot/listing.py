"""전략7의 '원화 상장 숏' 몫(검증: docs/STRATEGY_FINDINGS.md 5-17·5-20).

하이퍼리퀴드에 이미 선물이 있던 코인이 빗썸 원화 마켓에 새로 올라오면, 상장일이 지난 뒤 그 코인을 숏하고 같은 금액만큼 BTC를 롱한다.
- 진입: 빗썸 첫 일봉 날(한국 날짜) 다음 날 01시(UTC)부터. PC가 꺼져 있었거나 주문이 안 됐으면 LATE_H시간까지는 늦게라도 들어간다.
- 대상: 상장 전 하이퍼리퀴드 일봉 3개 이상, 7일 거래대금 중앙 100만 달러 이상, 두 거래소 값이 비슷한 코인(이름만 같은 다른 코인 거르기).
- 돈: 상장날 하이퍼리퀴드 거래량이 직전 20일 중앙의 1.6배 이하(조용)면 전략 가치의 10%, 아니면 5%. 진입 금액 합 50%까지.
- 나가기: 30일 뒤, 또는 진입가보다 150% 오르면. 그사이 수량은 바꾸지 않는다.
- 전략5 목표(core)·되돌림 몫(dip)·상장 숏 몫을 한 장부에서 더해 '한 코인 = 한 목표'로 주문한다.
  BTC 롱은 숏이 실제로 체결된 만큼만 따로 맞춘다(덜 되면 매분 다시, 3번까지. 그다음은 하루 맞추기가 맞춤).

장부: bk["lst"][코인] = {qty(음수), hedge(BTC 수량), entry, at, until, w} (주문 결과를 기다리는 동안은 want·base도),
bk["lst_seen"][코인@상장일] = 시도 횟수(끝난 것은 99), bk["lst_btc"] = BTC를 맞춰야 할 때의 시도 횟수.
"""
from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

log = logging.getLogger(__name__)

KEYS = ("d15_dip_list", "d15_dip_list_chain")
QUIET_W, LOUD_W, CAP_W = 0.10, 0.05, 0.50
QUIET, LIQ_MIN, MIN_AGE = 1.6, 1e6, 3
STOP, DAYS = 1.5, 30
ENTRY_H, LATE_H, TRIES = 25, 48, 3     # 상장일 0시(UTC) 기준 진입 시각, 그 뒤 몇 시간까지 늦게 들어가나, 주문 시도 횟수
ROWS = 10                              # 빗썸 일봉이 이보다 적으면 새 상장
PAST = Path(__file__).with_name("lab") / "listing_daily.csv"
KNOWN = Path(__file__).resolve().parents[1] / "data" / "perp" / "krw_listing.json"


def past_daily() -> pd.Series:
    """이 몫의 하루 수익(전략 가치 대비, 하이퍼리퀴드 실제 가격·펀딩, 비용 뺀 값). 화면 성적용."""
    s = pd.read_csv(PAST, index_col=0).iloc[:, 0]
    s.index = pd.to_datetime(s.index, utc=True)
    return s


def with_listing(ret: pd.Series) -> pd.Series:
    if not len(ret):
        return ret
    d = past_daily()
    ret = ret[ret.index <= d.index[-1]]
    return ret + d.reindex(ret.index).fillna(0.0)


# ---------------------------------------------------------------- 신호
def judge(v: pd.Series, day: pd.Timestamp) -> dict | None:
    """하루 거래대금(달러) → 비중. 상장일까지의 값만 쓴다. 대상이 아니면 None."""
    old = v[v.index < day]
    if day not in v.index or len(old) < MIN_AGE:
        return None
    liq, x = float(v[v.index <= day].tail(7).median()), float(v[day] / max(old.tail(20).median(), 1e-9))
    return {"w": QUIET_W if x <= QUIET else LOUD_W, "x": round(x, 2), "liq": liq} if liq >= LIQ_MIN else None


def new_listings(t: datetime, names, bars=None, path: Path | None = None) -> dict[str, tuple[str, str]]:
    """{하이퍼리퀴드 이름: (빗썸 이름, 상장일)} — 지금 진입할 때인 것만. 마켓마다 첫 일봉 날을 한 번만 확인해 파일에 남긴다."""
    from . import bithumb, shortside
    path = path or KNOWN
    try:
        known = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        known = {}
    bars = bars or (lambda c: bithumb.parse_candles(bithumb._get("/candles/days", {"market": f"KRW-{c}", "count": ROWS}, tries=2)))
    out, n0 = {}, len(known)
    try:
        got = shortside.match(bithumb.markets(), names)

        def first(c):
            try:
                d = bars(c)
            except Exception as e:  # noqa: BLE001
                log.warning("빗썸 %s 일봉 실패(다음 시간에 다시): %s", c, e)
                return
            if len(d):                                    # 비었으면 아직 거래 전: 다음 시간에 다시
                known[c] = "old" if len(d) >= ROWS else f"{d.index[0]:%Y-%m-%d}"
        with ThreadPoolExecutor(6) as ex:                 # 처음 한 번만 150개쯤, 그 뒤로는 새 마켓만
            list(ex.map(first, [c for c in got if c not in known]))
        for c, h in got.items():
            if known.get(c, "old") != "old":
                at = datetime.fromisoformat(known[c]).replace(tzinfo=timezone.utc) + timedelta(hours=ENTRY_H)
                if at <= t < at + timedelta(hours=LATE_H):
                    out[h] = (c, known[c])
    finally:
        if len(known) != n0:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(known, ensure_ascii=False, indent=0), encoding="utf-8")
            tmp.replace(path)
    return out


def same_coin(krw: str, name: str, mid: float) -> bool:
    """이름만 같은 다른 코인 거르기: 빗썸 원화 값 ÷ 테더 값이 하이퍼리퀴드 값의 0.5~2배여야 한다."""
    from . import bithumb
    px = {x["market"]: float(x["trade_price"]) for x in bithumb._get("/ticker", {"markets": f"KRW-{krw},KRW-USDT"}, tries=2)}
    usd = px[f"KRW-{krw}"] / px["KRW-USDT"] * (1000 if name == "k" + krw else 1)
    return 0.5 < usd / mid < 2.0


def scan(t: datetime, find=None, bars=None, same=None, market=None) -> dict:
    """이번 시간의 상장 숏 후보. {hour, coins: [{coin, id, w, x, day}]}"""
    from . import hl
    if market is None:
        def market():
            meta, ctxs = hl._post({"type": "metaAndAssetCtxs"})
            return {a["name"]: float(x.get("midPx") or x.get("markPx") or 0) for a, x in zip(meta["universe"], ctxs) if not a.get("isDelisted")}
    mids = market()
    out = {"hour": _hour(t), "coins": []}
    for h, (c, day) in (find or new_listings)(t, list(mids)).items():
        d = (bars or (lambda x: hl.candles(x, "1d", days=40)))(h)
        j = judge(d["volume"] * d["close"], pd.Timestamp(day, tz="UTC")) if len(d) else None
        if j is None:
            log.info("[상장 숏] %s(%s 상장) 대상 아님: 거래 기간·거래대금 부족", h, day)
        elif not mids[h] or not (same or same_coin)(c, h, mids[h]):
            log.warning("[상장 숏] %s(%s 상장) 빗썸 값과 너무 달라 건너뜀(이름만 같은 코인일 수 있음)", h, day)
        else:
            out["coins"].append({"coin": h, "id": f"{h}@{day}", "day": day, **j})
    out["coins"].sort(key=lambda x: (-x["w"], x["x"]))
    return out


# ---------------------------------------------------------------- 장부
def _hour(t: datetime) -> str:
    return t.replace(minute=0, second=0, microsecond=0).isoformat()


def _books(st: dict):
    for k in KEYS:
        bk = (st.get("book") or {}).get(k)
        if bk is not None and k in st.get("cfg", {}):
            yield k, bk


def slots(bk: dict) -> dict[str, dict]:
    return bk.setdefault("lst", {})


def parts(bk: dict) -> dict[str, float]:
    """이 몫이 더하는 코인별 수량(숏 코인은 음수, BTC는 헤지 합)."""
    out: dict[str, float] = {}
    for c, s in (bk.get("lst") or {}).items():
        out[c] = out.get(c, 0.0) + s["qty"]
        out["BTC"] = out.get("BTC", 0.0) + s["hedge"]
    return out


def base(bk: dict, c: str) -> float:
    """전략5 목표 + 상장 숏 몫(되돌림 몫을 얹기 전 목표). 전략6에서는 전략5 목표 그대로."""
    return float((bk.get("core") or {}).get(c, 0.0)) + parts(bk).get(c, 0.0)


def _target(bk: dict, c: str) -> float:
    """세 몫을 모두 더한 목표."""
    return base(bk, c) + float(((bk.get("dip") or {}).get(c) or {}).get("qty", 0.0))


def scale(bk: dict, f: float) -> None:
    for s in slots(bk).values():
        s["qty"] *= f
        s["hedge"] *= f


def need(st: dict, t: datetime, mode: str = "run") -> bool:
    """이번 시간 상장 확인을 아직 안 했나."""
    if mode == "pause" or st.get("killed") or st.get("flatten") or st.get("stopped"):
        return False
    return any(not bk.get("off") and bk.get("lst_hour") != _hour(t) for _, bk in _books(st))


def _held(bk: dict, c: str) -> float:
    return float(((bk.get("hold") or {}).get(c) or {}).get("qty", 0.0))


def sync(st: dict) -> None:
    """주문 결과가 장부에 반영된 뒤, 숏 몫과 BTC 헤지를 실제로 체결된 만큼으로 맞춘다."""
    from . import live
    for _, bk in _books(st):
        if st.get("flatten") or st.get("killed") or bk.get("off"):
            bk["lst"] = {}
            bk.pop("lst_btc", None)
            continue
        if st.get("settle"):
            continue
        for c, s in list(slots(bk).items()):
            if "want" not in s:
                continue
            want, got = s.pop("want"), _held(bk, c) - s.pop("base")
            s["qty"] = min(0.0, max(got, want))
            s["hedge"] = s.pop("btc") * s["qty"] / want
            if -s["qty"] * s["entry"] < 1.0:
                slots(bk).pop(c)
                live.note(st, f"[상장 숏] {c} 숏이 체결되지 않음")
            else:
                bk["lst_btc"] = 0
                bk.setdefault("lst_seen", {})[s["id"]] = 99


def step(st: dict, b, ctl: dict, mids: dict, sig: dict | None, t: datetime) -> list[str]:
    """1분마다: 만기·손절 정리, (이번 시간 확인 결과가 있으면) 새 숏, BTC 헤지 맞추기. 반환: 한 일."""
    from . import live
    sync(st)
    done = []
    for k, bk in _books(st):
        if bk.get("off") or st.get("killed") or live.blocked(st):
            continue
        gone = [c for c in slots(bk) if c not in b.tradable()]
        for c in gone:                                         # 하이퍼리퀴드에서 폐지: 거래소가 정산하고, 남은 것은 하루 맞추기가 치운다
            slots(bk).pop(c)
            bk["lst_btc"] = 0
            live.note(st, f"[상장 숏] {c} 거래 종료 — 몫을 지우고 BTC 롱을 줄임")
        out = {}
        for c, s in slots(bk).items():
            m = mids.get(c)
            if m and m >= s["entry"] * (1 + STOP):
                out[c] = "150% 손절"
            elif m and t >= datetime.fromisoformat(s["until"]):
                out[c] = f"{DAYS}일 정리"
        if out:
            text = ", ".join(f"{c} {w}(코인 {mids[c] / slots(bk)[c]['entry'] - 1:+.1%})" for c, w in out.items())
            qty = {c: _target(bk, c) - slots(bk)[c]["qty"] for c in out}
            if live.rebalance(st, b, ctl, only={"key": k, "qty": qty, "exact": True, "text": "[상장 숏] 정리: " + text}) is not None:
                for c in out:
                    slots(bk).pop(c, None)
                bk["lst_btc"] = 0
                done.append(text)
        if not live.blocked(st) and (sig or {}).get("hour") == _hour(t) and need(st, t, ctl.get("mode", "run")) \
                and bk.get("lst_hour") != _hour(t):
            new = _pick(st, b, k, bk, ctl, mids, sig, t)
            ok = True
            if new:
                qty = {c: _target(bk, c) + s["want"] for c, s in new.items()}
                slots(bk).update(new)
                text = ", ".join(f"{c}({s['day']} 상장, {s['w']:.0%})" for c, s in new.items())
                ok = live.rebalance(st, b, ctl, only={"key": k, "qty": qty, "exact": True, "text": "[상장 숏] 빗썸 새 상장 숏: " + text})
                if ok is None:                                 # 주문 전 확인에서 막힘: 다음 분에 다시
                    for c in new:
                        slots(bk).pop(c, None)
                else:
                    for s in new.values():
                        n = bk.setdefault("lst_seen", {})
                        n[s["id"]] = n.get(s["id"], 0) + 1
                    sync(st)
                    done.append("숏 " + text)
            if ok is not None:
                bk["lst_hour"] = _hour(t)
        _hedge(st, b, k, bk, ctl, mids)
    return done


def _hedge(st, b, k, bk, ctl, mids) -> None:
    """BTC를 '전략5 목표 + 살아 있는 숏만큼'으로 맞춘다."""
    from . import live
    if "lst_btc" not in bk or live.blocked(st) or not mids.get("BTC"):
        return
    m, q, cap = mids["BTC"], _target(bk, "BTC"), st["cfg"][k].get("coin_cap")
    if cap is not None:
        q = max(-cap / m, min(cap / m, q))
    if abs(q - _held(bk, "BTC")) * m < live.MIN_ORDER or bk["lst_btc"] >= 3 or "BTC" in (bk.get("cut") or {}):
        bk.pop("lst_btc")
        return
    if live.rebalance(st, b, ctl, only={"key": k, "qty": {"BTC": q}, "exact": True, "text": "[상장 숏] 숏한 금액만큼 BTC 롱 맞춤"}) is not None:
        bk["lst_btc"] += 1


def _pick(st, b, k, bk, ctl, mids, sig, t) -> dict[str, dict]:
    from . import live
    val = max(bk["val"], 0.0) * float(ctl.get("risk", 1.0)) * live.cap_scale(st)
    cap, ok, eq = st["cfg"][k].get("coin_cap"), b.tradable(), b.equity()
    used = sum(-s["qty"] * s["entry"] for s in slots(bk).values())
    gross = sum(abs(q) * mids.get(c, 0.0) for c, q in b.positions().items())
    seen, out = bk.get("lst_seen") or {}, {}
    for x in sig["coins"]:
        c, m = x["coin"], mids.get(x["coin"])
        if c == "BTC" or c in slots(bk) or c in (bk.get("cut") or {}) or seen.get(x["id"], 0) >= TRIES or c not in ok or not m or not mids.get("BTC"):
            continue
        usd = min(x["w"] * val, CAP_W * val - used)
        if cap is not None:
            usd = min(usd, max(0.0, cap + _target(bk, c) * m))
        if usd < live.MIN_ORDER * 1.02 or gross + 2 * usd > live.HARD_LEV * eq:
            live.note(st, f"[상장 숏] {c}({x['day']} 상장) 넣을 수 있는 금액이 {usd:.1f}달러라 건너뜀(최소 주문·합계 {CAP_W:.0%}·코인 상한)")
            bk.setdefault("lst_seen", {})[x["id"]] = 99
            continue
        used, gross = used + usd, gross + 2 * usd
        out[c] = {"id": x["id"], "day": x["day"], "w": x["w"], "qty": 0.0, "hedge": 0.0, "want": -usd / m, "btc": usd / mids["BTC"], "base": _held(bk, c),
                  "entry": m, "at": t.isoformat(timespec="seconds"), "until": (t.replace(minute=0, second=0, microsecond=0) + timedelta(days=DAYS)).isoformat()}
    return out


def rows(bk: dict, mids: dict) -> list[dict]:
    """화면용. pnl_pct는 숏 기준(코인이 내리면 +)."""
    return [{"coin": c, "usd": round(-s["qty"] * mids.get(c, s["entry"]), 2), "entry": s["entry"], "stop": s["entry"] * (1 + STOP), "day": s["day"],
             "pnl_pct": round(1 - mids[c] / s["entry"], 4) if mids.get(c) else None, "until": s["until"]}
            for c, s in (bk.get("lst") or {}).items()]
