import json
from dataclasses import replace

import pytest
from PIL import Image

from naver_autopost import manual, persona, pipeline, publisher
from quest_board import requests as rq

SLUG = "promotion-calculator"


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(persona, "path", lambda: tmp_path / "none.md")
    monkeypatch.setattr(manual.notify, "send", lambda *a: None)
    c = manual.load_config()
    return replace(c, output_dir=tmp_path / "out", data_dir=tmp_path, log_dir=tmp_path, infographic=True,
                   history_file=tmp_path / "h.json")


def fake_image(cfg, _prompt, out):
    Image.new("RGB", (1536, 864), "#8ab").save(out)


def draft(cfg, monkeypatch):
    monkeypatch.setattr(pipeline.codex_image, "generate_image", fake_image)
    monkeypatch.setattr(pipeline.infographic, "generate", fake_image)
    sent = {}
    page = manual.draft(replace(cfg, image_backend="codex"), SLUG,
                        upload=lambda data, name, mime, state: sent.setdefault(name, data))
    return page.read_text(encoding="utf-8"), sent


def test_draft_makes_every_image_and_never_publishes(cfg, monkeypatch):
    monkeypatch.setattr(publisher, "publish", lambda *a, **k: pytest.fail("발행하면 안 됨"))
    page, sent = draft(cfg, monkeypatch)
    assert page.count("<img") == 1 + 3 + 3 + 1          # 썸네일, 일러스트, 화면, 인포그래픽
    assert "[[IMAGE" not in page and "인포그래픽 완성" in page
    assert f"manual_{SLUG}.html" in sent and len(sent) == 9


def test_failed_images_are_reported(cfg, monkeypatch):
    def boom(*a):
        raise RuntimeError("x")
    monkeypatch.setattr(manual.pipeline.codex_image, "generate_image", boom)
    monkeypatch.setattr(pipeline.infographic, "generate", boom)
    page = manual.draft(replace(cfg, image_backend="codex"), SLUG, upload=lambda *a: None).read_text(encoding="utf-8")
    assert "만들지 못한 그림: illust_a, illust_b, illust_c, infographic" in page


def test_publish_needs_preview_and_runs_once(cfg, monkeypatch):
    calls = []
    monkeypatch.setattr(publisher, "check_session", lambda c: True)
    monkeypatch.setattr(publisher, "publish", lambda c, post, imgs: calls.append(post) or "https://blog.naver.com/x/1")
    with pytest.raises(RuntimeError):
        manual.publish(cfg, SLUG)
    draft(cfg, monkeypatch)
    manual.publish(cfg, SLUG)
    with pytest.raises(RuntimeError):
        manual.publish(cfg, SLUG)
    assert len(calls) == 1 and calls[0]["blog_category"] == "교직 꿀팁"
    assert json.loads(cfg.history_file.read_text(encoding="utf-8"))[0]["source"] == "manual"


@pytest.mark.parametrize("old,new,kept", [("안녕하세요, 꾸쓰입니다.", "안녕하세요, 꾸쓰예요.", True),
                                          ("약 6년 2개월", "약 7년 2개월", False)])
def test_polish_is_dropped_when_facts_change(cfg, tmp_path, monkeypatch, old, new, kept):
    p = tmp_path / "persona.md"
    p.write_text("[E01] x", encoding="utf-8")
    monkeypatch.setattr(persona, "path", lambda: p)
    path = tmp_path / "post.json"
    path.write_text((manual.SOURCE / SLUG / "post.json").read_text(encoding="utf-8"), encoding="utf-8")

    def claude(*a, **k):
        text = path.read_text(encoding="utf-8")
        assert old in text
        path.write_text(text.replace(old, new), encoding="utf-8")
    monkeypatch.setattr(manual.generate, "_run_claude", claude)
    manual.polish(cfg, tmp_path)
    assert (new in path.read_text(encoding="utf-8")) is kept


def test_remote_requests_allow_only_plain_names():
    assert rq.command({"action": "manual_draft", "slug": SLUG})[-2:] == ["manual-draft", SLUG]
    for bad in ("../x", "a b", "--publish", "", None):
        assert rq.command({"action": "manual_publish", "slug": bad}) is None
