"""Claude Code를 헤드리스(-p)로 실행해 글을 쓰고(edu-auto-post) 팩트체크한다(edu-auto-factcheck)."""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import content, persona
from .config import ROOT, Config

log = logging.getLogger(__name__)

# 글쓰기·검수에 필요한 도구만 허용한다(쉘은 JSON 확인용 python만).
ALLOWED_TOOLS = [
    "WebSearch", "WebFetch", "Read", "Write", "Edit", "Glob", "Grep", "Skill",
    "Bash(python:*)", "Bash(python3:*)", "Bash(py:*)",
    "Bash(.venv/Scripts/python.exe:*)", "Bash(.venv/bin/python:*)",
    "mcp__claude_ai_Google_Drive__search_files",
    "mcp__claude_ai_Google_Drive__read_file_content",
]


class GenerationError(RuntimeError):
    pass


class NoPostError(GenerationError):
    """Claude가 post.json을 만들지 않고 끝났다(원문을 못 열어 질문으로 끝내는 등). 다른 주제로 다시 쓰면 된다."""


class ClaudeLimitError(GenerationError):
    """Claude 구독 사용 한도에 걸렸다. reset_at(KST) 이후에 다시 하면 된다."""

    def __init__(self, message: str, reset_at: datetime):
        super().__init__(message)
        self.reset_at = reset_at


KST = ZoneInfo("Asia/Seoul")
_LIMIT_TEXT = re.compile(r"(usage|session|weekly|5-hour|hour)\s*limit|limit (reached|exceeded)|hit your", re.I)
_RESETS = re.compile(r"resets\s+(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?(?:\s*\(([^)]+)\))?", re.I)


def limit_reset_at(text: str, now: datetime | None = None) -> datetime | None:
    """'You've hit your session limit · resets 7:30am (Asia/Seoul)' 같은 문구에서 풀리는 시각을 구한다.
    한도 문구가 아니면 None, 시각을 못 읽으면 1시간 뒤로 본다."""
    if not _LIMIT_TEXT.search(text or ""):
        return None
    now = now or datetime.now(KST)
    m = _RESETS.search(text)
    if not m:
        return now + timedelta(hours=1)
    hour, minute, ampm, tzname = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower(), m.group(4)
    if ampm == "pm" and hour != 12:
        hour += 12
    elif ampm == "am" and hour == 12:
        hour = 0
    try:
        tz = ZoneInfo(tzname) if tzname else KST
    except Exception:  # noqa: BLE001 - 모르는 시간대 이름이면 한국 시각으로 본다
        tz = KST
    local_now = now.astimezone(tz)
    try:
        reset = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    except ValueError:
        return now + timedelta(hours=1)
    if reset <= local_now:
        reset += timedelta(days=1)
    return reset.astimezone(KST)


def _claude_bin(cfg: Config) -> str:
    found = shutil.which(cfg.claude_bin)
    if not found:
        raise GenerationError(
            f"'{cfg.claude_bin}' 명령을 찾지 못했습니다. Claude Code 설치 후 로그인했는지 확인하세요."
        )
    return found


def _run_claude(cfg: Config, prompt: str, log_file: Path, light: bool = False,
                tools: list[str] | None = None, permission_mode: str = "acceptEdits") -> None:
    """tools·permission_mode: 쓰기 범위를 좁혀야 하는 작업(성장 실험실 리뷰)은 permission_mode="default"와
    경로가 붙은 Write(...) 규칙만 허용해, 목록에 없는 도구·경로는 묻지 않고 거절되게 한다."""
    cmd = [
        _claude_bin(cfg), "-p",
        "--permission-mode", permission_mode,
        "--allowedTools", ",".join(tools or ALLOWED_TOOLS),
        "--output-format", "json",
    ]
    model = cfg.claude_model_light if light else cfg.claude_model
    if model:
        cmd += ["--model", model]
    log.info("Claude 실행(%s): %s", model or "기본 모델", log_file.name)
    try:
        proc = subprocess.run(
            # 프롬프트는 stdin으로 넘긴다(Windows의 claude.cmd는 여러 줄 한글 인자를 망가뜨린다).
            cmd, input=prompt, cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
            # Claude가 돌리는 확인용 python이 Windows 콘솔(cp949)에서 이모지를 출력하다 멈추지 않게 한다.
            env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
            errors="replace", timeout=cfg.generate_timeout,
        )
    except subprocess.TimeoutExpired as e:
        raise GenerationError(f"Claude 실행 시간 초과({cfg.generate_timeout}초)") from e
    log_file.write_text(proc.stdout + "\n--- stderr ---\n" + proc.stderr, encoding="utf-8")
    try:
        result = json.loads(proc.stdout)
    except json.JSONDecodeError:
        result = None
    if not isinstance(result, dict):
        result = {}
    text = str(result.get("result", ""))
    if proc.returncode != 0 or result.get("is_error"):
        reset = limit_reset_at(f"{text}\n{proc.stderr}") if (
            result.get("api_error_status") == 429 or _LIMIT_TEXT.search(f"{text}\n{proc.stderr}")) else None
        if result.get("api_error_status") == 429 and reset is None:
            reset = datetime.now(KST) + timedelta(hours=1)
        if reset is not None:
            raise ClaudeLimitError(f"Claude 사용 한도: {text.strip()[:200]}", reset)
    if proc.returncode != 0:
        detail = (proc.stderr.strip() or proc.stdout.strip())[-600:]
        raise GenerationError(f"Claude 실행 실패(exit {proc.returncode}). 로그: {log_file}\n{detail}")
    if result.get("is_error"):
        raise GenerationError(f"Claude 오류: {text[:300]}")
    if result:
        log.info("Claude 결과: %s", text.strip()[-300:])


