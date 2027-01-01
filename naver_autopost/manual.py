"""Claude 대화에서 함께 쓴 글(data/manual_posts/<이름>/)을 집 PC에서 완성한다.

매일 자동 글과 달리 주제와 본문이 이미 정해져 있다. 그래서 글을 새로 쓰지 않고
  draft   : 페르소나로 말투만 다듬기 → 일러스트·인포그래픽(Codex) → 썸네일 → 미리보기를 드라이브에 올리기(발행 안 함)
  publish : 블로그 주인이 미리보기를 보고 승인한 뒤에만, draft가 만든 그 글 그대로 발행
두 단계를 나눈다. 블로그 주인의 페르소나 파일은 PC에만 있으므로 결과는 저장소가 아니라 주인만 보는 드라이브로 보낸다.
"""
from __future__ import annotations

import base64
import html
import io
import json
import logging
import re
import shutil
from dataclasses import replace
from pathlib import Path

from PIL import Image

from . import content, generate, history, notify, persona, pipeline
from .config import ROOT, Config

log = logging.getLogger(__name__)
SOURCE = ROOT / "data" / "manual_posts"
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
PROFILE = "edu_series"                 # 교육 블로그 '교직 꿀팁' 카테고리, 본문 그림 위에 글씨를 얹는 썸네일

PERSONA_PROMPT = """OUTPUT_DIR={out}
{persona}
OUTPUT_DIR/post.json은 블로그 주인이 대화에서 확인한 글이다. 새 글을 쓰지 말고 body_html의 말투만 다듬어 같은 파일에 저장하라.
- PERSONA_FILE을 끝까지 읽고 말투를 맞춘다. 이 글과 자연스럽게 맞는 에피소드가 있으면 도입에 1개만 1~2문장으로 넣는다. 없으면 넣지 않는다.
- 페르소나에 없는 경험·후기는 한 문장도 만들지 않는다. 담당 학년, 지역, 학교, 가족 이름은 쓰지 않는다.
- 마지막 '내 생각' 문단은 페르소나의 생각에 맞게 2~4문장으로 고쳐도 된다.
- 규정 설명, 표, 소제목, 주소, 출처, 참고용·개인정보 안내와 [[IMAGE:...]] 표시는 그대로 둔다. 숫자를 새로 넣거나 바꾸지 않는다.
- 넣은 에피소드 번호를 persona_used 배열에 적는다(없으면 []). body_html과 persona_used 말고는 바꾸지 않는다.
""" + generate.FILE_RULES


def check_slug(slug: str) -> str:
    if not SLUG.fullmatch(slug or ""):
        raise ValueError(f"글 이름이 올바르지 않습니다: {slug!r}")
    return slug


def load_config() -> Config:
    cfg = Config.load(PROFILE)
    return replace(cfg, output_dir=cfg.output_dir.parent / "manual")


def changed_facts(before: dict, after: dict) -> list[str]:
    """말투 다듬기에서 바뀌면 안 되는 것이 바뀌었는지 본다."""
    a, b = before.get("body_html", ""), after.get("body_html", "")
    problems = []
    for what, pattern in (("숫자", r"\d+(?:\.\d+)*"),):
        new = set(re.findall(pattern, content.html_to_text(b))) ^ set(re.findall(pattern, content.html_to_text(a)))
        if new:
            problems.append(f"{what}: {sorted(new)[:5]}")
    for what, pattern in (("주소", r"https?://[^\s<]+"), ("이미지 자리", r"\[\[IMAGE:\w+\]\]"), ("소제목", r"<h[23]>.*?</h[23]>"),
                          ("표", r"<table.*?</table>"), ("디자인 표시", r'data-block="\w+"')):
        if re.findall(pattern, a, re.S) != re.findall(pattern, b, re.S):
            problems.append(what)
    if any(before.get(k) != after.get(k) for k in ("title", "tags", "thumbnail", "illustrations", "photos")):
        problems.append("본문 밖의 항목")
    return problems


def polish(cfg: Config, out_dir: Path) -> str:
    """PC에만 있는 페르소나로 말투를 다듬는다. 안 되거나 사실이 바뀌면 원래 글을 쓴다."""
    path = out_dir / "post.json"
    original = path.read_text(encoding="utf-8")
    if not persona.path().exists():
        return "페르소나 파일이 없어 말투는 그대로"
    try:
        generate._run_claude(cfg, PERSONA_PROMPT.format(out=generate._rel(out_dir), persona=generate._persona_lines(cfg)),
                             out_dir / "claude_polish.log")
        after = pipeline._load_post(path)
        problems = changed_facts(content.normalize(json.loads(original)), after)
    except Exception as e:  # noqa: BLE001 - 다듬지 못해도 확인된 원래 글은 쓸 수 있다
        log.warning("말투 다듬기 실패(원래 글 사용): %s", e)
        problems = ["실행 실패"]
    if problems:
        path.write_text(original, encoding="utf-8")
        return f"말투 다듬기를 쓰지 않고 원래 글 사용({', '.join(problems)})"
    return f"페르소나로 말투 다듬음(에피소드: {', '.join(after.get('persona_used') or []) or '없음'})"


