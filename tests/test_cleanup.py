import os
import time

from quest_board import cleanup

DAY = 86400


def _file(path, age_days, now, data=b"x" * 100):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, (now - age_days * DAY, now - age_days * DAY))
    return path


def test_clean_removes_only_old_heavy_files(tmp_path):
    now = time.time()
    out, logs, codex, temp = (tmp_path / n for n in ("output", "logs", "codex", "temp"))
    old_img = _file(out / "edu" / "2026-10-01" / "thumb.png", 30, now)
    old_post = _file(out / "edu" / "2026-10-01" / "post.json", 30, now)        # 글 내용은 남긴다
    new_img = _file(out / "edu" / "2026-11-29" / "thumb.png", 1, now)
    lab_img = _file(out / "lab" / "invest" / "2026-10-01" / "shot.png", 30, now)  # 실험실은 건드리지 않음
    os.utime(out / "edu" / "2026-10-01", (now - 30 * DAY, now - 30 * DAY))
    shot = _file(logs / "20261001-attach-failed.png", 30, now)
    lock = _file(logs / ".run-invest.lock", 30, now)                            # 잠금 파일은 두기
    recent_log = _file(logs / "edu-2026-11-20.log", 10, now)
    gen_old = _file(codex / "generated_images" / "s1" / "a.png", 5, now)
    os.utime(codex / "generated_images" / "s1", (now - 5 * DAY, now - 5 * DAY))
    gen_new = _file(codex / "generated_images" / "s2" / "b.png", 0, now)
    pw = _file(temp / "playwright_chromiumdev_profile-x" / "f", 5, now)
    os.utime(temp / "playwright_chromiumdev_profile-x", (now - 5 * DAY, now - 5 * DAY))

    freed = cleanup.clean(out, logs, codex_home=codex, temp=temp, now=now)
    assert not old_img.exists() and old_post.exists() and new_img.exists() and lab_img.exists()
    assert not shot.exists() and lock.exists() and recent_log.exists()
    assert not gen_old.exists() and gen_new.exists() and not pw.exists()
    assert freed["output"] == 100 and freed["logs"] == 100 and freed["codex"] == 100 and freed["temp"] == 100


def test_daily_runs_once_and_warns_on_low_space(tmp_path, monkeypatch):
    alerts = []
    monkeypatch.setattr(cleanup, "free_gb", lambda p: 3.2)
    kw = dict(codex_home=tmp_path / "c", temp=tmp_path / "t")
    msg = cleanup.daily(tmp_path / "data", tmp_path / "out", tmp_path / "logs", today="2026-11-30", alert=alerts.append, **kw)
    assert "남은 공간 3.2GB" in msg and len(alerts) == 1 and "3.2GB" in alerts[0]
    assert cleanup.daily(tmp_path / "data", tmp_path / "out", tmp_path / "logs", today="2026-11-30",
                         alert=alerts.append, **kw) is None and len(alerts) == 1
    monkeypatch.setattr(cleanup, "free_gb", lambda p: 16.0)
    cleanup.daily(tmp_path / "data", tmp_path / "out", tmp_path / "logs", today="2026-12-01", alert=alerts.append, **kw)
    assert len(alerts) == 1


def test_low_space_alert_names_the_biggest_folders(tmp_path, monkeypatch):
    alerts = []
    monkeypatch.setattr(cleanup, "free_gb", lambda p: 0.2)
    home, root = tmp_path / "home", tmp_path / "repo"
    big = home / ".codex" / "sessions" / "s.jsonl"
    big.parent.mkdir(parents=True)
    big.write_bytes(b"x" * 300_000)
    (root / "output").mkdir(parents=True)
    (root / "logs").mkdir()
    (root / "logs" / "a.log").write_bytes(b"x" * 1000)
    cleanup.daily(tmp_path / "data", root / "output", root / "logs", today="2026-12-08", alert=alerts.append,
                  codex_home=tmp_path / "c", temp=tmp_path / "t", where={"home": home, "temp": tmp_path / "t"})
    assert len(alerts) == 1 and "0.2GB" in alerts[0]
    top = cleanup.biggest(cleanup.suspects(root, home=home, temp=tmp_path / "t"))
    assert top[0][0].endswith(".codex")