# 헤드리스 실행에서는 프로젝트 폴더 밖(윈도우 Temp 등)에 파일을 쓰거나 지울 권한이 없다.
# 거기에 고칠 스크립트를 만들려다 막히면 Claude가 '계획만 세우고' 결과 파일 없이 끝난다(2026-11-11 장소 글 검수).
FILE_RULES = (
    "\n\n[파일 규칙] 파일은 OUTPUT_DIR 안에서만 만들고 고친다(Write·Edit 도구). OUTPUT_DIR 밖(윈도우 Temp 같은 임시 폴더)에는 "
    "쓸 권한이 없어 실패한다. JSON을 고칠 파이썬 스크립트가 필요하면 OUTPUT_DIR 안에 만들어 실행하라. "
    "파일을 지우는 명령은 쓰지 마라(남겨 둬도 된다). 끝내기 전에 결과 파일을 반드시 저장하라."
)


def _rel(path: Path) -> Path:
    return path.relative_to(ROOT) if path.is_relative_to(ROOT) else path


def _persona_lines(cfg: Config, recent: bool = True, out_dir: Path | None = None) -> str:
    """페르소나 파일 위치(없으면 '(없음)')와 최근 자동 글에서 쓴 에피소드 번호.
    경험 메모를 쓰는 블로그면 OUTPUT_DIR/experience_notes.json(아직 안 쓴 메모) 위치도 알린다."""
    notes_line = ""
    if cfg.profile.formats and recent:
        from . import formats, history
        past = formats.recent(history.load(cfg.history_file), datetime.now(KST).strftime("%Y-%m-%d"))
        voice = formats.write_recent_voice(cfg.output_dir, [d for d, _ in past], out_dir) if out_dir else None
        notes_line += f"RECENT_VOICE_FILE={_rel(voice) if voice else '(없음)'}\n"
        notes_line += f"RECENT_FORMATS={', '.join(f'{d[5:]} {f}' for d, f in past) or '(없음)'}\n"
    if cfg.profile.experience_notes and out_dir is not None:
        f = out_dir / "experience_notes.json"
        notes_line += f"EXPERIENCE_NOTES_FILE={_rel(f) if f.exists() else '(없음)'}\n"
    if cfg.profile.photo_store and out_dir is not None:
        f = out_dir / "photo_store.json"
        notes_line += f"PHOTO_STORE_FILE={_rel(f) if f.exists() else '(없음)'}\n"
    p = persona.path()
    if not cfg.profile.use_persona or not p.exists():
        return "PERSONA_FILE=(없음)\n" + notes_line
    lines = f"PERSONA_FILE={_rel(p)}\n"
    if recent:
        used = persona.recent_used(sorted(cfg.data_dir.glob("published_*.json")))
        lines += f"RECENT_PERSONA_EPISODES={','.join(used) or '(없음)'}\n"
    return lines + notes_line


def _lab_brief(cfg: Config, today: str) -> str:
    """성장 실험실 안내(오늘 차례·주제·화풍). 실험실 대상 블로그가 아니거나 실패하면 빈 문자열."""
    try:
        from growth_lab import brief, config as lab_config
        return brief.for_blog(cfg.profile.name, today) if lab_config.enabled(cfg.profile.name) else ""
    except Exception as e:  # noqa: BLE001 - 실험실 문제로 글쓰기가 멈추면 안 된다
        log.warning("성장 실험실 안내 실패(원래대로 씁니다): %s", e)
        return ""