def _data_uri(path: Path) -> str:
    im = Image.open(path).convert("RGB")
    im.thumbnail((1200, 3000))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def preview_html(post: dict, imgs: dict[str, Path], note: str) -> str:
    def image(m: re.Match) -> str:
        name = m.group(1)
        return f'<p><img src="{_data_uri(imgs[name])}" alt="{html.escape(name)}"></p>' if name in imgs else ""
    body = content.IMAGE_MARKER.sub(image, post["body_html"])
    title = html.escape(post["title"])
    return (f'<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            f"<title>{title}</title><style>body{{max-width:720px;margin:32px auto;padding:0 16px;font:16px/1.8 sans-serif;"
            "color:#000;background:#fff;word-break:keep-all;overflow-wrap:anywhere}img{max-width:100%}"
            "table{border-collapse:collapse;width:100%}th,td{border:1px solid #bbb;padding:8px 12px;text-align:left}"
            f'[data-block],.note{{padding:12px 16px;background:#f3f3f3}}</style><p class="note">발행 전 미리보기 · '
            f'{html.escape(note)}</p><p><img src="{_data_uri(imgs["thumbnail"])}" alt="썸네일" style="max-width:360px"></p>'
            f'<h1>{title}</h1>{body}<p>{html.escape(" ".join("#" + t for t in post["tags"]))}</p></html>')


def draft(cfg: Config, slug: str, upload=None) -> Path:
    """그림까지 넣은 글을 만들어 드라이브에 올린다. 네이버에는 아무것도 올리지 않는다."""
    src, out_dir = SOURCE / check_slug(slug), cfg.output_dir / slug
    if (out_dir / "publishing.json").exists():
        raise RuntimeError("이미 발행을 시도한 글입니다")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "ready.json").unlink(missing_ok=True)
    for f in src.iterdir():
        if f.is_file():
            shutil.copy2(f, out_dir / f.name)
    path = out_dir / "post.json"
    notes = [polish(cfg, out_dir)]
    post = pipeline._load_post(path)
    wanted = [i["name"] for i in post.get("illustrations") or []]
    pipeline._make_illustrations(cfg, post, out_dir)
    missing = [n for n in wanted if not (out_dir / f"{n}.png").exists()]
    pipeline._save_json(path, post)
    if not pipeline.add_infographic(cfg, post, out_dir):
        missing.append("infographic")
    notes.append(f"만들지 못한 그림: {', '.join(missing)}" if missing else f"Codex 그림 {len(wanted)}장과 인포그래픽 완성")
    imgs = pipeline.render_images(cfg, post, out_dir)
    note = " · ".join(notes)
    page = out_dir / "preview.html"
    page.write_text(preview_html(post, imgs, note), encoding="utf-8")
    if upload is None:
        from quest_board.drive import put as upload
    for name, f in imgs.items():
        mime = "image/jpeg" if f.suffix.lower() in (".jpg", ".jpeg") else "image/png"
        upload(f.read_bytes(), f"manual_{slug}_{name}{f.suffix}", mime, out_dir / f"drive_{name}.json")
    upload(page.read_bytes(), f"manual_{slug}.html", "text/html", out_dir / "drive_preview.json")
    pipeline._save_json(out_dir / "ready.json", {"note": note, "missing": missing})
    notify.send(cfg, f"[블로그 글 미리보기] {post['title']}\n구글 드라이브 manual_{slug}.html을 확인하세요(아직 발행 안 함)\n{note}")
    return page


def publish(cfg: Config, slug: str) -> str:
    """draft가 만든 글을 그대로 발행한다. 중복 발행을 막으려고 글마다 한 번만 시도한다."""
    from . import publisher
    out_dir = cfg.output_dir / check_slug(slug)
    if not (out_dir / "ready.json").exists():
        raise RuntimeError("미리보기가 없습니다. 먼저 manual-draft를 실행하세요")
    mark = out_dir / "publishing.json"
    if mark.exists():
        raise RuntimeError("이미 발행을 시도한 글입니다. 블로그를 확인하세요")
    post = pipeline._load_post(out_dir / "post.json")
    imgs = pipeline.render_images(cfg, post, out_dir)
    post["blog_category"] = cfg.category_for(post.get("lane"))
    if not publisher.check_session(cfg):
        raise publisher.SessionExpired("네이버 로그인이 풀려 있습니다. `python -m naver_autopost login --profile edu`")
    with pipeline._PublishLock(cfg.log_dir / ".publishing.lock"):
        pipeline._save_json(mark, {"title": post["title"]})
        url = publisher.publish(cfg, post, imgs)
    pipeline._save_json(mark, {"title": post["title"], "url": url})
    # source를 autopost로 적으면 그날 시리즈 글이 '이미 발행함'으로 건너뛰므로 직접 쓴 글로 남긴다.
    history.upsert(cfg.history_file, {"date": pipeline.today_kst(), "title": post["title"], "url": url,
                                      "category": post["blog_category"], "tags": post["tags"], "source": "manual"})
    notify.send(cfg, f"[블로그 글 발행 완료] {post['title']}\n{url}")
    return url


def main(action: str, slug: str) -> int:
    cfg = load_config()
    pipeline.setup_logging(cfg, f"manual-{check_slug(slug)}")
    try:
        with pipeline._Lock(cfg.log_dir / ".run-manual.lock"):
            print(draft(cfg, slug) if action == "draft" else publish(cfg, slug))
        return 0
    except Exception as e:  # noqa: BLE001 - 원격 요청이라 실패를 알림으로 남긴다
        log.exception("직접 쓴 글 작업 실패")
        notify.send(cfg, f"[블로그 글 {'미리보기' if action == 'draft' else '발행'} 실패] {slug}\n{e}")
        return 1
