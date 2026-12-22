"""단일 주문 실행기와 판정(D15 주문 관리 재설계안 1·3·4장).

세 원칙
1. 미확정 주문·불일치·청산 대기 중에는 계좌의 모든 위험 증가 주문을 막는다(같은 묶음의 다음 코인도).
2. 보냈다는 사실(DISPATCHING), 실제 체결량(FINAL_PENDING의 confirmed_lots), 장부 반영 완료(RECONCILED)를 따로 저장한다.
3. 시간·조회 횟수는 다시 조회하고 경보하는 데만 쓴다. 어떤 시간도 주문 결과를 확정하지 않는다.

판정 순서(코인마다)
- 응답이 사라진 주문(UNKNOWN)은 주문 고유 번호(cloid) 조회가 '종결 + 누적 체결량'을 줄 때만 FINAL_PENDING이 된다.
  그 전까지 그 코인은 범위(lo~hi)로만 안다. 다시 보내지 않는다.
- FINAL_PENDING 주문은 '마지막 확인 수량 + 확정 체결 합'이 완전한 포지션 조회와 같을 때 RECONCILED(장부 반영).
  조회가 다르면 기다린다(옛 조회일 수 있음). 우리 주문이 아닌 체결(수동·강제 청산)로 차이가 설명되면 외부 변동으로 기록하고 반영.
- 설명되지 않는 차이는 불일치로 남기고 경보, 위험 증가 금지(운영자 대조 도구 order_review로만 재판정).
"""
from __future__ import annotations

import inspect
import json
import os
import secrets
from datetime import datetime
from pathlib import Path

from .order_evidence import BadEvidence, lots, norm_fill, status_verdict
from .order_store import LIVE_PHASES, LedgerError, Store, now_iso

ALERT_MIN = (30, 120, 720)      # 처음 알림 뒤 다시 알리는 경과 분, 그 뒤는 12시간마다
CRASH_ENV = "PERP_TEST_CRASH_AT"


def _crash(point: str) -> None:
    """강제 종료 시험용(환경 변수로 지정한 경계에서 프로세스를 바로 끝낸다)."""
    if os.environ.get(CRASH_ENV) == point:
        os._exit(77)


def ledger_path(st: dict):
    f = st.get("_file")
    if not f:
        return ":memory:"
    p = Path(f)
    return p.with_name(p.stem + ".orders.sqlite")


def open_store(st: dict) -> Store:
    path = ledger_path(st)
    try:
        s = Store(path, st.get("account", "paper"), expect_id=st.get("ledger_id") if path != ":memory:" else None)
    except LedgerError:
        raise
    st["ledger_id"] = s.ledger_id
    if s.meta("legacy_old") is None:
        # 원장을 처음 연 순간(이 원장이 장부를 바꾸기 전)의 옛 미결과 장부 기대 수량을 보존. 그 뒤의 pending·exit는 이 원장 것.
        old, want = [], {}
        if s.state()["verified_at"] is None:
            if st.get("pending"):
                old.append("이전 정리 재시도(pending)")
            if st.get("settle") and "rev" not in st["settle"]:
                old.append("이전 주문 뒤 확인(settle)")
            if any((bk.get("exit") or {}) for bk in st.get("book", {}).values()):
                old.append("정리 중인 몫(exit)")
            for bk in st.get("book", {}).values():
                for part in ("hold", "exit"):
                    for c, h in (bk.get(part) or {}).items():
                        want[c] = want.get(c, 0.0) + float(h["qty"])
            for c, q in (st.get("orphan") or {}).items():
                want[c] = want.get(c, 0.0) + float(q)
        import json as _j
        with s.tx() as db:
            s.set_meta(db, "legacy_old", _j.dumps(old, ensure_ascii=False))
            s.set_meta(db, "legacy_book", _j.dumps(want))
            if old:
                s.set_meta(db, "legacy_src", _j.dumps({k: st.get(k) for k in ("pending", "settle", "book", "orphan")},
                                                      ensure_ascii=False, default=str)[:20000])
    if s.meta("atomic_reconcile") is None:
        # 8차 이전 원장: 주문 대조(RECONCILED)와 확정 수량이 따로 커밋돼 한쪽만 남았을 수 있음 → 운영자 대조 전 새 진입 금지
        old = s.db.execute("SELECT COUNT(*) FROM orders WHERE account=? AND phase='RECONCILED'", (s.account,)).fetchone()[0]
        with s.tx() as db:
            if old:
                s.set_meta(db, "legacy_review", f"8차 이전 원장, 대조된 주문 {old}건")
            s.set_meta(db, "atomic_reconcile", "1")
    return s


BOOK_KEYS = ("book", "killed", "flatten", "settle", "orphan", "book_seq")


def book_snapshot(st: dict) -> str:
    """원장에 같이 남기는 전략 장부(손절·정리 의도·전략 귀속). 재시작 때 JSON보다 새로우면 이것으로 되살린다."""
    import json
    return json.dumps({k: st.get(k) for k in BOOK_KEYS if k in st}, ensure_ascii=False, default=str)


def _accepts_cloid(fn) -> bool:
    try:
        return "cloid" in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