def _market_brief(cfg: Config, out_dir: Path, today: str) -> str:
    """시황 글이면 시장 대시보드의 오늘 요약을 OUTPUT_DIR/market_brief.json에 받아 두고 그 위치를 알려준다."""
    if cfg.profile.name != "market":
        return ""
    from market_dashboard import brief

    path = out_dir / "market_brief.json"
    site = os.environ.get("DASHBOARD_URL") or brief.DASHBOARD_URL
    if path.exists():   # 예전에 받아 둔 요약에 미국 섹터·한국 종목이 빠져 있으면 다시 받는다
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old = {}
        if old.get("date") != today or not all(old.get(k) for k in brief.REQUIRED):
            path.unlink()
    if not path.exists():
        brief.for_post(today, path, site_url=site)
    try:   # 대시보드가 새 주소(내 도메인)로 옮겼으면 요약에 적힌 주소를 쓴다
        site = json.loads(path.read_text(encoding="utf-8")).get("dashboard_url") or site
    except (OSError, ValueError):
        pass
    return f"MARKET_BRIEF={_rel(path)}\nDASHBOARD_URL={site}\n"


VIEW_AGE = 7      # 발행 후 이 날수까지의 조회수 합으로 클러스터 성적을 본다


def _views_brief(cfg: Config, out_dir: Path, today: str) -> str:
    """성장 실험실이 모은 글별 일별 조회수(data/lab/daily_<프로필>.json)가 있으면, 발행 이력에 7일 조회수를 붙여
    OUTPUT_DIR/views.json으로 넘긴다(클러스터를 이어 쓸지·접을지 판단용). 없거나 실패하면 빈 문자열."""
    daily_path = cfg.data_dir / "lab" / f"daily_{cfg.profile.name}.json"
    if not daily_path.exists():
        return ""
    try:
        from datetime import date as _date, timedelta as _td

        from . import history
        daily = json.loads(daily_path.read_text(encoding="utf-8"))
        fetched, posts = set(daily.get("fetched") or []), daily.get("posts") or {}
        d0 = _date.fromisoformat(today)
        rows = []
        for e in history.load(cfg.history_file):
            if e.get("source") != "autopost" or not e.get("url"):
                continue
            pub = _date.fromisoformat(str(e.get("date", ""))[:10])
            key = e["url"].split("?")[0].split("#")[0].rstrip("/")
            by_day = posts.get(key, {})
            days = [(pub + _td(days=i)).isoformat() for i in range(VIEW_AGE + 1)]
            v7 = (sum(int(by_day.get(d, 0)) for d in days)
                  if (pub + _td(days=VIEW_AGE)) < d0 and all(d in fetched for d in days) else None)
            rows.append({"date": pub.isoformat(), "title": e.get("title", ""), "lane": e.get("lane", ""),
                         "cluster": e.get("cluster", ""), f"views_{VIEW_AGE}d": v7,
                         "views_total": sum(int(v) for v in by_day.values()),
                         **({"format": e["format"]} if e.get("format") else {})})
        path = out_dir / "views.json"
        path.write_text(json.dumps(sorted(rows, key=lambda r: r["date"], reverse=True)[:80], ensure_ascii=False,
                                   indent=1), encoding="utf-8")
        return f"VIEWS_FILE={_rel(path)}\n"
    except Exception as e:  # noqa: BLE001 - 조회수 자료가 없어도 글은 쓴다
        log.warning("조회수 자료를 넘기지 못했습니다: %s", e)
        return ""


