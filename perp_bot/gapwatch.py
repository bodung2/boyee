"""표시가격 틈 수집기 — 주문은 절대 내지 않고 기록만 한다.

하이퍼리퀴드 선물의 표시가격(mark)이 실제로 사고팔 수 있는 값(impact 매수·매도가)과 벌어질 때,
그 틈 쪽으로 샀다가(롱: 매도가에 사서 나중에 매수가에 팜) 몇 초~몇 분 뒤 정리했으면 수수료를 빼고도
남았는지를 재기 위한 자료를 모은다. 실험 결과는 PC 안(data/perp/gapwatch/)과 사용자 텔레그램에만 둔다.

  python -m perp_bot gapwatch collect [--minutes 58]   몇 초마다 기록(예약 작업이 매시간 58분씩, 7일 뒤 스스로 멈춤)
  python -m perp_bot gapwatch report [--notify]        지금까지 모은 자료로 결과 보기(텔레그램으로도)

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
    if finished():
        if not (DIR / "done.json").exists():
            text = report()
            if notify:
                notify(text)
            (DIR / "done.json").write_text(json.dumps({"at": datetime.now(timezone.utc).isoformat()}))
            print(text)
        print(f"수집은 끝났습니다({DAYS:g}일). 예약 작업 PerpGapWatch는 지워도 됩니다.")
        return 0
    from .control import single_instance
    with single_instance(DIR / "collect.pid") as ok:
        if not ok:
            print("수집기가 이미 돌고 있습니다.")
            return 0
        return _collect(minutes)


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


def load() -> dict[str, list[tuple]]:
    by = defaultdict(list)
    for p in _files():
        try:
            with gzip.open(p, "rt") as f:
                for r in csv.DictReader(f):
                    by[r["coin"]].append((float(r["ts"]), float(r["mark"]), float(r["mid"]), float(r["bid"]), float(r["ask"])))
        except (OSError, EOFError, ValueError):
            continue                                    # 쓰다 끊긴 파일은 건너뜀
    for v in by.values():
        v.sort()
    return by


def events(by: dict, th: float, lag: int = 1):
    """(코인, 방향, 그때 표시가격 기준 '장부상' 수익, {정리 단계: 수수료 뺀 실제 수익}). 기록 사이가 15초 넘게 비면 끊긴 것으로 본다."""
    out = []
    for coin, v in by.items():
        prev = 0
        for i, (ts, mark, mid, bid, ask) in enumerate(v):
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


def report() -> str:
    by = load()
    n = sum(len(v) for v in by.values())
    if not n:
        return "표시가격 틈 수집: 아직 모은 자료가 없습니다."
    t = [x[0] for v in by.values() for x in (v[0], v[-1])]
    hours = (max(t) - min(t)) / 3600
    lines = [f"📏 표시가격 틈 수집 결과(주문 없음, 기록만) — {hours:.1f}시간 · 코인 {len(by)}개 · 기록 {n:,}줄",
             f"체결: 틈을 본 다음 기록(약 {EVERY:g}초 뒤) impact 가격 · 왕복 수수료 {2 * TAKER:.2%} 뺌",
             "정리 시점별 평균 실제 수익(승률) — 장부상 수익은 진입 순간 표시가격 기준"]
    secs = {k: f"{k * EVERY:g}초" if k * EVERY < 60 else f"{k * EVERY / 60:g}분" for k in STEPS}
    best = None
    for th in THRESH:
        ev = events(by, th)
        if not ev:
            lines.append(f"• 틈 {th:.2%} 이상: 0번")
            continue
        paper = sum(e[2] for e in ev) / len(ev)
        parts = []
        for k in STEPS:
            r = [e[3][k] for e in ev if k in e[3]]
            if r:
                m = sum(r) / len(r)
                parts.append(f"{secs[k]} {m:+.3%}({sum(x > 0 for x in r) / len(r):.0%})")
                if best is None or m > best[0]:
                    best = (m, th, secs[k], len(r))
        lines.append(f"• 틈 {th:.2%} 이상: {len(ev)}번(하루 {len(ev) / max(hours / 24, 1e-9):.0f}번) · 장부상 {paper:+.3%}")
        lines.append("   " + " · ".join(parts))
    ev = events(by, 0.001)
    if ev:
        cnt = defaultdict(list)
        for e in ev:
            if 10 in e[3]:
                cnt[e[0]].append(e[3][10])
        top = sorted(cnt.items(), key=lambda x: -len(x[1]))[:5]
        lines.append("틈 0.10% 이상이 잦은 코인(30초 뒤 평균): " + ", ".join(f"{c} {len(r)}번 {sum(r) / len(r):+.3%}" for c, r in top))
    if best is None:
        lines.append("→ 아직 틈이 0.05%를 넘었다가 정리까지 지켜본 경우가 없습니다. 자료를 더 모아야 합니다.")
    elif hours < 72:
        lines.append(f"→ 아직 {hours:.0f}시간치라 판단하기 이릅니다(3일 이상 모은 뒤에 보세요). 지금까지 가장 좋은 조합: "
                     f"틈 {best[1]:.2%}·{best[2]} 뒤 평균 {best[0]:+.3%}({best[3]}번).")
    elif best[0] > 0:
        lines.append(f"→ 가장 좋은 조합: 틈 {best[1]:.2%}·{best[2]} 뒤 정리 평균 {best[0]:+.3%}({best[3]}번). "
                     "플러스여도 여러 조합 중 최고라 운이 섞일 수 있어 더 모아 확인이 필요합니다.")
    else:
        lines.append("→ 어떤 조합도 수수료를 빼면 플러스가 아니었습니다. 이 방식은 접는 게 맞습니다.")
    return "\n".join(lines)
