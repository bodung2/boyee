"""경험 메모 창고(persona/경험메모.txt): 블로그 주인이 일주일에 두세 줄씩 적는 진짜 경험.

자동 정보글이 '사람 냄새'가 나지 않는 이유는 쓸 수 있는 진짜 경험이 거의 없어서다(경험은 지어내지 않는다).
그래서 블로그 주인이 아이들과 있었던 일, 교실에서 본 장면, 학부모가 자주 묻는 질문을 짧게 적어 두면
글쓰기가 주제와 맞는 것만 골라 그대로 쓴다. 파일은 집 PC에만 둔다(persona/는 .gitignore).

형식: 빈 줄로 메모를 나눈다. 맨 앞에 날짜(2027-01-05)를 적어도 되고 안 적어도 된다. '#'으로 시작하는 줄은 무시.
메모마다 내용으로 만든 번호(N1a2b3c)가 붙고, 글에 쓴 번호는 발행 이력(notes_used)에 남겨 최근에 쓴 메모가
반복되지 않게 한다. 글쓰기에는 아직 안 쓴 메모만 OUTPUT_DIR/experience_notes.json으로 넘긴다.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path

from .config import ROOT

RECENT_POSTS = 40          # 최근 이만큼의 자동 글에서 쓴 메모는 다시 주지 않는다
MAX_NOTES = 30             # 한 번에 넘기는 최대 메모 수(최근 것부터)
STALE_DAYS = 7             # 이만큼 메모 파일이 안 바뀌었으면 월요일 알림에 한 줄 붙인다
_DATE = re.compile(r"^\s*\[?(\d{4}[-./]\d{1,2}[-./]\d{1,2})\]?\s*[:：]?\s*")

TEMPLATE = """# 경험 메모 창고 — 일주일에 두세 줄이면 충분합니다.
# 유아 블로그 자동 글이 주제에 맞는 메모만 골라 '그대로' 씁니다(지어내지 않습니다).
# 메모끼리는 빈 줄로 나눕니다. 맨 앞에 날짜를 적어도 되고 안 적어도 됩니다. '#'으로 시작하는 줄은 읽지 않습니다.
#
# [적으면 좋은 것]
# - 아이들과 있었던 일: 아이가 한 말, 의외였던 순간, 잘 안 됐던 것
# - 교실에서 본 장면: 1학년 아이들이 처음에 어려워하는 것, 학부모 상담에서 자주 듣는 질문
# - 부모로서 고민했던 것: 어린이집·유치원 고를 때, 입학 준비하며 헷갈렸던 것
#
# [적지 말 것] 아이·학생 이름, 학교·어린이집 이름, 담당 학년, 사는 동네
#
# [예시 — 지우고 쓰셔도 됩니다. '#'이 붙어 있어 글에 쓰이지 않습니다]
# 2027-01-05 둘째가 어린이집 가방을 스스로 싸겠다고 해서 10분 늦었다. 그래도 다음 날은 5분 빨랐다.
#
# 2027-01-06 학부모 상담에서 "한글 다 떼고 보내야 하나요?"를 올해도 세 번 넘게 들었다.
"""


def path() -> Path:
    return Path(os.environ.get("EXPERIENCE_NOTES_FILE") or ROOT / "persona" / "경험메모.txt")


def ensure_template(p: Path | None = None) -> Path:
    p = p or path()
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(TEMPLATE, encoding="utf-8")
    return p


def _read(p: Path) -> str:
    raw = p.read_bytes()
    for enc in ("utf-8-sig", "cp949", "utf-16"):          # 윈도우 메모장 ANSI(cp949)로 저장해도 읽는다
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def note_id(text: str) -> str:
    return "N" + hashlib.sha1(re.sub(r"\s+", " ", text).strip().encode("utf-8")).hexdigest()[:6]


def load(p: Path | None = None) -> list[dict]:
    """메모 목록(파일 순서). 각 항목: id, date('' 가능), text."""
    p = p or path()
    if not p.exists():
        return []
    lines = [l for l in _read(p).splitlines() if not l.lstrip().startswith("#")]
    blocks, cur = [], []
    for line in lines + [""]:
        if line.strip():
            cur.append(line.strip())
        elif cur:
            blocks.append(" ".join(cur))
            cur = []
    notes = []
    for block in blocks:
        m = _DATE.match(block)
        date = m.group(1).replace(".", "-").replace("/", "-") if m else ""
        text = block[m.end():].strip() if m else block
        if len(text) >= 8:
            notes.append({"id": note_id(text), "date": date, "text": text})
    return notes


def recent_used(history_files: list[Path], posts: int = RECENT_POSTS) -> set[str]:
    used: set[str] = set()
    for f in history_files:
        try:
            entries = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
        except (OSError, json.JSONDecodeError):
            continue
        for e in [e for e in entries if e.get("source") == "autopost"][-posts:]:
            used |= {str(i) for i in e.get("notes_used") or []}
    return used


def prepare_for_post(out_dir: Path, history_files: list[Path], p: Path | None = None) -> Path | None:
    """아직 안 쓴 메모를 OUTPUT_DIR/experience_notes.json으로 둔다(최근 것부터). 쓸 메모가 없으면 None."""
    p = ensure_template(p or path())
    used = recent_used(history_files)
    fresh = [n for n in reversed(load(p)) if n["id"] not in used][:MAX_NOTES]
    target = out_dir / "experience_notes.json"
    if not fresh:
        target.unlink(missing_ok=True)
        return None
    out_dir.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"notes": fresh}, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def clean_used(value, out_dir: Path) -> list[str]:
    """글쓴이가 적은 notes_used 중 이번에 넘긴 메모에 실제로 있던 번호만 남긴다."""
    try:
        known = {n["id"] for n in json.loads((out_dir / "experience_notes.json").read_text(encoding="utf-8"))["notes"]}
    except (OSError, ValueError, KeyError, TypeError):
        return []
    items = value if isinstance(value, list) else []
    return [i for i in dict.fromkeys(str(x).strip() for x in items) if i in known]


def stale(p: Path | None = None, days: int = STALE_DAYS, now: float | None = None) -> bool:
    """메모 파일이 days일 넘게 안 바뀌었거나 아직 메모가 하나도 없으면 True."""
    p = p or path()
    if not p.exists() or not load(p):
        return True
    return ((now or time.time()) - p.stat().st_mtime) > days * 86400