def write_post(cfg: Config, out_dir: Path, today: str, feedback: str = "") -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    market = _market_brief(cfg, out_dir, today) + _views_brief(cfg, out_dir, today)
    related = [p for p in sorted(cfg.data_dir.glob("published_*.json")) if p != cfg.history_file]
    prompt = (
        f"/{cfg.profile.write_skill}\n\n"
        f"TODAY={today}\nOUTPUT_DIR={_rel(out_dir)}\nHISTORY_FILE={_rel(cfg.history_file)}\n"
        f"RELATED_HISTORY_FILES={','.join(str(_rel(p)) for p in related) or '(없음)'}\n"
        f"ILLUSTRATIONS={min(cfg.illustration_count, cfg.profile.max_illustrations) if cfg.profile.illustrations else 0}\n"
        f"{market}{_persona_lines(cfg, out_dir=out_dir)}\n"
        f"스킬 지침대로 오늘의 {cfg.profile.label} 정보성 글 1편을 완성해 OUTPUT_DIR/post.json에 저장하라. "
        "사람 검토 없이 자동 발행되므로 사실 정확성이 최우선이다. 질문하지 말고 끝까지 진행하라. "
        "고른 주제의 원문(보도자료·PDF 등)을 열 수 없으면 사람에게 묻지 말고, 원문을 확인할 수 있는 다른 주제로 바꿔 끝까지 써라."
    )
    if cfg.profile.photos:
        prompt = _place_prompt(cfg, out_dir, today, related)
    if cfg.profile.worksheet:
        prompt += (f"\nWORKSHEET_FILE={_rel(out_dir / 'worksheet.json')}\n"
                   "오늘 글은 이미 만들어 둔 무료 활동지(WORKSHEET_FILE, 장 이미지 worksheet_p*.png·미리보기 worksheet_cover.png)의 "
                   "나눔글이다. 새 활동지를 지어내지 말고 그 활동지를 소개하라. PDF는 [[IMAGE:worksheet_pdf]] 자리에 첨부파일로 들어간다(다운로드 주소를 따로 쓰지 마라).")
    lab = _lab_brief(cfg, today)
    if lab:
        prompt += "\n\n" + lab
    if feedback:
        prompt += (f"\n\n직전 시도는 아래 이유로 발행이 거부되었다. "
                   f"{'같은 장소·같은 사진으로' if cfg.profile.photos else '다른 주제를 고르거나'} 문제를 해결하라:\n{feedback}")
    _run_claude(cfg, prompt + FILE_RULES, out_dir / "claude_write.log")
    post_path = out_dir / "post.json"
    if not post_path.exists():
        raise NoPostError("post.json이 만들어지지 않았습니다(Claude가 글을 쓰지 않고 끝남)")
    return post_path


def _place_prompt(cfg: Config, out_dir: Path, today: str, related: list[Path]) -> str:
    """장소 글(직접 찍은 사진 + 메모): 글감은 정해져 있으니 주제를 고르지 않는다."""
    return (
        f"/{cfg.profile.write_skill}\n\n"
        f"TODAY={today}\nOUTPUT_DIR={_rel(out_dir)}\nHISTORY_FILE={_rel(cfg.history_file)}\n"
        f"RELATED_HISTORY_FILES={','.join(str(_rel(p)) for p in related) or '(없음)'}\n"
        f"MEMO_FILE={_rel(out_dir / 'memo.txt')}\nPHOTOS_FILE={_rel(out_dir / 'photos.json')}\n"
        f"{_persona_lines(cfg)}\n"
        "스킬 지침대로 블로그 주인이 아이들과 직접 다녀온 장소 소개 글 1편을 완성해 OUTPUT_DIR/post.json에 저장하라. "
        "경험·아이 반응·느낌은 MEMO_FILE(과 PERSONA_FILE)에 적힌 것만 쓰고 지어내지 마라. "
        "사진은 OUTPUT_DIR의 photo_*.jpg를 Read로 직접 보고 고른다(원본 폴더는 열지 마라). "
        "운영시간·요금·주차 같은 장소 정보는 공식 홈페이지로 오늘 기준을 확인하고, 확인되지 않으면 쓰지 마라. "
        "사람 검토 없이 자동 발행된다. 질문하지 말고 끝까지 진행하라."
    )


def circled(n: int) -> str:
    """1→①, 21→㉑, 36→㊱ (50까지). 그 밖은 숫자 그대로."""
    if 1 <= n <= 20:
        return chr(0x2460 + n - 1)
    if 21 <= n <= 35:
        return chr(0x3251 + n - 21)
    if 36 <= n <= 50:
        return chr(0x32B1 + n - 36)
    return str(n)


def restyle_post(cfg: Config, out_dir: Path, number: int) -> None:
    """발행했던 글을 새 형식으로만 고친다(사실·출처는 그대로). 웹 검색·원문 다시 받기를 하지 않아 가볍다."""
    prompt = (
        f"/{cfg.profile.write_skill}\n\n"
        f"OUTPUT_DIR={_rel(out_dir)}\nMODE=restyle\nSERIES_NO={number} (제목·썸네일에는 원문자 {circled(number)})\n"
        f"HISTORY_FILE={_rel(cfg.history_file)}\n"
        f"{_persona_lines(cfg, recent=False)}\n"
        "OUTPUT_DIR/post.json은 이미 원문 확인과 팩트체크를 통과해 발행했던 글이다. 블로그 주인이 형식을 바꿔 다시 발행한다. "
        "사실·수치·출처(sources)·claims·본문 챕터 내용은 바꾸지 말고, 스킬의 지금 형식(제목·도입·썸네일 규칙)에 맞춰 "
        "다음만 고쳐 같은 파일에 저장하라: (1) title과 title_candidates (2) 3줄 요약 다음 도입 첫 문단 "
        "(3) thumbnail과 series 번호 (4) 본문에 남은 옛 시리즈 번호 표기. "
        "웹 검색이나 원문 다시 받기는 하지 마라(필요한 원문은 OUTPUT_DIR의 src_*.txt에 있다). 질문하지 말고 끝까지 진행하라."
    )
    _run_claude(cfg, prompt + FILE_RULES, out_dir / "claude_restyle.log")


