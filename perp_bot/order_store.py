"""계좌별 주문 원장(SQLite, 운영 PC의 로컬 디스크 — Drive에 동기화하지 않는다).

- 주문(orders): 보내기 전에 PREPARED로 커밋 → 보내기 직전 DISPATCHING으로 조건부 갱신(한 실행기만) → 응답·조회 결과로
  FINAL_PENDING(종결·누적 체결 확정) → 완전한 포지션 조회와 맞으면 RECONCILED. 응답을 모르면 UNKNOWN, 모순은 REVIEW.
- 체결(fills): 거래소 체결 고유 번호(tid)로 중복 제거. 우리 주문이 아닌 체결은 외부 변동(수동 주문·강제 청산)으로 따로 센다.
- 청산 요청(exits), 명령(commands, 같은 명령 ID 한 번만), 사건(events), 경보 단계(alerts)도 함께 저장한다.
- 실행기 잠금은 운영체제 파일 잠금(프로세스가 죽으면 풀림). 시간이 지났다고 살아 있는 실행기의 잠금을 빼앗지 않는다.
- 원장이 손상됐거나, 장부(JSON)는 원장이 있었다고 하는데 파일이 없으면 빈 계좌로 새로 만들지 않고 LedgerError.
"""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

PHASES = ("PREPARED", "DISPATCHING", "UNKNOWN", "FINAL_PENDING", "RECONCILED", "REVIEW", "CANCELLED_LOCAL")
LIVE_PHASES = ("DISPATCHING", "UNKNOWN", "FINAL_PENDING", "REVIEW")     # 아직 장부에 반영 안 된 주문

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS account_state(
  account TEXT PRIMARY KEY, mode TEXT, killed TEXT, flatten TEXT, epoch INTEGER NOT NULL DEFAULT 0,
  plan_rev INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL DEFAULT 0,
  verified TEXT NOT NULL DEFAULT '{}', verified_at TEXT, last_verified_cursor INTEGER, book_json TEXT);
CREATE TABLE IF NOT EXISTS commands(
  account TEXT NOT NULL, cmd_id TEXT NOT NULL, kind TEXT, received_at TEXT, outcome TEXT,
  PRIMARY KEY(account, cmd_id));
CREATE TABLE IF NOT EXISTS orders(
  account TEXT NOT NULL, cloid TEXT NOT NULL, intent_id TEXT NOT NULL, leg TEXT NOT NULL, seq INTEGER NOT NULL,
  epoch INTEGER NOT NULL, coin TEXT NOT NULL, side INTEGER NOT NULL CHECK(side IN (-1, 1)),
  qty_lots INTEGER NOT NULL CHECK(qty_lots > 0), lot_size REAL NOT NULL CHECK(lot_size > 0),
  reduce_only INTEGER NOT NULL, baseline_lots INTEGER, phase TEXT NOT NULL, oid TEXT, confirmed_lots INTEGER,
  kind TEXT, strategy TEXT, reason TEXT, created_at TEXT NOT NULL, last_check TEXT, note TEXT,
  PRIMARY KEY(account, cloid), UNIQUE(account, intent_id, leg, seq));
CREATE TABLE IF NOT EXISTS fills(
  account TEXT NOT NULL, coin TEXT NOT NULL, tid TEXT NOT NULL, oid TEXT, cloid TEXT, lots INTEGER NOT NULL,
  venue_time INTEGER, source TEXT, applied INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(account, coin, tid));
CREATE TABLE IF NOT EXISTS exits(
  account TEXT NOT NULL, exit_id TEXT NOT NULL, scope TEXT NOT NULL, coin TEXT, strategy TEXT, target_lots INTEGER,
  remaining_lots INTEGER, phase TEXT NOT NULL, origin_epoch INTEGER, reason TEXT, created_at TEXT, done_at TEXT,
  PRIMARY KEY(account, exit_id));
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL, ref TEXT, event_type TEXT NOT NULL,
  observed_at TEXT, venue_cursor INTEGER, evidence TEXT, prev TEXT, new TEXT, cause TEXT);
CREATE TABLE IF NOT EXISTS alerts(
  account TEXT NOT NULL, key TEXT NOT NULL, first_seen TEXT NOT NULL, stage INTEGER NOT NULL DEFAULT 0, text TEXT,
  PRIMARY KEY(account, key));
