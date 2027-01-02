"""사용법 (--profile 기본값: childhood, 교육 정책 글은 --profile edu):
  python -m naver_autopost login                             최초 1회 네이버 로그인(세션 저장)
  python -m naver_autopost run --profile childhood           오늘 글 1편 생성·검수·발행(스케줄러가 매일 실행)
  python -m naver_autopost run --profile childhood --dry-run 발행 버튼 직전까지만(설치 확인용)
  python -m naver_autopost preview output/childhood/날짜      post.json으로 이미지·HTML 미리보기만 생성
  python -m naver_autopost import-history 시트.csv --profile childhood  발행 이력 가져오기
  python -m naver_autopost check-ai                          그림 생성·Codex(ChatGPT) 웹 검색 연결 확인
  python -m naver_autopost social-draft --profile edu        오늘 발행한 글로 인스타·쓰레드 초안 만들기
  python -m naver_autopost social-publish --profile edu      초안을 인스타·쓰레드에 발행(저녁 예약 작업)
  python -m naver_autopost social-check --profile edu        인스타·쓰레드 토큰·계정 확인
  python -m naver_autopost sheets-auth                       최초 1회 구글 시트 쓰기 승인(이웃 후보 추천용)
  python -m naver_autopost neighbors --profile childhood     이웃 후보 5곳을 콘텐츠 관리 시트에 추가
  python -m naver_autopost manual-draft 이름                 대화에서 쓴 글(data/manual_posts/이름)에 그림을 넣어 드라이브 미리보기로
  python -m naver_autopost manual-publish 이름               그 미리보기를 확인한 뒤 발행
  python -m naver_autopost photos                            사진 창고(photo_store)의 새 사진을 지금 거르기
  python -m naver_autopost place-redo 글주소                 지운 '아이와 가볼 곳' 글을 다시 쓰게 준비(폴더를 되돌림)
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from . import profiles
from .config import Config


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="naver_autopost")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def with_profile(p):
        p.add_argument("--profile", default=profiles.DEFAULT_PROFILE, choices=sorted(profiles.PROFILES))
        return p

    with_profile(sub.add_parser("login"))
    with_profile(sub.add_parser("check-login"))
    cap = sub.add_parser("capture-style")
    cap.add_argument("url", help="디자인 기준이 되는 기존 네이버 글 주소")
    cap.add_argument("--no-push", action="store_true", help="GitHub에 올리지 않고 파일만 만든다")
    lab = sub.add_parser("style-lab")
    lab.add_argument("--link", default="https://blog.naver.com/kkus_i/224403929458", help="링크 카드 시험용 글 주소")
    lab.add_argument("--no-push", action="store_true")
    prevw = with_profile(sub.add_parser("preview-editor"))
    prevw.add_argument("dir", nargs="?", type=Path, help="post.json이 있는 폴더(기본: 가장 최근 글)")
    prevw.add_argument("--no-push", action="store_true")
    prevw.add_argument("--style", choices=["native", "plain"], default="native", help="시험할 서식 방식")
    lab3 = sub.add_parser("style-lab3")
    lab3.add_argument("url", nargs="?", default="https://blog.naver.com/kkus_i/224403935438")
    lab3.add_argument("--no-push", action="store_true")
    lab2 = sub.add_parser("style-lab2")
    lab2.add_argument("url", nargs="?", default="https://blog.naver.com/kkus_i/224403935438")
    lab2.add_argument("--no-push", action="store_true")
    run_p = with_profile(sub.add_parser("run"))
    run_p.add_argument("--dry-run", action="store_true", help="발행 버튼은 누르지 않는다")
    run_p.add_argument("--force", action="store_true", help="오늘 이미 발행했어도 한 편 더 발행")
    run_p.add_argument("--day", help="자정을 넘겨 다시 쓸 때 그날 폴더(YYYY-MM-DD)를 이어서 쓴다")
    rst = with_profile(sub.add_parser("restyle"))
    rst.add_argument("--day", required=True, help="다시 다듬을 글 날짜 YYYY-MM-DD(옛 글은 블로그에서 지운 뒤)")
    rst.add_argument("--no", type=int, help="시리즈 번호(기본: 지난 시리즈 글 수 + 1)")
    rst.add_argument("--publish", action="store_true", help="고친 뒤 바로 검수·발행까지")
    rth = with_profile(sub.add_parser("rethumb"))
    rth.add_argument("--day", required=True, help="썸네일을 다시 그릴 글 날짜 YYYY-MM-DD")
    prev = with_profile(sub.add_parser("preview"))
    prev.add_argument("dir", type=Path)
    rec = with_profile(sub.add_parser("record"))
    rec.add_argument("url", help="발행된 글 주소(프로그램이 주소를 확인하지 못했을 때 직접 기록)")
    rec.add_argument("--date", help="글 날짜 YYYY-MM-DD(기본: 오늘)")
    with_profile(sub.add_parser("sync-history"))
    hc = with_profile(sub.add_parser("history-check"))
    hc.add_argument("--days", type=int, default=7, help="최근 며칠을 볼지(기본 7)")
    hc.add_argument("--fix", action="store_true", help="제목으로 찾은 글을 자동 발행 기록으로 바로잡는다")
    for name, text in (("manual-draft", "대화에서 쓴 글에 그림을 넣어 드라이브 미리보기로(발행 안 함)"),
                       ("manual-publish", "미리보기로 확인한 글을 발행")):
        sub.add_parser(name, help=text).add_argument("slug", help="data/manual_posts 아래 폴더 이름")
    redo = sub.add_parser("place-redo")
    redo.add_argument("target", help="지운 '아이와 가볼 곳' 글 주소 또는 발행 날짜(YYYY-MM-DD)")
    forget = with_profile(sub.add_parser("forget"))
    forget.add_argument("target", help="지운 글 주소 또는 날짜(YYYY-MM-DD)")
    imp = with_profile(sub.add_parser("import-history"))
    imp.add_argument("csv", type=Path)
    with_profile(sub.add_parser("check-ai"))
    sdraft = with_profile(sub.add_parser("social-draft"))
    sdraft.add_argument("--date", help="블로그 글 날짜 YYYY-MM-DD(기본: 오늘)")
    spub = with_profile(sub.add_parser("social-publish"))
    spub.add_argument("--date", help="블로그 글 날짜 YYYY-MM-DD(기본: 오늘)")
    spub.add_argument("--dry-run", action="store_true", help="검사·이미지 준비까지만 하고 올리지 않는다")
    with_profile(sub.add_parser("social-check"))
    nb = with_profile(sub.add_parser("neighbors"))
    nb.add_argument("--force", action="store_true", help="오늘 이미 추천했어도 한 번 더")
    sub.add_parser("sheets-auth")
    sub.add_parser("photos")
    args = parser.parse_args(argv)
    if args.cmd in ("manual-draft", "manual-publish"):
        from . import manual
        return manual.main(args.cmd.removeprefix("manual-"), args.slug)
    cfg = Config.load("place" if args.cmd == "place-redo" else getattr(args, "profile", profiles.DEFAULT_PROFILE))

    if args.cmd == "photos":
        from . import photo_store
        res = photo_store.process(cfg)
        print(photo_store.summary(res) or f"새로 볼 사진이 없습니다. {res['folder'] / photo_store.INBOX}에 사진을 넣어 주세요.")
        print(f"글에 쓸 수 있는 사진: {res['ready']}장")
        return 0
    if args.cmd == "login":
        from .publisher import login
        login(cfg)
        return 0
    if args.cmd == "check-login":
        from .publisher import check_session
        ok = check_session(cfg)
        print("네이버 로그인 유지됨 ✅" if ok else "네이버 로그인이 풀려 있습니다 ❌ → python -m naver_autopost login")
        return 0 if ok else 1
    if args.cmd == "style-lab":
        from .config import ROOT
        from .publisher import style_lab
        res = style_lab(cfg, ROOT / "diagnostics" / "style", ROOT / "diagnostics" / "lab", args.link)
        for name, r in res["experiments"].items():
            print(f"  {'✅' if r.get('ok') else '❌'} {name}: {r.get('classes') or r.get('error')}")
        return 0 if args.no_push else _push_diagnostics("Style lab results")
    if args.cmd == "preview-editor":
        cfg.style_mode = args.style
        return _preview_editor(cfg, args.dir, push=not args.no_push)
    if args.cmd == "style-lab3":
        from .config import ROOT
        from .publisher import style_lab3
        res = style_lab3(cfg, args.url, ROOT / "diagnostics" / "lab3")
        for k, v in res.items():
            if isinstance(v, dict) and "diff" in v:
                print(f"  {k}: 저장소 변화 {len(v['diff'])}건 {[d['key'] for d in v['diff']][:5]}")
            else:
                print(f"  {k}: {str(v)[:120]}")
        return 0 if args.no_push else _push_diagnostics("Style lab 3 results")
    if args.cmd == "style-lab2":
        from .config import ROOT
        from .publisher import style_lab2
        res = style_lab2(cfg, args.url, ROOT / "diagnostics" / "lab2")
        for k, v in res.items():
            size = len(json.dumps(v, ensure_ascii=False))
            print(f"  {k}: {size:,}자" + (" ⚠️" if "ERR" in str(v)[:20] or "__error" in str(v)[:40] else ""))
        return 0 if args.no_push else _push_diagnostics("Style lab 2 results")
    if args.cmd == "capture-style":
        return _capture_style(cfg, args.url, push=not args.no_push)
    if args.cmd == "run":
        from .pipeline import run
        return run(cfg, dry_run=args.dry_run, force=args.force, day=args.day)
    if args.cmd == "rethumb":
        from .pipeline import rethumb, setup_logging
        setup_logging(cfg, f"{cfg.profile.name}-{args.day}")
        print(rethumb(cfg, args.day))
        return 0
    if args.cmd == "restyle":
        from .pipeline import restyle, run, setup_logging
        setup_logging(cfg, f"{cfg.profile.name}-{args.day}")
        lines = restyle(cfg, args.day, args.no)
        for line in lines:
            print(line)
        if lines and lines[0].startswith("이미 새 형식으로 발행"):
            return 0
        return run(cfg, day=args.day) if args.publish else 0
    if args.cmd == "preview":
        from . import content
        from .pipeline import render_images
        post = content.normalize(json.loads((args.dir / "post.json").read_text(encoding="utf-8")))
        for err in content.validate(post, cfg.profile):
            print("검증 문제:", err)
        imgs = render_images(cfg, post, args.dir)
        body = post["body_html"]
        for name, path in imgs.items():
            if name != "thumbnail":
                body = content.IMAGE_MARKER.sub(
                    lambda m, n=name, p=path: f'<p><img src="{p.name}" width="640"></p>' if m.group(1) == n else m.group(0),
                    body)
        html = (f'<!doctype html><meta charset="utf-8"><title>{post["title"]}</title>'
                f'<body style="max-width:760px;margin:40px auto;padding:0 16px;font-family:sans-serif;line-height:1.8">'
                f'<h1>{post["title"]}</h1><img src="{imgs["thumbnail"].name}" width="400">{body}'
                f'<p>{" ".join("#" + t for t in post["tags"])}</p></body>')
        (args.dir / "preview.html").write_text(html, encoding="utf-8")
        print("미리보기:", args.dir / "preview.html")
        return 0
    if args.cmd in ("social-draft", "social-publish", "social-check"):
        return _social(cfg, args)
    if args.cmd == "check-ai":
        return _check_ai(cfg)
    if args.cmd == "neighbors":
        from .neighbors import run as run_neighbors
        return run_neighbors(cfg, force=args.force)
    if args.cmd == "sheets-auth":
        from . import sheets
        sheets.authorize(sheets.SheetsAuth.load())
        print("구글 시트 승인 완료. 이제 neighbors 명령이 콘텐츠 관리 시트에 쓸 수 있습니다.")
        return 0
    if args.cmd == "record":
        from . import history
        from .pipeline import today_kst
        date = args.date or today_kst()
        post_path = cfg.output_dir / date / "post.json"
        post = json.loads(post_path.read_text(encoding="utf-8")) if post_path.exists() else {}
        url = args.url.split("?")[0].rstrip("/")
        history.upsert(cfg.history_file, history.autopost_entry(date, post, url))   # 같은 주소가 있으면 합친다
        print(f"  기록했습니다: {date} {post.get('title', '(제목 없음)')} {url}")
        return 0
    if args.cmd == "history-check":
        return _history_check(cfg, args.days, args.fix)
    if args.cmd == "sync-history":
        from . import history
        print(f"  {cfg.blog_id}: {history.sync(cfg.history_file, cfg.blog_id)}")
        print(f"  이력 파일에 있는 글: {len(history.load(cfg.history_file))}편 ({cfg.history_file})")
        return 0
    if args.cmd == "place-redo":
        from .pipeline import redo_place
        try:
            for line in redo_place(cfg, args.target):
                print(f"  {line}")
        except ValueError as e:
            print(f"  {e}")
            return 1
        print("  → 블로그에서 원래 글을 지웠는지 확인한 뒤 `scripts\\run_daily.bat --profile place`로 다시 쓰세요"
              "(10분쯤 기다려야 할 수 있습니다). 그냥 두면 오늘 18:10 예약 작업이 다시 씁니다.")
        return 0
    if args.cmd == "forget":
        from . import history
        removed = history.remove(cfg.history_file, args.target)
        for e in removed:
            print(f"  이력에서 뺐습니다: {e.get('date')} {e.get('title')} {e.get('url')}")
        if not removed:
            print("  일치하는 발행 이력이 없습니다(이미 없거나 주소가 다릅니다).")
        return 0
    if args.cmd == "import-history":
        from . import history
        added = history.import_csv(cfg.history_file, args.csv)
        print(f"{added}개 글을 발행 이력에 추가했습니다: {cfg.history_file}")
        return 0
    return 1


def _capture_style(cfg: Config, url: str, push: bool) -> int:
    """기존 글의 디자인 구조를 diagnostics/style 에 저장하고, GitHub에 올려 Claude가 볼 수 있게 한다."""
    from .config import ROOT
    from .publisher import capture_style
    out = ROOT / "diagnostics" / "style"
    files = capture_style(cfg, url, out)
    for f in files:
        print(f"  저장: {f.relative_to(ROOT)} ({f.stat().st_size:,} bytes)")
    if not push:
        return 0
    return _push_diagnostics(f"Capture blog design sample from {url}")


def _preview_editor(cfg: Config, post_dir: Path | None, push: bool) -> int:
    """저장된 글(post.json)을 새 디자인으로 에디터에 넣어 보고(발행 안 함) 결과를 올린다."""
    from . import content
    from .config import ROOT
    from .pipeline import render_images
    from .publisher import publish
    if post_dir is None:
        candidates = sorted((p for p in cfg.output_dir.glob("*/post.json") if "rejected" not in p.parent.name),
                            key=lambda p: p.stat().st_mtime)
        if not candidates:
            print("post.json이 있는 글이 없습니다. 먼저 run --dry-run 으로 글을 만드세요.")
            return 1
        post_dir = candidates[-1].parent
    post = content.normalize(json.loads((post_dir / "post.json").read_text(encoding="utf-8")))
    imgs = render_images(cfg, post, post_dir)
    diag = ROOT / "diagnostics" / "preview"
    print(f"미리보기: {post['title']} ({post_dir})")
    publish(cfg, post, imgs, dry_run=True, diag_dir=diag)
    print(f"  에디터 화면: {diag / 'editor_full.png'}")
    return 0 if not push else _push_diagnostics("Editor preview with native style")


def _history_check(cfg: Config, days: int, fix: bool) -> int:
    """최근 며칠의 글 폴더와 발행 이력이 맞는지 본다(발행했는데 기록이 빠진 날 찾기)."""
    from datetime import date, timedelta
    from . import history
    from .pipeline import today_kst
    print(f"[{cfg.profile.label}] 블로그 {cfg.blog_id} · 이력 {cfg.history_file}")
    problems = fixable = 0
    end = date.fromisoformat(today_kst())
    for i in range(days):
        day = (end - timedelta(days=i)).isoformat()
        post_path = cfg.output_dir / day / "post.json"
        post = json.loads(post_path.read_text(encoding="utf-8")) if post_path.exists() else {}
        exact = history.published_on(cfg.history_file, day)
        found = exact or history.find_published(cfg.history_file, day, post.get("title", ""))
        social_state = cfg.output_dir / day / "social_state.json"
        sns = ", ".join(json.loads(social_state.read_text(encoding="utf-8"))) if social_state.exists() else "-"
        if exact:
            status = f"✅ 기록됨 {exact['url']}"
        elif found:
            problems += 1
            fixable += 1
            status = f"⚠️ 날짜 기록 없음(제목으로 찾음) {found['url']}"
            if fix:
                history.upsert(cfg.history_file, history.autopost_entry(day, post, found["url"]))
                status += " → 바로잡음"
        elif post:
            problems += 1
            status = "❌ 글은 만들었는데 발행 기록 없음 → 발행됐다면 `record 주소 --date " + day + "`"
        else:
            status = "· 글 없음"
        title = (post.get("title") or (exact or {}).get("title") or "")[:40]
        print(f"  {day}  {status}  | 소셜: {sns}  | {title}")
    if fixable and not fix:
        print("  → `history-check --fix`로 제목으로 찾은 항목을 바로잡을 수 있습니다.")
    return 0 if not problems or fix else 1


def _social(cfg: Config, args) -> int:
    from . import history, social
    from .pipeline import setup_logging, today_kst
    if args.cmd == "social-check":
        return social.check(cfg)
    date = args.date or today_kst()
    setup_logging(cfg, f"{cfg.profile.name}-social-{date}")
    if args.cmd == "social-publish":
        try:
            return social.publish(cfg, date, dry_run=args.dry_run)
        except Exception as e:  # noqa: BLE001 - 예약 작업이므로 실패를 알림으로 남긴다
            logging.getLogger(__name__).exception("소셜 발행 실패")
            from . import notify
            notify.send(cfg, f"[{cfg.profile.label} 소셜 발행 실패] {date}\n{e}")
            return 1
    _, blog_url = social.blog_post(cfg, date)
    if not blog_url:
        print(f"{date} {cfg.profile.label} 글을 찾지 못했습니다. `history-check --profile {cfg.profile.name}`로 확인하세요.")
        return 1
    result = social.draft(cfg, cfg.output_dir / date, blog_url)
    print(social.preview_md(result))
    print(f"저장: {cfg.output_dir / date / 'social.json'}")
    return 0


def _push_diagnostics(message: str) -> int:
    """diagnostics 폴더를 GitHub에 올려 Claude가 볼 수 있게 한다."""
    import subprocess

    from .config import ROOT
    # 집 PC의 로컬 브랜치 이름이 추적하는 원격 브랜치와 달라도 그 원격 브랜치로 올린다.
    git = ["git", "-c", "user.name=naver-autopost", "-c", "user.email=naver-autopost@localhost",
           "-c", "push.default=upstream"]
    steps = [git + ["pull", "--no-rebase", "--no-edit"], git + ["add", "diagnostics"],
             git + ["commit", "-m", message], git + ["push"]]
    for cmd in steps:
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode != 0 and "nothing to commit" not in (r.stdout + r.stderr):
            print(f"  ❌ git {cmd[5]} 실패:\n{(r.stdout + r.stderr).strip()[-600:]}")
            return 1
    print("✅ 결과를 GitHub에 올렸습니다. Claude에게 '올렸어'라고 알려주세요.")
    return 0


def _check_ai(cfg: Config) -> int:
    import logging

    from . import openai_client
    from .pipeline import image_generator
    logging.basicConfig(level=logging.INFO, format="  %(message)s")
    ok = True

    print(f"1) 그림 생성 확인 ({cfg.image_backend}) ... (1~3분)")
    out = cfg.output_dir.parent / "check" / f"{cfg.image_backend}_test.png"
    try:
        image_generator(cfg).generate_image(
            cfg, "a cute flat vector illustration of a child stacking colorful wooden blocks in a Korean living room, "
                 "warm pastel light, wide 16:9", out)
        print(f"   ✅ 성공: {out}  (그림을 열어 확인해 보세요)")
    except Exception as e:
        ok = False
        print(f"   ❌ 실패: {e}")

    print("2) Codex(ChatGPT 구독) 웹 검색 확인 ... (1~3분)")
    try:
        r = openai_client.codex_selftest(cfg)
        if r.get("ok"):
            print(f"   ✅ 성공: {r.get('date', '')} {r.get('title', '')}\n      {r.get('url', '')}")
        else:
            ok = False
            print(f"   ❌ Codex는 실행되지만 웹 검색이 꺼져 있습니다: {r.get('reason', '')}")
    except Exception as e:
        ok = False
        print(f"   ❌ 실패: {e}")
    print("모두 정상입니다." if ok else "실패한 항목의 메시지를 Claude에게 알려주세요.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