def repair_post(cfg: Config, out_dir: Path, errors: list[str]) -> None:
    """구조 검사에서 떨어진 글을 버리지 않고, 같은 주제·내용으로 그 문제만 고치게 한다."""
    prompt = (
        f"/{cfg.profile.write_skill}\n\n"
        f"OUTPUT_DIR={_rel(out_dir)}\nMODE=repair\n{_persona_lines(cfg, recent=False, out_dir=out_dir)}\n"
        "OUTPUT_DIR/post.json은 이미 다 쓴 글인데 발행 전 구조 검사에서 아래 문제로 떨어졌다. "
        "새 글을 쓰지 말고 주제·제목·본문 내용은 그대로 둔 채 아래 문제만 고쳐 같은 post.json에 저장하라. "
        "출처가 부족하면 글을 쓰며 실제로 확인한 자료와, 지금 웹에서 새로 열어 본문을 확인한 공식 자료로 sources를 채워라. "
        "열어 보지 않은 출처나 주소를 지어내지 마라. "
        "'글 틀 반복:'으로 시작하는 문제가 있을 때만 제목·도입·소제목·챕터 순서를 바꿔도 된다(사실·출처는 그대로). 질문하지 말고 끝까지 진행하라.\n- " + "\n- ".join(errors)
    )
    _run_claude(cfg, prompt + FILE_RULES, out_dir / "claude_repair.log")


def factcheck(cfg: Config, out_dir: Path) -> dict:
    prompt = (
        f"/{cfg.profile.factcheck_skill}\n\n"
        f"OUTPUT_DIR={_rel(out_dir)}\nMODE=check\n{_persona_lines(cfg, recent=False, out_dir=out_dir)}\n"
        "스킬 지침대로 post.json(과 일러스트가 있으면 그 이미지)을 검수하고 factcheck.json을 저장하라. "
        "질문하지 말고 끝까지 진행하라."
    )
    fc_path = out_dir / "factcheck.json"
    fc_path.unlink(missing_ok=True)          # 지난 시도의 판정을 이번 판정으로 잘못 읽지 않게
    _run_claude(cfg, prompt + FILE_RULES, out_dir / "claude_factcheck.log")
    if not fc_path.exists():
        # 검수는 했는데 저장 단계에서 막혀 끝나는 경우가 있다. 글을 버리기 전에 한 번 더 저장을 요청한다.
        log.warning("factcheck.json이 없어 검수를 한 번 더 요청합니다")
        _run_claude(cfg, prompt + FILE_RULES + (
            "\n\n직전 검수는 factcheck.json을 저장하지 못하고 끝났다. 이번에는 고칠 것은 Edit 도구로 OUTPUT_DIR/post.json에 "
            "바로 반영하고, 마지막에 Write 도구로 OUTPUT_DIR/factcheck.json을 반드시 저장하라."),
            out_dir / "claude_factcheck_retry.log")
    if not fc_path.exists():
        raise GenerationError("factcheck.json이 만들어지지 않았습니다(검수 기록: claude_factcheck.log, claude_factcheck_retry.log)")
    return content.load_json_file(fc_path)


def apply_gpt_review(cfg: Config, out_dir: Path, round_no: int) -> dict:
    """ChatGPT 지적을 Claude가 원문으로 재확인해 맞는 것만 반영한다(한쪽 모델의 오판 방지)."""
    prompt = (
        f"/{cfg.profile.factcheck_skill}\n\n"
        f"OUTPUT_DIR={_rel(out_dir)}\nMODE=apply_gpt_review\n{_persona_lines(cfg, recent=False, out_dir=out_dir)}\n"
        "스킬 지침의 MODE=apply_gpt_review 절차대로 gpt_review.json의 지적을 원문과 대조해 반영하고 "
        "gpt_applied.json을 저장하라. 질문하지 말고 끝까지 진행하라."
    )
    path = out_dir / "gpt_applied.json"
    path.unlink(missing_ok=True)
    _run_claude(cfg, prompt + FILE_RULES, out_dir / f"claude_apply_gpt_{round_no}.log", light=True)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
