"""하루 1편: (티스토리 로그인 확인) → 화제 제보 받기 → 주제 선정 → Claude 글쓰기 → 구조 검증
→ Claude 팩트체크 → ChatGPT(Codex) 교차 팩트체크 → 티스토리 발행 → 이력 기록 → 알림.
멈추면 다음 실행이 멈춘 단계부터 이어서 한다."""
from __future__ import annotations

import json
import logging
import re
import shutil
import time
from datetime import date, datetime
from pathlib import Path

from naver_autopost import codex_image, generate, history, infographic
from naver_autopost.errors import ExternalAccountError
from naver_autopost.notify import send_text
from naver_autopost.pipeline import KST, _Lock, today_kst

from . import content, inbox, topics, writer
from .config import TistoryConfig

log = logging.getLogger(__name__)
LABEL = "티스토리"


class Rejected(Exception):
    """이번 글이 발행 기준에 못 미침(다른 주제로 다시 쓴다)."""


def notify(cfg: TistoryConfig, text: str) -> None:
    send_text(cfg.telegram_bot_token, cfg.telegram_chat_id, text)


def setup_logging(cfg: TistoryConfig, name: str) -> None:
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.FileHandler(cfg.log_dir / f"{name}.log", encoding="utf-8"),
                                  logging.StreamHandler()])


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}


