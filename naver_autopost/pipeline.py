"""하루 1편: 글쓰기 → 구조 검증 → 일러스트(ChatGPT·Codex) → Claude 팩트체크 → ChatGPT 팩트체크
→ 핵심 인포그래픽(Codex onepage 스킬) → 이미지 → 네이버 발행 → 이력 기록 → 알림."""
from __future__ import annotations

import json
import logging
import re
import os
import shutil
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import formats as post_formats
from . import notes as exp_notes
from . import photo_store
from . import (codex_image, content, gemini_client, generate, history, images, infographic, notify,
               openai_client, persona, places, social, source_shot)
from .config import Config
from .errors import ExternalAccountError

log = logging.getLogger(__name__)
KST = ZoneInfo("Asia/Seoul")


class Rejected(Exception):
    """이번 시도의 글이 발행 기준에 못 미침(다른 주제로 다시 시도)."""


def today_kst() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d")


def setup_logging(cfg: Config, name: str) -> None:
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(cfg.log_dir / f"{name}.log", encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )


class _Lock:
    """같은 시간에 두 번 실행되는 것(예: 작업 스케줄러 중복 실행)을 막는다."""

    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            age = datetime.now().timestamp() - self.path.stat().st_mtime
            if age < 4 * 3600:
                raise RuntimeError(f"이미 실행 중입니다({self.path}). 멈춘 실행이면 이 파일을 지우세요.")
            self.path.unlink()
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        return self

    def __exit__(self, *exc):
        self.path.unlink(missing_ok=True)


class _PublishLock:
    """교육·유아 작업이 같은 PC에서 동시에 네이버 에디터에 글을 넣지 않게 한다(클립보드는 PC에 하나뿐).
    다른 쪽이 발행 중이면 끝날 때까지 기다린다. 오래된 잠금(비정상 종료)은 걷어 낸다."""

    def __init__(self, path: Path, wait_sec: int = 1800, stale_sec: int = 1800, poll: float = 10):
        self.path, self.wait_sec, self.stale_sec, self.poll = path, wait_sec, stale_sec, poll

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.time() + self.wait_sec
        told = False
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > self.stale_sec:
                        self.path.unlink(missing_ok=True)
                        continue
                except FileNotFoundError:
                    continue
                if time.time() > deadline:
                    raise RuntimeError(f"다른 블로그 발행이 끝나지 않아 기다리다 멈췄습니다({self.path})")
                if not told:
                    log.info("다른 블로그가 발행 중이라 끝날 때까지 기다립니다")
                    told = True
                _sleep(self.poll)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        return self

    def __exit__(self, *exc):
        self.path.unlink(missing_ok=True)


def _load_post(path: Path) -> dict:
    return content.normalize(content.load_json_file(path))


def _save_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _drop_images(post: dict, names: set[str], out_dir: Path, why: str) -> None:
    if not names:
        return
    log.warning("이미지 %s 제외(%s)", sorted(names), why)
    post["body_html"] = content.remove_markers(post["body_html"], names)
    post["illustrations"] = [i for i in post.get("illustrations") or [] if i.get("name") not in names]
    if post.get("photos"):
        post["photos"] = [p for p in post["photos"] if p.get("name") not in names]
    for name in names:
        (out_dir / f"{name}.png").unlink(missing_ok=True)
        (out_dir / f"{name}.jpg").unlink(missing_ok=True)


def image_generator(cfg: Config):
    """IMAGE_BACKEND: codex(ChatGPT 구독, 기본) / gemini / openai(API)"""
    return {"codex": codex_image, "gemini": gemini_client, "openai": openai_client}.get(cfg.image_backend, codex_image)


def _make_illustrations(cfg: Config, post: dict, out_dir: Path) -> None:
    failed = set()
    for ill in post.get("illustrations") or []:
        name = ill.get("name", "")
        if (out_dir / f"{name}.png").exists():      # 이어서 실행할 때 이미 만든 그림은 재사용
            continue
        try:
            image_generator(cfg).generate_image(cfg, ill["prompt"], out_dir / f"{name}.png")
            log.info("일러스트 생성(%s): %s", cfg.image_backend, name)
        except ExternalAccountError:
            raise                                    # 잔액·키 문제는 그림만 빼지 말고 멈춘다
        except Exception as e:
            log.warning("일러스트 %s 생성 실패: %s", name, e)
            failed.add(name)
    _drop_images(post, failed, out_dir, "생성 실패")


def _published_issues(post: dict, issues: list[dict]) -> list[dict]:
    """실제로 블로그에 보이는 글(제목·본문·썸네일·카드)에 있는 문장에 대한 지적만 남긴다.
    발행되지 않는 내부 출처 목록(sources)의 표기 지적 때문에 좋은 글을 버리지 않기 위해서다."""
    def norm(text: str) -> str:
        return re.sub(r"\s+", "", text or "")
    visible = norm(" ".join([
        post.get("title", ""), content.html_to_text(post.get("body_html", "")),
        json.dumps(post.get("thumbnail", {}), ensure_ascii=False),
        json.dumps(post.get("card", {}), ensure_ascii=False),
    ]))
    kept = []
    for issue in issues:
        text = norm(issue.get("text", ""))
        if not text or text in visible or text[:30] in visible:
            kept.append(issue)
    return kept


def _gpt_factcheck(cfg: Config, post_path: Path, out_dir: Path) -> dict:
    """ChatGPT 교차검증. 확실히 틀린 사실만 지적받아 Claude가 원문으로 재확인해 반영한다.
    확인은 최대 GPT_CHECK_ROUNDS번(기본 2번)이고, 마지막 확인의 지적까지 반영하면 재검사 없이 발행한다
    (매일 쓰는 글이라 글을 버리고 새로 쓰는 비용이 크다)."""
    post = _load_post(post_path)
    last_round = cfg.gpt_check_rounds
    for round_no in range(1, last_round + 1):
        review = openai_client.factcheck(cfg, post)
        _save_json(out_dir / f"gpt_factcheck_{round_no}.json", review)
        if review["verdict"] == "fix":
            visible = _published_issues(post, review.get("issues", []))
            if not visible:
                log.info("ChatGPT 지적 %d건은 모두 발행되지 않는 출처 목록 표기라 통과로 봅니다",
                         len(review.get("issues", [])))
                return post
            review["issues"] = visible
        if review["verdict"] == "pass":
            return post
        _save_json(out_dir / "gpt_review.json", review)
        applied = generate.apply_gpt_review(cfg, out_dir, round_no)
        log.info("ChatGPT 지적 반영: 적용 %d건, 반박 %d건",
                 len(applied.get("applied", [])), len(applied.get("rejected", [])))
        before, post = post, _load_post(post_path)
        _save_json(post_path, post)
        if post == before and applied.get("rejected") and not applied.get("applied"):
            # Claude가 원문을 열어 지적을 모두 반박하고 글을 한 글자도 안 고쳤다.
            # 같은 글을 ChatGPT에 다시 물어도 같은 지적만 반복되므로 여기서 끝내고, 반박 내역을 남긴다.
            _save_json(out_dir / "gpt_disputed.json", {"round": round_no, "issues": review.get("issues", []),
                                                      "rejected": applied.get("rejected", [])})
            log.warning("ChatGPT 지적 %d건을 Claude가 원문으로 모두 반박해 글이 바뀌지 않았습니다. "
                        "재검사를 생략하고 통과로 봅니다(근거: gpt_disputed.json)",
                        len(applied.get("rejected", [])))
            return post
    log.info("ChatGPT 확인 %d회를 마쳐 마지막 지적까지 반영하고 발행합니다", last_round)
    return post