def _subset_sums(xs: list[int], cap: int = 12) -> set:
    """같은 ms 체결 중 일부만 지난 조회에 들어 있었을 때 가능한 '이번에 새로 들어온 양'. 너무 많으면 판단 안 함."""
    if len(xs) > cap:
        return set()
    out = {0}
    for x in xs:
        out |= {y + x for y in out}
    return out


class _Changed(Exception):
    """대조 결과를 쓰기 직전 원장이 바뀌었음(다른 실행 경로가 먼저 씀) — 이번 결과는 버린다."""


class Engine:
    def __init__(self, st: dict, b, t: datetime, note, store: Store | None = None):
        self.st, self.b, self.t, self._note = st, b, t, note
        self.store = store or open_store(st)
        self.dec: dict[str, int] = {}
        self.snap: dict[str, float] | None = None
        self.snap_time = None
        self.unresolved: dict[str, tuple[int, int]] = {}     # 결과를 모르는 주문이 있는 코인 → 가능한 수량 범위(lots)
        self.waiting: dict[str, tuple[int, int]] = {}        # 종결됐지만 조회가 아직 다름 → (조회, 기대)
        self.diff: dict[str, tuple[int, int]] = {}           # 설명 안 되는 차이 → (조회, 마지막 확인)
        self.fills_ok = False
        self.active_alerts: set[str] = set()

    # ------------------------------------------------------------ 기본
    def lot(self, c: str) -> float:
        return 10 ** -self.dec.get(c, 6)

    def now(self) -> str:
        return now_iso(self.t)

    def note(self, text: str) -> None:
        self._note(self.st, text)

    def verified(self) -> dict[str, int]:
        return {c: v[0] for c, v in self.store.state()["verified"].items()}

    def positions(self) -> dict[str, float]:
        """마지막으로 확인된 수량(장부 반영 기준)."""
        out = {}
        for c, (n, lot) in self.store.state()["verified"].items():
            if n:
                out[c] = round(n * lot, 10)
        return out

    def alert(self, key: str, text: str) -> None:
        """불일치 즉시, 그 뒤 30·120·720분, 그 뒤 12시간마다(재시작해도 처음 본 시각·단계는 원장에 남는다)."""
        self.active_alerts.add(key)
        stage, first = self.store.alert_stage(key, self.now())
        age = (self.t - datetime.fromisoformat(first)).total_seconds() / 60
        target = 1 + sum(age >= m for m in ALERT_MIN) + (int((age - 720) // 720) if age >= 1440 else 0)
        if target > stage:
            when = f"{int(age)}분째 " if age >= 1 else ""
            self.note(f"[확인 필요] {when}{text}")
            self.store.alert_set(key, target, text)

    # ------------------------------------------------------------ 새로 읽기
    def refresh(self) -> bool:
        """원장 복구 → 주문 상태 조회 → 체결 기록 → 포지션 조회 → 코인별 대조. 포지션 조회에 실패하면 False."""
        self.stale = ""
        self.unresolved, self.waiting, self.diff = {}, {}, {}
        self._recover()
        try:
            self.dec = dict(self.b.sz_decimals() or {})
        except Exception as e:  # noqa: BLE001
            self.alert("api:meta", f"종목 정보 조회 실패: {e}")
        self._statuses()
        self._close_zero()
        self._fills()
        if self.store.state()["verified_at"] is None:
            with self.store.tx() as db:
                if self.store.meta("boot_open"):     # 지난 시작 대조가 판정을 쓰기 전에 멈춤 → 자동 시작 금지
                    self.store.set_meta(db, "boot_crash", "1")
                self.store.set_meta(db, "boot_open", "1")
        try:
            snap = self.b.positions()
            if not isinstance(snap, dict):
                raise RuntimeError("포지션 응답 형식 이상")
            tf = getattr(self.b, "snapshot_time", None)
            self.snap_time = tf() if tf else None
        except Exception as e:  # noqa: BLE001
            self._boot_close()
            self.alert("api:positions", f"포지션 조회 실패 — 주문 결과 확인·새 진입을 미룸: {e}")
            self._finish_alerts()
            return False
        self.snap = snap
        try:
            self._reconcile(snap)
        except _Changed:
            self.stale = "대조하는 사이 주문 원장이 바뀜(다시 대조)"
        self._finish_alerts()
        return True

    def _finish_alerts(self) -> None:
        for k in self.store.alert_clear("", keep=self.active_alerts):
            if not k.startswith("api:"):
                self.note(f"확인됨: {k.split(':', 2)[-1]}")

    def _recover(self) -> None:
        """이전 실행기가 중간에 멈춘 흔적: PREPARED(호출 전이 보장됨) → 로컬 취소, DISPATCHING → 모름(조회만, 재전송 없음)."""
        for o in self.store.orders(("PREPARED", "DISPATCHING")):
            with self.store.tx() as db:
                if o["phase"] == "PREPARED":
                    self.store.move(db, o["cloid"], "PREPARED", "CANCELLED_LOCAL")
                    self.store.event(db, o["cloid"], "recover_prepared", self.now(), cause="보내기 전 멈춤 → 로컬 취소")
                else:
                    self.store.move(db, o["cloid"], "DISPATCHING", "UNKNOWN")
                    self.store.event(db, o["cloid"], "recover_dispatching", self.now(),
                                     cause="보내는 중 멈춤 → 체결됐을 수 있음(조회로만 확정)")

    def _statuses(self) -> None:
        f = getattr(self.b, "order_status", None)
        for o in self.store.orders(("UNKNOWN",)):
            ev = None
            if f is not None:
                try:
                    ev = f(o["cloid"])
                except Exception as e:  # noqa: BLE001
                    ev = None
                    self.alert(f"api:status:{o['coin']}", f"{o['coin']} 주문 상태 조회 실패: {e}")
            kind, filled, why = status_verdict(o, ev)
            with self.store.tx() as db:
                if kind == "final":
                    self.store.move(db, o["cloid"], "UNKNOWN", "FINAL_PENDING", confirmed_lots=filled,
                                    oid=str(ev.get("oid")) if ev.get("oid") is not None else o["oid"], last_check=self.now())
                    self.store.event(db, o["cloid"], "status_final", self.now(), evidence=ev, prev="UNKNOWN",
                                     new="FINAL_PENDING", cause=why)
                    stt = ev.get("status_time") if isinstance(ev, dict) else None
                    if isinstance(stt, int):
                        k = f"ft:{o['coin']}"
                        self.store.set_meta(db, k, str(max(int(self.store.meta(k) or 0), stt)))
                elif kind == "open":
                    db.execute("UPDATE orders SET confirmed_lots=?, last_check=? WHERE account=? AND cloid=?",
                               (filled, self.now(), self.store.account, o["cloid"]))
                elif kind == "bad":
                    db.execute("UPDATE orders SET last_check=?, note=? WHERE account=? AND cloid=?",
                               (self.now(), why[:200], self.store.account, o["cloid"]))
                    self.store.event(db, o["cloid"], "bad_evidence", self.now(), evidence=ev, cause=why)
                else:
                    db.execute("UPDATE orders SET last_check=? WHERE account=? AND cloid=?",
                               (self.now(), self.store.account, o["cloid"]))
            if kind == "final":
                _crash("status_recorded")
            if kind == "bad":
                self.alert(f"bad:{o['cloid']}", f"{o['coin']} 주문 조회 응답이 주문과 맞지 않음({why}) — 그 응답은 쓰지 않음")

    def _fills(self) -> None:
        f = getattr(self.b, "fills_since", None)
        if f is None:
            return
        self.fills_ok, self.fills_err = False, ""
        ast = self.store.state()
        live = self.store.orders(LIVE_PHASES)
        since = ast["last_verified_cursor"] or int(self.t.timestamp() * 1000)
        if live:
            since = min(since, min(int(datetime.fromisoformat(o["created_at"]).timestamp() * 1000) for o in live))
        try:
            raw = f(since - 3_600_000)                       # 1시간 겹쳐 읽고 고유 번호로 중복 제거
            if not isinstance(raw, list):
                raise RuntimeError("체결 기록 응답 형식 이상")
        except Exception as e:  # noqa: BLE001
            self.fills_err = str(e)[:160]
            return
        good, bad = [], []
        for r in raw:
            try:
                x = norm_fill(r, self.lot(str(r.get("coin"))))
            except BadEvidence as e:
                with self.store.tx() as db:
                    self.store.event(db, None, "bad_fill", self.now(), evidence=r, cause=str(e))
                bad.append(str(e))
                continue
            good.append(x)
        cur = ast["last_verified_cursor"]
        # 지난 확인 조회보다 앞선 체결은 그 조회에 들어 있음. 같은 밀리초는 시각만으로 모름 → 미반영으로 두고 수량으로 대조
        old = [x for x in good if cur is not None and x["t"] < cur]
        new = [x for x in good if not (cur is not None and x["t"] < cur)]
        self.store.add_fills(new, "venue")
        if old:   # 마지막 확인 조회 전에 일어난 체결은 그 조회에 들어 있었어야 함 — 늦게 처음 본 것이니 더 새 조회 한 번으로 확인
            hw = int(self.store.meta("snap_hwm") or cur)
            with self.store.tx() as db:
                for c in {x["coin"] for x in old if not self.store.db.execute(
                        "SELECT 1 FROM fills WHERE account=? AND coin=? AND tid=?", (self.store.account, x["coin"], x["tid"])
                ).fetchone()}:
                    self.store.set_meta(db, f"late:{c}", str(max(int(self.store.meta(f"late:{c}") or 0), hw)))
            for x in old:
                x["applied"] = 1
            with self.store.tx() as db:
                for x in old:
                    db.execute("INSERT OR IGNORE INTO fills(account, coin, tid, oid, cloid, lots, venue_time, source, applied) "
                               "VALUES(?,?,?,?,?,?,?,?,1)", (self.store.account, x["coin"], x["tid"], x["oid"],
                                                            x.get("cloid"), x["lots"], x["t"], "venue"))
        if bad:      # 식별할 수 없는 체결이 섞임: 격리하고 새 진입을 막는다(나머지는 정상 반영)
            self.alert("fills:bad", f"체결 기록에 식별할 수 없는 항목 {len(bad)}개 — 새 진입 금지, 확인 필요: {bad[0][:80]}")
            return
        self.fills_ok = True

    # ------------------------------------------------------------ 대조
    def _ours(self) -> tuple[set, set]:
        rows = self.store.orders()
        return {o["oid"] for o in rows if o["oid"]}, {o["cloid"] for o in rows}

    # ---- 조회 최신성(거래소 시각 기준)
    def _fresh(self, snap: dict) -> dict[str, str]:
        """이 포지션 조회를 대조에 써도 되는가. 코인별 보류 사유(전체 보류는 키 '*').
        - 거래소가 조회 시각을 주는데 없으면 최신성 입증 불가
        - 전에 받아들인 조회보다 시각이 앞이면(역행) 옛 조회
        - 이미 받은 체결(우리·외부 모두)보다 조회 시각이 앞이면 그 코인은 옛 조회"""
        out: dict[str, str] = {}
        if getattr(self.b, "snapshot_time", None) is None:
            return out                                   # 연습 브로커: 거래소 시각 없음(로컬 장부라 순서가 보장됨)
        if self.snap_time is None:
            out["*"] = "포지션 조회에 거래소 시각이 없음"
            return out
        hwm = int(self.store.meta("snap_hwm") or 0)
        if self.snap_time < hwm:
            out["*"] = f"포지션 조회 시각이 전에 받은 조회보다 앞(역행 {hwm - self.snap_time}ms)"
            return out
        dt = self.store.meta("diff_t")          # 불일치를 본 조회(원장에 저장 → 재시작해도 유지)
        if dt is not None and self.snap_time <= int(dt):
            out["*"] = "불일치를 본 조회보다 새 조회가 아님(같은 시각 재응답으로 풀지 않음)"
            return out
        known: dict[str, int] = {}
        for r in self.store.db.execute("SELECT coin, MAX(venue_time) AS t FROM fills WHERE account=? GROUP BY coin",
                                       (self.store.account,)):
            if r["t"] is not None:
                known[r["coin"]] = int(r["t"])
        for r in self.store.db.execute("SELECT k, v FROM meta WHERE k LIKE 'ft:%'"):
            c = r["k"][3:]
            known[c] = max(known.get(c, 0), int(r["v"]))
        for r in self.store.db.execute("SELECT k, v FROM meta WHERE k LIKE 'late:%'"):
            if self.snap_time <= int(r["v"]):
                out[r["k"][5:]] = "마지막 확인 조회보다 앞선 체결을 늦게 처음 받음 — 더 새 조회로 확인 전"
        for c, t in known.items():
            # 조회 시각이 체결·주문 종결 시각보다 '뒤'여야 그 사건이 들어 있다고 본다(같은 ms는 입증 안 됨)
            if t >= self.snap_time:
                out[c] = f"포지션 조회가 이미 받은 체결·주문 종결보다 오래됨({t - self.snap_time}ms, 같은 ms 포함)"
        return out

    def _reconcile(self, snap: dict) -> None:
        """코인별 대조. 변경 후보는 DB 밖에서 계산하고, 주문 RECONCILED 전환·외부 체결 반영 표시·확정 수량·
        확인 커서·사건을 한 쓰기 트랜잭션으로 함께 커밋한다(중간에 죽으면 전부 이전 상태)."""
        ast = self.store.state()
        stale = self._fresh(snap)
        if "*" in stale:
            self.stale = stale["*"]
            self.alert("snap:stale", f"{stale['*']} — 새 진입·정리 완료를 미룸(줄이기 전용 정리는 계속)")
            self._boot_close()
            return
        if ast["verified_at"] is None:
            if stale:
                self.stale = "; ".join(f"{c}: {w}" for c, w in sorted(stale.items()))
                self.alert("snap:stale", f"주문 원장 시작 대조를 미룸 — {self.stale}")
                self._boot_close()
                return
            self._baseline(snap)
            return
        ver = dict(ast["verified"])
        live = self.store.orders(LIVE_PHASES)
        oids, cloids = self._ours()
        changed = False
        cursor = self.snap_time or int(self.t.timestamp() * 1000)
        prev_cur = ast["last_verified_cursor"]
        moves, applied, events, notes = [], [], [], []
        coins = set(ver) | set(snap) | {o["coin"] for o in live} | {f["coin"] for f in self.store.fills(applied=0)} \
            | set(stale)
        for c in sorted(coins):
            lot = self.lot(c)
            base, vlot = ver.get(c, [0, lot])
            os_ = [o for o in live if o["coin"] == c]
            if any(abs(o["lot_size"] - lot) > lot * 1e-9 for o in os_) or (base and abs(vlot - lot) > lot * 1e-9):
                self.diff[c] = (0, base)
                self.alert(f"coin:{c}:lot", f"{c} 최소 주문 단위가 바뀜 — 자동 변환하지 않고 대조 필요")
                continue
            try:
                s = lots(snap.get(c, 0.0), lot)
            except BadEvidence as e:
                self.diff[c] = (0, base)
                self.alert(f"coin:{c}:snap", f"{c} 포지션 조회 값 이상: {e}")
                continue
            fin = [o for o in os_ if o["phase"] == "FINAL_PENDING"]
            unk = [o for o in os_ if o["phase"] != "FINAL_PENDING"]
            exp = base + sum(o["confirmed_lots"] or 0 for o in fin)
            if unk:
                lo = hi = exp
                for o in unk:
                    k = o["confirmed_lots"] or 0
                    q = o["side"] * o["qty_lots"]
                    lo, hi = lo + min(k, q), hi + max(k, q)
                if any(o["reduce_only"] for o in unk) and exp:        # 줄이기 전용은 0을 넘지 못한다
                    lo, hi = (max(lo, 0), hi) if exp > 0 else (lo, min(hi, 0))
                self.unresolved[c] = (lo, hi)
                kinds = "·".join(sorted({o["phase"] for o in unk}))
                self.alert(f"coin:{c}:unknown", f"{c} 주문 결과 확인 전({kinds}) — 가능한 수량 {lo * lot:g}~{hi * lot:g}, "
                                                f"조회 {s * lot:g}. 같은 주문을 다시 보내지 않고 주문 번호로 계속 조회")
                continue
            if c in stale:                                 # 이 코인은 옛 조회: 대조·확정하지 않음
                self.waiting[c] = (None, base)
                self.alert(f"coin:{c}:stale", f"{c} {stale[c]} — 장부 반영·새 진입·정리 완료를 미룸")
                continue
            after, edge = [], []
            if self.fills_ok:
                for f in self.store.fills(coin=c, applied=0):
                    if f["oid"] in oids or f["cloid"] in cloids:
                        continue                               # 우리 주문의 체결은 주문 쪽에서 셈(외부로 두 번 세지 않음)
                    if self.snap_time is not None and f["venue_time"] is not None and f["venue_time"] >= self.snap_time:
                        continue
                    # 지난 확인 조회와 같은 밀리초의 체결: 그 조회에 들었는지 시각만으로 모름 → 수량으로 둘 다 대조
                    (edge if prev_cur is not None and f["venue_time"] == prev_cur else after).append(f)
            blind = any(o["oid"] is None and o["confirmed_lots"] for o in fin)   # 우리 체결을 체결 기록에서 못 가려냄
            if blind:
                after, edge = [], []
            ext_a = sum(f["lots"] for f in after)
            ext_e = sum(f["lots"] for f in edge)
            # 지난 확인 조회와 같은 ms 체결은 그 조회에 일부·전부·하나도 안 들어 있었을 수 있다 → 수량이 맞는 경우가 있을 때만
            if s == exp + ext_a or (edge and (s == exp + ext_a + ext_e
                                             or (s - exp - ext_a) in _subset_sums([f["lots"] for f in edge]))):
                rows = after + edge
                for o in fin:
                    moves.append((o["cloid"], {"snapshot": s, "expected": exp}))
                for f in rows:
                    applied.append((c, f["tid"]))
                if s != exp:
                    events.append((c, "external", {"tids": [f["tid"] for f in rows]}, str(exp), str(s),
                                   "우리 주문이 아닌 체결(수동 주문·강제 청산 등)"))
                    notes.append(f"{c} 봇 밖의 체결로 포지션이 {exp * lot:g} → {s * lot:g} 바뀜(수동 주문·강제 청산 등) — 기록함")
                if s != base or c not in ver:
                    changed = True
                ver[c] = [s, lot]
            elif fin:
                self.waiting[c] = (s, exp)
                self.alert(f"coin:{c}:wait", f"{c} 주문은 끝났는데(확정 {exp * lot:g}) 포지션 조회는 {s * lot:g} — "
                                             f"조회가 맞을 때까지 장부 반영·새 진입을 미룸")
            else:
                self.diff[c] = (s, base)
                if self.store.meta(f"lot:{c}") is None:          # 운영자 대조(order_review accept)에 쓸 종목 단위
                    with self.store.tx() as db:
                        self.store.set_meta(db, f"lot:{c}", repr(lot))
                ext = ext_a + ext_e
                why = (f"봇 밖의 체결 기록 합 {ext * lot:+g}가 포지션 변화 {(s - exp) * lot:+g}와 맞지 않음" if after or edge
                       else "체결 기록으로 설명되지 않음")
                self.alert(f"coin:{c}:diff", f"{c} 포지션 조회 {s * lot:g}가 마지막 확인 {base * lot:g}와 다르거나 {why} — "
                                             f"새 진입 금지, 대조 필요(order_review)")
        ver = {c: v for c, v in ver.items() if v[0] or c in self.diff}
        kw = {"verified": ver, "verified_at": self.now()} if changed else {}
        clean = not (self.unresolved or self.waiting or self.diff)
        if clean:
            kw["last_verified_cursor"] = cursor          # 모든 코인이 맞을 때만 '여기까지 확인' 표시를 옮긴다
        if not (kw or moves or applied):
            self._hwm(self.snap_time)
            self._diff_mark()
            return
        with self.store.tx() as db:
            if self.store.state()["version"] != ast["version"]:
                raise _Changed()                         # 계산하는 사이 원장이 바뀜 → 전부 버리고 다음 조회에서 다시
            for cl, ev in moves:
                if not self.store.move(db, cl, "FINAL_PENDING", "RECONCILED", last_check=self.now()):
                    raise _Changed()
                self.store.event(db, cl, "reconciled", self.now(), prev="FINAL_PENDING", new="RECONCILED",
                                 evidence=ev, cursor=cursor)
            if moves:
                _crash("reconcile_moved")
            for c, tid in applied:
                db.execute("UPDATE fills SET applied=1 WHERE account=? AND coin=? AND tid=?", (self.store.account, c, tid))
            for c, kind, ev, prev, new, cause in events:
                self.store.event(db, c, kind, self.now(), evidence=ev, prev=prev, new=new, cause=cause, cursor=cursor)
            self.store.set_state(db, **kw) if kw else self.store.set_state(db, verified_at=ast["verified_at"])
            if self.snap_time is not None:
                self.store.set_meta(db, "snap_hwm", str(max(int(self.store.meta("snap_hwm") or 0), self.snap_time)))
            if moves:
                _crash("reconcile_precommit")
        if moves:
            _crash("reconcile_committed")
        self._diff_mark()
        for n in notes:
            self.note(n)

    def _boot_close(self) -> None:
        """시작 대조를 시도하지 않고 끝난 회차(조회 실패·최신성 보류): 시작 시도 표시만 지우고 조회 시각은 남김."""
        if self.store.meta("boot_open") is None:
            return
        with self.store.tx() as db:
            if self.snap_time is not None:
                self.store.set_meta(db, "snap_hwm", str(max(int(self.store.meta("snap_hwm") or 0), self.snap_time)))
            db.execute("DELETE FROM meta WHERE k='boot_open'")

    def _close_zero(self) -> None:
        """체결 0으로 끝난 것이 확인된 주문(명시적 거절·0 체결 종결)은 포지션에 영향이 없다 → 포지션 조회 없이 닫는다."""
        for o in self.store.orders(("FINAL_PENDING",)):
            if o["confirmed_lots"] == 0:
                with self.store.tx() as db:
                    if self.store.move(db, o["cloid"], "FINAL_PENDING", "RECONCILED", last_check=self.now()):
                        self.store.event(db, o["cloid"], "reconciled", self.now(), prev="FINAL_PENDING", new="RECONCILED",
                                         cause="체결 0으로 끝남(포지션 변화 없음)")

    def _hwm(self, t) -> None:
        if t is None:
            return
        if int(self.store.meta("snap_hwm") or 0) < t:
            with self.store.tx() as db:
                self.store.set_meta(db, "snap_hwm", str(t))

    def _diff_mark(self) -> None:
        """설명되지 않는 불일치를 본 조회 시각을 원장에 남긴다. 그보다 새 조회로만 풀린다(모든 코인이 맞을 때 지움)."""
        if self.snap_time is None:
            return
        with self.store.tx() as db:
            if self.diff:
                self.store.set_meta(db, "diff_t", str(max(int(self.store.meta("diff_t") or 0), self.snap_time)))
            elif not (self.unresolved or self.waiting):
                db.execute("DELETE FROM meta WHERE k='diff_t'")

    def _baseline(self, snap: dict) -> None:
        """원장을 처음 쓸 때: 장부(JSON)가 기대하는 수량과 거래소 조회가 같으면 그대로 시작점으로, 다르면 대조 필요.
        판정(일치·불일치)과 보호 정보(조회 시각, 불일치를 본 조회 시각, 종목 단위, 시작 시도 표시 해제)는
        마지막에 한 트랜잭션으로 쓴다 — 중간에 죽으면 '시작 시도 중' 표시가 남아 다음 실행이 자동 시작을 하지 않는다."""
        want: dict[str, float] = {}
        for bk in self.st.get("book", {}).values():
            for part in ("hold", "exit"):
                for c, h in (bk.get(part) or {}).items():
                    want[c] = want.get(c, 0.0) + float(h["qty"])
        for c, q in (self.st.get("orphan") or {}).items():
            want[c] = want.get(c, 0.0) + float(q)
        legacy = self.store.orders(("REVIEW",))
        old = json.loads(self.store.meta("legacy_old") or "[]")       # 원장을 처음 연 때 판정(open_store)
        if self.store.meta("boot_crash"):
            old = old + ["시작 대조 중 멈춘 기록"]
        coins = set(want) | set(snap)
        bad, ver, diff = [], {}, {}
        for c in coins:
            lot = self.lot(c)
            try:
                s = lots(snap.get(c, 0.0), lot)
                w = round(want.get(c, 0.0) / lot)
            except BadEvidence:
                bad.append(c)
                diff[c] = (0, 0)
                continue
            if s != w:
                bad.append(c)
            diff[c] = (s, w)
            if s:
                ver[c] = [s, lot]
        why = None
        if old:
            why = ("주문 원장 시작: 이전 방식의 미결이 남아 있음(" + ", ".join(old)
                   + ") — 새 진입 금지(전부 정리는 계속하되 완료는 미룸). 거래소 포지션·주문 내역을 보고 코인마다 "
                   "order_review accept <코인> --qty <거래소 수량, 0 포함>으로 대조")
            self.diff.update({c: diff[c] for c in coins})
        elif bad or legacy:
            why = ("주문 원장 시작: 장부와 거래소 포지션이 다름(" + ", ".join(sorted(bad))[:120]
                   + (", 이전 미확정 주문 있음" if legacy else "") + ") — 새 진입 금지, order_review accept로 대조")
            self.diff.update({c: diff[c] for c in bad})
        # 시작 대조 전(불일치로 막힌 동안)에 보낸 줄이기 전용 정리 주문: 결과가 끝났고 그 체결이 이 조회보다 앞이면
        # 이 조회에 이미 들어 있다 → 같은 트랜잭션에서 대조 완료. 결과를 모르는 주문이 있으면 시작 대조를 미룬다.
        inside = []
        if why is None:
            for o in self.store.orders(LIVE_PHASES):
                fs = [f for f in self.store.fills(coin=o["coin"])
                      if f["cloid"] == o["cloid"] or (o["oid"] and f["oid"] == o["oid"])]
                if o["phase"] != "FINAL_PENDING":
                    why = "주문 원장 시작 대조 전에 보낸 주문의 결과 확인 전 — 시작 대조를 미룸"
                elif not o["confirmed_lots"]:
                    inside.append(o)
                elif fs and sum(f["lots"] for f in fs) == o["confirmed_lots"] and self.snap_time is not None \
                        and all(f["venue_time"] is not None and f["venue_time"] < self.snap_time for f in fs):
                    inside.append(o)
                else:
                    why = f"{o['coin']} 시작 대조 전에 보낸 주문의 체결 기록 확인 전 — 시작 대조를 미룸"
                if why:
                    self.waiting[o["coin"]] = (None, 0)
                    break
        if why:
            self.alert("baseline", why)
        _crash("baseline_judged")
        with self.store.tx() as db:
            for c in coins:                                    # 운영자 대조(order_review accept)에 쓸 종목 단위
                self.store.set_meta(db, f"lot:{c}", repr(self.lot(c)))
            if self.snap_time is not None:
                self.store.set_meta(db, "snap_hwm", str(max(int(self.store.meta("snap_hwm") or 0), self.snap_time)))
                if self.diff:
                    self.store.set_meta(db, "diff_t", str(max(int(self.store.meta("diff_t") or 0), self.snap_time)))
            db.execute("DELETE FROM meta WHERE k='boot_open'")
            _crash("baseline_precommit")
            if why is not None:
                return
            for o in inside:
                if not self.store.move(db, o["cloid"], "FINAL_PENDING", "RECONCILED", last_check=self.now()):
                    raise _Changed()
                self.store.event(db, o["cloid"], "reconciled", self.now(), prev="FINAL_PENDING", new="RECONCILED",
                                 cause="시작 대조 조회에 이미 들어 있음(체결이 조회보다 앞)", cursor=self.snap_time)
            if self.snap_time is not None:      # 시작 조회보다 앞선 체결은 이 조회(=시작 수량)에 들어 있음
                db.execute("UPDATE fills SET applied=1 WHERE account=? AND applied=0 AND venue_time < ?",
                           (self.store.account, self.snap_time))
            db.execute("DELETE FROM meta WHERE k IN ('diff_t','boot_crash')")
            self.store.set_state(db, verified=ver, verified_at=self.now(),
                                 last_verified_cursor=self.snap_time or int(self.t.timestamp() * 1000))
            self.store.event(db, None, "baseline", self.now(), evidence=ver, cause="장부와 거래소 포지션 일치")

    # ------------------------------------------------------------ 차단 판단
    def coin_busy(self, c: str) -> bool:
        return c in self.unresolved or c in self.waiting or c in self.diff or bool(
            self.store.orders(LIVE_PHASES, coin=c))

    def clear(self) -> str:
        """위험 증가 주문을 막아야 하는 이유(없으면 빈 글). 계좌 전체 단위."""
        ast = self.store.state()
        if self.st.get("killed") or ast["killed"]:
            return "정지"
        if self.st.get("flatten") or ast["flatten"]:
            return "전부 정리 확인 전"
        if self.snap is None:
            return "포지션 조회 전"
        if ast["verified_at"] is None:
            return "주문 원장 시작 대조 전"
        if self.stale:
            return f"포지션 조회 최신성 확인 전: {self.stale}"
        legacy = self.store.meta("legacy_review")
        if legacy:
            return f"이전 판 주문 원장 대조 필요({legacy}) — order_review review-ok"
        if getattr(self.b, "fills_since", None) is not None and not self.fills_ok:
            return "체결 기록 확인 전" + (f"({self.fills_err})" if getattr(self, "fills_err", "") else "")
        busy = sorted(set(self.unresolved) | set(self.waiting) | set(self.diff)
                      | {o["coin"] for o in self.store.orders(LIVE_PHASES)})
        if busy:
            return "주문 결과·포지션 확인 전: " + ", ".join(busy[:6])
        if self.store.exits():
            return "청산 요청 진행 중"
        return ""

    # ------------------------------------------------------------ 보내기
    def send(self, coin: str, q: float, reduce_only: bool, intent: str, kind: str, strategy: str | None = None,
             reason: str = "", leg: str = "0", plan_rev: int | None = None, base: int | None = None) -> dict | None:
        """원장에 먼저 적고(PREPARED) → 보내기 직전 다시 확인하고 DISPATCHING → 한 번만 호출 → 응답 기록.
        같은 의도(intent)는 두 번 보내지 않는다. 반환: {got, state} 또는 None(안 보냄)."""
        lot = self.lot(coin)
        try:
            n = lots(q, lot)
        except BadEvidence as e:
            self.note(f"{coin} 주문 수량 이상으로 보내지 않음: {e}")
            return None
        if not n:
            return None
        if not self.store.writer():
            self.alert("writer", "다른 실행기가 주문 원장을 쓰고 있음 — 이 프로세스는 주문을 보내지 않음")
            return None
        side = 1 if n > 0 else -1
        ast = self.store.state()
        epoch = ast["epoch"]
        cloid = "0x" + secrets.token_hex(16)
        have = ast["verified"].get(coin, [0, lot])[0]
        if base is None:
            base = have
        with self.store.tx() as db:
            if self.store.intent_exists(intent):
                prev = [o for o in self.store.orders() if o["intent_id"] == intent and o["phase"] != "CANCELLED_LOCAL"]
                # 줄이기 전용만: 앞 시도가 모두 '체결 0 확정'(거절 등)이면 같은 의도를 새 시도로(10회까지). 늘리는 주문은 다시 안 냄
                if not (reduce_only and len(prev) < 10
                        and all(o["phase"] == "RECONCILED" and o["confirmed_lots"] == 0 for o in prev)):
                    return None
            # 전략 장부(JSON)를 주문과 같은 트랜잭션으로 원장에 남긴다: 손절·정리 결정이 주문보다 먼저 영구 저장됨
            self.st["book_seq"] = int(self.st.get("book_seq") or 0) + 1
            self.store.set_state(db, book_json=book_snapshot(self.st))
            seq = db.execute("SELECT COUNT(*) FROM orders WHERE account=? AND intent_id=?",
                             (self.store.account, intent)).fetchone()[0]
            db.execute("INSERT INTO orders(account, cloid, intent_id, leg, seq, epoch, coin, side, qty_lots, lot_size, "
                       "reduce_only, baseline_lots, phase, kind, strategy, reason, created_at) "
                       "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'PREPARED',?,?,?,?)",
                       (self.store.account, cloid, intent, leg, seq, epoch, coin, side, abs(n), lot, int(reduce_only),
                        base, kind, strategy, reason[:200], self.now()))
        _crash("prepared")
        with self.store.tx() as db:
            cur = self.store.state()
            ok = cur["epoch"] == epoch and (reduce_only or not (cur["killed"] or cur["flatten"] or self.st.get("killed")
                                                                 or self.st.get("flatten")))
            if ok and not reduce_only:      # 늘리는 주문: 계획 번호·계획 때 확정 수량이 그대로여야(오래된 계획 폐기)
                ok = (plan_rev is None or cur["plan_rev"] == plan_rev) and \
                    cur["verified"].get(coin, [0, lot])[0] == base and not self.store.orders(
                        ("DISPATCHING", "UNKNOWN", "REVIEW"))
            if not ok or not self.store.move(db, cloid, "PREPARED", "DISPATCHING"):
                self.store.move(db, cloid, "PREPARED", "CANCELLED_LOCAL")
                self.store.event(db, cloid, "cancel_local", self.now(), cause="보내기 직전 정지·정리 요청·세대·계획 변경")
                cancelled = True
            else:
                cancelled = False
        if cancelled:
            return {"got": 0.0, "state": "CANCELLED_LOCAL", "err": None, "cloid": cloid}
        _crash("dispatching")
        fn = self.b.reduce if reduce_only else self.b.order
        try:
            self.b.last_oid = None
        except Exception:  # noqa: BLE001
            pass
        err = None
        try:
            got = fn(coin, n * lot, cloid=cloid) if _accepts_cloid(fn) else fn(coin, n * lot)
        except Exception as e:  # noqa: BLE001
            got, err = None, e
        _crash("sent")
        from .live import NoPosition, NotSent, Rejected          # 순환 참조 피하기
        if isinstance(err, NotSent):                    # 주문 전 준비 실패: 거래소로 나가지 않음
            with self.store.tx() as db:
                self.store.move(db, cloid, "DISPATCHING", "CANCELLED_LOCAL", last_check=self.now())
                self.store.event(db, cloid, "not_sent", self.now(), cause=str(err)[:200])
            return {"got": 0.0, "state": "CANCELLED_LOCAL", "err": err, "cloid": cloid}
        state = "UNKNOWN"
        filled = None
        if err is None:
            try:
                g = lots(got, lot)
                if g and (g * side < 0 or abs(g) > abs(n)):
                    raise BadEvidence(f"체결 {got}가 주문 {n * lot}와 방향·크기가 맞지 않음")
                filled, state = g, "FINAL_PENDING"
            except BadEvidence as e:
                err = e
        elif isinstance(err, (Rejected, NoPosition)):
            filled, state = 0, "FINAL_PENDING"                # 거래소가 이 주문을 분명히 거절: 체결 0
        # 그 밖(시간 초과·연결 끊김·응답 해석 실패·ValueError)은 체결됐을 수 있음 → UNKNOWN, 같은 cloid로 조회만
        oid = getattr(self.b, "last_oid", None)
        with self.store.tx() as db:
            self.store.move(db, cloid, "DISPATCHING", state, confirmed_lots=filled,
                            oid=None if oid is None else str(oid), last_check=self.now())
            self.store.event(db, cloid, "response", self.now(), prev="DISPATCHING", new=state,
                             evidence={"got": got, "err": None if err is None else str(err)[:200]})
        _crash("recorded")
        return {"got": None if filled is None else filled * lot, "state": state, "err": err, "cloid": cloid}

    def live_orders(self, coin: str | None = None) -> list[dict]:
        return self.store.orders(LIVE_PHASES, coin=coin)


__all__ = ["Engine", "open_store", "ledger_path", "LedgerError"]
