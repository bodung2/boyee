"""하이퍼리퀴드 API 지연 실측(읽기 전용). D15_V8_FIX_AND_HL_LATENCY ③.

주문·취소·설정 변경을 하지 않는다. 개인 키를 읽지 않는다. 봇 코드(전송 함수)를 부르지 않는다.
  A(기본): 공개 시세 allMids · l2Book(BTC)을 30초마다 번갈아 1건 — 응답시간·성공 여부, l2Book의 time
  B(--account, 선택): .env의 HL_ACCOUNT_ADDRESS(공개 주소)로 체결 기록·포지션·주문 상태만 조회.
     봇이 원래 하는 거래에서 자연히 생긴 체결만 본다(실측용 거래를 만들지 않는다).
     새 체결을 처음 본 뒤 0·0.5·1·2·5·10·30·60초에 포지션을 확인, 시각과 수량이 맞으면 그 표본 종료.

기록: data/perp/latency/run-*.jsonl (PC에만). 체결 번호·주문 번호·주소·수량·잔고는 저장하지 않는다
(대조는 메모리에서만 하고 결과만 남긴다). 요약: python -m perp_bot.latency_probe summary
실행: .venv\\Scripts\\python.exe -m perp_bot.latency_probe run --hours 24 [--account]
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

URL = "https://api.hyperliquid.xyz/info"
OUT = Path(__file__).resolve().parents[1] / "data" / "perp" / "latency"
OFFSETS = (0, 0.5, 1, 2, 5, 10, 30, 60)        # 첫 체결 인지 뒤 포지션 확인 시점(초)
BUDGET = 60                                    # 실측용 분당 가중치 상한(거래소 한도 1,200 중)
WEIGHT = {"allMids": 2, "l2Book": 2, "clearinghouseState": 2, "orderStatus": 2, "userFillsByTime": 20}
TIMEOUT = (5.0, 15.0)                          # 봇과 같은 연결·읽기 제한


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def clock_status() -> str:
    """PC 시계의 UTC 동기화 상태(윈도우 w32tm). 해석은 사람이 한다 — 다른 시계 차이를 통신시간으로 보지 않음."""
    if os.name != "nt":
        return "윈도우 아님(확인 안 함)"
    try:
        r = subprocess.run(["w32tm", "/query", "/status"], capture_output=True, text=True, timeout=10)
        drop = ("Source", "원본", "Reference", "참조", "Root", "루트")     # 시간 서버 이름·주소가 든 줄은 빼고 상태만
        keep = [x.strip() for x in r.stdout.splitlines() if x.strip() and not any(d in x for d in drop)][:6]
        return " | ".join(keep)[:400] or f"응답 없음(코드 {r.returncode})"
    except Exception as e:  # noqa: BLE001
        return f"확인 실패: {e}"[:200]


class Budget:
    """1분 창의 가중치 합을 BUDGET 아래로. 넘으면 그 호출을 건너뛴다(기다렸다 몰아 보내지 않음)."""

    def __init__(self, cap: int = BUDGET):
        self.cap, self.used = cap, []

    def charge(self, w: int, now: float) -> None:
        """이미 발생한 비용(반환 건수 추가 가중치 등)은 한도와 무관하게 기록 — 넘었으면 take가 여유 회복까지 거절."""
        if w:
            self.used.append((now, w))

    def take(self, w: int, now: float) -> bool:
        self.used = [(t, x) for t, x in self.used if now - t < 60]
        if sum(x for _, x in self.used) + w > self.cap:
            return False
        self.used.append((now, w))
        return True


class Probe:
    def __init__(self, out: Path, session_factory=None, mono=time.perf_counter_ns, sleep=time.sleep,
                 address: str | None = None):
        import requests
        self._mk = session_factory or requests.Session
        self.s = None
        self.mono, self.sleep = mono, sleep
        self.address = address
        self.budget = Budget()
        self.run = uuid.uuid4().hex[:8]
        out.mkdir(parents=True, exist_ok=True)
        self.path = out / f"run-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{self.run}.jsonl"
        self.errs = 0
        self.paused_until = 0.0
        self.stopped_b = False
        # B: 메모리에서만 쓰는 대조 상태(저장하지 않음)
        self.seen: set = set()
        self.last_pos: dict | None = None      # {"t": 거래소 시각, "pos": {coin: szi}}
        self.fill_cursor: int | None = None

    # ---- 기록
    def log(self, **r) -> None:
        r = {"run": self.run, "utc": _utc(), **r}
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    # ---- 요청 1건
    def call(self, kind: str, body: dict, extra_w: int = 0, extra=None):
        """(json 또는 None, 기록). 응답시간 = 호출 직전 ~ 본문 전체 수신(파싱 제외).
        모든 시도를 이 함수에서 정확히 한 번 기록한다. extra(data) → 기록에 덧붙일 익명 필드(valid 등)."""
        now = time.monotonic()
        if now < self.paused_until:
            return None, None
        if not self.budget.take(WEIGHT[kind] + extra_w, now):
            self.log(kind=kind, skipped="budget")
            return None, None
        fresh = self.s is None
        if fresh:
            self.s = self._mk()
        rec = {"kind": kind, "first_or_reconnect": fresh}
        t0 = self.mono()
        try:
            r = self.s.post(URL, json=body, timeout=TIMEOUT, allow_redirects=False)
            raw = r.content
            t1 = self.mono()
        except Exception as e:  # noqa: BLE001
            t1 = self.mono()
            name = type(e).__name__
            rec.update(ok=False, ms=round((t1 - t0) / 1e6, 3), error="timeout" if "Timeout" in name else name)
            self.s = None                                   # 다음 요청은 새 연결(재연결로 표시)
            self._fail(rec)
            return None, rec
        rec.update(ms=round((t1 - t0) / 1e6, 3), http=r.status_code)
        if r.status_code != 200:
            rec.update(ok=False, error="429" if r.status_code == 429 else ("5xx" if r.status_code >= 500 else "http"))
            self._fail(rec)
            return None, rec
        p0 = self.mono()
        try:
            data = json.loads(raw)
        except Exception:  # noqa: BLE001
            rec.update(ok=False, error="parse", parse_ms=round((self.mono() - p0) / 1e6, 3))
            self._fail(rec)
            return None, rec
        rec.update(ok=True, parse_ms=round((self.mono() - p0) / 1e6, 3))
        if extra is not None:
            try:
                rec.update(extra(data))
            except Exception:  # noqa: BLE001
                rec["valid"] = False
        if rec.get("valid") is False:
            rec["ok"] = False
            rec["error"] = "shape"
            self._fail(rec)
            return None, rec
        if kind == "userFillsByTime" and isinstance(data, list):
            self.budget.charge(len(data) // 20, time.monotonic())   # 반환 건수 추가 가중치(사후 정산, 무조건 기록)
        self.errs = 0
        self.log(**rec)
        return data, rec

    def _fail(self, rec: dict) -> None:
        self.errs += 1
        if rec.get("error") == "429":
            self.paused_until = time.monotonic() + 900       # 429: 실측 호출을 15분 멈춤(운영 트래픽 우선)
            self.stopped_b = True                           # 계좌 관찰은 이번 실행에서 그만둠
            rec["action"] = "429 — 15분 멈춤, 계좌 관찰 중단"
        elif self.errs >= 5:
            self.paused_until = time.monotonic() + 300
            rec["action"] = "연속 오류 5회 — 5분 멈춤"
            self.errs = 0
        self.log(**rec)

    # ---- A: 공개 시세
    def public(self, i: int) -> None:
        if i % 2 == 0:
            self.call("allMids", {"type": "allMids"}, extra=lambda d: {"valid": isinstance(d, dict) and "BTC" in d})
        else:
            def ex(d):
                bt = d.get("time") if isinstance(d, dict) else None
                if not isinstance(bt, int):
                    return {"valid": False}
                # 호가 나이 = PC 시계 − 호가 시각(시계 차이 포함, 네트워크 지연 아님)
                return {"valid": True, "book_age_ms_incl_clock": int(time.time() * 1000) - bt}
            self.call("l2Book", {"type": "l2Book", "coin": "BTC"}, extra=ex)

    # ---- B: 계좌(읽기 전용)
    def _positions(self):
        box = {}

        def ex(d):
            box["p"] = {"t": int(d["time"]),
                        "pos": {a["position"]["coin"]: float(a["position"]["szi"]) for a in d["assetPositions"]}}
            back = self.last_pos is not None and box["p"]["t"] < self.last_pos["t"]
            return {"valid": True, "time_backwards": back}
        data, rec = self.call("clearinghouseState", {"type": "clearinghouseState", "user": self.address}, extra=ex)
        if not (rec and rec.get("ok")):
            return None, rec
        return box["p"], rec

    def baseline(self) -> None:
        p, rec = self._positions()
        if p is not None and not rec.get("time_backwards"):
            self.last_pos = p

    def fills(self) -> list[dict]:
        if self.fill_cursor is None:
            self.fill_cursor = int(time.time() * 1000) - 60_000
        data, rec = self.call("userFillsByTime", {"type": "userFillsByTime", "user": self.address,
                                                  "startTime": self.fill_cursor - 120_000, "aggregateByTime": False},
                              extra=lambda d: {"valid": isinstance(d, list), "items": len(d) if isinstance(d, list) else 0})
        if not (rec and rec.get("ok")):
            return []
        new = []
        for f in data:
            try:
                key = (f["tid"], f["time"], f["oid"], f["sz"])
                q = float(f["sz"]) * (1 if f["side"] == "B" else -1)
                x = {"key": key, "coin": f["coin"], "t": int(f["time"]), "q": q, "oid": f["oid"]}
            except Exception:  # noqa: BLE001
                continue
            if key not in self.seen:
                self.seen.add(key)
                new.append(x)
        if new:
            self.fill_cursor = max(self.fill_cursor, max(x["t"] for x in new))
        return new

    def sample(self, new: list[dict]) -> None:
        """첫 체결 인지 뒤 포지션이 그 체결을 반영할 때까지의 관측. 여러 체결은 계좌당 한 표본으로 합침."""
        t_notice = self.mono()
        base = self.last_pos
        coins = sorted({x["coin"] for x in new})
        fill_t = max(x["t"] for x in new)
        smp = {"kind": "fill_sample", "fills": len(new), "coins": len(coins)}
        if base is None or base["t"] >= min(x["t"] for x in new):
            smp.update(result="ambiguous", why="체결 전 포지션 기준이 없음(또는 기준이 체결 뒤)")
            self.log(**smp)
            self.baseline()
            return
        last_fill = max(new, key=lambda x: x["t"])
        prev_miss = None
        smp.update(any_pos_older=False, any_qty_bad=False, any_backwards=False, checks=0)
        smp.update(status="not_observed", misses=0, miss_pos_older=0, miss_qty=0, miss_backwards=0)

        def status_once():                   # 0초 포지션 확인 바로 뒤에 주문 상태 1회(일치 여부와 무관, 가장 늦은 체결의 주문)
            st, srec = self.call("orderStatus", {"type": "orderStatus", "user": self.address, "oid": last_fill["oid"]})
            if srec and srec.get("ok") and isinstance(st, dict) and isinstance(st.get("order"), dict):
                smp["status"] = "observed"
                ts = st["order"].get("statusTimestamp")
                if isinstance(ts, int):
                    smp["status_minus_fill_ms"] = ts - last_fill["t"]
                smp["status_after_notice_ms"] = round((self.mono() - t_notice) / 1e6, 1)
            elif srec is not None:
                smp["status"] = "failed"
        for k, off in enumerate(OFFSETS):
            if k:                                           # 첫 확인(0초)은 바로. 그 뒤는 지나간 시점이면 건너뜀
                wait = off - (self.mono() - t_notice) / 1e9
                if wait < 0:
                    continue
                self.sleep(wait)
            t_req = round((self.mono() - t_notice) / 1e6, 1)
            p, rec = self._positions()
            if k == 0:
                status_once()
            if p is None:
                continue
            late = [x for x in new if x["t"] > p["t"]]
            # 기준 이후 체결(이번에 새로 본 것 + 기준 뒤에 이미 본 것은 new에 다 들어 있음)
            exp = {c: base["pos"].get(c, 0.0) + sum(x["q"] for x in new if x["coin"] == c and x["t"] > base["t"])
                   for c in coins}
            qty_ok = all(abs(p["pos"].get(c, 0.0) - exp[c]) < 1e-9 * max(1.0, abs(exp[c])) for c in coins)
            # 문서 기준 부호: 체결 시각 − 포지션 시각(양수 = 포지션이 더 오래됨)
            obs = {"at_ms": t_req, "got_ms": round((self.mono() - t_notice) / 1e6, 1), "fill_minus_pos_ms": fill_t - p["t"],
                   "pos_older": bool(late), "qty_ok": qty_ok, "backwards": bool(rec.get("time_backwards"))}
            smp["checks"] += 1
            if not (not late and qty_ok):
                smp["misses"] += 1                                   # 개별 불일치 횟수(표본당 '한 번이라도'와 구분)
                smp["miss_pos_older"] += obs["pos_older"]
                smp["miss_qty"] += (not qty_ok and not late)
                smp["miss_backwards"] += obs["backwards"]
                smp["any_pos_older"] |= obs["pos_older"]
                smp["any_qty_bad"] |= (not qty_ok and not late)       # 시각은 충분한데 수량이 다름
                smp["any_backwards"] |= obs["backwards"]
            if not late and qty_ok:
                smp.update(result="match", first_match=obs, last_miss=prev_miss)
                self.last_pos = p
                self.log(**smp)
                return
            prev_miss = obs
        smp.update(result="unconfirmed_60s", last_miss=prev_miss)
        self.log(**smp)
        self.baseline()

    # ---- 반복
    def loop(self, hours: float, account: bool, deadline=None) -> None:
        self.log(kind="start", mode="A+B" if account else "A", clock=clock_status(), budget_per_min=BUDGET,
                 offsets=list(OFFSETS))
        end = deadline or (time.monotonic() + hours * 3600)
        i = 0
        nxt = time.monotonic()
        try:
            while time.monotonic() < end:
                self.public(i)
                if account and not self.stopped_b and i % 2 == 1:       # 1분마다: 체결 기록 → (새 체결이면) 표본
                    new = self.fills()
                    if new:
                        self.sample(new)
                    elif i % 4 == 1:
                        self.baseline()                              # 2분마다 체결 전 기준 갱신
                i += 1
                nxt += 30
                now = time.monotonic()
                if nxt < now:                                       # 계좌 관찰로 밀린 주기는 건너뜀(보충 호출 없음)
                    miss = int((now - nxt) // 30) + 1
                    self.log(kind="skipped_cycles", n=miss)
                    nxt += 30 * miss
                self.sleep(max(0.0, nxt - time.monotonic()))
        except KeyboardInterrupt:
            pass
        self.log(kind="stop")


# ---------------------------------------------------------------- 요약(익명 집계)
def _pct(xs: list[float], p: float):
    if not xs:
        return None
    xs = sorted(xs)
    k = max(0, min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1)))))
    return round(xs[k], 1)


def summarize(paths: list[Path]) -> dict:
    api: dict[str, dict] = {}
    samples, runs, clocks = [], set(), []
    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            runs.add(r.get("run"))
            k = r.get("kind")
            if k == "start":
                clocks.append(r.get("clock"))
            if k in WEIGHT:
                a = api.setdefault(k, {"tries": 0, "ok": 0, "timeout": 0, "429": 0, "5xx": 0, "parse": 0, "other": 0,
                                       "skipped_budget": 0, "reconnect": 0, "_ms": [], "time_backwards": 0,
                                       "shape": 0})
                if r.get("skipped"):
                    a["skipped_budget"] += 1
                    continue
                a["tries"] += 1
                a["reconnect"] += bool(r.get("first_or_reconnect"))
                a["time_backwards"] += bool(r.get("time_backwards"))
                if r.get("ok"):
                    a["ok"] += 1
                    a["_ms"].append(r["ms"])
                else:
                    e = r.get("error")
                    a[e if e in ("timeout", "429", "5xx", "parse", "shape") else "other"] += 1
            if k == "fill_sample":
                samples.append(r)
    for a in api.values():
        ms = a.pop("_ms")
        a.update(p50=_pct(ms, 50), p95=_pct(ms, 95), p99=_pct(ms, 99), max=round(max(ms), 1) if ms else None)
    m = [s for s in samples if s.get("result") == "match"]
    return {
        "runs": len(runs), "clock": clocks, "api": api,
        "fills": {
            "samples": len(samples), "match": len(m),
            "unconfirmed_60s": sum(s.get("result") == "unconfirmed_60s" for s in samples),
            "ambiguous": sum(s.get("result") == "ambiguous" for s in samples),
            "pos_older_than_fill": sum(bool(s.get("any_pos_older")) for s in samples),
            "qty_mismatch_seen": sum(bool(s.get("any_qty_bad")) for s in samples),
            "time_backwards": sum(bool(s.get("any_backwards")) for s in samples),
            "miss_checks_total": sum(int(s.get("misses", 0)) for s in samples),
            "status_not_observed": sum(s.get("status") != "observed" for s in samples),
            # 최초 일치 관측 구간: (직전 불일치 수신, 최초 일치 수신] ms. 첫 조회부터 맞으면 하한 0
            "match_windows_ms": [[(s.get("last_miss") or {}).get("got_ms", 0), s["first_match"]["got_ms"]] for s in m],
            "fill_minus_pos_ms_at_match": [s["first_match"]["fill_minus_pos_ms"] for s in m],
            "status_minus_fill_ms": [s["status_minus_fill_ms"] for s in samples if "status_minus_fill_ms" in s],
        },
    }


def _env_address() -> str:
    """.env에서 HL_ACCOUNT_ADDRESS 한 줄만 읽는다(다른 값·비밀은 읽지 않음)."""
    f = Path(__file__).resolve().parents[1] / ".env"
    try:
        with f.open(encoding="utf-8") as fh:
            for line in fh:                                  # 줄 단위로 읽고 주소 줄에서 멈춤(값은 그 줄만 씀)
                k, _, v = line.partition("=")
                if k.strip() == "HL_ACCOUNT_ADDRESS":
                    return v.strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m perp_bot.latency_probe", description="하이퍼리퀴드 API 지연 실측(읽기 전용)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--hours", type=float, default=24.0)
    r.add_argument("--account", action="store_true", help="계좌 조회·체결 반영 순서 관찰(B). 공개 주소만 씀")
    r.add_argument("--address", default="", help="공개 지갑 주소를 직접 줌(주면 .env를 열지 않음)")
    s = sub.add_parser("summary")
    s.add_argument("--out", default=None, help="요약 JSON 저장 경로(공유용, 익명 집계)")
    x = ap.parse_args(argv)
    if x.cmd == "run":
        addr = None
        if x.account:
            addr = x.address.strip() or os.environ.get("HL_ACCOUNT_ADDRESS", "").strip() or _env_address() or None
            if not addr:
                print("HL_ACCOUNT_ADDRESS가 없어 계좌 관찰(B)은 하지 않고 공개 시세(A)만 잽니다.")
        p = Probe(OUT, address=addr)
        print(f"기록: {p.path}  (Ctrl+C로 멈춤, 주문은 하지 않음)")
        p.loop(x.hours, account=bool(addr))
        print("끝. 요약: python -m perp_bot.latency_probe summary --out 요약.json")
        return 0
    paths = sorted(OUT.glob("run-*.jsonl"))
    if not paths:
        print("기록이 없습니다.")
        return 1
    res = summarize(paths)
    txt = json.dumps(res, ensure_ascii=False, indent=1)
    if x.out:
        Path(x.out).write_text(txt, encoding="utf-8")
    print(txt)
    return 0


if __name__ == "__main__":
    sys.exit(main())
