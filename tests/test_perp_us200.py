import json

import pytest

from perp_bot import us200


def series(n, up=True):
    # 300일 오르다가(위) 마지막에 꺾이는 등 상태를 만들기 쉬운 가짜 종가
    return [(f"2025-{1 + i // 28:02d}-{1 + i % 28:02d}" if i < 336 else f"2026-01-{i - 335:02d}", 100 + i * (1 if up else -1)) for i in range(n)]


def test_compute_states_and_curve():
    d = us200.compute(series(300))
    assert d["state"] == "hold" and d["gap"] > 0 and d["flips_1y"] == 0
    assert d["since"] == series(300)[199][0]
    assert len(d["curve"]) == 300 - 200
    px = series(300) + [("2026-02-01", 50.0)]
    d2 = us200.compute(px)
    assert d2["state"] == "cash" and d2["since"] == "2026-02-01" and d2["flips"][-1] == {"date": "2026-02-01", "to": "cash"}


def test_too_short():
    with pytest.raises(ValueError):
        us200.compute(series(150))


def test_summary_caches_and_notifies_once(tmp_path, monkeypatch):
    monkeypatch.setattr(us200, "PATH", tmp_path / "us200.json")
    said, calls = [], []
    up = series(300)

    def fetch():
        calls.append(1); return list(up)
    d = us200.summary(notify=said.append, now=1000.0, fetch=fetch)
    assert d["state"] == "hold" and said == []            # 처음엔 알리지 않음
    us200.summary(notify=said.append, now=2000.0, fetch=fetch)
    assert len(calls) == 1                                  # 6시간 안에는 다시 받지 않음
    up.append(("2026-02-01", 50.0))
    d = us200.summary(notify=said.append, now=1000.0 + us200.EVERY + 1, fetch=fetch)
    assert d["state"] == "cash" and len(said) == 1 and "아래로" in said[0]


def test_summary_keeps_old_on_error(tmp_path, monkeypatch):
    monkeypatch.setattr(us200, "PATH", tmp_path / "us200.json")
    us200.summary(now=0.0 + us200.RETRY, fetch=lambda: series(300))

    def boom():
        raise OSError("net")
    d = us200.summary(now=us200.EVERY * 2, fetch=boom)
    assert d["state"] == "hold"
    assert "net" in json.loads((tmp_path / "us200.json").read_text())["error"]
