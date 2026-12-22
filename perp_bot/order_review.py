"""운영자 대조 도구(주문 원장). 단순 확인 버튼·resume·파일 삭제로는 차단이 풀리지 않는다.
운영자가 거래소 화면에서 주문별 최종 내역·미결 주문·잔고를 확인하고, 그 근거와 시각을 적어 재판정한다.
적은 값도 다음 '완전한 포지션 조회'와 맞아야 장부에 반영된다(틀리게 적으면 계속 막힌다). 주문을 내지 않는다.

  python -m perp_bot.order_review list
  python -m perp_bot.order_review resolve <cloid> --filled 1.5 --evidence "거래소 주문 내역: 1.5 체결 후 취소(12:03 확인)"
  python -m perp_bot.order_review review-ok --evidence "거래소 포지션·주문 내역과 list의 확정 수량 대조(12:15)"
  python -m perp_bot.order_review accept LINK --qty 2.0 --evidence "포지션 화면 2.0, 수동 매수 기록 확인(12:10)"
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import live
from .order_evidence import BadEvidence, lots
from .order_engine import open_store
from .order_store import LIVE_PHASES


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="order_review")
    ap.add_argument("--state", default=str(live.STATE))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    r = sub.add_parser("resolve")
    r.add_argument("cloid")
    r.add_argument("--filled", type=float, required=True, help="그 주문의 최종 누적 체결량(양수)")
    r.add_argument("--evidence", required=True)
    a = sub.add_parser("accept")
    a.add_argument("coin")
    a.add_argument("--qty", type=float, required=True, help="거래소 화면의 지금 포지션(롱 +, 숏 −)")
    a.add_argument("--evidence", required=True)
    rv = sub.add_parser("review-ok", help="8차 이전 원장 대조를 마쳤다고 기록(근거 필수)")
    rv.add_argument("--evidence", required=True)
    x = ap.parse_args(argv)
    st = live.load_state(Path(x.state))
    s = open_store(st)
    if x.cmd == "list":
        for o in s.orders(LIVE_PHASES):
            print(f"{o['phase']:13} {o['coin']:6} {o['side'] * o['qty_lots'] * o['lot_size']:+g} cloid={o['cloid']} "
                  f"확정={o['confirmed_lots']} 만든 시각={o['created_at']} {o['note'] or ''}")
        for al in s.alerts():
            print(f"경보 {al['key']} 처음 {al['first_seen']} 단계 {al['stage']}: {al['text']}")
        print("마지막 확인 수량:", {c: v[0] * v[1] for c, v in s.state()["verified"].items()})
        return 0
    if len(x.evidence.strip()) < 8:
        print("근거를 구체적으로 적어 주세요(무엇을 어디서 몇 시에 확인했는지).")
        return 2
    if x.cmd == "review-ok":
        if not s.meta("legacy_review"):
            print("이전 판 원장 대조가 필요한 상태가 아닙니다.")
            return 2
        with s.tx() as db:
            s.event(db, None, "operator_legacy_ok", _now(), evidence=x.evidence, prev=s.meta("legacy_review"),
                    cause="운영자 대조")
            db.execute("DELETE FROM meta WHERE k='legacy_review'")
        print("기록함 — 확정 수량이 다음 완전한 포지션 조회와 맞으면 새 진입이 풀립니다.")
        return 0
    if x.cmd == "resolve":
        o = s.order(x.cloid)
        if not o or o["phase"] not in ("UNKNOWN", "REVIEW", "DISPATCHING"):
            print("결과를 모르는 주문이 아닙니다.")
            return 2
        try:
            n = lots(x.filled, o["lot_size"])
        except BadEvidence as e:
            print(f"수량 이상: {e}")
            return 2
        if not 0 <= n <= o["qty_lots"]:
            print("체결량은 0~주문 수량 사이여야 합니다.")
            return 2
        with s.tx() as db:
            s.move(db, o["cloid"], o["phase"], "FINAL_PENDING", confirmed_lots=n * o["side"], last_check=_now())
            s.event(db, o["cloid"], "operator_resolve", _now(), evidence=x.evidence, prev=o["phase"], new="FINAL_PENDING",
                    cause="운영자 대조")
        print("기록함 — 다음 완전한 포지션 조회와 맞으면 장부에 반영됩니다.")
        return 0
    lot = None
    for o in s.orders(coin=x.coin)[-1:]:
        lot = o["lot_size"]
    lot = lot or s.state()["verified"].get(x.coin, [0, None])[1] or (float(s.meta(f"lot:{x.coin}") or 0) or None)
    if not lot:
        print("이 코인의 최소 단위를 모릅니다(원장에 기록 없음).")
        return 2
    try:
        n = lots(x.qty, lot)
    except BadEvidence as e:
        print(f"수량 이상: {e}")
        return 2
    live_o = s.orders(LIVE_PHASES, coin=x.coin)
    if any(o["phase"] != "FINAL_PENDING" for o in live_o):
        print("이 코인에 결과를 모르는 주문이 있어 먼저 resolve가 필요합니다.")
        return 2
    # 결과가 끝난 주문(FINAL_PENDING)은 운영자가 지금 본 거래소 수량에 이미 들어 있다 → 이 수량으로 함께 대조 완료
    ast = s.state()
    ver = dict(ast["verified"])
    prev = ver.get(x.coin, [0, lot])[0]
    ver[x.coin] = [n, lot]
    with s.tx() as db:
        s.set_state(db, verified=ver, verified_at=ast["verified_at"] or _now())
        db.execute("DELETE FROM meta WHERE k IN ('boot_crash','boot_open')")      # 운영자가 시작 수량을 정함
        # 지금까지 받은 이 코인의 체결은 운영자가 본 수량에 이미 들어 있다(다시 더하지 않음)
        db.execute("UPDATE fills SET applied=1 WHERE account=? AND coin=? AND applied=0", (s.account, x.coin))
        for o in live_o:
            s.move(db, o["cloid"], "FINAL_PENDING", "RECONCILED", last_check=_now())
            s.event(db, o["cloid"], "reconciled", _now(), prev="FINAL_PENDING", new="RECONCILED",
                    cause="운영자 대조 수량에 포함(결과가 끝난 주문)")
        s.event(db, x.coin, "operator_accept", _now(), evidence=x.evidence, prev=str(prev), new=str(n), cause="운영자 대조")
    print("기록함 — 다음 완전한 포지션 조회와 맞으면 차단이 풀립니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