def _stage(out_dir: Path) -> dict:
    path = out_dir / "stage.json"
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except json.JSONDecodeError:
        return {}


def _mark(out_dir: Path, **flags) -> None:
    _save_json(out_dir / "stage.json", {**_stage(out_dir), **flags})


def _load_fixed(post_path: Path, card: bool = True, formats: bool = False) -> dict:
    post = _load_post(post_path)
    if formats:
        if post.get("format") not in post_formats.FORMATS:
            post["format"] = post_formats.infer(post)
            log.info("글 형식이 적혀 있지 않아 뼈대로 정했습니다: %s", post["format"])
        if post_formats.drop_card(post):
            log.info("%s 형식이라 본문의 요약 카드를 뺐습니다", post["format"])
        card = card and post_formats.uses_card(post)
    if card:
        post["body_html"], moved = content.fix_card_marker(post["body_html"])
        if moved:
            log.info("요약 카드 자리([[IMAGE:card]])를 맞췄습니다")
    _save_json(post_path, post)
    return post


def _fix_structure(cfg: Config, out_dir: Path, post_path: Path, today: str) -> dict:
    """구조 검사. 떨어지면 글을 버리기 전에 같은 글을 한 번 고치게 한다(출처 부족 같은 형식 문제로 주제를 날리지 않게)."""
    entries = history.load(cfg.history_file) if cfg.profile.formats else []

    def check() -> tuple[dict, list[str], list[str], list[str]]:
        """(글, 발행을 막는 문제, 형식 뼈대 문제, 최근 글과 틀 반복). 뒤의 둘은 고쳐 보되 그것 때문에 글을 버리지 않는다."""
        p = _load_fixed(post_path, cfg.profile.summary_card, cfg.profile.formats)
        shape = post_formats.problems(p) if cfg.profile.formats else []
        again = post_formats.repeats(p, entries, today) if cfg.profile.formats else []
        return p, [e for e in content.validate(p, cfg.profile) if e not in shape], shape, again

    post, errors, shape, again = check()
    if not (errors or shape or again):
        return post
    log.warning("구조 검증 실패 → 같은 글을 고칩니다:\n- %s", "\n- ".join(errors + shape + again))
    good = None if errors else (json.loads(json.dumps(post)), shape, again)     # 틀만 어긋난 글은 그대로도 발행할 수 있다
    try:
        generate.repair_post(cfg, out_dir, errors + shape + again)
        post, errors, shape, again = check()
    except generate.ClaudeLimitError:
        raise
    except Exception as e:  # noqa: BLE001
        if good is None:
            raise
        log.warning("글 틀을 고치다 실패했습니다: %s", e)
        errors = [str(e)]
    if errors and good is not None:
        log.warning("글 틀을 고친 글을 쓸 수 없어 고치기 전 글로 되돌립니다:\n- %s", "\n- ".join(errors))
        (post, shape, again), errors = good, []
        _save_json(post_path, post)
    if errors:
        raise Rejected("구조 검증 실패:\n- " + "\n- ".join(errors))
    if shape or again:
        log.warning("글 틀이 다 맞지 않지만 발행합니다:\n- %s", "\n- ".join(shape + again))
    if shape:                                     # 형식별 조회수 비교에서는 뺀다
        post["format_ok"] = False
        _save_json(post_path, post)
    log.info("고친 글이 구조 검증을 통과했습니다")
    return post


def _attach_photos(cfg: Config, post_path: Path, out_dir: Path) -> None:
    """사진 창고에서 고른 사진을 글 폴더로 가져온다."""
    if not cfg.profile.photo_store:
        return
    post = content.load_json_file(post_path)
    photo_store.attach(post, out_dir)
    _save_json(post_path, post)


def _photo_note(cfg: Config, post: dict, now: datetime | None = None) -> str:
    """발행 알림: 쓴 사진 수, 그리고 월요일에 사진이 모자라면 채워 달라는 부탁."""
    if not cfg.profile.photo_store:
        return ""
    used = len(post.get("photos") or [])
    note = f"\n📷 직접 찍은 사진 {used}장을 썼습니다" if used else ""
    try:
        if (now or datetime.now(KST)).weekday() == 0 and (photo_store.root() / photo_store.INDEX).exists():
            left = len(photo_store.available(cfg))
            if left < photo_store.LOW_STOCK:
                note += f"\n📷 글에 쓸 사진이 {left}장 남았어요. {photo_store.root() / photo_store.INBOX}에 새 사진을 넣어 주세요."
    except Exception as e:  # noqa: BLE001
        log.warning("사진 창고 확인 실패: %s", e)
    return note


def _notes_reminder(cfg: Config, post: dict, out_dir: Path, now: datetime | None = None) -> str:
    """발행 알림 끝 한 줄: 이번 글에 쓴 경험 메모, 그리고 월요일에 메모가 한 주 넘게 비었으면 적어 달라는 부탁."""
    if not cfg.profile.experience_notes:
        return ""
    note = ""
    used = exp_notes.clean_used(post.get("notes_used"), out_dir)
    if used:
        note += f"\n✍️ 경험 메모 {len(used)}개를 썼습니다({', '.join(used)})"
    now = now or datetime.now(KST)
    if now.weekday() == 0 and exp_notes.stale():
        note += (f"\n✍️ 이번 주 경험 메모가 비어 있어요. {exp_notes.path().relative_to(exp_notes.ROOT) if exp_notes.path().is_relative_to(exp_notes.ROOT) else exp_notes.path()}"
                 "에 아이들·교실 이야기 두세 줄만 적어 주시면 다음 글부터 골라 씁니다.")
    return note


