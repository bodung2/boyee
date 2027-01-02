import pytest


@pytest.fixture(autouse=True)
def _alerts_outbox(tmp_path, monkeypatch):
    """알림 기록(data/alerts.jsonl)이 테스트 중에 진짜 data/ 폴더에 쌓이지 않게 한다."""
    monkeypatch.setenv("AUTOPOST_ALERTS_FILE", str(tmp_path / "alerts.jsonl"))


@pytest.fixture(autouse=True)
def _no_us200_network(tmp_path, monkeypatch):
    """봇 관리자 테스트가 미국 200일선 알림판 때문에 진짜 야후에 접속하거나 data/에 파일을 쓰지 않게 한다."""
    from perp_bot import us200
    monkeypatch.setattr(us200, "PATH", tmp_path / "us200.json")
    monkeypatch.setattr(us200, "_fetch", lambda: (_ for _ in ()).throw(OSError("테스트 중에는 받지 않음")))

@pytest.fixture(autouse=True)
def _photo_store_elsewhere(tmp_path_factory, monkeypatch):
    """테스트가 저장소에 사진창고 폴더를 만들거나 진짜 사진을 읽지 않게 한다."""
    monkeypatch.setenv("PHOTO_STORE", str(tmp_path_factory.mktemp("photo_store")))
