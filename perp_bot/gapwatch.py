"""표시가격 틈 수집기 — 주문은 절대 내지 않고 기록만 한다.

하이퍼리퀴드 선물의 표시가격(mark)이 실제로 사고팔 수 있는 값(impact 매수·매도가)과 벌어질 때,
그 틈 쪽으로 샀다가(롱: 매도가에 사서 나중에 매수가에 팜) 몇 초~몇 분 뒤 정리했으면 수수료를 빼고도
남았는지를 재기 위한 자료를 모은다. 실험 결과는 PC 안(data/perp/gapwatch/)과 사용자 텔레그램에만 둔다.

  python -m perp_bot gapwatch collect [--minutes 58]   몇 초마다 기록(예약 작업이 매시간 58분씩, 7일 뒤 스스로 멈춤)
  python -m perp_bot gapwatch report [--notify]        지금까지 모은 자료로 결과 보기(텔레그램으로도)

- 기준가 분석: 기준가(oracle)는 바이낸스·OKX·바이비트 등 여러 거래소 현물 가격을 묶은 값이다. 하이퍼리퀴드에서 실제로
  사고팔 수 있는 값이 기준가보다 문턱 넘게 뒤처지면(기준가 > 매도가 → 롱, 기준가 < 매수가 → 숏) 같은 방식으로
  체결·정리해 '여러 거래소가 먼저 움직이면 하이퍼리퀴드가 따라오는가'를 잰다.
- 결과 요약(summary.json)은 수집이 한 번(58분) 끝날 때마다 새로 쓰고, 봇 관리자가 1분마다 올리는 상태에 실어
  투자 웹앱 🧪 전략 실험실 탭에 보여 준다. 원본 기록은 처음 한 번만 읽어 누적 집계(stats.json)에 더한다(7일치를 매번 다시 읽지 않게).

- 기록: 하루 거래대금 100만 달러 이상 코인의 시각·표시가격·중간가·기준가(oracle)·impact 매수가·매도가.
  impact 가격은 작은 주문보다 약간 불리한 체결가라 결과가 실제보다 조금 나쁘게 나온다(보수적으로).
- 판정: 틈이 문턱을 처음 넘은 순간(같은 틈이 이어지는 동안은 한 번만) 다음 기록에서 체결(약 3초 지연),
  1회·2회·10회·20회·100회 기록 뒤(약 3초~5분) 정리. 왕복 테이커 수수료 0.09%를 뺀다.
"""
from __future__ import annotations

import csv
import gzip
import json
import os
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import requests

DIR = Path(__file__).resolve().parent.parent / "data" / "perp" / "gapwatch"
URL = "https://api.hyperliquid.xyz/info"
EVERY = float(os.environ.get("GAPWATCH_EVERY", "3"))     # 몇 초마다(무게 20 → 분당 400, 거래소 한도 1200 안)
DAYS = float(os.environ.get("GAPWATCH_DAYS", "7"))       # 첫 기록부터 며칠 모으고 멈출지
MIN_VLM = 1e6
FLUSH_SEC = 600                                         # 10분마다 파일 하나(꺼져도 잃는 건 10분)
TAKER = 0.00045
FIELDS = ("ts", "coin", "mark", "mid", "oracle", "bid", "ask")
THRESH = (0.0005, 0.001, 0.002, 0.005)
STEPS = (1, 2, 10, 20, 100)


def _files():
    return sorted(DIR.glob("*.csv.gz"))


def started() -> datetime | None:
    f = _files()
    return datetime.strptime(f[0].name[:15], "%Y%m%d_%H%M%S").replace(tzinfo=timezone.utc) if f else None


def finished() -> bool:
    s = started()
    return bool(s) and (datetime.now(timezone.utc) - s).total_seconds() >= DAYS * 86400


def snapshot(session) -> list[tuple]:
    meta, ctx = session.post(URL, json={"type": "metaAndAssetCtxs"}, timeout=10).json()
    ts = round(time.time(), 2)
    out = []
    for a, c in zip(meta["universe"], ctx):
        imp = c.get("impactPxs") or []
        if a.get("isDelisted") or not c.get("midPx") or len(imp) != 2 or float(c.get("dayNtlVlm") or 0) < MIN_VLM:
            continue
        out.append((ts, a["name"], c["markPx"], c["midPx"], c["oraclePx"], imp[0], imp[1]))
    return out