def _duplicate_check(cfg: Config, post_path: Path, today: str) -> str:
    """최근 dedupe_days일 안에 자동 발행한 글과 사실상 같은 주제면 거절 사유. 아니면 빈 문자열."""
    if not cfg.profile.dedupe_days:
        return ""
    from . import dedupe
    try:
        post = json.loads(post_path.read_text(encoding="utf-8"))
        found = dedupe.recent_duplicate(post, history.load(cfg.history_file), today, cfg.profile.dedupe_days)
    except Exception as e:  # noqa: BLE001 - 검사 문제로 글쓰기가 멈추면 안 된다
        log.warning("주제 중복 확인 실패(통과로 봅니다): %s", e)
        return ""
    if not found:
        return ""
    score, e = found
    return (f"최근 {cfg.profile.dedupe_days}일 안에 사실상 같은 주제의 글이 있습니다: {e.get('date')} 「{e.get('title')}」"
            f"(유사도 {score:.2f}). 같은 주제를 다시 쓰면 두 글이 검색에서 서로 경쟁하고 다시 쓴 글이 덜 읽힌다. "
            "HISTORY_FILE의 최근 60일 주제와 겹치지 않는 다른 주제를 골라 새로 써라.")


def _lab_check(cfg: Config, post_path: Path) -> str:
    """성장 실험실 무덤(해 봤는데 안 된 주제)에 있는 주제면 거절 사유. 실험실 대상이 아니면 빈 문자열."""
    try:
        from growth_lab import brief, config as lab_config
        if not lab_config.enabled(cfg.profile.name):
            return ""
        return brief.check_post(cfg.profile.name, content.load_json_file(post_path))
    except Exception as e:  # noqa: BLE001
        log.warning("성장 실험실 확인 실패(통과로 봅니다): %s", e)
        return ""


def _lab_fields(post: dict) -> dict:
    """발행 이력에 남길 실험실 꼬리표(주제 이름·차례·글 모양). 실패해도 기록은 남긴다."""
    try:
        from growth_lab.features import history_fields
        return history_fields(post)
    except Exception:  # noqa: BLE001
        return {}


def _attempt(cfg: Config, today: str, out_dir: Path, feedback: str, resume: bool = False,
             place: "places.Folder | None" = None) -> dict:
    """글 1편을 발행 가능한 상태로 만든다. resume이면 지난 실행이 멈춘 단계부터 이어서 한다
    (예: OpenAI 잔액 부족으로 멈췄을 때 이미 쓴 글·통과한 검수를 다시 하지 않음).
    place: 장소 글(사진 프로필)이면 오늘 쓸 places_inbox 폴더. 사진을 먼저 준비(위치 정보 삭제·얼굴 흐림)한다."""
    post_path = out_dir / "post.json"
    stage = _stage(out_dir) if resume else {}
    if place is not None and not (out_dir / "photos.json").exists():
        places.prepare(place, out_dir, models_dir=cfg.data_dir / "models")
    if cfg.profile.worksheet and not stage.get("worksheet"):
        from worksheets.build import WorksheetRejected, build as build_worksheet, prepared_dir
        ready_set = prepared_dir(cfg, today)
        if (ready_set / "worksheet.json").exists() and not feedback:
            # 전날 밤 미리 만들어 둔 활동지(python -m worksheets prepare): 그대로 가져와 나눔글만 쓴다
            out_dir.mkdir(parents=True, exist_ok=True)
            shutil.copytree(ready_set, out_dir, dirs_exist_ok=True)
            shutil.rmtree(ready_set, ignore_errors=True)
            log.info("미리 만들어 둔 활동지를 씁니다: %s", ready_set)
        else:
            try:
                build_worksheet(cfg, out_dir, today, feedback)
            except WorksheetRejected as e:
                raise Rejected(str(e)) from e
        _mark(out_dir, worksheet=True)
    if not stage.get("written"):
        if cfg.profile.experience_notes:
            try:
                exp_notes.prepare_for_post(out_dir, sorted(cfg.data_dir.glob("published_*.json")))
            except Exception as e:  # noqa: BLE001 - 메모 문제로 글쓰기가 멈추면 안 된다
                log.warning("경험 메모 준비 실패(메모 없이 씁니다): %s", e)
        if cfg.profile.photo_store:
            try:
                msg = photo_store.summary(photo_store.process(cfg))
                if msg:
                    notify.send(cfg, msg)
            except Exception as e:  # noqa: BLE001 - 사진 문제로 글쓰기가 멈추면 안 된다(사진은 그대로 남아 다음에 다시 본다)
                log.warning("사진 창고 정리 실패(이미 확인한 사진만 씁니다): %s", e)
            try:
                photo_store.prepare_for_post(cfg, out_dir)
            except Exception as e:  # noqa: BLE001
                log.warning("사진 창고를 읽지 못했습니다(사진 없이 씁니다): %s", e)
        try:
            generate.write_post(cfg, out_dir, today, feedback)
        except generate.NoPostError as e:
            raise Rejected(f"{e}. 직전 주제는 원문을 확인하지 못했을 수 있으니 원문을 열 수 있는 다른 주제를 골라 "
                           "질문하지 말고 끝까지 써라.") from e
        dup_problem = _duplicate_check(cfg, post_path, today)
        if dup_problem:
            raise Rejected(dup_problem)
        lab_problem = _lab_check(cfg, post_path)
        if lab_problem:
            raise Rejected(lab_problem)
        _attach_photos(cfg, post_path, out_dir)
        post = _fix_structure(cfg, out_dir, post_path, today)
        _attach_photos(cfg, post_path, out_dir)              # 고치다 사진 자리를 바꿨을 수 있다
        _mark(out_dir, written=True)
    else:
        log.info("이미 쓴 글을 이어서 처리합니다: %s", _load_post(post_path)["title"])
    post = _load_post(post_path)

    if cfg.profile.illustrations and not stage.get("illustrated"):
        # 직접 찍은 사진이 들어간 만큼 AI 그림을 줄인다
        room = max(0, cfg.illustration_count - len(post.get("photos") or []))
        post["illustrations"] = (post.get("illustrations") or [])[:room]
        extra = {m.group(1) for m in content.IMAGE_MARKER.finditer(post["body_html"])} - {"card", infographic.NAME} \
            - {i.get("name") for i in post["illustrations"]} - content.photo_names(post)
        post["body_html"] = content.remove_markers(post["body_html"], extra)
        _make_illustrations(cfg, post, out_dir)
        _save_json(post_path, post)
        _mark(out_dir, illustrated=True)

    if not stage.get("claude_pass"):
        fc = generate.factcheck(cfg, out_dir)
        post = _load_post(post_path)
        bad = {name for name, verdict in (fc.get("images") or {}).items() if not str(verdict).startswith("ok")}
        if cfg.profile.photo_store:
            try:
                photo_store.block({n: str(fc["images"][n]) for n in bad & content.photo_names(post)
                                   if "사생활" in str(fc["images"][n])})
            except Exception as e:  # noqa: BLE001
                log.warning("사진 창고 기록 실패: %s", e)
        _drop_images(post, bad, out_dir, "검수 탈락")
        _save_json(post_path, post)
        if cfg.profile.photos:
            _check_photos_left(post)
        if fc.get("verdict") != "pass":
            raise Rejected(f"Claude 팩트체크 불합격: {fc.get('summary', '')}\n"
                           + json.dumps(fc.get("issues", [])[:10], ensure_ascii=False))
        log.info("Claude 팩트체크 통과: %s", fc.get("summary", ""))
        _mark(out_dir, claude_pass=True)

    if cfg.gpt_factcheck and not stage.get("gpt_pass"):
        post = _gpt_factcheck(cfg, post_path, out_dir)
        log.info("ChatGPT 팩트체크 완료")
        _mark(out_dir, gpt_pass=True)

    if cfg.profile.formats:
        post["body_html"], split = post_formats.split_long_paragraphs(post["body_html"])
        if split:
            log.info("긴 문단 %d개를 문장 경계에서 나눴습니다", split)
            _save_json(post_path, post)
    errors = content.validate(post, cfg.profile, after_factcheck=True)
    if errors:
        raise Rejected("팩트체크 수정 후 구조 검증 실패:\n- " + "\n- ".join(errors))
    return post