"""

_MEM: dict[str, sqlite3.Connection] = {}


class LedgerError(RuntimeError):
    """원장을 믿을 수 없음(손상·누락·다른 실행기). 위험 증가 금지, 경보 유지."""


class _FileLock:
    """운영체제 파일 잠금(비차단). 프로세스가 끝나면 저절로 풀린다."""

    def __init__(self, path: Path):
        self.path, self.fh = path, None

    def acquire(self) -> bool:
        self.fh = open(self.path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            self.fh.close()
            self.fh = None
            return False

    def release(self) -> None:
        if not self.fh:
            return
        try:
            if os.name == "nt":
                import msvcrt
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fh.fileno(), fcntl.LOCK_UN)
        finally:
            self.fh.close()
            self.fh = None


class Store:
    def __init__(self, path, account: str, expect_id: str | None = None):
        self.account = account
        self.path = path
        self.lock = None
        if path == ":memory:":
            self.db = _MEM.get(account)
            if self.db is None:
                self.db = _MEM[account] = sqlite3.connect(":memory:", isolation_level=None)
        else:
            path = Path(path)
            if expect_id and not path.exists():
                raise LedgerError(f"주문 원장 파일이 없음({path.name}) — 빈 계좌로 새로 만들지 않음")
            path.parent.mkdir(parents=True, exist_ok=True)
            self.db = None
            try:
                self.db = sqlite3.connect(str(path), isolation_level=None, timeout=30)
                ok = self.db.execute("PRAGMA integrity_check").fetchone()[0]
                if ok != "ok":
                    raise LedgerError(f"주문 원장 손상: {ok}")
            except (sqlite3.DatabaseError, LedgerError) as e:
                if self.db is not None:      # 손상 파일을 붙잡고 있지 않게(윈도우 파일 잠금)
                    self.db.close()
                raise e if isinstance(e, LedgerError) else LedgerError(f"주문 원장을 열 수 없음: {e}") from e
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript(SCHEMA)
        lid = self.meta("ledger_id")
        if lid is None:
            if expect_id:
                self._fail()
                raise LedgerError("주문 원장이 비어 있음(장부는 원장이 있었다고 함) — 빈 계좌로 새로 만들지 않음")
            lid = uuid.uuid4().hex
            self.db.execute("INSERT INTO meta VALUES('ledger_id', ?)", (lid,))
        elif expect_id and lid != expect_id:
            self._fail()
            raise LedgerError("다른 주문 원장 파일(장부와 번호가 다름) — 계정 전환·파일 교체로 보고 멈춤")
        self.ledger_id = lid
        self.db.execute("INSERT OR IGNORE INTO account_state(account) VALUES(?)", (account,))

    # ---- 잠금·트랜잭션
    def writer(self) -> bool:
        """계좌당 하나의 실행기만 주문을 보낸다."""
        if self.path == ":memory:" or self.lock is not None:
            return True
        lk = _FileLock(Path(str(self.path) + ".lock"))
        if not lk.acquire():
            return False
        self.lock = lk
        return True

    def _fail(self) -> None:
        if self.path != ":memory:":
            self.db.close()

    def close(self) -> None:
        if self.lock:
            self.lock.release()
            self.lock = None
        if self.path != ":memory:":
            self.db.close()

    @contextmanager
    def tx(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield self.db
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    def set_meta(self, db, k: str, v: str) -> None:
        db.execute("INSERT OR REPLACE INTO meta VALUES(?, ?)", (k, v))

    def meta(self, k: str):
        r = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return r[0] if r else None

    # ---- 계좌 상태
    def state(self) -> dict:
        r = dict(self.db.execute("SELECT * FROM account_state WHERE account=?", (self.account,)).fetchone())
        r["verified"] = json.loads(r["verified"] or "{}")
        return r

    def set_state(self, db, **kw) -> None:
        if "verified" in kw:
            kw["verified"] = json.dumps(kw["verified"], sort_keys=True)
        cols = ", ".join(f"{k}=?" for k in kw)
        db.execute(f"UPDATE account_state SET {cols}, version=version+1 WHERE account=?", (*kw.values(), self.account))

    # ---- 주문
    def orders(self, phases=None, coin: str | None = None) -> list[dict]:
        q, a = "SELECT * FROM orders WHERE account=?", [self.account]
        if phases:
            q += f" AND phase IN ({','.join('?' * len(phases))})"
            a += list(phases)
        if coin:
            q += " AND coin=?"
            a.append(coin)
        return [dict(r) for r in self.db.execute(q + " ORDER BY created_at, seq", a)]

    def order(self, cloid: str) -> dict | None:
        r = self.db.execute("SELECT * FROM orders WHERE account=? AND cloid=?", (self.account, cloid)).fetchone()
        return dict(r) if r else None

    def intent_exists(self, intent_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM orders WHERE account=? AND intent_id=? AND phase!='CANCELLED_LOCAL'",
                               (self.account, intent_id)).fetchone() is not None

    def move(self, db, cloid: str, frm, to: str, **kw) -> bool:
        """조건부 상태 전환(지금 상태가 frm 중 하나일 때만). 성공하면 True."""
        frm = (frm,) if isinstance(frm, str) else tuple(frm)
        sets = ", ".join(["phase=?"] + [f"{k}=?" for k in kw])
        cur = db.execute(f"UPDATE orders SET {sets} WHERE account=? AND cloid=? AND phase IN ({','.join('?' * len(frm))})",
                         (to, *kw.values(), self.account, cloid, *frm))
        return cur.rowcount == 1

    # ---- 사건·경보·명령
    def event(self, db, ref, kind: str, observed_at: str, evidence=None, prev=None, new=None, cause=None, cursor=None):
        db.execute("INSERT INTO events(account, ref, event_type, observed_at, venue_cursor, evidence, prev, new, cause) "
                   "VALUES(?,?,?,?,?,?,?,?,?)", (self.account, ref, kind, observed_at, cursor,
                                                 None if evidence is None else json.dumps(evidence, ensure_ascii=False, default=str),
                                                 prev, new, cause))

    def events(self, kind: str | None = None) -> list[dict]:
        q, a = "SELECT * FROM events WHERE account=?", [self.account]
        if kind:
            q += " AND event_type=?"
            a.append(kind)
        return [dict(r) for r in self.db.execute(q + " ORDER BY id", a)]

    def alert_stage(self, key: str, now_iso: str) -> tuple[int, str]:
        """(지금까지 보낸 단계, 처음 본 시각). 처음이면 기록."""
        with self.tx() as db:
            db.execute("INSERT OR IGNORE INTO alerts(account, key, first_seen, stage) VALUES(?,?,?,0)",
                       (self.account, key, now_iso))
            r = db.execute("SELECT stage, first_seen FROM alerts WHERE account=? AND key=?", (self.account, key)).fetchone()
        return r[0], r[1]

    def alert_set(self, key: str, stage: int, text: str) -> None:
        with self.tx() as db:
            db.execute("UPDATE alerts SET stage=?, text=? WHERE account=? AND key=?", (stage, text, self.account, key))

    def alert_clear(self, prefix: str = "", keep=()) -> list[str]:
        """prefix로 시작하고 keep에 없는 경보를 지운다(해결됨). 지운 키 목록."""
        rows = [r[0] for r in self.db.execute("SELECT key FROM alerts WHERE account=? AND key LIKE ?",
                                              (self.account, prefix + "%")) if r[0] not in keep]
        if rows:
            with self.tx() as db:
                db.executemany("DELETE FROM alerts WHERE account=? AND key=?", [(self.account, k) for k in rows])
        return rows

    def alerts(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM alerts WHERE account=? ORDER BY first_seen", (self.account,))]

    def command(self, cmd_id: str, kind: str, now_iso: str) -> str | None:
        """같은 명령 ID는 한 번만. 처음이면 None, 이미 받았으면 그때 결과(진행 중이면 '처리 중')."""
        with self.tx() as db:
            r = db.execute("SELECT outcome FROM commands WHERE account=? AND cmd_id=?", (self.account, cmd_id)).fetchone()
            if r:
                return r[0] or "처리 중"
            db.execute("INSERT INTO commands VALUES(?,?,?,?,NULL)", (self.account, cmd_id, kind, now_iso))
        return None

    def command_done(self, cmd_id: str, outcome: str) -> None:
        with self.tx() as db:
            db.execute("UPDATE commands SET outcome=? WHERE account=? AND cmd_id=?", (outcome[:500], self.account, cmd_id))

    # ---- 체결
    def add_fills(self, fills: list[dict], source: str) -> int:
        n = 0
        with self.tx() as db:
            for f in fills:
                n += db.execute("INSERT OR IGNORE INTO fills(account, coin, tid, oid, cloid, lots, venue_time, source) "
                                "VALUES(?,?,?,?,?,?,?,?)", (self.account, f["coin"], f["tid"], f["oid"], f.get("cloid"),
                                                           f["lots"], f["t"], source)).rowcount
        return n

    def fills(self, coin: str | None = None, applied: int | None = None) -> list[dict]:
        q, a = "SELECT * FROM fills WHERE account=?", [self.account]
        if coin:
            q += " AND coin=?"
            a.append(coin)
        if applied is not None:
            q += " AND applied=?"
            a.append(applied)
        return [dict(r) for r in self.db.execute(q + " ORDER BY venue_time, tid", a)]

    # ---- 청산 요청
    def exits(self, phases=("ACTIVE", "DUST", "REVIEW")) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            f"SELECT * FROM exits WHERE account=? AND phase IN ({','.join('?' * len(phases))}) ORDER BY created_at",
            (self.account, *phases))]


def now_iso(t: datetime) -> str:
    return t.isoformat(timespec="seconds")
