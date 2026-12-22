"""주문 관리 시험용 가짜 거래소. 실제 수량(truth)·주문 기록·체결 기록을 따로 보관하고, 조회마다 따로 늦출 수 있다.
실브로커·외부 네트워크는 쓰지 않는다. 상태를 JSON 파일에 둘 수 있어(path) 자식 프로세스 강제 종료 시험에서도 부모가 보관한다."""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

from perp_bot import live

T0 = datetime(2026, 12, 21, 3, 0, tzinfo=timezone.utc)
MIDS = {"LINK": 20.0, "ETH": 100.0, "BTC": 50000.0}
DEC = {"LINK": 1, "ETH": 3, "BTC": 5}


class Venue:
    """knobs
    - pos_lag: 포지션 조회가 몇 분 전 상태를 보여 주나 / fills_lag: 체결 기록이 몇 분 늦게 보이나
    - status_lag: 주문 상태 조회가 몇 분 뒤부터 보이나(그 전엔 None) / status_fn: 상태 응답을 바꿔치기(cloid, 진짜 응답, 분) → 응답
    - lose: 다음 n개 주문은 체결 뒤 응답 유실 / frac: 다음 주문들의 체결 비율 목록 / liquidity: 한 번에 체결되는 최대 수량
    - reject: 다음 n개 주문 거절 / late: {cloid: (분, 수량)} 늦게 체결(상태는 그때까지 open)
    - garble: 다음 n개 주문은 체결된 뒤 응답 본문이 깨짐(SDK가 돌려주는 {"error": "Could not parse JSON…"}을 실제 파서로 해석)"""

    live = False

    def __init__(self, pos=None, path: Path | None = None, **kw):
        self.path = path
        self.s = {"truth": dict(pos or {}), "hist": [[0, dict(pos or {})]], "orders": {}, "fills": [], "seq": 0,
                  "clock": 0, "pos_lag": 0, "fills_lag": 0, "status_lag": 0, "lose": 0, "frac": [], "liquidity": None,
                  "reject": 0, "sent": [], "late": {}, "pos_fail": 0, "fills_down": False, "status_down": False,
                  "garble": 0}
        self.s.update(kw)
        self.status_fn = None
        self.last_oid = None
        if path and Path(path).exists():
            self.s = json.loads(Path(path).read_text())
        self._save()

    # ---- 파일 보관(강제 종료 시험)
    def _save(self):
        if self.path:
            Path(self.path).write_text(json.dumps(self.s))

    def _load(self):
        if self.path and Path(self.path).exists():
            self.s = json.loads(Path(self.path).read_text())

    @property
    def clock(self):
        return self.s["clock"]

    def at(self, minute: int):
        self._load()
        self.s["clock"] = minute
        self._settle_late()
        self._save()

    def t(self) -> datetime:
        return T0 + timedelta(minutes=self.clock)

    def __getattr__(self, k):
        if k in ("s", "path", "status_fn", "last_oid"):
            raise AttributeError(k)
        if k in self.__dict__.get("s", {}):
            return self.s[k]
        raise AttributeError(k)

    def set(self, **kw):
        self._load()
        self.s.update(kw)
        self._save()

    # ---- 거래소 동작
    def _ms(self, minute=None):
        return int((T0 + timedelta(minutes=self.clock if minute is None else minute)).timestamp() * 1000)

    def _fill(self, coin, q, oid):
        if not q:
            return
        tr = self.s["truth"]
        tr[coin] = round(tr.get(coin, 0.0) + q, 8)
        if not tr[coin]:
            del tr[coin]
        self.s["hist"].append([self.clock, dict(tr)])
        self.s["seq"] += 1
        self.s["fills"].append({"tid": f"t{self.s['seq']}", "oid": oid, "coin": coin, "side": "B" if q > 0 else "A",
                                "sz": abs(q), "time": self._ms(), "minute": self.clock})

    def _settle_late(self):
        for cl, (m, q) in list(self.s["late"].items()):
            if self.clock >= m:
                o = self.s["orders"][cl]
                self._fill(o["coin"], q, o["oid"])
                o["filled"] = round(o["filled"] + abs(q), 8)
                o["status"] = "filled"
                del self.s["late"][cl]

    def _send(self, coin, dq, cloid, reduce):
        self._load()
        self.s["seq"] += 1
        oid = 1000 + self.s["seq"]
        self.last_oid = oid
        o = {"status": "filled", "coin": coin, "side": "B" if dq > 0 else "A", "orig": abs(dq), "filled": 0.0,
             "oid": oid, "minute": self.clock, "reduce": reduce}
        if cloid:
            self.s["orders"][cloid] = o
        self.s["sent"].append([coin, dq, reduce, cloid, self.clock])
        if self.s["reject"]:
            self.s["reject"] -= 1
            o["status"] = "rejected"
            self._save()
            raise live.Rejected(f"{coin} 주문 거절")
        have = self.s["truth"].get(coin, 0.0)
        if reduce and (not have or have * dq >= 0):
            o["status"] = "reduceOnlyCanceled"
            self._save()
            raise live.NoPosition(f"{coin} Reduce only order would increase position")
        q = dq
        if reduce:
            q = math.copysign(min(abs(dq), abs(have)), dq)
        if self.s["frac"]:
            q *= self.s["frac"].pop(0)
        if self.s["liquidity"] is not None:
            q = math.copysign(min(abs(q), self.s["liquidity"]), q)
        q = round(q, 8)
        late = self.s.get("late_next")
        if late:
            self.s["late_next"] = None
            o["status"] = "open"
            self.s["late"][cloid] = [self.clock + late[0], math.copysign(late[1], dq)]
            q = 0.0
        self._fill(coin, q, oid)
        o["filled"] = abs(q)
        if o["status"] == "filled" and abs(q) < abs(dq):
            o["status"] = "canceled"            # IOC 나머지 취소
        lost = self.s["lose"] > 0
        if lost:
            self.s["lose"] -= 1
        garbled = not lost and self.s.get("garble", 0) > 0
        if garbled:
            self.s["garble"] -= 1
        self._save()
        if lost:
            raise TimeoutError("응답 유실")
        if garbled:     # 공식 SDK api.py: HTTP 200인데 JSON 해석 실패 → 이 사전을 그대로 돌려줌
            return live._filled(coin, {"error": "Could not parse JSON: <html>502 Bad Gateway</html>"}, dq, single=True)
        return q

    def order(self, coin, dq, cloid=None):
        return self._send(coin, dq, cloid, False)

    def reduce(self, coin, dq, cloid=None):
        return self._send(coin, dq, cloid, True)

    def order_status(self, cloid):
        self._load()
        o = self.s["orders"].get(cloid)
        if self.s["status_down"]:
            raise TimeoutError("상태 조회 실패")
        if o is None or self.clock < o["minute"] + self.s["status_lag"]:
            real = None
        else:
            real = {k: o[k] for k in ("status", "coin", "side", "orig", "filled", "oid")}
        return self.status_fn(cloid, real, self.clock) if self.status_fn else real

    def positions(self):
        self._load()
        if self.s["pos_fail"]:
            self.s["pos_fail"] -= 1
            self._save()
            raise TimeoutError("포지션 조회 실패")
        m = self.clock - self.s["pos_lag"]
        snap = self.s["hist"][0][1]
        for when, p in self.s["hist"]:
            if when <= m:
                snap = p
        return dict(snap)

    def snapshot_time(self):
        return self._ms(self.clock - self.s["pos_lag"])

    def fills_since(self, ms):
        self._load()
        if self.s["fills_down"]:
            raise TimeoutError("체결 기록 실패")
        m = self.clock - self.s["fills_lag"]
        return [dict(f) for f in self.s["fills"] if f["minute"] <= m and f["time"] >= ms]

    def external(self, coin, q):
        """봇 밖의 체결(수동 주문·강제 청산)."""
        self._load()
        self.s["seq"] += 1
        self._fill(coin, q, 9000 + self.s["seq"])
        self._save()

    def equity(self):
        return 1000.0

    def mids(self):
        return dict(MIDS)

    def tradable(self):
        return set(MIDS)

    def sz_decimals(self):
        return dict(DEC)

    def save(self):
        pass

    # ---- 시험 보조
    def opens(self, coin=None):
        return [x for x in self.s["sent"] if not x[2] and (coin is None or x[0] == coin)]

    def reduces(self, coin=None):
        return [x for x in self.s["sent"] if x[2] and (coin is None or x[0] == coin)]