def _wait_for_limit(cfg: Config, err: "generate.ClaudeLimitError", deadline: datetime) -> None:
    """Claude 사용 한도가 풀릴 때까지 기다린다. 너무 오래 걸리면 그날은 멈추고 알린다."""
    resume_at = err.reset_at + timedelta(minutes=2)
    if resume_at > deadline:
        raise generate.GenerationError(
            f"{err} — {err.reset_at:%H:%M}에 풀리지만 최대 대기({cfg.limit_wait_max_min}분)를 넘어 오늘은 멈춥니다. "
            "다음 실행 때 멈춘 단계부터 이어서 합니다.")
    msg = (f"[{cfg.profile.label}] Claude 사용 한도에 걸려 {err.reset_at:%H:%M}(한국 시각)에 풀린 뒤 "
           f"{resume_at:%H:%M}부터 이어서 진행합니다.")
    log.warning(msg)
    notify.send(cfg, msg)
    while (left := (resume_at - datetime.now(KST)).total_seconds()) > 0:
        _sleep(min(left, 300))


_sleep = time.sleep


def _check_photos_left(post: dict) -> None:
    """검수가 사진(얼굴·명찰 등)을 빼고 나서 본문 사진이 너무 적으면 멈춘다. 다시 써도 사진은 그대로라 새로 쓰지 않는다."""
    left = [m.group(1) for m in content.IMAGE_MARKER.finditer(post["body_html"])
            if m.group(1) in content.photo_names(post)]
    if len(left) < content.MIN_PHOTOS_IN_POST:
        raise places.PhotoError(
            f"검수에서 사진을 빼고 나니 본문 사진이 {len(left)}장만 남아 올리지 않았습니다"
            "(아이 얼굴·명찰·차 번호판이 보이는 사진은 뺍니다). 뒷모습·풍경·시설 사진을 폴더에 더 넣어 주세요.")


def produce(cfg: Config, today: str, out_dir: Path, place: "places.Folder | None" = None) -> dict:
    """발행 가능한 post를 만든다. 떨어지면 최대 MAX_ATTEMPTS번까지 새로 쓴다."""
    ready = out_dir / "ready.json"
    if ready.exists() and (out_dir / "post.json").exists():
        post = _load_post(out_dir / "post.json")
        if not content.validate(post, cfg.profile, after_factcheck=True):
            log.info("검수를 통과한 오늘 글이 이미 있어 재사용합니다: %s", post["title"])
            return post

    feedback = ""
    stage0 = _stage(out_dir)
    # 글을 이미 썼거나, 활동지(무료 활동지 나눔)를 이미 만들어 둔 폴더는 버리지 않고 이어서 한다
    resume = (stage0.get("written") and (out_dir / "post.json").exists()) or bool(stage0.get("worksheet"))
    deadline = datetime.now(KST) + timedelta(minutes=cfg.limit_wait_max_min)
    for attempt in range(1, cfg.max_attempts + 1):
        if not resume and out_dir.exists() and any(out_dir.iterdir()):
            stamp = datetime.now(KST).strftime("%H%M%S")
            shutil.move(str(out_dir), str(out_dir.with_name(f"{out_dir.name}-rejected-{stamp}")))
        while True:
            log.info("[%s] 글쓰기 시도 %d/%d%s", cfg.profile.name, attempt, cfg.max_attempts,
                     " (이어서)" if resume else "")
            try:
                post = (_attempt(cfg, today, out_dir, feedback, resume=bool(resume), place=place) if place is not None
                        else _attempt(cfg, today, out_dir, feedback, resume=bool(resume)))
            except generate.ClaudeLimitError as e:
                _wait_for_limit(cfg, e, deadline)
                resume = True  # 한도가 풀리면 같은 글을 멈춘 단계부터 이어서 한다
                continue
            except Rejected as e:
                feedback = str(e)
                log.warning(feedback)
                post = None
            break
        if post is None:
            resume = False
            continue
        _save_json(ready, {"title": post["title"], "at": datetime.now(KST).isoformat()})
        return post
    raise RuntimeError(f"{cfg.max_attempts}번 시도했지만 발행 기준을 통과한 글을 만들지 못했습니다.\n{feedback[:800]}")


def add_infographic(cfg: Config, post: dict, out_dir: Path) -> bool:
    """팩트체크를 통과한 최종 글로 핵심 인포그래픽을 만들어 '한 줄 요약' 앞에 넣는다.
    만들지 못하면 인포그래픽만 빼고 발행은 계속한다(False)."""
    if not cfg.infographic:
        return True
    path = out_dir / f"{infographic.NAME}.png"
    if not path.exists():
        try:
            infographic.generate(cfg, post, path)
            log.info("인포그래픽 생성(codex %s 스킬)", cfg.infographic_skill)
        except Exception as e:  # noqa: BLE001 - 사용 한도·로그인 문제여도 글은 발행한다
            log.warning("인포그래픽 생성 실패(인포그래픽 없이 발행): %s", e)
            return False
    post["body_html"] = infographic.insert_marker(post["body_html"])
    _save_json(out_dir / "post.json", post)
    return True


