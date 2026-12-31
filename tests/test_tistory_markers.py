from tistory_autopost.pipeline import drop_orphan_markers


def test_missing_illustrations_drop_their_body_markers():
    post = {"body_html": "<p>a</p><p>[[IMAGE:illust_a]]</p>\n<p>b</p>[[IMAGE:illust_b]]<p>[[IMAGE:infographic]]</p>",
            "illustrations": [{"name": "infographic"}]}
    assert drop_orphan_markers(post) == ["illust_a", "illust_b"]
    assert "illust_a" not in post["body_html"] and "illust_b" not in post["body_html"]
    assert "[[IMAGE:infographic]]" in post["body_html"] and "<p>b</p>" in post["body_html"]


def test_captcha_quiz_request_is_recognised():
    from tistory_autopost.publisher import _captcha_seen
    assert _captcha_seen({"requests": [{"url": "https://dkaptcha.kakao.com/dkaptcha/quiz", "status": 200}]})
    assert not _captcha_seen({"requests": [{"url": "https://x.tistory.com/manage/autosave", "status": 200}]})