def state(tmp: Path, hold=None, strat="d15", usd=1000.0, extra=None):
    """전략 장부 상태(파일에 저장된 것처럼 _file 포함)."""
    st = live.load_state(tmp / "live_state.json", account="paper")
    st.update(start_equity=1000.0, last_day="", cfg={strat: live.default_cfg(usd)})
    st["book"] = {strat: {"start": usd, "val": usd, "peak": usd, "off": None,
                          "hold": {c: {"qty": q, "entry": MIDS[c], "px": MIDS[c]} for c, q in (hold or {}).items()}}}
    for k, (u, h) in (extra or {}).items():
        st["cfg"][k] = live.default_cfg(u)
        st["book"][k] = {"start": u, "val": u, "peak": u, "off": None,
                         "hold": {c: {"qty": q, "entry": MIDS[c], "px": MIDS[c]} for c, q in h.items()}}
    live.save_state(st, tmp / "live_state.json")
    return live.load_state(tmp / "live_state.json", account="paper")


def plans(w, strat="d15"):
    return {"asof": "2026-12-20", "btc_up": True, "strats": {strat: {"name": strat, "stats": {}, "weights": w}}}


class Bot:
    """분 단위 운용 흉내: 매 분 reconcile, 차례가 되고 막히지 않았으면 rebalance. 재시작은 상태 파일을 다시 읽는 것."""

    def __init__(self, tmp: Path, venue: Venue, monkeypatch, w=None, strat="d15"):
        self.tmp, self.v, self.w, self.strat = tmp, venue, w, strat
        self.mp = monkeypatch
        self.st = live.load_state(tmp / "live_state.json", account="paper")
        self.peak = 0.0
        self.done_truth = []
        monkeypatch.setattr(live, "now", lambda: self.v.t())

    def restart(self):
        live.save_state(self.st, self.tmp / "live_state.json")
        self.st = live.load_state(self.tmp / "live_state.json", account="paper")

    def crash(self):
        """프로세스가 장부(JSON)를 저장하지 못하고 죽음: 마지막으로 저장된 파일에서 다시 시작."""
        self.st = live.load_state(self.tmp / "live_state.json", account="paper")

    def tick(self, minute: int, rebal: bool = True):
        self.v.at(minute)
        was = bool(self.st.get("flatten"))
        live.reconcile(self.st, self.v, self.v.mids(), t=self.v.t())
        if was and not self.st.get("flatten"):
            self.done_truth.append(dict(self.v.truth))      # 전부 정리 완료 표시 순간의 실제 수량
        if rebal and self.w is not None and live.due(self.st, self.v.t()) and not live.blocked(self.st):
            live.rebalance(self.st, self.v, {"mode": "run", "risk": 1.0}, plans=plans(self.w, self.strat))
        live.save_state(self.st, self.tmp / "live_state.json")
        for c, q in self.v.truth.items():
            self.peak = max(self.peak, abs(q))

    def run(self, a: int, b: int, **kw):
        for m in range(a, b):
            self.tick(m, **kw)

    def log(self):
        return [x["text"] for x in self.st.get("log", [])]