def render_images(cfg: Config, post: dict, out_dir: Path) -> dict[str, Path]:
    names = post.get("image_names") or {}

    def fname(key: str, default: str) -> Path:
        stem = "".join(ch for ch in str(names.get(key) or default) if ch not in '\\/:*?"<>|').strip() or default
        return out_dir / f"{stem}.png"

    if cfg.profile.thumbnail_style in ("bold", "edu_scene"):
        # edu_scene: 교육 블로그 시리즈 글(저경력 교사 필수)도 투자 블로그처럼 본문 그림 위에 글씨(색은 교육 레인 색)
        tone = images.edu_tone(post.get("lane")) if cfg.profile.thumbnail_style == "edu_scene" \
            else images.invest_tone(post.get("lane"))
        # 홈피드용: 검수를 통과한 첫 일러스트 장면 위에 질문 글씨를 얹는다(새 그림을 만들지 않음). 없으면 단색.
        scene = next((out_dir / f"{i.get('name')}.png" for i in post.get("illustrations") or []
                      if (out_dir / f"{i.get('name')}.png").exists()), None)
        thumb_out = fname("thumbnail", "thumbnail")
        imgs = {
            "thumbnail": (images.make_thumbnail_scene(post["thumbnail"], scene, thumb_out, tone) if scene
                          else images.make_thumbnail_childhood(post["thumbnail"], None, thumb_out, tone=tone)),
            **({"card": images.make_card(post["card"], fname("card", "card"), tone=tone)} if post.get("card") else {}),
        }
    elif cfg.profile.thumbnail_style == "photo":
        # 직접 찍은 대표 사진 위에 질문 글씨를 얹는다(검수를 통과한 사진만). 사진이 없으면 단색.
        tone = images.childhood_tone(None)
        kept = [p.get("name") for p in post.get("photos") or [] if (out_dir / f"{p.get('name')}.jpg").exists()]
        cover = post.get("cover_photo") if post.get("cover_photo") in kept else (kept[0] if kept else None)
        thumb_out = fname("thumbnail", "thumbnail")
        imgs = {
            "thumbnail": (images.make_thumbnail_scene(post["thumbnail"], out_dir / f"{cover}.jpg", thumb_out, tone)
                          if cover else images.make_thumbnail_childhood(post["thumbnail"], None, thumb_out, tone=tone)),
            **({"card": images.make_card(post["card"], fname("card", "card"), tone=tone)} if post.get("card") else {}),
        }
    elif cfg.profile.thumbnail_style == "childhood":
        tone = images.childhood_tone(post.get("domain"))
        # 2026-11-22 블로그 주인 결정: 투자 블로그처럼 검수를 통과한 첫 일러스트 장면 위에 질문 글씨를 얹는다
        # (홈피드에서 눈에 띄게). 일러스트가 없으면 예전 단색 썸네일.
        scene = next((out_dir / f"{i.get('name')}.png" for i in post.get("illustrations") or []
                      if (out_dir / f"{i.get('name')}.png").exists()), None)
        thumb_out = fname("thumbnail", "thumbnail")
        imgs = {
            "thumbnail": (images.make_thumbnail_scene(post["thumbnail"], scene, thumb_out, tone) if scene
                          else images.make_thumbnail_childhood(post["thumbnail"], post.get("domain"), thumb_out)),
            **({"card": images.make_card(post["card"], fname("card", "card"), tone=tone)} if post.get("card") else {}),
        }
    else:
        tone = images.edu_tone(post.get("lane"))          # 주제 레인마다 다른 색
        imgs = {
            "thumbnail": images.make_thumbnail(post["thumbnail"], fname("thumbnail", "thumbnail"), tone=tone),
            **({"card": images.make_card(post["card"], fname("card", "card"), tone=tone)} if post.get("card") else {}),
        }
    for ill in post.get("illustrations") or []:
        path = out_dir / f"{ill.get('name')}.png"
        if path.exists():
            imgs[ill["name"]] = path
    for photo in post.get("photos") or []:
        path = out_dir / f"{photo.get('name')}.jpg"
        if path.exists():
            imgs[photo["name"]] = path
    shot = source_shot.image_path(post, out_dir)
    if shot:
        imgs[source_shot.NAME] = shot
    info = out_dir / f"{infographic.NAME}.png"
    if info.exists():
        thumb_name = str(names.get("thumbnail") or "")
        default = (thumb_name.replace("썸네일", "인포그래픽") if "썸네일" in thumb_name
                   else f"{thumb_name}_인포그래픽" if thumb_name else infographic.NAME)
        named = fname(infographic.NAME, default)
        if named == info:
            named = out_dir / f"{infographic.NAME}_{images.INFOGRAPHIC_WIDTH}.png"
        # 원본(고해상도)은 두고, 올릴 파일만 가로 600px로 줄인다(세로는 비율대로).
        imgs[infographic.NAME] = images.fit_width(info, named, images.INFOGRAPHIC_WIDTH)
    if not cfg.profile.summary_card or (cfg.profile.formats and not post_formats.uses_card(post)):
        imgs.pop("card", None)
    if cfg.profile.worksheet:                       # 무료 활동지 PDF는 이미지처럼 자리를 잡아 첨부파일로 올린다
        try:
            ws = json.loads((out_dir / "worksheet.json").read_text(encoding="utf-8"))
            pdf = out_dir / ws.get("pdf_file", "")
            if ws.get("pdf_file") and pdf.exists():
                imgs[content.ATTACH_NAME] = pdf
            post["worksheet_pdf_url"] = ws.get("pdf_url", "")
        except (OSError, ValueError) as e:
            log.warning("활동지 정보를 읽지 못했습니다: %s", e)
    # 본문에 표시가 남아 있는데 파일이 없는 이미지는 지운다(발행 중 오류 방지).
    missing = {m.group(1) for m in content.IMAGE_MARKER.finditer(post["body_html"])} - set(imgs)
    post["body_html"] = content.remove_markers(post["body_html"], missing)
    return imgs


