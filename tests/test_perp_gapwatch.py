import csv
import gzip

from perp_bot import gapwatch as G


def _write(tmp_path, rows, name="20261223_000000"):
    with gzip.open(tmp_path / f"{name}.csv.gz", "wt", newline="") as f:
        w = csv.writer(f)
        w.writerow(G.FIELDS)
        w.writerows(rows)


def test_gap_event_counts_real_fill_not_paper_profit(tmp_path, monkeypatch):
    """표시가격이 매도가보다 0.3% 높을 때 롱 → 다음 기록 매도가에 사고, 매수가에 판 값에서 수수료를 뺀다."""
    monkeypatch.setattr(G, "DIR", tmp_path)
    rows = []
    for i in range(130):
        mark = 100.3 if i == 5 else 100.0
        rows.append((i * 3.0, "AAA", mark, 100.0, 100.0, 99.99, 100.01))
    _write(tmp_path, rows)
    ev = G.events(G.load(), 0.002)
    assert len(ev) == 1
    coin, side, paper, res = ev[0]
    assert coin == "AAA" and side == 1 and paper > 0.002
    # 가격이 그대로면 실제로는 호가 차이 + 수수료만큼 손해
    assert abs(res[10] - ((99.99 / 100.01 - 1) - 2 * G.TAKER)) < 1e-12
    assert "판단하기 일러요" in G.report()


def test_same_gap_counted_once_and_gaps_in_records_skip(tmp_path, monkeypatch):
    monkeypatch.setattr(G, "DIR", tmp_path)
    rows = [(i * 3.0, "BBB", 100.0, 100.0, 100.0, 100.2 if 5 <= i < 9 else 100.0, 100.3) for i in range(130)]
    rows[20] = (20 * 3.0 + 500, *rows[20][1:])   # 중간에 기록이 끊김(정렬 순서는 유지)
    rows = sorted(rows)
    _write(tmp_path, rows)
    ev = G.events(G.load(), 0.001)
    assert len(ev) == 1 and ev[0][1] == -1          # 매수가가 표시가격보다 높음 → 숏 한 번만


def test_collect_stops_after_days_and_reports_once(tmp_path, monkeypatch):
    monkeypatch.setattr(G, "DIR", tmp_path)
    _write(tmp_path, [(0.0, "AAA", 100, 100, 100, 99.9, 100.1)], name="20200101_000000")   # 7일 넘게 지난 기록
    sent = []
    assert G.collect(0.01, notify=sent.append) == 0
    assert len(sent) == 1 and (tmp_path / "done.json").exists()
    assert G.collect(0.01, notify=sent.append) == 0
    assert len(sent) == 1


def test_update_reads_each_file_once_and_writes_summary(tmp_path, monkeypatch):
    """누적 집계는 새 파일만 더한다(7일치를 매번 다시 읽지 않게). 웹앱용 요약엔 숫자만 담긴다."""
    monkeypatch.setattr(G, "DIR", tmp_path)
    rows = [(i * 3.0, "AAA", 100.3 if i == 5 else 100.0, 100.0, 100.0, 99.99, 100.01) for i in range(130)]
    _write(tmp_path, rows)
    st = G.update()
    n = st["mark"]["th"]["0.002"]["n"]
    assert n == 1 and st["rows"] == 130
    st = G.update()
    assert st["mark"]["th"]["0.002"]["n"] == n and st["rows"] == 130
    s = G.read_summary()
    assert s["tone"] == "wait" and s["best"]["avg"] < 0 and [r["th"] for r in s["table"]] == list(G.THRESH)


def test_oracle_lead_counts_when_hyperliquid_lags(tmp_path, monkeypatch):
    """기준가(여러 거래소)가 매도가보다 0.3% 높으면 롱. 하이퍼리퀴드가 따라 오르면 실제 수익이 플러스."""
    monkeypatch.setattr(G, "DIR", tmp_path)
    rows = []
    for i in range(130):
        px = 100.0 if i < 7 else 100.5                    # 2기록 뒤부터 따라 오름
        oracle = 100.3 if i >= 5 else 100.0
        rows.append((i * 3.0, "AAA", px, px, oracle, px - 0.01, px + 0.01))
    _write(tmp_path, rows)
    by = G.load()
    assert G.events(by, 0.002) == []                        # 표시가격 틈은 없음
    ev = G.events(by, 0.002, ref="oracle")
    assert len(ev) == 1 and ev[0][1] == 1 and ev[0][3][10] > 0
    G.update()
    s = G.read_summary()
    assert s["oracle"]["best"]["avg"] > 0 and s["best"] is None


def test_old_stats_format_is_rebuilt(tmp_path, monkeypatch):
    monkeypatch.setattr(G, "DIR", tmp_path)
    _write(tmp_path, [(i * 3.0, "AAA", 100.0, 100.0, 100.0, 99.99, 100.01) for i in range(130)])
    (tmp_path / "stats.json").write_text('{"files": ["20261223_000000.csv.gz"], "rows": 130, "th": {}, "coin10": {}}')
    st = G.update()
    assert st["v"] == G.VERSION and st["rows"] == 130 and "oracle" in st