def _write(rows: list[tuple], t0: float):
    if not rows:
        return
    DIR.mkdir(parents=True, exist_ok=True)
    name = datetime.fromtimestamp(t0, timezone.utc).strftime("%Y%m%d_%H%M%S") + ".csv.gz"
    with gzip.open(DIR / name, "wt", newline="") as f:
        w = csv.writer(f)
        w.writerow(FIELDS)
        w.writerows(rows)


def collect(minutes: float = 58, notify=None) -> int:
    from .control import single_instance
    DIR.mkdir(parents=True, exist_ok=True)
    with single_instance(DIR / "collect.pid") as ok:
        if not ok:
            print("수집기가 이미 돌고 있습니다.")
            return 0
        if not finished():
            _collect(minutes)
        update()                                        # 이번에 쌓인 기록을 집계·요약에 더함
        if finished():
            if not (DIR / "done.json").exists():
                text = report()
                if notify:
                    notify(text)
                (DIR / "done.json").write_text(json.dumps({"at": datetime.now(timezone.utc).isoformat()}))
                print(text)
            print(f"수집은 끝났습니다({DAYS:g}일). 예약 작업 PerpGapWatch는 지워도 됩니다.")
        return 0


def _collect(minutes: float) -> int:
    s = requests.Session()
    lock = DIR / "collect.pid"
    end = time.time() + minutes * 60
    rows, t0, fails = [], time.time(), 0
    while time.time() < end:
        t = time.time()
        try:
            os.utime(lock)                              # 살아 있다고 표시(겹쳐 띄워지지 않게)
        except OSError:
            pass
        try:
            rows += snapshot(s)
            fails = 0
        except Exception as e:  # noqa: BLE001
            fails += 1
            print("기록 실패:", e)
            time.sleep(min(60, 5 * fails))
        if time.time() - t0 >= FLUSH_SEC:
            _write(rows, t0)
            rows, t0 = [], time.time()
        time.sleep(max(0.0, EVERY - (time.time() - t)))
    _write(rows, t0)
    return 0


def load(files=None) -> dict[str, list[tuple]]:
    by = defaultdict(list)
    for p in (_files() if files is None else files):
        try:
            with gzip.open(p, "rt") as f:
                for r in csv.DictReader(f):
                    by[r["coin"]].append((float(r["ts"]), float(r["mark"]), float(r["mid"]), float(r["bid"]), float(r["ask"]),
                                          float(r["oracle"])))
        except (OSError, EOFError, ValueError):
            continue                                    # 쓰다 끊긴 파일은 건너뜀
    for v in by.values():
        v.sort()
    return by


def events(by: dict, th: float, lag: int = 1, ref: str = "mark"):
    """(코인, 방향, 그때 기준 가격으로 본 '장부상' 수익, {정리 단계: 수수료 뺀 실제 수익}). 기록 사이가 15초 넘게 비면 끊긴 것으로 본다.
    ref="mark"면 표시가격, "oracle"이면 여러 거래소 현물을 묶은 기준가와의 틈을 본다."""
    out = []
    for coin, v in by.items():
        prev = 0
        for i, (ts, mark, mid, bid, ask, *rest) in enumerate(v):
            if ref == "oracle":
                mark = rest[0] if rest else mid
            side = 1 if (mark - ask) / ask > th else -1 if (bid - mark) / bid > th else 0
            if side and side != prev and i + lag + max(STEPS) < len(v) and v[i + lag][0] - ts < 15:
                e = v[i + lag]
                entry = e[4] if side > 0 else e[3]
                res = {}
                for k in STEPS:
                    x = v[i + lag + k]
                    if x[0] - e[0] > k * EVERY * 3:          # 중간에 기록이 끊겼으면 이 단계는 뺀다
                        continue
                    exit_ = x[3] if side > 0 else x[4]
                    res[k] = side * (exit_ / entry - 1) - 2 * TAKER
                paper = side * (mark / (ask if side > 0 else bid) - 1)
                out.append((coin, side, paper, res))
            prev = side
    return out


