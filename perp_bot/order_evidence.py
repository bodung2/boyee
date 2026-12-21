"""거래소 응답을 '증거'로 정규화하고 주문과 맞는지 판정한다. 주문을 내는 함수는 없다(네트워크 호출 없음).

원칙(D15 주문 관리 재설계안 4장)
- 수량은 종목별 최소 단위(lot)의 정수로 바꿔 다룬다. 유한하지 않거나 단위의 배수가 아니면 증거로 쓰지 않는다.
- 주문 상태 조회의 NOT_FOUND·unknownOid·None·타임아웃·처음 보는 상태는 UNKNOWN(모름)이다. '주문이 없다'는 응답 한 번으로 0을 확정하지 않는다.
- 최종 상태(체결·취소·거절)도 그 주문(종목·방향·원수량)임이 맞고 누적 체결량이 0~원수량 범위일 때만 쓴다.
- 누적 체결량이 전에 본 값보다 줄면 모순 → 격리(원래 예약 유지).
- 빈 체결 목록, 조회 실패, +3과 −3의 순합 0은 서로 다른 것이다(빈 목록은 '증거 없음').
"""
from __future__ import annotations

import math

# 하이퍼리퀴드 주문 상태 중 더 바뀌지 않는 것(이 밖의 값은 모름으로 본다)
TERMINAL = {"filled", "canceled", "rejected", "marginCanceled", "reduceOnlyCanceled", "selfTradeCanceled",
            "siblingFilledCanceled", "delistedCanceled", "liquidatedCanceled", "scheduledCancel",
            "openInterestCapCanceled", "vaultWithdrawalCanceled", "tickRejected", "minTradeNtlRejected",
            "perpMarginRejected", "reduceOnlyRejected", "badAloPxRejected", "iocCancelRejected",
            "badTriggerPxRejected", "marketOrderNoLiquidityRejected", "positionIncreaseAtOpenInterestCapRejected",
            "positionFlipAtOpenInterestCapRejected", "tooAggressiveAtOpenInterestCapRejected",
            "openInterestIncreaseRejected", "insufficientSpotBalanceRejected", "oracleRejected",
            "perpMaxPositionRejected"}
OPEN = {"open", "triggered"}


class BadEvidence(ValueError):
    """형식·단위·부호가 맞지 않는 응답(격리: 판정에 쓰지 않는다)."""


def lots(q, lot: float) -> int:
    """수량 → 최소 단위 정수. 유한하지 않거나 단위의 배수가 아니면 BadEvidence."""
    try:
        x = float(q)
    except (TypeError, ValueError) as e:
        raise BadEvidence(f"수량이 숫자가 아님: {q!r}") from e
    if not math.isfinite(x) or not (lot > 0 and math.isfinite(lot)):
        raise BadEvidence(f"수량·단위가 유한하지 않음: {q!r} / {lot!r}")
    n = x / lot
    r = round(n)
    if abs(n - r) > 1e-6 * max(1.0, abs(n)):
        raise BadEvidence(f"수량 {x}가 최소 단위 {lot}의 배수가 아님")
    return int(r)


def status_verdict(order: dict, ev) -> tuple[str, int | None, str]:
    """주문 상태 조회 결과 판정 → (kind, 누적 체결 lots(부호 포함), 사유).
    kind: 'final'(더 안 바뀜, 누적 체결 확정) / 'open'(진행 중, 누적 체결은 하한) / 'unknown'(모름) / 'bad'(모순·형식 이상: 격리).
    order: {coin, side(+1/-1), qty_lots, lot_size, confirmed_lots(전에 확인한 누적, 없으면 None)}
    ev: 브로커가 정규화한 dict {status, coin, side('B'/'A'), orig, filled, oid} 또는 None/'unknownOid'."""
    if ev is None or ev == "unknownOid" or not isinstance(ev, dict):
        return "unknown", None, "주문 조회 결과 없음(모름)"
    st = ev.get("status")
    if st == "mismatch":
        return "bad", None, f"다른 주문 번호가 돌아옴({ev.get('cloid')!r})"
    if st not in TERMINAL and st not in OPEN:
        return "unknown", None, f"처음 보는 주문 상태({st!r})"
    try:
        if ev.get("coin") != order["coin"]:
            raise BadEvidence(f"종목이 다름({ev.get('coin')!r})")
        side = {"B": 1, "A": -1}.get(ev.get("side"))
        if side != order["side"]:
            raise BadEvidence(f"방향이 다름({ev.get('side')!r})")
        lot = order["lot_size"]
        orig = lots(ev["orig"], lot)
        filled = lots(ev["filled"], lot)
        if orig != order["qty_lots"]:
            raise BadEvidence(f"원수량이 다름({orig} ≠ {order['qty_lots']})")
        if not 0 <= filled <= orig:
            raise BadEvidence(f"누적 체결 {filled}가 0~{orig} 밖")
        prev = order.get("confirmed_lots")
        if prev is not None and filled < abs(prev):
            raise BadEvidence(f"누적 체결이 줄어듦({abs(prev)} → {filled})")
    except (KeyError, TypeError) as e:
        return "bad", None, f"필드 누락: {e}"
    except BadEvidence as e:
        return "bad", None, str(e)
    return ("final" if st in TERMINAL else "open"), filled * side, st


def norm_fill(raw: dict, lot: float) -> dict:
    """체결 하나 → {tid, oid, coin, lots(부호), t}. 식별 불가·형식 이상이면 BadEvidence."""
    try:
        if raw.get("tid") in (None, ""):
            raise BadEvidence("체결 번호(tid) 없음")
        tid = str(raw["tid"])
        coin = str(raw["coin"])
        side = {"B": 1, "A": -1}[raw["side"]]
        n = lots(raw["sz"], lot)
        t = int(raw["time"])
    except (KeyError, TypeError, ValueError) as e:
        raise BadEvidence(f"체결 형식 이상: {e}") from e
    if n <= 0:
        raise BadEvidence("체결 수량이 0 이하")
    oid = raw.get("oid")
    return {"tid": tid, "oid": None if oid is None else str(oid), "coin": coin, "lots": n * side, "t": t,
            "cloid": raw.get("cloid")}