def _social_drafts(cfg: Config, out_dir: Path, url: str) -> str:
    """블로그 발행 직후 인스타·쓰레드 초안을 만든다(저녁 예약 작업이 발행). 실패해도 블로그 발행 결과에는 영향 없음."""
    if not cfg.social_draft:
        return ""
    try:
        social.draft(cfg, out_dir, url)
    except Exception as e:  # noqa: BLE001 - 저녁 발행 때 다시 만들어 본다
        log.warning("소셜 초안 실패: %s", e)
        return f"\n⚠️ 소셜 초안을 만들지 못했습니다(저녁 발행 때 다시 시도): {str(e)[:200]}"
    return f"\n📱 인스타·쓰레드 초안 준비 → 저녁 예약 시각에 발행(고치려면 {out_dir / 'social.json'})"


def _preflight(cfg: Config) -> None:
    if not cfg.blog_id:
        raise RuntimeError(".env에 NAVER_BLOG_ID가 없습니다")
    if cfg.profile.illustrations and cfg.illustration_count > 0:
        if cfg.image_backend == "codex" and not shutil.which(cfg.codex_bin):
            raise RuntimeError("Codex CLI를 찾지 못했습니다(ChatGPT 구독 그림 생성에 필요)")
        if cfg.image_backend == "gemini" and not cfg.gemini_api_key:
            raise RuntimeError(".env에 GEMINI_API_KEY가 없습니다(Gemini 일러스트 생성에 필요)")
        if cfg.image_backend == "openai" and not cfg.openai_api_key:
            raise RuntimeError(".env에 OPENAI_API_KEY가 없습니다(IMAGE_BACKEND=openai)")
    if cfg.profile.worksheet and cfg.image_backend == "codex" and not shutil.which(cfg.codex_bin):
        raise RuntimeError("Codex CLI를 찾지 못했습니다(활동지 원화 생성에 필요)")
    if cfg.gpt_factcheck:
        has_codex = cfg.factcheck_backend == "codex" and shutil.which(cfg.codex_bin)
        if not has_codex and not cfg.openai_api_key:
            raise RuntimeError("ChatGPT 팩트체크에 쓸 Codex CLI(ChatGPT 로그인)도 OPENAI_API_KEY도 없습니다")


NO_PLACE_LOG = "새 장소 폴더가 없어 오늘은 쉽니다"     # 퀘스트 보드가 이 문구로 '건너뜀'을 표시한다


def _pick_place(cfg: Config, out_dir: Path) -> "places.Folder | None":
    """장소 글: 오늘 쓸 places_inbox 폴더. 오늘 이미 준비하다 멈춘 폴더가 있으면 그 폴더를 이어서 쓴다.
    이미 발행한 폴더(이력의 place_folder)는 다시 쓰지 않는다(폴더를 옮기지 못한 경우의 중복 발행 방지)."""
    root = cfg.places_inbox
    places.ensure_inbox(root)
    published = {str(e.get("place_key")) for e in history.load(cfg.history_file) if e.get("place_key")}
    try:
        started = json.loads((out_dir / "photos.json").read_text(encoding="utf-8")).get("place_folder")
    except (OSError, ValueError):
        started = None
    if started and (root / started).is_dir():
        folder = places.inspect(root / started, now=float("inf"))     # 이어서 할 때는 '방금 바뀜'을 따지지 않는다
        if folder.ready and folder.key not in published:
            log.info("오늘 준비하던 장소 폴더를 이어서 씁니다: %s", folder.name)
            return folder
    for f in places.pending(root):
        if f.key in published:           # 발행은 됐는데 폴더를 옮기지 못했던 경우
            log.warning("'%s'는 이미 발행한 폴더라 %s로 옮깁니다", f.name, places.DONE_DIR)
            _archive_place(cfg, f, today_kst())
    folder, waiting = places.pick(root)
    if folder is not None and folder.key in published:
        folder = None                    # 옮기지 못해 남아 있으면 이번에는 쉰다(같은 글을 두 번 올리지 않게)
    waiting = [f for f in waiting if f.key not in published]
    blocked = [f for f in waiting if any("방금" not in p for p in f.problems)]
    for f in blocked:
        log.warning("장소 폴더 '%s' 준비 덜 됨: %s", f.name, " / ".join(f.problems))
    if folder is None:
        log.info("%s(%s)", NO_PLACE_LOG, root)
        if blocked:
            notify.send(cfg, f"[{cfg.profile.label}] 장소 폴더를 확인해 주세요(오늘은 올리지 않았습니다)\n" + "\n".join(
                f"- {f.name}: {' / '.join(p for p in f.problems if '방금' not in p)}" for f in blocked))
        return None
    log.info("오늘 쓸 장소 폴더: %s (사진 %d장)", folder.name, len(folder.photos))
    return folder


def redo_place(cfg: Config, target: str) -> list[str]:
    """블로그에서 지운 장소 글을 다시 쓰게 준비한다(글 주소 또는 발행 날짜).
    발행 이력에서 빼고, _발행됨으로 옮긴 사진 폴더를 places_inbox로 되돌리고, 그날 만든 글 폴더는 옆으로 치운다
    (그대로 두면 이미 검수를 통과한 옛 글을 다시 올린다)."""
    key = target.strip().rstrip("/")
    entries = [e for e in history.load(cfg.history_file) if e.get("place_folder")
               and (history._norm_url(e.get("url", "")) == history._norm_url(key) or e.get("date") == key)]
    if not entries:
        raise ValueError(f"'{target}'에 해당하는 '아이와 가볼 곳' 발행 이력이 없습니다(주소나 날짜를 확인하세요)")
    entry = entries[-1]
    name, day = str(entry["place_folder"]), str(entry.get("date", ""))
    done_dir = cfg.places_inbox / places.DONE_DIR
    moved = [d for d in (done_dir / f"{day} {name}", *sorted(done_dir.glob(f"{day} {name} (*)"), reverse=True))
             if d.is_dir()]
    back = cfg.places_inbox / name
    if not moved and not back.is_dir():
        raise ValueError(f"사진 폴더를 찾지 못했습니다: {done_dir / f'{day} {name}'}")
    if moved and back.exists():
        raise ValueError(f"places_inbox에 같은 이름의 폴더가 이미 있습니다: {back}. 이름을 바꾸거나 옮긴 뒤 다시 하세요")
    lines = []
    for e in history.remove(cfg.history_file, entry["url"]):
        lines.append(f"발행 이력에서 뺐습니다: {e.get('date')} {e.get('title')}")
    for other in sorted(cfg.data_dir.glob("published_*.json")):     # 같은 블로그의 유아 글 이력(내부 링크 후보)에서도
        if other != cfg.history_file and history.remove(other, entry["url"]):
            lines.append(f"{other.name}의 내부 링크 후보에서도 뺐습니다")
    if moved:
        shutil.move(str(moved[0]), str(back))
        lines.append(f"사진 폴더를 되돌렸습니다: {back}")
    out = cfg.output_dir / day
    if day and out.exists():
        stamp = datetime.now(KST).strftime("%H%M%S")
        aside = out.with_name(f"{day}-redo-{stamp}")
        shutil.move(str(out), str(aside))
        lines.append(f"그날 만든 글 폴더를 옆으로 치웠습니다: {aside.name}")
    return lines