VERSION = 2          # 집계 형식이 바뀌면 올린다 → 원본 기록을 처음부터 다시 집계


def _part() -> dict:
    return {"th": {str(th): {"n": 0, "paper": 0.0, "steps": {str(k): [0, 0.0, 0] for k in STEPS}} for th in THRESH},
            "coin10": {}}


def _empty() -> dict:
    return {"v": VERSION, "files": [], "rows": 0, "coins": [], "first": None, "last": None, "seconds": 0.0,
            "mark": _part(), "oracle": _part()}


def add(st: dict, by: dict) -> dict:
    """기록 묶음 하나(이어진 시간)의 결과를 누적 집계에 더한다. steps = [횟수, 수익 합, 이긴 횟수]."""
    if not by:
        return st
    ts = [x[0] for v in by.values() for x in (v[0], v[-1])]
    st["rows"] += sum(len(v) for v in by.values())
    st["coins"] = sorted(set(st["coins"]) | set(by))
    st["first"] = min(ts) if st["first"] is None else min(st["first"], min(ts))
    st["last"] = max(ts) if st["last"] is None else max(st["last"], max(ts))
    st["seconds"] += max(ts) - min(ts)
    for ref in ("mark", "oracle"):
        _add_part(st[ref], by, ref)
    return st


def _add_part(part: dict, by: dict, ref: str):
    for th in THRESH:
        a = part["th"][str(th)]
        for coin, side, paper, res in events(by, th, ref=ref):
            a["n"] += 1
            a["paper"] += paper
            for k, r in res.items():
                c = a["steps"][str(k)]
                c[0] += 1; c[1] += r; c[2] += r > 0
            if th == 0.001 and 10 in res:
                c = part["coin10"].setdefault(coin, [0, 0.0])
                c[0] += 1; c[1] += res[10]


def _groups(files):
    """파일을 이어진 수집 묶음으로 나눈다(앞 파일 끝과 15분 넘게 떨어지면 새 묶음)."""
    out, cur, last = [], [], None
    for p in files:
        t = datetime.strptime(p.name[:15], "%Y%m%d_%H%M%S").replace(tzinfo=timezone.utc).timestamp()
        if cur and last is not None and t - last > FLUSH_SEC + 900:
            out.append(cur); cur = []
        cur.append(p); last = t
    return out + ([cur] if cur else [])


def update() -> dict:
    """아직 집계하지 않은 기록 파일만 읽어 stats.json에 더하고 summary.json을 새로 쓴다."""
    path = DIR / "stats.json"
    try:
        st = json.loads(path.read_text())
        if st.get("v") != VERSION:
            st = _empty()
    except (OSError, ValueError):
        st = _empty()
    done = set(st["files"])
    new = [p for p in _files() if p.name not in done]
    for g in _groups(new):
        add(st, load(g))
        st["files"] += [p.name for p in g]
    DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(st))
    (DIR / "summary.json").write_text(json.dumps(summary(st), ensure_ascii=False))
    return st


def _secs(k: int) -> str:
    return f"{k * EVERY:g}초" if k * EVERY < 60 else f"{k * EVERY / 60:g}분"