def _save(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _mark(out_dir: Path, **flags) -> None:
    _save(out_dir / "stage.json", {**_load(out_dir / "stage.json"), **flags})


def _load_post(out_dir: Path) -> dict:
    try:
        return content.normalize(_load(out_dir / "post.json"))
    except json.JSONDecodeError as e:
        raise Rejected(f"post.json이 올바른 JSON이 아닙니다: {e}") from e


def _validate(cfg: TistoryConfig, post: dict) -> list[str]:
    return content.validate(post, cfg.min_sources, cfg.min_primary_sources, cfg.min_data_points,
                            cfg.min_body_chars, cfg.mode)


def topic_brief(cfg: TistoryConfig, today: date, slot: int = 1) -> str:
    entries = history.load(cfg.history_file)
    if cfg.mode == "scoop":
        return _scoop_brief(cfg, today, slot, entries)
    ranked = topics.rank(topics.load(cfg.topics_file), entries, today)
    lab = _lab_brief(today.isoformat(), slot)
    if lab:
        # 성장 실험실: 무덤 계열은 큐에서 빼고 유망 계열을 앞으로(탐색 차례면 큐 밖 주제도 쓴다)
        from growth_lab.brief import queue_order
        ranked = queue_order("tistory", ranked)
    if not ranked and not inbox.pending(cfg) and not lab:
        raise RuntimeError(f"주제 큐를 모두 썼습니다. {cfg.topics_file.name}에 주제를 추가하세요.")
    text = topics.brief(ranked, inbox.pending(cfg), mode=cfg.mode) if (ranked or inbox.pending(cfg)) else ""
    return (text + "\n\n" + lab).strip() if lab else text


def _scoop_brief(cfg: TistoryConfig, today: date, slot: int, entries: list[dict]) -> str:
    """선점형: 레이더로 방금 나온 것을 모아 후보를 준다. 레이더가 비어도 글쓰기 단계가 직접 찾는다."""
    from . import radar
    try:
        ranked = radar.collect(cfg.topics_file, radar.written_ids(entries),
                               cooldown=radar.ai_tools_on_cooldown(entries, today.isoformat()))
    except Exception as e:  # noqa: BLE001 - 레이더 문제로 그날 글이 멈추면 안 된다
        log.warning("레이더 실패(글쓰기 단계가 직접 찾습니다): %s", e)
        ranked = []
    text = radar.brief(ranked, inbox.pending(cfg))
    lab = _lab_brief(today.isoformat(), slot)
    return (text + "\n\n" + lab).strip() if lab else text


def _lab_brief(today: str, slot: int) -> str:
    try:
        from growth_lab import brief, config as lab_config
        return brief.for_blog("tistory", today, slot) if lab_config.enabled("tistory") else ""
    except Exception as e:  # noqa: BLE001 - 실험실 문제로 글쓰기가 멈추면 안 된다
        log.warning("성장 실험실 안내 실패(원래대로 씁니다): %s", e)
        return ""


def _lab_fields(post: dict) -> dict:
    try:
        from growth_lab.features import history_fields
        return history_fields(post)
    except Exception:  # noqa: BLE001
        return {}


def _gpt_check(cfg: TistoryConfig, out_dir: Path) -> dict:
    """ChatGPT 교차검증. 지적이 있으면 Claude가 원문으로 재확인해 맞는 것만 반영하고, ChatGPT가 다시 본다."""
    post = _load_post(out_dir)
    last = cfg.gpt_fix_rounds + 1
    for round_no in range(1, last + 1):
        review = writer.gpt_factcheck(cfg, post)
        _save(out_dir / f"gpt_factcheck_{round_no}.json", review)
        if review["verdict"] == "pass":
            return post
        if review["verdict"] == "fail" or round_no == last:
            raise Rejected(f"ChatGPT 팩트체크 불합격({review['verdict']}): {review.get('summary', '')}\n"
                           + json.dumps(review.get("issues", [])[:8], ensure_ascii=False))
        _save(out_dir / "gpt_review.json", review)
        applied = writer.apply_gpt_review(cfg, out_dir, round_no)
        log.info("ChatGPT 지적 반영: 적용 %d건, 반박 %d건",
                 len(applied.get("applied", [])), len(applied.get("rejected", [])))
        post = _load_post(out_dir)
        _save(out_dir / "post.json", post)
    return post


def make_illustrations(cfg: TistoryConfig, post: dict, out_dir: Path) -> None:
    """post.json의 illustrations 프롬프트로 상황 그림을 만든다(ChatGPT 이미지, Codex). 실패한 그림은 뺀다."""
    keep = []
    for ill in (post.get("illustrations") or [])[:cfg.illustration_count]:
        name = re.sub(r"\W", "", str(ill.get("name") or ""))
        if not name or not ill.get("prompt"):
            continue
        path = out_dir / f"{name}.png"
        if not path.exists():
            try:
                codex_image.generate_image(cfg, ill["prompt"], path)
                log.info("그림 생성: %s", name)
            except ExternalAccountError:
                raise
            except Exception as e:  # noqa: BLE001 - 그림 하나 때문에 글을 버리지 않는다
                log.warning("그림 %s 생성 실패: %s", name, e)
                continue
        keep.append({**ill, "name": name})
    post["illustrations"] = keep


def drop_orphan_markers(post: dict) -> list[str]:
    """그림이 빠졌는데(생성·검수 실패) 본문에 남은 [[IMAGE:이름]] 자리를 지운다.
    12/29~30: 그림 생성이 모두 실패하자 빈 자리 때문에 구조 검증에서 글 전체가 떨어졌다."""
    have = {str(i.get("name")) for i in post.get("illustrations") or [] if isinstance(i, dict)}
    body = post.get("body_html", "")
    gone = sorted(set(re.findall(r"\[\[IMAGE:(\w+)\]\]", body)) - have)
    for n in gone:
        body = re.sub(rf"<p>\s*\[\[IMAGE:{n}\]\]\s*</p>\s*|\[\[IMAGE:{n}\]\]", "", body)
    if gone:
        log.warning("그림이 없어 본문에서 자리를 뺍니다: %s", gone)
        post["body_html"] = body
    return gone


def add_infographic(cfg: TistoryConfig, post: dict, out_dir: Path) -> None:
    """검수를 통과한 글로 핵심 숫자 인포그래픽을 만들어 한 줄 요약 앞에 넣는다. 실패해도 발행은 계속한다."""
    if not cfg.infographic:
        return
    path = out_dir / f"{infographic.NAME}.png"
    if not path.exists():
        try:
            infographic.generate(cfg, post, path)
            log.info("인포그래픽 생성")
        except Exception as e:  # noqa: BLE001
            log.warning("인포그래픽 생성 실패(빼고 발행): %s", e)
            return
    post["body_html"] = infographic.insert_marker(post["body_html"])
    if not any(i.get("name") == infographic.NAME for i in post.get("illustrations") or []):
        post.setdefault("illustrations", []).append(
            {"name": infographic.NAME, "caption": "한 장으로 보는 핵심 숫자", "alt": post.get("title", "")})


def image_files(post: dict, out_dir: Path) -> list[tuple[str, Path]]:
    """본문에 자리가 있고 파일도 있는 그림만, 본문에 나오는 순서대로."""
    names = re.findall(r"\[\[IMAGE:(\w+)\]\]", post.get("body_html", ""))
    return [(n, out_dir / f"{n}.png") for n in dict.fromkeys(names) if (out_dir / f"{n}.png").exists()]


def _attempt(cfg: TistoryConfig, today: str, out_dir: Path, feedback: str, resume: bool, slot: int = 1) -> dict:
    stage = _load(out_dir / "stage.json") if resume else {}
    if not stage.get("written"):
        brief = topic_brief(cfg, date.fromisoformat(today), slot)
        try:
            writer.write_post(cfg, out_dir, today, brief, feedback)
        except generate.NoPostError as e:
            raise Rejected(f"{e}. 원문을 확인할 수 있는 다음 후보 주제로 질문하지 말고 끝까지 써라.") from e
        if _lab_brief(today, slot):
            from growth_lab.brief import check_post
            problem = check_post("tistory", _load(out_dir / "post.json"))
            if problem:
                raise Rejected(problem)
        _mark(out_dir, written=True)
    else:
        log.info("이미 쓴 글을 이어서 처리합니다")
    post = _load_post(out_dir)
    _save(out_dir / "post.json", post)
    errors = _validate(cfg, post)
    if errors:
        raise Rejected("구조 검증 실패:\n- " + "\n- ".join(errors))

    if not stage.get("illustrated"):
        make_illustrations(cfg, post, out_dir)
        drop_orphan_markers(post)
        _save(out_dir / "post.json", post)
        _mark(out_dir, illustrated=True)

    if not stage.get("claude_pass"):
        fc = writer.factcheck(cfg, out_dir)
        bad = {n for n, v in (fc.get("images") or {}).items() if not str(v).startswith("ok")}
        if bad:
            post = _load_post(out_dir)
            log.warning("검수에서 빠진 그림: %s", sorted(bad))
            post["illustrations"] = [i for i in post.get("illustrations") or [] if i.get("name") not in bad]
            for n in bad:
                (out_dir / f"{n}.png").unlink(missing_ok=True)
            drop_orphan_markers(post)
            _save(out_dir / "post.json", post)
        if fc.get("verdict") != "pass":
            raise Rejected(f"Claude 팩트체크 불합격: {fc.get('summary', '')}\n"
                           + json.dumps(fc.get("issues", [])[:10], ensure_ascii=False))
        log.info("Claude 팩트체크 통과: %s", fc.get("summary", ""))
        _mark(out_dir, claude_pass=True)
        post = _load_post(out_dir)

    if cfg.gpt_factcheck and not stage.get("gpt_pass"):
        post = _gpt_check(cfg, out_dir)
        _mark(out_dir, gpt_pass=True)
        log.info("ChatGPT 팩트체크 통과")

    if drop_orphan_markers(post):              # 팩트체크가 고쳐 쓰며 빈 자리를 되살린 경우
        _save(out_dir / "post.json", post)
    errors = _validate(cfg, post)
    if errors:
        raise Rejected("팩트체크 수정 후 구조 검증 실패:\n- " + "\n- ".join(errors))
    return post


def produce(cfg: TistoryConfig, today: str, out_dir: Path, slot: int = 1) -> dict:
    """발행할 글을 만든다. 떨어지면 TISTORY_MAX_ATTEMPTS번까지 다시 쓴다(Claude 한도는 기다렸다 이어서)."""
    feedback = ""
    resume = bool(_load(out_dir / "stage.json").get("written")) and (out_dir / "post.json").exists()
    for attempt in range(1, cfg.max_attempts + 1):
        if not resume and out_dir.exists() and any(out_dir.iterdir()):
            stamp = datetime.now(KST).strftime("%H%M%S")
            shutil.move(str(out_dir), str(out_dir.with_name(f"{out_dir.name}-rejected-{stamp}")))
        log.info("[tistory] 글쓰기 시도 %d/%d%s", attempt, cfg.max_attempts, " (이어서)" if resume else "")
        try:
            return _attempt(cfg, today, out_dir, feedback, resume, slot)
        except Rejected as e:
            feedback = str(e)
            log.warning(feedback)
            resume = False
    raise RuntimeError(f"{cfg.max_attempts}번 시도했지만 발행 기준을 통과한 글을 만들지 못했습니다.\n{feedback[:800]}")


def _refresh_note(cfg: TistoryConfig, today: date) -> str:
    try:
        due = topics.refresh_due(topics.load(cfg.topics_file), history.load(cfg.history_file), today)
    except Exception as e:  # noqa: BLE001 - 알림 보조 정보라 실패해도 발행은 계속한다
        log.warning("갱신 목록 확인 실패: %s", e)
        return ""
    if not due:
        return ""
    lines = [f"- {d['title']} ({d['url']})" for d in due[:5]]
    return "🔄 새 통계가 나와 갱신하면 좋은 글:\n" + "\n".join(lines)


def repair_urls(cfg: TistoryConfig) -> int:
    """발행은 됐는데 글 주소를 못 찾아 '글 관리' 주소로 남은 기록을 RSS로 다시 찾아 고친다(퀘스트 보드·성장 실험실용)."""
    from . import publisher
    try:
        entries = history.load(cfg.history_file)
        fixed = 0
        for e in entries:
            if str(e.get("url", "")).rstrip("/").endswith("/manage/posts") and e.get("title"):
                url = publisher.find_post_url(cfg, e["title"])
                if url:
                    e["url"] = url
                    fixed += 1
        if fixed:
            history.save(cfg.history_file, entries)
            log.info("글 주소를 다시 찾아 고친 기록: %d건", fixed)
        return fixed
    except Exception as e:  # noqa: BLE001 - 보조 기능이라 발행을 막지 않는다
        log.warning("글 주소 고치기 실패: %s", e)
        return 0


def _slot_dir(day: str, slot: int) -> str:
    """하루 여러 편: 1편째는 output/tistory/<날짜>, 2편째부터는 <날짜>-2, <날짜>-3 ..."""
    return day if slot <= 1 else f"{day}-{slot}"


def published_slot(cfg: TistoryConfig, day: str, slot: int = 1) -> dict | None:
    """그날 slot번째 자동 발행 기록(예전 기록은 slot이 없으면 1편째로 본다)."""
    for e in history.load(cfg.history_file):
        if (e.get("source") == "autopost" and e.get("date") == day and e.get("url")
                and int(e.get("slot") or 1) == slot):
            return e
    return None


class _Held:
    """이미 잡은 잠금을 with 문으로 풀어 주는 껍데기."""

    def __init__(self, lock: _Lock):
        self.lock = lock

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.lock.__exit__(*exc)


def _wait_lock(cfg: TistoryConfig, minutes: int = 180) -> _Held:
    """다른 편이 아직 쓰는 중이면(예: Claude 한도로 늦어짐) 끝날 때까지 기다렸다가 잡는다."""
    deadline = time.time() + minutes * 60
    while True:
        lock = _Lock(cfg.log_dir / ".run-tistory.lock")
        try:
            lock.__enter__()
            return _Held(lock)
        except RuntimeError:
            if time.time() > deadline:
                raise
            log.info("다른 티스토리 글을 쓰는 중이라 기다립니다")
            _sleep(300)


def run(cfg: TistoryConfig, dry_run: bool = False, force: bool = False, slot: int = 1) -> int:
    from . import publisher

    today = today_kst()
    label = "" if slot <= 1 else f" {slot}편째"
    setup_logging(cfg, f"tistory-{today}")
    try:
        lock = _wait_lock(cfg)
        with lock:
            done = published_slot(cfg, today, slot)
            if done and not force:
                log.info("오늘(%s)%s은 이미 발행했습니다: %s", today, label, done["url"])
                return 0
            if not cfg.blog_name:
                raise RuntimeError(".env에 TISTORY_BLOG(블로그 주소 이름)가 없습니다")
            repair_urls(cfg)
            out_dir = cfg.output_dir / _slot_dir(today, slot)
            if _load(out_dir / "stage.json").get("published"):
                if not force:
                    log.info("오늘(%s)%s 글은 이미 발행했습니다", today, label)
                    return 0
                stamp = datetime.now(KST).strftime("%H%M%S")
                shutil.move(str(out_dir), str(out_dir.with_name(f"{out_dir.name}-published-{stamp}")))
            # 글쓰기(수십 분) 전에 로그인부터 확인한다. 풀려 있으면 이유·화면을 알리고 다시 로그인할 때까지 기다린다.
            _ensure_session(cfg, label)
            try:
                log.info("텔레그램 화제 제보 %d건을 받았습니다", inbox.pull(cfg))
            except Exception as e:  # noqa: BLE001 - 제보는 보조 입력이라 실패해도 큐로 진행한다
                log.warning("화제 제보 받기 실패(큐로 진행): %s", e)

            post = None
            deadline = datetime.now(KST).timestamp() + cfg.limit_wait_max_min * 60
            while post is None:
                try:
                    post = produce(cfg, today, out_dir, slot)
                except generate.ClaudeLimitError as e:
                    if e.reset_at.timestamp() > deadline:
                        raise
                    notify(cfg, f"[{LABEL}] Claude 사용 한도 → {e.reset_at:%H:%M}에 이어서 진행합니다.")
                    while datetime.now(KST) < e.reset_at:
                        _sleep(min(300, max(1, (e.reset_at - datetime.now(KST)).total_seconds())))

            add_infographic(cfg, post, out_dir)
            _save(out_dir / "post.json", post)
            imgs = image_files(post, out_dir)
            url = publisher.publish(cfg, post, out_dir, dry_run=dry_run, images=imgs)
            cat_note = f"그림 {post.get('_images_ok', 0)}/{len(imgs)}장 · 카테고리: {cfg.category or '(없음)'}"
            if post.get("_category_ok") is False:
                cat_note += " ⚠️ 카테고리를 찾지 못해 카테고리 없이 올렸습니다"
                seen = post.get("_category_seen") or []
                cat_note += ("\n화면에 보인 카테고리: " + ", ".join(seen)) if seen else "\n(카테고리 목록을 읽지 못했습니다)"
            if dry_run:
                notify(cfg, f"[{LABEL} 테스트] 공개 발행 직전까지 확인했습니다: {post['title']}\n{cat_note}\n"
                            f"스크린샷: {out_dir}")
                return 0
            _mark(out_dir, published=True, url=url)
            history.append(cfg.history_file, {
                "date": today, "slot": slot, "title": post["title"], "url": url, "topic_id": post.get("topic_id", ""),
                "lane": post.get("lane", "queue"), "tip_id": post.get("tip_id", ""),
                "tags": post.get("tags", []), "source": "autopost", **_lab_fields(post),
            })
            if post.get("tip_id"):
                inbox.mark_used(cfg, post["tip_id"], url)
            refresh = _refresh_note(cfg, date.fromisoformat(today))
            notify(cfg, f"[{LABEL} 자동발행 완료{label}] {post['title']}\n{url}\n{cat_note}"
                        + (f"\n{refresh}" if refresh else ""))
            return 0
    except Exception as e:
        log.exception("티스토리 자동 발행 실패")
        notify(cfg, f"[{LABEL} 자동발행 실패{label}] {today}\n{e}")
        return 1


def _login_reason() -> str:
    from . import publisher
    return publisher.LAST_LOGIN.get("reason") or (
        "티스토리(카카오) 로그인이 풀려 있습니다. PC에서 `.venv\\Scripts\\python.exe -m tistory_autopost login`으로 "
        "다시 로그인하세요('로그인 상태 유지' 체크).")


def _share_login_failure(cfg: TistoryConfig) -> None:
    """막힌 로그인 화면을 텔레그램 사진으로 보내고, 주인만 보는 구글 드라이브에도 올린다(원격 진단용).
    GitHub 저장소는 공개라서 화면은 올리지 않는다. 실패해도 넘어간다."""
    from naver_autopost.notify import send_photo
    shot = cfg.output_dir / "login_failed.png"
    send_photo(cfg.telegram_bot_token, cfg.telegram_chat_id, shot, f"[{LABEL}] 로그인에서 멈춘 화면")
    try:
        from quest_board import drive
        state_dir = cfg.data_dir / ".drive"
        dump = cfg.output_dir / "login_failed.json"
        if dump.exists():
            drive.put(dump.read_bytes(), "tistory_login_failed.json", "application/json",
                      state_dir / "tistory_login_failed_json.json")
        if shot.exists():
            drive.put(shot.read_bytes(), "tistory_login_failed.png", "image/png", state_dir / "tistory_login_failed_png.json")
    except Exception as e:  # noqa: BLE001 - 진단 자료 올리기는 보조 기능이다
        log.info("로그인 실패 화면을 드라이브에 올리지 못했습니다: %s", e)


def _ensure_session(cfg: TistoryConfig, label: str = "") -> None:
    """로그인을 확인한다. 풀려 있으면 막힌 이유·화면을 알리고, 블로그 주인이 PC에서 `login`을 다시 하면
    (쿠키 파일이 바뀌면) 바로 이어서 글을 쓴다. cfg.login_wait_min분 안에 안 되면 SessionExpired."""
    from . import publisher

    if publisher.check_session(cfg):
        return
    reason = _login_reason()
    _share_login_failure(cfg)
    if cfg.login_wait_min <= 0:
        raise publisher.SessionExpired(reason)
    if cfg.login_popup:          # 창을 띄워 기다렸는데도 안 되면 그날은 멈춘다(창 없이 다시 기다리지 않는다)
        if _login_popup(cfg, cfg.login_wait_min, label):
            return
        raise publisher.SessionExpired(reason)
    notify(cfg, f"[{LABEL}{label}] 로그인이 풀려 글을 시작하지 못했습니다.\n{reason}\n"
                f"{cfg.login_wait_min}분 동안 기다렸다가, 다시 로그인하면 바로 이어서 발행합니다.")
    cookie_file = publisher._state_file(cfg)
    seen, settled = _mtime(cookie_file), -1          # settled: 쿠키 파일이 바뀐 뒤 조용히 지난 분
    for _ in range(cfg.login_wait_min):                # 1분마다 본다
        _sleep(60)
        now = _mtime(cookie_file)
        if now != seen:                                 # `login`이 쿠키를 새로 저장했다 → 끝날 때까지 1분 더 본다
            seen, settled = now, 0
            continue
        if settled < 0:
            continue
        settled = -1
        try:
            if publisher.check_session(cfg):
                log.info("다시 로그인된 것을 확인해 이어서 진행합니다")
                return
        except Exception as e:  # noqa: BLE001 - 아직 `login` 창이 프로필을 쓰는 중일 수 있다
            log.info("로그인 다시 확인 실패(계속 기다립니다): %s", e)
        reason = _login_reason()
        seen = _mtime(cookie_file)                      # 확인하면서 파일을 다시 썼다
    raise publisher.SessionExpired(reason)


def _login_popup(cfg: TistoryConfig, minutes: int, label: str = "") -> bool:
    """카카오 로그인이 끊겼을 때 PC 화면에 로그인 창을 바로 띄우고 minutes분 기다린다(TISTORY_LOGIN_POPUP, 기본 켬).
    로그인은 블로그 주인이 직접 한다. 로그인되면 True, 창을 띄우지 않았거나 시간 안에 안 되면 False."""
    from . import publisher

    if not cfg.login_popup or minutes <= 0:
        return False
    notify(cfg, f"[{LABEL}{label}] 카카오 로그인이 끊겨 PC 화면에 로그인 창을 띄웠습니다. "
                f"{minutes}분 안에 로그인하면 바로 이어서 진행합니다('로그인 상태 유지' 체크).")
    try:
        publisher.login(cfg, wait_minutes=minutes)
        log.info("로그인 창에서 다시 로그인되어 이어서 진행합니다")
        return True
    except Exception as e:  # noqa: BLE001 - 시간 안에 로그인하지 않았거나 창을 띄우지 못함
        log.warning("로그인 창에서 로그인되지 않았습니다: %s", e)
        return False


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0



def keepalive(cfg: TistoryConfig) -> int:
    """로그인 유지 점검(하루 몇 번, 글쓰기·통계 읽기 전에). 글쓰기 화면을 한 번 열어 티스토리·카카오 로그인을
    새로 고친다. 풀려 있으면 .env의 카카오 계정으로 스스로 다시 로그인하고, 그래도 안 되면 막힌 화면과 할 일을
    알린다. 발행 실행이 브라우저를 쓰는 중이면(잠금) 건너뛴다 — 그 실행이 로그인을 새로 고친다."""
    from . import publisher

    today = today_kst()
    setup_logging(cfg, f"tistory-keepalive-{today}")
    try:
        with _Lock(cfg.log_dir / ".run-tistory.lock"):
            if publisher.check_session(cfg):
                from . import login_log
                log.info("로그인 유지 기록: %s", login_log.summary(cfg))
                remind = login_log.due_reminder(cfg)
                if remind:
                    notify(cfg, remind)
                log.info("티스토리 로그인 유지 확인 완료")
                return 0
            reason = _login_reason()
            _share_login_failure(cfg)
            if _login_popup(cfg, cfg.keepalive_popup_min, " 로그인 점검"):
                return 0
            raise publisher.SessionExpired(reason)
    except RuntimeError as e:
        if "이미 실행 중" in str(e):
            log.info("티스토리 글을 쓰는 중이라 로그인 점검을 건너뜁니다(완료)")
            return 0
        log.exception("티스토리 로그인 유지 점검 실패")
        notify(cfg, f"[{LABEL} 로그인 점검 실패] 다음 발행 전에 고쳐 주세요.\n{e}")
        return 1


def relogin_test(cfg: TistoryConfig, real: bool = False) -> int:
    """티스토리 로그인이 끊긴 상황을 흉내 내 비밀번호 없이 다시 들어가는지 시험한다.
    기본: 지금 브라우저 프로필을 임시로 복사하고, 그 복사본에서 티스토리 쿠키만 지운 뒤 글쓰기 화면을 연다(진짜는 안 건드림).
    real=True: 진짜 프로필에서 티스토리 쿠키만 지우고 시험한다. 실패하면 저장해 둔 티스토리 쿠키로 되돌린다."""
    import dataclasses
    import tempfile

    from . import publisher

    if not cfg.profile_dir.exists():
        print("❌ 저장된 로그인이 없습니다. 먼저 `python -m tistory_autopost login`을 실행하세요.")
        return 1
    publisher.LAST_LOGIN_KAKAO.clear()
    if real:
        cookie_file = publisher._state_file(cfg)
        backup = cookie_file.read_bytes() if cookie_file.exists() else None
        test_cfg = dataclasses.replace(cfg, kakao_password_login=False, output_dir=cfg.output_dir / "relogin_test")
        print("진짜 브라우저에서 티스토리 로그인만 지우고, 비밀번호 없이 카카오로 다시 들어가는지 시험합니다(1~2분).")
        ok = publisher.check_session(test_cfg, forget_tistory=True, record=False)
        if not ok and backup is not None:
            cookie_file.write_bytes(backup)                 # 티스토리 로그인 되돌리기
            back = publisher.check_session(cfg, record=False)
            print("   (시험 전 티스토리 로그인으로 되돌렸습니다" + (")" if back else
                  " — 되돌리지 못했습니다. `login`을 한 번 해 주세요)"))
    else:
        skip = shutil.ignore_patterns("Singleton*", "lockfile", "*.lock", "Cache", "Code Cache", "GPUCache",
                                      "Service Worker", "GrShaderCache", "ShaderCache", "DawnCache", "Crashpad")
        with tempfile.TemporaryDirectory(prefix="tistory-relogin-") as tmp:
            copy = Path(tmp) / "profile"
            shutil.copytree(cfg.profile_dir, copy, ignore=skip)
            test_cfg = dataclasses.replace(cfg, profile_dir=copy, headless=False, kakao_password_login=False,
                                           output_dir=cfg.output_dir / "relogin_test")
            print("티스토리 로그인이 끊긴 상황을 만들어(복사본), 비밀번호 없이 카카오로 다시 들어가는지 시험합니다(1~2분).")
            ok = publisher.check_session(test_cfg, forget_tistory=True, record=False)
    kakao = publisher.LAST_LOGIN_KAKAO.get("logged_in")
    print("   카카오 계정 자체 로그인: " + {True: "살아 있음", False: "풀려 있음(카카오가 이 브라우저를 로그인 안 된 것으로 봄)",
                                       None: "확인 못 함"}[kakao])
    if ok:
        print("✅ 티스토리 로그인이 끊겨도 카카오 로그인 유지·간편로그인으로 비밀번호 없이 다시 들어갑니다.")
        return 0
    print(f"❌ 다시 들어가지 못했습니다: {_login_reason()}\n   막힌 화면: {cfg.output_dir / 'relogin_test' / 'login_failed.png'}")
    try:
        dump = json.loads((cfg.output_dir / "relogin_test" / "login_failed.json").read_text(encoding="utf-8"))
        texts = [f"{i.get('tag', '').lower()}:{i.get('text', '')}" for i in dump.get("items", []) if i.get("text")]
        print(f"   막힌 화면 제목: {dump.get('title', '')} / 주소: {dump.get('url', '')}")
        print("   화면에 보인 버튼·글자(계정은 가림): " + " | ".join(texts[:30]))
    except (OSError, ValueError):
        pass
    cookies = publisher.LAST_COOKIES
    print("   저장된 카카오 쿠키(★ 로그인 유지 관련, 값은 표시 안 함):")
    print("\n".join(f"     {c}" for c in cookies) if cookies else "     (카카오 쿠키가 하나도 없습니다)")
    if not any(c.startswith("★") and "까지" in c for c in cookies):
        print("   → 오래 가는 카카오 로그인 유지 쿠키가 없습니다. `login` 창에서 '로그인 상태 유지'가 체크되지 않았거나 "
              "카카오가 저장하지 않았습니다.")
    return 1

_sleep = time.sleep


def republish(cfg: TistoryConfig, day: str | None = None, dry_run: bool = False, slot: int = 1) -> int:
    """이미 검수를 통과한 날의 글(output/tistory/<날짜>/post.json)을 다시 올린다. 글을 새로 쓰지 않는다.
    잘못 올라간 글(예: 본문이 빈 글)은 먼저 블로그에서 지워야 한다(같은 제목이 있으면 멈춘다)."""
    from . import publisher

    day = day or today_kst()
    setup_logging(cfg, f"tistory-{today_kst()}")
    out_dir = cfg.output_dir / _slot_dir(day, slot)
    try:
        with _Lock(cfg.log_dir / ".run-tistory.lock"):
            if not (out_dir / "post.json").exists():
                raise RuntimeError(f"{out_dir}에 post.json이 없습니다")
            stage = _load(out_dir / "stage.json")
            if not (stage.get("claude_pass") and (stage.get("gpt_pass") or not cfg.gpt_factcheck)):
                raise RuntimeError(f"{day} 글은 팩트체크를 통과하지 않아 다시 올리지 않습니다")
            post = _load_post(out_dir)
            errors = _validate(cfg, post)
            if errors:
                raise RuntimeError("구조 검증 실패:\n- " + "\n- ".join(errors))
            same = publisher.find_post_url(cfg, post["title"])
            if same and not dry_run:
                raise RuntimeError(f"블로그에 같은 제목의 글이 아직 있습니다. 티스토리에서 먼저 삭제하세요: {same}")
            add_infographic(cfg, post, out_dir)
            _save(out_dir / "post.json", post)
            url = publisher.publish(cfg, post, out_dir, dry_run=dry_run, images=image_files(post, out_dir))
            if dry_run:
                notify(cfg, f"[{LABEL} 다시 올리기 테스트] 공개 발행 직전까지 확인했습니다: {post['title']}")
                return 0
            _mark(out_dir, published=True, url=url)
            entries = history.load(cfg.history_file)
            for e in entries:
                if e.get("source") == "autopost" and e.get("date") == day and int(e.get("slot") or 1) == slot:
                    e["url"] = url
                    break
            else:
                entries.append({"date": day, "slot": slot, "title": post["title"], "url": url, "topic_id": post.get("topic_id", ""),
                                "lane": post.get("lane", "queue"), "tip_id": post.get("tip_id", ""),
                                "tags": post.get("tags", []), "source": "autopost", **_lab_fields(post)})
            history.save(cfg.history_file, entries)
            note = "" if post.get("_category_ok") is not False else (
                "\n⚠️ 카테고리를 찾지 못했습니다. 화면에 보인 카테고리: " + (", ".join(post.get("_category_seen") or []) or "(읽지 못함)"))
            notify(cfg, f"[{LABEL} 다시 올리기 완료] {post['title']}\n{url}{note}")
            return 0
    except Exception as e:
        log.exception("티스토리 다시 올리기 실패")
        notify(cfg, f"[{LABEL} 다시 올리기 실패] {day}\n{e}")
        return 1
