"""실전 전환 전 기존 장부·원장·거래소 대조(읽기 전용). D15_V11_RELEASE_DECISION ③.

주문·취소·설정 변경을 하지 않고, 장부·원장 파일을 고치지 않는다(원장은 읽기 전용으로 연다).
출력은 공유해도 되는 것만: 확인 시각, 확인 가능 여부, 미해결 건수, 수량 일치 여부, 전환 가능·보류 판정.
주소·키·주문/체결 번호·잔고·실제 보유 수량·원본 응답은 출력하지 않는다.

실행: .venv\\Scripts\\python.exe -m perp_bot.preflight            (거래소 조회는 .env의 공개 주소로 읽기만)
      .venv\\Scripts\\python.exe -m perp_bot.preflight --no-venue  (장부·원장만)
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

LIVE = ("PREPARED", "DISPATCHING", "UNKNOWN", "FINAL_PENDING", "REVIEW")


def book_check(st: dict) -> dict:
    """JSON 장부의 옛 미결 표식(내용이 아니라 건수만)."""
    ex = sum(len(bk.get("exit") or {}) for bk in (st.get("book") or {}).values())
    s = st.get("settle") or {}
    return {"pending": len(st.get("pending") or {}), "settle": 1 if s else 0,
            "settle_old_format": 1 if (s and ("rev" not in s or any(k not in s for k in ("wq", "mids", "touched")))) else 0,
            "exit": ex, "flatten": 1 if st.get("flatten") else 0, "orphan": len(st.get("orphan") or {}),
            "killed": 1 if st.get("killed") else 0}


def want_from_book(st: dict) -> dict[str, float]:
    want: dict[str, float] = {}
    for bk in (st.get("book") or {}).values():
        for part in ("hold", "exit"):
            for c, h in (bk.get(part) or {}).items():
                want[c] = want.get(c, 0.0) + float(h["qty"])
    for c, q in (st.get("orphan") or {}).items():
        want[c] = want.get(c, 0.0) + float(q)
    return {c: q for c, q in want.items() if abs(q) > 1e-12}


def ledger_check(path: Path) -> dict:
    """원장을 읽기 전용(mode=ro)으로 열어 미해결 건수만 센다. 없으면 exists=False."""
    if not path.exists():
        return {"exists": False}
    db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        out = {"exists": True}
        for ph in LIVE:
            out[ph] = db.execute("SELECT COUNT(*) FROM orders WHERE phase=?", (ph,)).fetchone()[0]
        out["open_unresolved"] = sum(out[p] for p in LIVE)
        out["active_exits"] = db.execute("SELECT COUNT(*) FROM exits WHERE phase!='DONE'").fetchone()[0]
        meta = {r["k"]: r["v"] for r in db.execute("SELECT k, v FROM meta")}
        out["boot_crash"] = 1 if meta.get("boot_crash") else 0
        out["boot_open"] = 1 if meta.get("boot_open") else 0
        out["legacy_review"] = 1 if meta.get("legacy_review") else 0
        out["legacy_old"] = len(json.loads(meta.get("legacy_old") or "[]"))
        # 봇 주문의 체결은 주문 쪽에서 셈 → 설명 안 된(봇 밖) 미반영 체결만
        out["unapplied_fills"] = db.execute(
            "SELECT COUNT(*) FROM fills f WHERE f.applied=0 AND NOT EXISTS (SELECT 1 FROM orders o WHERE "
            "(o.oid IS NOT NULL AND o.oid=f.oid) OR (f.cloid IS NOT NULL AND o.cloid=f.cloid))").fetchone()[0]
        acc = db.execute("SELECT * FROM account_state LIMIT 1").fetchone() if _has(db, "account_state") else None
        out["baseline_done"] = 1 if (acc is not None and acc["verified_at"]) else 0
        out["_verified"] = json.loads(acc["verified"]) if acc is not None and acc["verified"] else {}
        return out
    finally:
        db.close()


def _has(db, table: str) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def judge(book: dict, led: dict, venue: dict | None) -> tuple[str, list[str]]:
    why = []
    for k in ("pending", "settle", "exit", "flatten", "orphan"):
        if book.get(k):
            why.append(f"장부 {k} {book[k]}건")
    if book.get("killed"):
        why.append("정지 상태")
    if led.get("exists"):
        if led["open_unresolved"]:
            why.append(f"원장 미해결 주문 {led['open_unresolved']}건")
        if led["active_exits"]:
            why.append(f"진행 중인 청산 {led['active_exits']}건")
        for k in ("boot_crash", "boot_open", "legacy_review"):
            if led.get(k):
                why.append(f"원장 {k}")
        if led.get("unapplied_fills"):
            why.append(f"원장 미반영 체결 {led['unapplied_fills']}건")
    if venue is None:
        why.append("거래소 미확인")
    else:
        if not venue.get("ok"):
            why.append("거래소 조회 실패")
        else:
            if venue["open_orders"]:
                why.append(f"거래소 미체결 주문 {venue['open_orders']}건")
            if venue["mismatch_coins"]:
                why.append(f"수량 불일치 {venue['mismatch_coins']}종목")
    return ("전환 가능" if not why else "전환 보류"), why


def venue_check(st: dict, led: dict) -> dict:
    """공개 주소로 포지션·미체결 주문만 조회(읽기). 기대 수량 = 원장 확정 수량(시작 대조 뒤) 또는 장부."""
    import os
    import requests
    from naver_autopost.config import _load_dotenv
    _load_dotenv()
    addr = os.environ.get("HL_ACCOUNT_ADDRESS", "").strip()
    if not addr:
        return {"ok": False}
    url = "https://api.hyperliquid.xyz/info"
    try:
        cs = requests.post(url, json={"type": "clearinghouseState", "user": addr}, timeout=(5, 15),
                           allow_redirects=False).json()
        oo = requests.post(url, json={"type": "openOrders", "user": addr}, timeout=(5, 15), allow_redirects=False).json()
        pos = {a["position"]["coin"]: float(a["position"]["szi"]) for a in cs["assetPositions"]}
    except Exception:  # noqa: BLE001
        return {"ok": False}
    if led.get("baseline_done"):
        want = {c: v[0] * v[1] for c, v in led.get("_verified", {}).items()}
    else:
        want = want_from_book(st)
    coins = {c for c, q in pos.items() if q} | set(want)
    bad = sum(1 for c in coins if abs(pos.get(c, 0.0) - want.get(c, 0.0)) > 1e-9 * max(1.0, abs(want.get(c, 0.0))))
    return {"ok": True, "open_orders": len(oo) if isinstance(oo, list) else -1, "coins": len(coins), "mismatch_coins": bad}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m perp_bot.preflight", description="실전 전환 전 대조(읽기 전용)")
    ap.add_argument("--state", default=None, help="장부 파일(기본: 봇의 live_state.json)")
    ap.add_argument("--no-venue", action="store_true", help="거래소 조회 없이 장부·원장만")
    x = ap.parse_args(argv)
    from perp_bot import live
    path = Path(x.state) if x.state else live.STATE
    if not path.exists():
        st = {}
        book = book_check(st)
        book["state_file"] = "없음"
    else:
        st = json.loads(path.read_text(encoding="utf-8"))
        book = book_check(st)
    led = ledger_check(path.with_name(path.stem + ".orders.sqlite"))
    venue = None if x.no_venue else venue_check(st, led)
    verdict, why = judge(book, led, venue)
    out = {"checked_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "book": book, "ledger": {k: v for k, v in led.items() if not k.startswith("_")},
           "venue": venue if venue is not None else "미확인", "verdict": verdict, "reasons": why}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if verdict == "전환 가능" else 1


if __name__ == "__main__":
    sys.exit(main())