def _section(part: dict, hours: float, what: str) -> dict:
    rows, best = [], None
    for th in THRESH:
        a = part["th"][str(th)]
        cells = []
        for k in STEPS:
            n, tot, win = a["steps"][str(k)]
            m = tot / n if n else None
            cells.append({"label": _secs(k), "n": n, "avg": m, "win": win / n if n else None})
            if m is not None and (best is None or m > best["avg"]):
                best = {"th": th, "label": _secs(k), "avg": m, "n": n}
        rows.append({"th": th, "n": a["n"], "per_day": a["n"] / (hours / 24) if hours >= 24 else None,   # 하루 안 된 자료로 늘려 말하지 않게
                     "paper": a["paper"] / a["n"] if a["n"] else None, "cells": cells})
    top = sorted(part["coin10"].items(), key=lambda x: -x[1][0])[:5]
    if best is None:
        verdict, tone = f"아직 {what}이 0.05%를 넘었다가 정리까지 지켜본 경우가 없어요. 자료를 더 모아야 해요.", "wait"
    elif hours < 72:
        verdict, tone = (f"아직 {hours:.0f}시간치라" if hours >= 1 else "아직 1시간도 안 돼서") + " 판단하기 일러요(3일 이상 모은 뒤에 보세요).", "wait"
    elif best["avg"] > 0:
        verdict, tone = ("가장 좋은 조합이 수수료를 빼고도 플러스예요. 다만 여러 조합 중 최고라 운이 섞일 수 있어 "
                         "더 모아 확인해야 해요."), "good"
    else:
        verdict, tone = "어떤 조합도 수수료를 빼면 플러스가 아니었어요. 이 방식은 접는 게 맞아요.", "bad"
    return {"table": rows, "best": best, "verdict": verdict, "tone": tone,
            "top": [{"coin": c, "n": n, "avg": tot / n} for c, (n, tot) in top]}


def summary(st: dict) -> dict:
    """웹앱 실험실 탭용 짧은 요약(숫자만, 주소·키 없음). 위쪽은 표시가격 틈, oracle은 여러 거래소 기준가와의 틈."""
    hours = st["seconds"] / 3600
    start = started()
    return {"updated": datetime.now(timezone.utc).isoformat(timespec="minutes"), "hours": round(hours, 1),
            "days_goal": DAYS, "started": start.isoformat() if start else None, "done": finished(),
            "rows": st["rows"], "coins": len(st["coins"]), "every": EVERY, "fee": 2 * TAKER,
            **_section(st["mark"], hours, "표시가격 틈"), "oracle": _section(st["oracle"], hours, "기준가와의 틈")}


def read_summary() -> dict | None:
    try:
        return json.loads((DIR / "summary.json").read_text())
    except (OSError, ValueError):
        return None


def _report_part(sec: dict, title: str) -> list[str]:
    lines = [title]
    for r in sec["table"]:
        if not r["n"]:
            lines.append(f"• 틈 {r['th']:.2%} 이상: 0번")
            continue
        lines.append(f"• 틈 {r['th']:.2%} 이상: {r['n']}번" + (f"(하루 {r['per_day']:.0f}번)" if r["per_day"] else "") + f" · 장부상 {r['paper']:+.3%}")
        lines.append("   " + " · ".join(f"{c['label']} {c['avg']:+.3%}({c['win']:.0%})" for c in r["cells"] if c["n"]))
    if sec["top"]:
        lines.append("틈 0.10% 이상이 잦은 코인(30초 뒤 평균): " + ", ".join(f"{t['coin']} {t['n']}번 {t['avg']:+.3%}" for t in sec["top"]))
    b = sec["best"]
    lines.append("→ " + sec["verdict"] + (f" 지금까지 가장 좋은 조합: 틈 {b['th']:.2%}·{b['label']} 뒤 평균 {b['avg']:+.3%}({b['n']}번)." if b else ""))
    return lines


def report() -> str:
    st = update()
    s = summary(st)
    if not st["rows"]:
        return "표시가격 틈 수집: 아직 모은 자료가 없습니다."
    lines = [f"📏 표시가격 틈 수집 결과(주문 없음, 기록만) — {s['hours']:.1f}시간 · 코인 {s['coins']}개 · 기록 {s['rows']:,}줄",
             f"체결: 틈을 본 다음 기록(약 {EVERY:g}초 뒤) impact 가격 · 왕복 수수료 {2 * TAKER:.2%} 뺌 · 정리 시점별 평균 실제 수익(승률)"]
    lines += _report_part(s, "① 표시가격과의 틈(장부상 = 진입 순간 표시가격 기준)")
    lines += [""] + _report_part(s["oracle"], "② 여러 거래소 기준가와의 틈(하이퍼리퀴드가 뒤처졌을 때 따라오나 · 장부상 = 기준가 기준)")
    return "\n".join(lines)
