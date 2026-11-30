"""PC 저장 공간 자동 정리(하루 한 번, 퀘스트 보드 갱신 때) + 남은 공간 경고.

2026-11-28 C 드라이브가 꽉 차 그날 글쓰기가 연달아 실패했다. 자동 작업이 남기는 큰 파일 가운데
다시 쓰지 않는 것만 지운다. 발행 기록(data/), 원화 보관함, 글 내용(post.json 등 작은 파일)은 건드리지 않는다.

- output/<블로그>/<날짜…>/ : KEEP_DAYS일 지난 폴더의 그림·PDF(다시 쓰기는 그날·다음 날까지만 쓴다)
- logs/ : 스크린샷(png) SCREENSHOT_DAYS일, 로그 LOG_DAYS일 지난 것
- ~/.codex/generated_images : 원화·삽화를 만든 뒤 우리 폴더로 옮겨 둔 원본(CODEX_DAYS일 지난 것)
- 임시 폴더의 Playwright 찌꺼기(playwright*) : TEMP_DAYS일 지난 것
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import time
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

KEEP_DAYS = 14
SCREENSHOT_DAYS = 14
LOG_DAYS = 45
CODEX_DAYS = 3
TEMP_DAYS = 2
WARN_FREE_GB = 5.0
HEAVY = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf", ".mp4", ".zip"}
SKIP_OUTPUT = {"lab"}          # output/lab: 성장 실험실 원본(따로 관리)
STATE = "cleanup_state.json"


def _old(path: Path, days: float, now: float) -> bool:
    try:
        return now - path.stat().st_mtime > days * 86400
    except OSError:
        return False


def _rm_file(path: Path) -> int:
    try:
        size = path.stat().st_size
        path.unlink()
        return size
    except OSError:
        return 0


def _rm_tree(path: Path) -> int:
    size = sum(_size(f) for f in path.rglob("*") if f.is_file())
    shutil.rmtree(path, ignore_errors=True)
    return 0 if path.exists() else size


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def clean(output: Path, logs: Path, codex_home: Path | None = None, temp: Path | None = None,
          now: float | None = None) -> dict[str, int]:
    """지운 바이트 수를 종류별로 돌려준다."""
    now = now or time.time()
    freed = {"output": 0, "logs": 0, "codex": 0, "temp": 0}
    if output.is_dir():
        for blog in output.iterdir():
            if not blog.is_dir() or blog.name in SKIP_OUTPUT:
                continue
            for day in blog.iterdir():
                if not day.is_dir() or not day.name[:4].isdigit() or not _old(day, KEEP_DAYS, now):
                    continue
                for f in day.rglob("*"):
                    if f.is_file() and f.suffix.lower() in HEAVY and _old(f, KEEP_DAYS, now):
                        freed["output"] += _rm_file(f)
    if logs.is_dir():
        for f in logs.rglob("*"):
            if not f.is_file() or f.name.startswith("."):          # .run-*.lock 같은 잠금 파일은 두기
                continue
            days = SCREENSHOT_DAYS if f.suffix.lower() in HEAVY else LOG_DAYS
            if _old(f, days, now):
                freed["logs"] += _rm_file(f)
    gen = (codex_home or _codex_home()) / "generated_images"
    if gen.is_dir():
        for d in gen.iterdir():
            if _old(d, CODEX_DAYS, now):
                freed["codex"] += _rm_tree(d) if d.is_dir() else _rm_file(d)
    tmp = temp or Path(tempfile.gettempdir())
    if tmp.is_dir():
        for d in tmp.glob("playwright*"):
            if _old(d, TEMP_DAYS, now):
                freed["temp"] += _rm_tree(d) if d.is_dir() else _rm_file(d)
    return freed


def free_gb(path: Path) -> float:
    return shutil.disk_usage(path).free / 1024 ** 3


def daily(data: Path, output: Path, logs: Path, today: str | None = None, alert=None, **kw) -> str | None:
    """하루 한 번만 정리하고, 남은 공간이 WARN_FREE_GB보다 적으면 알림을 남긴다(하루 한 번). 요약 한 줄을 돌려준다."""
    today = today or datetime.now().strftime("%Y-%m-%d")
    state_path = data / STATE
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    if state.get("date") == today:
        return None
    freed = clean(output, logs, **kw)
    total = sum(freed.values())
    try:
        free = free_gb(output if output.exists() else data)
    except OSError:
        free = -1.0
    msg = f"저장 공간 정리: {total / 1024 ** 2:,.0f}MB 비움 · 남은 공간 {free:.1f}GB"
    if 0 <= free < WARN_FREE_GB:
        text = (f"[PC 저장 공간 부족] C 드라이브 남은 공간이 {free:.1f}GB예요(자동 정리 뒤). "
                f"꽉 차면 그날 글쓰기가 모두 실패합니다. 휴지통 비우기·디스크 정리를 해 주세요.")
        try:
            if alert:
                alert(text)
            else:
                from naver_autopost import notify
                notify.record(text)
        except Exception as e:  # noqa: BLE001
            log.warning("저장 공간 알림 실패: %s", e)
    data.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({"date": today, "freed": freed, "free_gb": round(free, 1)}, ensure_ascii=False),
                          encoding="utf-8")
    return msg