def _archive_place(cfg: Config, place: "places.Folder", today: str) -> str:
    try:
        moved = places.archive(place.path, cfg.places_inbox, today)
        log.info("장소 폴더를 옮겼습니다: %s", moved)
        return f"\n📁 장소 폴더 → {places.DONE_DIR}\\{moved.name}"
    except OSError as e:
        log.warning("장소 폴더를 옮기지 못했습니다(다음 실행 때 다시 옮깁니다): %s", e)
        return f"\n⚠️ 장소 폴더를 {places.DONE_DIR}로 옮기지 못했습니다(다음 실행 때 다시 옮김): {e}"


def retry_note(cfg: Config, now: datetime | None = None) -> str:
    """아침 실패 알림에 붙이는 안내: 재시도 시각 전이면 그때 자동으로 한 번 더 돈다고 알려 준다.
    (재시도는 예약 작업이 같은 명령을 다시 실행하는 것. 이미 발행했으면 바로 끝나고, 멈춘 단계부터 이어서 한다)"""
    if not cfg.retry_time or cfg.retry_time.lower() == "off":
        return ""
    now = now or datetime.now(KST)
    try:
        hh, mm = (int(x) for x in cfg.retry_time.split(":"))
    except ValueError:
        return ""
    if (now.hour, now.minute) >= (hh, mm):
        return "\n(오늘 자동 재시도 시각이 지나 더는 시도하지 않습니다. 원인을 해결한 뒤 직접 실행하세요)"
    return f"\n→ {cfg.retry_time}에 자동으로 한 번 더 시도합니다(멈춘 단계부터 이어서)."


def restyle(cfg: Config, day: str, number: int | None = None) -> list[str]:
    """이미 발행한 글을 새 형식(제목·도입·썸네일)으로 고쳐 다시 발행할 준비를 한다(블로그 주인이 옛 글을 지움).
    원문 확인·사실·출처는 그대로 두고 형식만 고치므로 처음부터 쓰는 것보다 훨씬 적게 든다.
    - 그날 발행 기록을 지운다(다시 발행할 수 있게). 다른 이력 파일에서도 옛 주소를 뺀다.
    - Claude(글쓰기 스킬 MODE=restyle)가 post.json의 형식만 고친다.
    - 바뀐 문장만 다시 보도록 Claude 팩트체크 단계만 되돌린다(ChatGPT 교차검증은 이미 통과)."""
    out_dir = cfg.output_dir / day
    if not (out_dir / "post.json").exists() or not _stage(out_dir).get("written"):
        raise ValueError(f"{out_dir}에 다듬을 글(post.json)이 없습니다")
    done = history.published_on(cfg.history_file, day)
    if done and cfg.profile.title_pattern and re.search(cfg.profile.title_pattern, str(done.get("title", ""))):
        return [f"이미 새 형식으로 발행했습니다(다시 하지 않음): {done.get('title')} {done.get('url')}"]
    lines = []
    for e in history.remove(cfg.history_file, day):
        lines.append(f"발행 기록에서 뺐습니다: {e.get('title')} {e.get('url', '')}")
        for other in sorted(cfg.data_dir.glob("published_*.json")):
            if e.get("url") and history.remove(other, e["url"]):
                lines.append(f"{other.name}에서도 옛 주소를 뺐습니다")
    if number is None:
        number = 1 + sum(1 for e in history.load(cfg.history_file)
                         if str(e.get("title", "")).startswith("[저경력 교사 필수") and e.get("date") != day)
    generate.restyle_post(cfg, out_dir, number)
    (out_dir / "ready.json").unlink(missing_ok=True)
    _save_json(out_dir / "stage.json", {**_stage(out_dir), "claude_pass": False})
    post = _load_post(out_dir / "post.json")
    lines.append(f"새 형식으로 고쳤습니다: {post.get('title')}")
    return lines


def rethumb(cfg: Config, day: str, upload=None) -> Path:
    """발행한 글의 썸네일을 지금 규칙(칩 번호를 원문자로)으로 다시 그려 드라이브 thumb_<프로필>_<날짜>.png로 올린다.
    블로그 주인이 휴대폰에서 받아 글의 대표 이미지를 직접 바꾼다."""
    out_dir = cfg.output_dir / day
    post = _load_post(out_dir / "post.json")
    thumb = dict(post["thumbnail"])
    thumb["chip"] = re.sub(r"(\d+)\s*$", lambda m: generate.circled(int(m.group(1))), str(thumb.get("chip", "")))
    title = re.sub(r"(시리즈 )(\d+)(\])", lambda m: m.group(1) + generate.circled(int(m.group(2))) + m.group(3),
                   post.get("title", ""))
    scene = next((out_dir / f"{i.get('name')}.png" for i in post.get("illustrations") or []
                  if (out_dir / f"{i.get('name')}.png").exists()), None)
    tone = images.edu_tone(post.get("lane")) if cfg.profile.thumbnail_style != "bold" else images.invest_tone(post.get("lane"))
    path = out_dir / "thumbnail_redo.png"
    if scene:
        images.make_thumbnail_scene(thumb, scene, path, tone)
    else:
        images.make_thumbnail_childhood(thumb, None, path, tone=tone)
    if upload is None:
        from quest_board.drive import put as upload
    upload(path.read_bytes(), f"thumb_{cfg.profile.name}_{day}.png", "image/png",
           cfg.data_dir / f"drive_thumb_{cfg.profile.name}.json")
    log.info("썸네일 다시 그림: 칩 '%s' / 바꿀 제목 '%s' → 드라이브 thumb_%s_%s.png", thumb["chip"], title,
             cfg.profile.name, day)
    return path


