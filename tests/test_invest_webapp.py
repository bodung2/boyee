"""투자 대시보드 웹앱(webapp/invest/): 화면이 부르는 함수가 Code.gs에 있고, 파일 이름이 PC 쪽과 맞는지."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GS = (ROOT / "webapp" / "invest" / "Code.gs").read_text(encoding="utf-8")
HTML = (ROOT / "webapp" / "invest" / "index.html").read_text(encoding="utf-8")


def test_screen_calls_exist_on_server():
    called = set(re.findall(r'api\("(\w+)"', HTML))
    assert called == {"getLab", "getBot", "botCommand"}
    for name in called:
        assert re.search(rf"^function {name}\(", GS, re.M), name
    assert "createHtmlOutputFromFile('index')" in GS


def test_file_names_match_pc_side():
    from market_dashboard import lab_html, nav
    from perp_bot import control
    assert f"const LAB_FILE = '{lab_html.DRIVE_FILE}';" in GS
    assert f"const BOT_CMD_FILE = '{control.CMD_FILE}';" in GS
    assert f"const BOT_STATUS_FILE = '{control.STATUS_FILE}';" in GS
    assert f"const BOT_RISKS = [{', '.join(f'{r:g}' for r in control.RISKS)}];" in GS
    assert f'src="{nav.PUBLIC_URL}"' in HTML and f'const PUBLIC_URL = "{nav.PUBLIC_URL}"' in HTML


def test_only_three_tabs_and_no_life_dashboard():
    assert re.findall(r'data-tab="(\w+)"', HTML) == ["market", "lab", "bot"]
    for old in ("quest", "assets", "growth", "timer", "camp"):
        assert f'data-tab="{old}"' not in HTML


def test_public_lab_link_opens_whole_window(monkeypatch):
    from market_dashboard import nav
    monkeypatch.delenv("MARKET_LAB_TAB", raising=False)
    monkeypatch.setenv("MARKET_LAB_URL", "https://script.google.com/macros/s/abc/exec")
    bar = nav.bar("index.html")
    assert 'href="https://script.google.com/macros/s/abc/exec?page=lab" target="_top"' in bar
    assert 'href="sectors.html">' in bar      # 사이트 안 탭은 그대로


@pytest.mark.skipif(not shutil.which("node"), reason="node 없음")
def test_server_code_parses():
    r = subprocess.run(["node", "-e", "new Function(require('fs').readFileSync(0,'utf8'))"], input=GS,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_strategy_keys_pass_webapp_check():
    from perp_bot import multi
    pat = re.search(r"const STRAT_RE = /(.+?)/;", GS).group(1)
    assert all(re.fullmatch(pat, k) for k in multi.STRATS)
    assert "strategies: 1" in GS and 'data-bot="strategies"' in HTML
