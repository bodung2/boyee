"""화면(자산군·미국 섹터·한국 종목·시황 기록)을 오가는 위쪽 탭. 각 화면 HTML의 __NAV__ 자리에 넣는다.

'전략 실험실' 탭:
- 집 PC 화면(MARKET_LAB_TAB=1): 같은 폴더의 lab.html로.
- 공개 사이트(GitHub Pages, MARKET_LAB_URL = 투자 대시보드 웹앱 주소, webapp/invest/): '전략 실험실 🔒' → 웹앱의 ?page=lab(실험실 탭).
  웹앱이 '나만'으로 배포돼 있어 주인 구글 계정으로만 열린다. 실험 결과 자체는 공개 사이트·저장소에 올리지 않는다.
- 둘 다 없으면 탭이 없다.
"""
from __future__ import annotations

import os

PAGES = [("index.html", "자산군"), ("sectors.html", "미국 섹터"), ("kr.html", "한국 종목"), ("history.html", "시황 기록")]

CSS = """<style>
.topnav{display:flex;gap:6px;flex-wrap:wrap;margin:0 0 14px;padding-bottom:10px;border-bottom:1px solid var(--grid)}
.topnav a{font-size:14px;text-decoration:none;color:var(--ink2);border:1px solid var(--ring);border-radius:999px;padding:5px 14px;background:#111}
.topnav a.on{color:var(--page);background:var(--yellow);border-color:var(--yellow);font-weight:700}
.brief{display:flex;flex-wrap:wrap;gap:6px 14px;align-items:center;font-size:13px;color:var(--ink2);margin:-4px 0 12px}
.brief b{color:var(--yellow);font-weight:700}
.brief a{color:var(--yellow);white-space:nowrap}
select.speed{font:inherit;font-size:14px;height:36px;border-radius:8px;border:1px solid var(--ring);background:#141414;color:var(--ink);padding:0 6px;cursor:pointer}
</style>"""

# 재생 속도 고르기(세 화면 공통). 고른 값은 브라우저에 기억해 다른 탭에서도 같은 속도로 재생한다.
SPEED_JS = """<script>
const SPEED_LIST=[0.2,0.5,1,2,4];
function bindSpeed(sel){
  sel.innerHTML=SPEED_LIST.map(v=>`<option value="${v}">${v}×</option>`).join("");
  let v=1; try{ v=+(localStorage.getItem("playSpeed")||1); }catch(e){}
  sel.value=String(SPEED_LIST.includes(v)?v:1);
  sel.addEventListener("change",()=>{ try{ localStorage.setItem("playSpeed",sel.value); }catch(e){} });
  return ()=>+sel.value;
}
</script>"""


# 오늘의 요약 줄: brief.json(매일 갱신)을 읽어 탭 아래에 한 줄로. 파일이 없으면(내 PC에서 연 화면 등) 아무것도 안 보인다.
BRIEF_JS = """<div class="brief" id="briefStrip" hidden></div>
<script>
(function(){
  const box=document.getElementById("briefStrip"); if(!box||!window.fetch) return;
  const esc=s=>String(s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
  fetch("brief.json",{cache:"no-cache"}).then(r=>r.ok?r.json():null).then(b=>{
    if(!b||!b.headline||!b.headline.length) return;
    let h=`<b>${esc(b.date)} 요약</b>`+b.headline.map(t=>`<span>${esc(t)}</span>`).join("");
    if(b.latest_post) h+=`<a href="${esc(b.latest_post.url)}" target="_blank" rel="noopener">최근 시황 글(${esc(b.latest_post.date.slice(5).replace("-","/"))}) →</a>`;
    if(!location.pathname.endsWith("history.html")) h+=`<a href="history.html">지난 시황 →</a>`;
    box.innerHTML=h; box.hidden=false;
  }).catch(()=>{});
})();
</script>"""


LAB = ("lab.html", "전략 실험실")


PUBLIC_URL = "https://bodung2.github.io/boyee/"


def lab_url() -> str:
    """공개 사이트에서 실험실 탭이 가리킬 웹앱 주소(없으면 빈 문자열)."""
    url = os.environ.get("MARKET_LAB_URL", "").strip()
    if not url.startswith("https://script.google.com/"):
        return ""
    return url if "page=" in url else url + ("&" if "?" in url else "?") + "page=lab"


def pages(active: str = "") -> list[tuple[str, str]]:
    if os.environ.get("MARKET_LAB_TAB", "").strip() == "1" or active == LAB[0]:
        return PAGES + [LAB]
    url = lab_url()
    return PAGES + [(url, LAB[1] + " 🔒")] if url else list(PAGES)


def bar(active: str, base: str = "") -> str:
    """base를 주면(웹앱 안에서 보는 실험실 화면) 다른 탭은 공개 사이트 주소로, 창 전체를 바꿔 연다."""
    on = ' class="on" aria-current="page"'

    def link(href: str, name: str) -> str:
        cur = on if href == active else ""
        if base:
            href = "#" if cur else (href if href.startswith("http") else base + href)
            return f'<a href="{href}" target="_top"{cur}>{name}</a>'
        if href.startswith("http"):   # 웹앱(실험실 🔒)은 창 전체로 연다(투자 대시보드 안에서 보면 틀 안에 못 뜨므로)
            return f'<a href="{href}" target="_top"{cur}>{name}</a>'
        return f'<a href="{href}"{cur}>{name}</a>'
    links = "".join(link(href, name) for href, name in pages(active))
    return f'{CSS}{SPEED_JS}<nav class="topnav" aria-label="대시보드 탭">{links}</nav>{BRIEF_JS}'