def run(cfg: Config, dry_run: bool = False, force: bool = False, day: str | None = None) -> int:
    # 브라우저 자동화는 무거우므로 필요할 때만 불러온다.
    from . import publisher

    today = day or today_kst()
    label = f"{cfg.profile.label}"
    setup_logging(cfg, f"{cfg.profile.name}-{today}")
    try:
        with _Lock(cfg.log_dir / f".run-{cfg.profile.name}.lock"):
            done = history.published_on(cfg.history_file, today)
            if done and not force:
                log.info("오늘(%s)은 이미 발행했습니다: %s", today, done["url"])
                return 0
            place = None
            if cfg.profile.photos:
                place = _pick_place(cfg, cfg.output_dir / today)
                if place is None:
                    return 0
            _preflight(cfg)
            # 글쓰기(30분+) 전에 네이버 로그인부터 확인한다.
            if not publisher.check_session(cfg):
                raise publisher.SessionExpired(
                    "네이버 로그인이 풀려 있습니다. `python -m naver_autopost login`으로 다시 로그인하세요"
                    "('로그인 상태 유지' 체크).")

            # 직접 쓴 글까지 이력에 반영(주제 중복 피하기·내부 링크 후보). 실패해도 발행은 계속한다.
            try:
                log.info("발행 목록 동기화: %s", history.sync(cfg.history_file, cfg.blog_id))
            except Exception as e:
                log.warning("발행 목록 동기화 실패(계속 진행): %s", e)

            out_dir = cfg.output_dir / today
            # 발행 버튼은 눌렀지만 주소를 확인하지 못해 기록이 빠진 경우: 블로그 목록에 같은 제목이 있으면
            # 다시 발행하지 않고 기록만 바로잡는다(중복 발행 방지).
            if not force and (out_dir / "ready.json").exists() and (out_dir / "post.json").exists():
                ready_post = _load_post(out_dir / "post.json")
                found = history.find_published(cfg.history_file, today, ready_post["title"])
                if found:
                    entry = history.autopost_entry(today, ready_post, found["url"])
                    if place:
                        entry.update(place_folder=place.name, place_key=place.key)
                    history.upsert(cfg.history_file, entry)
                    log.info("오늘 글은 이미 블로그에 있습니다(기록만 바로잡음): %s", found["url"])
                    if place:
                        _archive_place(cfg, place, today)
                    return 0
            post = produce(cfg, today, out_dir, place=place) if place else produce(cfg, today, out_dir)
            if cfg.profile.auto_related:
                post["body_html"], added = content.ensure_related(
                    post["body_html"], history.load(cfg.history_file), post.get("lane", ""), post.get("title", ""))
                if added:
                    log.info("함께 보면 좋은 글을 발행 이력에서 채웠습니다")
                    _save_json(out_dir / "post.json", post)
            shot_note = source_shot.apply(cfg.profile.name, post, out_dir, today)   # 이미지 비교 실험(교육 블로그)
            _save_json(out_dir / "post.json", post)
            info_ok = add_infographic(cfg, post, out_dir)
            imgs = render_images(cfg, post, out_dir)
            post["blog_category"] = cfg.category_for(post.get("lane"))
            log.info("카테고리: %s (레인 %s)", post["blog_category"] or "(기본)", post.get("lane", "-"))

            last_error: Exception | None = None
            with _PublishLock(cfg.log_dir / ".publishing.lock"):     # 교육·유아 공용
                for attempt in (1, 2):
                    try:
                        url = publisher.publish(cfg, post, imgs, dry_run=dry_run)
                        break
                    except (publisher.SessionExpired, publisher.PublishUncertain):
                        raise
                    except Exception as e:
                        last_error = e
                        log.warning("발행 시도 %d 실패: %s", attempt, e)
                else:
                    raise RuntimeError(f"네이버 발행 실패: {last_error}")

            cat_note = f"카테고리: {post.get('blog_category') or '(기본)'}"
            if post.get("_category_ok") is False:
                cat_note += " ⚠️ 이 카테고리를 찾지 못해 기본 카테고리로 들어갔습니다"
            if not info_ok:
                cat_note += "\n⚠️ 인포그래픽을 만들지 못해 빼고 올렸습니다(로그 확인)"
            if post.get("image_arm"):
                cat_note += "\n🧪 이미지 실험: " + ("공식 자료 화면" if post["image_arm"] == "shot" else "AI 그림") \
                    + (f"\n{shot_note}" if shot_note else "")
            if cfg.profile.formats:
                cat_note += f"\n🧩 글 형식: {post.get('format')} {post_formats.LABELS.get(post.get('format'), '')}" \
                    + ("(뼈대가 덜 맞아 비교에서 제외)" if post.get("format_ok") is False else "")
            if post.get("_attached") is False:
                cat_note += ("\n⚠️ PDF 첨부가 안 돼 드라이브 주소로 대신 넣었습니다" if post.get("worksheet_pdf_url")
                             else "\n⚠️ PDF 첨부가 안 됐습니다. 글에 직접 첨부해 주세요(로그·attach-failed 화면 확인)")
            if dry_run:
                notify.send(cfg, f"[{label} 자동발행 테스트] 최종 발행 직전까지 확인했습니다: {post['title']}\n{cat_note}")
                return 0
            history.append(cfg.history_file, {
                "date": today, "title": post["title"], "url": url, "topic": post.get("topic", ""),
                "category": post.get("blog_category", ""),
                "lane": post.get("lane", ""), "cluster": post.get("cluster", ""), "domain": post.get("domain"),
                "tags": post.get("tags", []), "source": "autopost",
                "persona_used": persona.clean_used(post.get("persona_used"), persona.load()),
                **({"notes_used": used} if (used := exp_notes.clean_used(post.get("notes_used"), out_dir)) else {}),
                **({"format": post["format"]} if post.get("format") else {}),
                **({"format_ok": False} if post.get("format_ok") is False else {}),
                **({"photos_used": sorted(content.photo_names(post))}
                   if cfg.profile.photo_store and post.get("photos") else {}),
                **({"image_arm": post["image_arm"]} if post.get("image_arm") else {}),
                **({"place_folder": place.name, "place_key": place.key} if place else {}),
                **_lab_fields(post),
            })
            if place:
                cat_note += _archive_place(cfg, place, today)
            notify.send(cfg, f"[{label} 자동발행 완료] {post['title']}\n{url}\n{cat_note}{_social_drafts(cfg, out_dir, url)}"
                             f"{_notes_reminder(cfg, post, out_dir)}{_photo_note(cfg, post)}")
            return 0
    except Exception as e:
        log.exception("자동 발행 실패")
        place_note = ("\n📁 장소 폴더는 places_inbox에 그대로 두었습니다. 내일 같은 시각에 다시 시도합니다(사진·메모를 고쳐도 됩니다)."
                      if cfg.profile.photos else "")
        notify.send(cfg, f"[{label} 자동발행 실패] {today}\n{e}{retry_note(cfg)}{place_note}")
        return 1
