"""블로그 분석 자료 내보내기: 글별 조회수·검색 순위·유입 경로 원본을 한 파일로 모아 블로그 주인 구글 드라이브에 올린다.

`python -m growth_lab export --blog edu` — 조회수를 지금 한 번 모은 뒤(--no-collect면 건너뜀) 내보낸다.
Claude 대화에서 이 파일(드라이브의 lab_export_<블로그>.md)을 읽어 분석한다.
글 제목이 들어가므로 공개 GitHub에는 올리지 않고, 주인만 보는 드라이브 파일 하나를 덮어쓴다.
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from statistics import median

from naver_autopost import history

from . import scoring, store
from .stats import post_key
from .config import BLOGS, SUB_BLOGS, LabConfig

RAW_KEYS = ("referer", "inflow", "search", "keyword", "visit", "path")   # 유입 경로·검색어로 보이는 응답
RAW_MAX_CHARS = 60000


def drive_name(blog: str) -> str:
    return f"lab_export_{blog}.md"


def _fmt(v) -> str:
    return "-" if v is None else str(v)


FORMAT_BASE_DAYS = 60       # 형식을 나누기 직전 이 기간의 같은 갈래 글을 기준으로 삼는다
FORMAT_MIN_POSTS = 8


def _format_table(entries: list[dict], by_key: dict[str, dict]) -> list[str]:
    """글 형식(F1~F4, naver_autopost/formats.py)별 조회수. 갈래마다 원래 조회수가 크게 달라서(C 31회, B 4회) 그대로
    비교하면 형식이 아니라 주제를 비교하게 된다 → 같은 갈래의 형식 나누기 전 중간값으로 나눈 배수를 함께 낸다."""
    from naver_autopost.formats import LABELS
    used = [e for e in entries if e.get("format") in LABELS and e.get("format_ok") is not False]
    if not used:
        return []
    start = min(str(e.get("date", ""))[:10] for e in used)
    since = (date.fromisoformat(start) - timedelta(days=FORMAT_BASE_DAYS)).isoformat()

    def v1_of(e: dict) -> int | None:
        v = (by_key.get(post_key(e["url"])) or {}).get("v1")
        return v if isinstance(v, int) else None
    old: dict[str, list[int]] = {}
    for e in entries:
        v = v1_of(e)
        if v is not None and e.get("source") == "autopost" and since <= str(e.get("date", ""))[:10] < start:
            old.setdefault(str(e.get("lane") or "-"), []).append(v)
    base = {lane: max(median(vs), 1) for lane, vs in old.items()}
    out = ["", "## 글 형식별 (참고: 조회수는 제목·검색 영향이 큼)", "",
           f"- 갈래 대비 = v1 ÷ 같은 갈래의 형식 나누기 전 글({since}부터 {start} 전까지) v1 중간값. 1보다 크면 예전보다 잘 읽힌 것",
           f"- 형식마다 v1이 나온 글이 {FORMAT_MIN_POSTS}편 이상 모이기 전에는 우열을 판단하지 않는다", "",
           "| 형식 | 글 | 갈래 | v1 중간값 | 갈래 대비 중간값 |", "|---|---|---|---|---|"]
    for fmt, label in LABELS.items():
        es = [e for e in used if e["format"] == fmt]
        got = [(v, str(e.get("lane") or "-")) for e in es if (v := v1_of(e)) is not None]
        ratios = [v / base[lane] for v, lane in got if lane in base]
        lanes = "·".join(sorted({str(e.get("lane") or "-") for e in es}))
        out.append(f"| {fmt} {label} | {len(es)} | {lanes or '-'} | {median(v for v, _ in got) if got else '-'} "
                   f"({len(got)}편) | {f'{median(ratios):.1f}배 ({len(ratios)}편)' if ratios else '-'} |")
    return out


def build(blog: str, cfg: LabConfig, today: str) -> str:
    spec = BLOGS[blog]
    entries = [e for e in history.load(cfg.history_file(blog)) if e.get("url")]
    daily = store.load_daily(cfg, blog)
    rows = store.load_metrics(cfg, blog)
    table = scoring.post_table(blog, entries, rows, today, scoring.topic_maps(cfg.history_dir), daily)
    by_key = {p["key"]: p for p in table}
    fetched = sorted(daily.get("fetched") or [])
    lines = [f"# 분석 자료 · {spec.label} · {today}", "",
             f"- 발행 이력 {len(entries)}편 · 일별 조회수 받은 날 {len(fetched)}일"
             + (f" ({fetched[0]} ~ {fetched[-1]})" if fetched else ""),
             f"- 판정 나이: {spec.eval_days[0]}일(v1), {spec.eval_days[1]}일(v2) · views_now = 받은 날들의 조회수 합", ""]

    # 갈래(레인·카테고리)별 요약
    def group(e: dict) -> str:
        return str(e.get("lane") or e.get("category") or "-")
    groups: dict[str, list[dict]] = {}
    for e in entries:
        p = by_key.get(post_key(e["url"]))
        if p:
            groups.setdefault(group(e), []).append(p)
    lines += ["## 갈래별 요약", "", "| 갈래 | 글 | v1 중간값 | v1 0~2회 글 | views_now 합 |", "|---|---|---|---|---|"]
    for g, ps in sorted(groups.items(), key=lambda x: -len(x[1])):
        v1 = [p["v1"] for p in ps if isinstance(p.get("v1"), int)]
        low = sum(1 for v in v1 if v <= 2)
        lines.append(f"| {g} | {len(ps)} | {median(v1) if v1 else '-'} | {low}/{len(v1)} | "
                     f"{sum(p['views_now'] or 0 for p in ps)} |")

    lines += _format_table(entries, by_key)

    # 이미지 비교 실험(naver_autopost/source_shot.py): 공식 자료 화면(shot) vs AI 그림(ai)
    # 같은 블로그의 다른 묶음(교직 꿀팁)은 그 묶음 이력에만 image_arm이 있다 → 주소로 모은다
    arm_rows = {p["key"]: (str(e["image_arm"]), p) for e in entries if e.get("image_arm")
                for p in [by_key.get(post_key(e["url"]))] if p}
    for sub, fname in SUB_BLOGS.get(blog, {}).items():
        sub_entries = [e for e in history.load(cfg.history_dir / fname) if e.get("url") and e.get("image_arm")]
        if not sub_entries:
            continue
        sub_daily = store.load_daily(cfg, sub)
        use = sub_daily if sub_daily.get("fetched") else daily
        for e in sub_entries:
            for p in scoring.post_table(blog, [e], rows, today, {}, use):     # 날짜가 없는 글은 빠진다
                arm_rows[p["key"]] = (str(e["image_arm"]), p)
    arms: dict[str, list[dict]] = {}
    for arm, p in arm_rows.values():
        arms.setdefault(arm, []).append(p)
    if arms:
        lines += ["", "## 이미지 실험 (공식 자료 화면 vs AI 그림)", "",
                  "| 갈래 | 글 | v1 중간값 | v2 중간값 | views_now 합 |", "|---|---|---|---|---|"]
        for arm in sorted(arms):
            ps = arms[arm]
            v1 = [p["v1"] for p in ps if isinstance(p.get("v1"), int)]
            v2 = [p["v2"] for p in ps if isinstance(p.get("v2"), int)]
            lines.append(f"| {arm} | {len(ps)} | {median(v1) if v1 else '-'} ({len(v1)}편) | "
                         f"{median(v2) if v2 else '-'} ({len(v2)}편) | {sum(p['views_now'] or 0 for p in ps)} |")

    lines += ["", "## 글별", "",
              "| 발행일 | 갈래 | 카테고리 | 주제 | 제목 | v1 | v2 | views_now | 최고 검색 순위 |",
              "|---|---|---|---|---|---|---|---|---|"]
    for e in sorted(entries, key=lambda e: str(e.get("date", "")), reverse=True):
        p = by_key.get(post_key(e["url"]), {})
        if not p:       # 날짜가 기록에 없는 직접 쓴 글도 일별 조회수는 모인다 → 누적만이라도 보여 준다
            by_day = (daily.get("posts") or {}).get(post_key(e["url"]), {})
            p = {"views_now": sum(int(v) for v in by_day.values())} if by_day else {}
        title = str(e.get("title", "")).replace("|", "/")
        lines.append(f"| {str(e.get('date', ''))[:10]} | {group(e)} | {e.get('category', '') or '-'} | "
                     f"{str(e.get('topic', '') or '-').replace('|', '/')[:40]} | {title} | {_fmt(p.get('v1'))} | "
                     f"{_fmt(p.get('v2'))} | {_fmt(p.get('views_now'))} | {_fmt(p.get('best_rank'))} |")

    # 유입 경로·검색어 원본(최근 수집)
    caps = sorted((cfg.output_dir / blog).glob("*/capture.json"), key=lambda f: f.stat().st_mtime)
    if caps:
        try:
            cap = json.loads(caps[-1].read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cap = {}
        raw = [r for r in cap.get("responses", []) if any(k in str(r.get("url", "")).lower() for k in RAW_KEYS)]
        text = json.dumps(raw, ensure_ascii=False)[:RAW_MAX_CHARS]
        lines += ["", f"## 유입 경로·검색어 원본 ({caps[-1].parent.name} 수집, 통계 화면 응답 {len(raw)}개)", "",
                  "```json", text, "```"]
        pages = [p for p in cap.get("pages", []) if "유입" in str(p.get("nav", "")) or "referer" in str(p.get("url", ""))]
        for pg in pages[:2]:
            lines += ["", f"### 화면 글자: {pg.get('nav') or pg.get('url')}", "", str(pg.get("text", ""))[:4000]]
    return "\n".join(lines) + "\n"


def run(blog: str, cfg: LabConfig, today: str | None = None, upload=None) -> Path:
    today = today or date.today().isoformat()
    text = build(blog, cfg, today)
    out = cfg.output_dir / blog / drive_name(blog)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    if upload is None:
        from quest_board.drive import put as upload
    upload(text.encode("utf-8"), drive_name(blog), "text/markdown", cfg.data_dir / f"drive_export_{blog}.json")
    return out
