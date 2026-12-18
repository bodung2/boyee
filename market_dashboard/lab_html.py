"""'전략 실험실' 화면: 코인 선물 매매법을 같은 비용·같은 규칙으로 검증한 결과(market_dashboard/lab_results.json).

결과 파일(data/lab/results.json, 집 PC에만)은 매주 예약 작업이 다시 계산한다(python -m perp_bot lab).
화면에는 과거 검증 결과만 있고, 지금 들고 있는 포지션이나 오늘의 매매 신호는 넣지 않는다.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import nav

RESULTS = Path(__file__).resolve().parents[1] / "data" / "lab" / "results.json"


DRIVE_FILE = "strategy_lab.html"   # webapp/Code.gs의 LAB_FILE과 같은 이름
DRIVE_STATE = RESULTS.parent / "drive.json"


def render(res: dict, base: str = "") -> str:
    """base = 웹앱(구글 로그인) 안에서 볼 화면이면 공개 사이트 주소. 다른 탭이 그 사이트로 가게 한다."""
    blob = json.dumps(res, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return TEMPLATE.replace("__NAV__", nav.bar("lab.html", base)).replace("__DATA__", blob)


def build(out_dir: Path, path: Path = RESULTS) -> Path | None:
    if not path.exists():
        return None
    res = json.loads(path.read_text(encoding="utf-8"))
    out = Path(out_dir) / "lab.html"
    out.write_text(render(res), encoding="utf-8")
    return out


def upload(path: Path = RESULTS, state: Path = DRIVE_STATE, **kw) -> str | None:
    """웹앱용 화면을 주인만 보는 드라이브 파일(strategy_lab.html)로 올린다. 공유 설정은 건드리지 않는다."""
    if not path.exists():
        return None
    from quest_board import drive
    res = json.loads(path.read_text(encoding="utf-8"))
    html = render(res, base=nav.PUBLIC_URL)
    return drive.put(html.encode("utf-8"), DRIVE_FILE, "text/html", state, **kw)


TEMPLATE = r"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>전략 실험실 · 코인 매매법 검증</title>
<style>
:root{
  color-scheme:dark;
  --page:#000000; --surface:#0b0b0b; --ink:#ffffff; --ink2:#e6e6e6; --muted:#a3a3a3;
  --grid:#262626; --axis:#5c5c5c; --ring:rgba(255,255,255,.14);
  --yellow:#ffd60a; --red:#ff5c5c; --blue:#4da3ff; --gray:#8a8a8a;
  --good:#0aac23; --warn:#fbb315; --crit:#dc3c3d;
}
*{box-sizing:border-box}
body{margin:0;background:var(--page);color:var(--ink);font:15px/1.6 system-ui,-apple-system,"Segoe UI","Apple SD Gothic Neo","Malgun Gothic",sans-serif}
main{max-width:1120px;margin:0 auto;padding:20px 16px 60px}
a{color:var(--yellow)}
h1{font-size:22px;margin:0 0 4px} h1 em{font-style:normal;color:var(--yellow)}
h2{font-size:17px;margin:0 0 8px}
h3{font-size:14px;margin:14px 0 6px;color:var(--ink2)}
.sub{color:var(--ink2);font-size:13px}
.muted{color:var(--muted)}
.card{background:var(--surface);border:1px solid var(--ring);border-radius:12px;padding:16px;margin-top:16px}
ul.plain{margin:6px 0;padding-left:18px} ul.plain li{margin:3px 0}
.lead li{font-size:15px}
.filters{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:14px 0 0}
.filters span.lbl{font-size:12px;color:var(--muted);margin-right:2px}
.filters button{font:inherit;font-size:13px;border:1px solid var(--ring);background:#111;color:var(--ink);border-radius:999px;padding:3px 11px;cursor:pointer}
.filters button.on{border-color:var(--yellow);color:var(--yellow)}
.badge{display:inline-flex;align-items:center;gap:4px;font-size:12px;border-radius:999px;padding:1px 9px;border:1px solid var(--ring);white-space:nowrap}
.badge.good{border-color:var(--good);color:#53c556} .badge.watch{border-color:var(--warn);color:var(--warn)} .badge.drop{border-color:#555;color:var(--muted)}
.fam{font-size:12px;color:var(--muted)}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px;margin:10px 0}
.tile{border:1px solid var(--ring);border-radius:10px;padding:8px 10px;background:#0f0f0f}
.tile .k{font-size:12px;color:var(--muted)} .tile .v{font-size:19px;font-weight:700}
.up{color:var(--red)} .dn{color:var(--blue)}
.tbl{border-collapse:collapse;width:100%;font-size:13px}
.tbl th,.tbl td{padding:5px 8px;border-bottom:1px solid var(--grid);text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}
.tbl th:first-child,.tbl td:first-child{text-align:left;white-space:normal}
.tbl th{color:var(--ink2);font-weight:600}
.tbl tr.pick td{color:var(--yellow)}
.scroll{overflow-x:auto}
details.st{border:1px solid var(--ring);border-radius:12px;background:var(--surface);margin-top:10px}
details.st>summary{list-style:none;cursor:pointer;padding:12px 14px;display:grid;grid-template-columns:1fr auto;gap:4px 12px;align-items:center}
details.st>summary::-webkit-details-marker{display:none}
details.st>summary .nm{font-weight:700;font-size:15px}
details.st>summary .nums{font-size:13px;color:var(--ink2);text-align:right;font-variant-numeric:tabular-nums}
details.st>summary .one{grid-column:1/-1;font-size:13px;color:var(--ink2)}
details.st[open]>summary{border-bottom:1px solid var(--grid)}
details.st .body{padding:4px 14px 14px}
.cols{display:grid;grid-template-columns:1fr 1fr;gap:14px}
@media (max-width:760px){.cols{grid-template-columns:1fr} details.st>summary{grid-template-columns:1fr} details.st>summary .nums{text-align:left}}
.chart{width:100%;position:relative}
.chart svg{width:100%;height:auto;display:block}
svg text{font-size:11px;fill:var(--muted)}
.legend{display:flex;flex-wrap:wrap;gap:12px;font-size:12px;color:var(--ink2);margin:4px 0}
.legend i{display:inline-block;width:14px;height:2px;vertical-align:middle;margin-right:5px}
.legend b.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:5px;vertical-align:middle}
#tip{position:fixed;pointer-events:none;background:#141414;color:var(--ink);border:1px solid var(--ring);border-radius:8px;padding:7px 9px;font-size:12px;display:none;max-width:280px;z-index:9;line-height:1.45}
#tip b{font-size:13px}
.checks{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0}
.checks span{font-size:12px;border:1px solid var(--ring);border-radius:6px;padding:1px 7px}
.checks span.ok{color:#53c556;border-color:#1f5f2a} .checks span.no{color:var(--muted)}
.log li{font-size:13px} .log .d{color:var(--muted);font-variant-numeric:tabular-nums;margin-right:6px}
.how summary{cursor:pointer;color:var(--yellow);font-size:14px}
.ovrow{cursor:pointer}
.ovrow:hover rect.hit, .ovrow:focus rect.hit{fill:rgba(255,255,255,.05)}
</style>
</head>
<body>
<main>
__NAV__
<h1>전략 실험실 <em>코인 선물 매매법 검증</em></h1>
<p class="sub" id="meta"></p>
<p class="sub">과거 데이터로 규칙을 시험한 결과입니다. 지금 사거나 팔라는 신호가 아니며, 과거 성적이 앞으로를 보장하지 않습니다.</p>

<section class="card" id="headline"><h2>이번 판 결론</h2><ul class="plain lead" id="hl"></ul>
<div id="memobox" hidden><h3 id="memoh"></h3><ul class="plain" id="memo"></ul></div></section>

<section class="card how">
<details><summary>숫자 읽는 법 (처음이면 펼쳐 보세요)</summary>
<ul class="plain">
<li><b>샤프(위험 대비 수익)</b>: 1년 수익 ÷ 1년 흔들림. 0이면 번 것이 없고, 1이면 흔들림만큼 벌었다는 뜻. 비트코인을 그냥 들고 있었을 때와 비교해 보세요.</li>
<li><b>고르는 기간(~2023)과 평가 기간(2024~)</b>: 변형(숫자) 여러 개 중 고르는 기간에 가장 좋았던 것을 대표로 뽑고, 그 대표가 그 뒤(평가 기간)에도 통했는지 봅니다. <b>평가 기간 성적이 진짜 성적</b>입니다.</li>
<li><b>같은 위험으로 맞춘 수익</b>: 매매법마다 흔들림이 달라서, 연 변동성 30%가 되도록 배율을 맞춰(최대 10배) 비교합니다. 배율은 그날까지의 정보로만 정합니다.</li>
<li><b>비용</b>: 하이퍼리퀴드 시장가 수수료 0.045% + 미끄러짐(코인별 0.01~0.05%) + 실제 펀딩비. '지정가(낙관)'는 수수료 0.015%로 모두 체결된다고 친 경우입니다.</li>
<li><b>운의 선</b>: 실력이 0인 매매법도 운으로 이 정도 샤프는 나올 수 있다는 선. 하나만 시험했다면 <span id="luck1"></span>, 이 실험실의 매매법 수만큼 시험해 가장 좋은 것을 고르면 <span id="luck2"></span>까지 운으로 나옵니다.</li>
<li><b>판정</b>: <span class="badge good">● 유망</span> 평가 기간 t값 ≥ 2, 고르는 기간도 플러스, 비용 두 배에도 플러스, 한 코인 덕이 아님 · <span class="badge watch">◐ 관찰</span> 평가 기간 샤프 > 0.3이지만 조건 일부 미달 · <span class="badge drop">○ 버림</span> 그 밖. 매주 같은 규칙으로 다시 매기고, 등록 뒤 90일 성적이 나쁘면 한 단계 내립니다.</li>
<li><b>데이터</b>: 바이낸스 USDT 무기한 선물 기록(2020~, 하이퍼리퀴드와 같은 코인의 시세). 일봉·4시간·1시간 매매는 2021년 초 대형 코인 40개(나중에 망한 LUNA·FTM 등 포함), 5분·15분 매매는 BTC·ETH·SOL·XRP·DOGE.</li>
</ul></details>
</section>

<section class="card">
<h2>한눈에 보기: 매매법별 위험 대비 수익(샤프)</h2>
<p class="sub">빈 점 = 고르는 기간(~2023), 채운 점 = 평가 기간(2024~). 줄을 누르면 그 매매법 설명으로 갑니다. 눈금 밖(−3 아래·3 위)은 끝에 숫자로 적었습니다.</p>
<div class="filters" id="famf"></div>
<div class="filters" id="stf"></div>
<div class="legend"><span><b class="dot" style="border:2px solid var(--gray);background:transparent"></b>고르는 기간 샤프</span><span><b class="dot" style="background:var(--yellow)"></b>평가 기간 샤프</span><span><i style="background:#555"></i>BTC 그냥 들고 있기(평가 기간)</span></div>
<div class="chart" id="ov"></div>
</section>

<section class="card" id="combo" hidden><h2>섞어 보기: 고르는 기간에 좋았던 매매법을 같은 위험으로 나눠 담으면</h2>
<p class="sub" id="combosub"></p><div class="tiles" id="combotiles"></div><div class="chart" id="combochart"></div></section>

<section id="cards"></section>

<section class="card"><h2>업데이트 기록</h2><p class="sub">매주 같은 규칙으로 다시 계산해 판정이 바뀌거나 새 매매법이 들어오면 여기에 남습니다.</p><ul class="plain log" id="log"></ul></section>
<section class="card"><h2>다음 실험</h2><ul class="plain" id="next"></ul></section>
<p class="sub muted" id="foot"></p>
</main>
<div id="tip" role="tooltip"></div>
<script id="labdata" type="application/json">__DATA__</script>
<script>
(function(){
const R=JSON.parse(document.getElementById("labdata").textContent);
const $=s=>document.querySelector(s);
const el=(t,a={},...ch)=>{const e=document.createElement(t);for(const k in a){if(k==="class")e.className=a[k];else if(k==="text")e.textContent=a[k];else e.setAttribute(k,a[k]);}ch.forEach(c=>c!=null&&e.append(c));return e;};
const NS="http://www.w3.org/2000/svg";
const sv=(t,a={})=>{const e=document.createElementNS(NS,t);for(const k in a)e.setAttribute(k,a[k]);return e;};
const fx=(v,d=2)=>v==null?"–":(+v).toFixed(d);
const pc=(v,d=1)=>v==null?"–":((v>0?"+":"")+(v*100).toFixed(d)+"%");
const cls=v=>v==null?"":(v>0?"up":(v<0?"dn":""));
const tip=$("#tip");
function showTip(ev,nodes){tip.replaceChildren(...nodes);tip.style.display="block";const x=Math.min(ev.clientX+14,innerWidth-tip.offsetWidth-8),y=Math.min(ev.clientY+14,innerHeight-tip.offsetHeight-8);tip.style.left=x+"px";tip.style.top=y+"px";}
function hideTip(){tip.style.display="none";}
const line=(b,s)=>{const d=el("div");d.append(el("b",{text:b})," ",el("span",{class:"muted",text:s}));return d;};

const STATUS={good:["● 유망","good"],watch:["◐ 관찰","watch"],drop:["○ 버림","drop"]};
const badge=s=>el("span",{class:"badge "+STATUS[s][1],text:STATUS[s][0]});
const FAM={};R.families.forEach(f=>FAM[f.key]=f);
const TF={"1d":"일봉","4h":"4시간 봉","1h":"1시간 봉","15m":"15분 봉","5m":"5분 봉"};
const UNI={broad:"코인 40개",majors:"큰 코인 5개",carry:"현물 있는 코인 10개",bot:"BTC·ETH·SOL",btc:"BTC"};
const S=R.strategies.filter(s=>s.ok);
const btc=(R.benchmarks.bm_btc||{});

// 머리말
const cnt={good:0,watch:0,drop:0};S.forEach(s=>cnt[s.status]++);
$("#meta").textContent=`마지막 계산 ${R.updated} · 매매법 ${S.length}개(시험한 변형 ${R.n_variants}개) · 유망 ${cnt.good} · 관찰 ${cnt.watch} · 버림 ${cnt.drop} · 매주 자동 갱신`;
$("#luck1").textContent="샤프 "+fx(R.luck.single);$("#luck2").textContent="샤프 "+fx(R.luck.best_of);
(R.headline||[]).forEach(t=>$("#hl").append(el("li",{text:t})));
if(!(R.headline||[]).length)$("#headline").hidden=true;
(R.next||[]).forEach(t=>$("#next").append(el("li",{text:t})));
if(R.memo&&R.memo.lines&&R.memo.lines.length){$("#memobox").hidden=false;$("#memoh").textContent=`연구 메모 (${R.memo.date}, 사람이 읽고 쓴 해석)`;R.memo.lines.forEach(t=>$("#memo").append(el("li",{text:t})));}
if(R.combo){const c=R.combo;$("#combo").hidden=false;
  $("#combosub").textContent=`함께 담은 것: ${c.members.map(m=>m.name).join(" · ")}. 고르는 기준은 2023년까지의 성적(샤프 0.5 초과)뿐이고, 각각 연 변동성 30%로 맞춘 뒤(흔들림이 거의 없는 차익거래는 원래 크기 그대로) 똑같이 나눴고, 자료가 늦게 시작하는 것은 시작한 날부터 넣었습니다. 평가 기간 서로의 상관 평균 ${fx(c.avg_corr)}.`;
  $("#combotiles").append(tile("평가 기간 샤프",fx(c.oos.sharpe),cls(c.oos.sharpe)),tile("평가 기간 수익",pc(c.oos.total,0),cls(c.oos.total)),tile("1년 평균",pc(c.oos.cagr,0),cls(c.oos.cagr)),tile("최대 낙폭",pc(c.oos.mdd,0),"dn"),tile("고르는 기간 샤프",fx(c.is.sharpe),cls(c.is.sharpe)));
  curve($("#combochart"),{name:"섞어 담기",curve:c.curve});}
const lg=(R.log||[]).slice().reverse().slice(0,40);
lg.forEach(x=>{const li=el("li");li.append(el("span",{class:"d",text:x.date}),x.text);$("#log").append(li);});
if(!lg.length)$("#log").append(el("li",{class:"muted",text:"아직 기록이 없습니다."}));
$("#foot").textContent=`계산 시간 ${R.seconds}초 · 평가 기간 ${fx(R.luck.oos_years,1)}년 · 결과 파일 market_dashboard/lab_results.json`;

// 필터
let famSel="all",stSel="all";
function mkFilters(){
  const ff=$("#famf");ff.replaceChildren(el("span",{class:"lbl",text:"종류"}));
  [["all","전체"]].concat(R.families.map(f=>[f.key,f.name])).forEach(([k,n])=>{const b=el("button",{text:n,class:famSel===k?"on":""});b.onclick=()=>{famSel=k;draw();};ff.append(b);});
  const sf=$("#stf");sf.replaceChildren(el("span",{class:"lbl",text:"판정"}));
  [["all","전체"],["good","● 유망"],["watch","◐ 관찰"],["drop","○ 버림"]].forEach(([k,n])=>{const b=el("button",{text:n,class:stSel===k?"on":""});b.onclick=()=>{stSel=k;draw();};sf.append(b);});
}
const vis=s=>(famSel==="all"||s.family===famSel)&&(stSel==="all"||s.status===stSel);

// 한눈에 보기(점 그림)
function overview(){
  const rows=[];R.families.forEach(f=>{const xs=S.filter(s=>s.family===f.key&&vis(s)).sort((a,b)=>(b.oos.sharpe||0)-(a.oos.sharpe||0));if(xs.length){rows.push({head:f.name});xs.forEach(s=>rows.push({s}));}});
  const box=$("#ov");box.replaceChildren();
  if(!rows.length){box.append(el("p",{class:"muted",text:"조건에 맞는 매매법이 없습니다."}));return;}
  const W=760,L=250,Rm=20,rh=24,hh=26,top=26;
  let H=top;rows.forEach(r=>H+=r.head?hh:rh);H+=10;
  const vals=S.flatMap(s=>[s.is.sharpe,s.oos.sharpe]).filter(v=>v!=null);
  let lo=Math.max(-3,Math.min(-1,...vals)),hi=Math.min(3,Math.max(1.5,...vals));lo=Math.floor(lo*2)/2;hi=Math.ceil(hi*2)/2;
  const clip=v=>v<lo||v>hi;
  const X=v=>L+(Math.max(lo,Math.min(hi,v))-lo)/(hi-lo)*(W-L-Rm);
  const g=sv("svg",{viewBox:`0 0 ${W} ${H}`,role:"img","aria-label":"매매법별 고르는 기간·평가 기간 샤프"});
  for(let v=lo;v<=hi+1e-9;v+=0.5){g.append(sv("line",{x1:X(v),x2:X(v),y1:top-6,y2:H-6,stroke:v===0?"#5c5c5c":"#1d1d1d","stroke-width":1}));const t=sv("text",{x:X(v),y:14,"text-anchor":"middle"});t.textContent=v.toFixed(1);g.append(t);}
  if(btc.oos_sharpe!=null){g.append(sv("line",{x1:X(btc.oos_sharpe),x2:X(btc.oos_sharpe),y1:top-6,y2:H-6,stroke:"#555","stroke-width":2}));}
  if(R.luck.single!=null){const lx=X(R.luck.single);g.append(sv("line",{x1:lx,x2:lx,y1:top-6,y2:H-6,stroke:"#7a6a10","stroke-width":1}));const t=sv("text",{x:lx+3,y:top+2});t.textContent="운의 선";t.setAttribute("style","fill:#b59d1a");g.append(t);}
  let y=top;
  rows.forEach(r=>{
    if(r.head){const t=sv("text",{x:4,y:y+17});t.textContent=r.head;t.setAttribute("style","fill:#e6e6e6;font-weight:700;font-size:12px");g.append(t);y+=hh;return;}
    const s=r.s,cy=y+rh/2;
    const grp=sv("g",{class:"ovrow",tabindex:0,role:"link","aria-label":`${s.name}: 고르는 기간 ${fx(s.is.sharpe)}, 평가 기간 ${fx(s.oos.sharpe)}, ${s.status_name}`});
    grp.append(sv("rect",{class:"hit",x:0,y:y,width:W,height:rh,fill:"transparent"}));
    const nm=sv("text",{x:14,y:cy+4});nm.textContent=(s.name.length>17?s.name.slice(0,16)+"…":s.name);nm.setAttribute("style","fill:#e6e6e6;font-size:12px");grp.append(nm);
    const st=sv("text",{x:L-8,y:cy+4,"text-anchor":"end"});st.textContent=STATUS[s.status][0];st.setAttribute("style","font-size:11px;fill:"+({good:"#53c556",watch:"#fbb315",drop:"#8a8a8a"})[s.status]);grp.append(st);
    if(s.is.sharpe!=null&&s.oos.sharpe!=null)grp.append(sv("line",{x1:X(s.is.sharpe),x2:X(s.oos.sharpe),y1:cy,y2:cy,stroke:"#444","stroke-width":2}));
    if(s.is.sharpe!=null)grp.append(sv("circle",{cx:X(s.is.sharpe),cy,r:5,fill:"#0b0b0b",stroke:"#8a8a8a","stroke-width":2}));
    if(s.oos.sharpe!=null)grp.append(sv("circle",{cx:X(s.oos.sharpe),cy,r:5.5,fill:"#ffd60a",stroke:"#0b0b0b","stroke-width":2}));
    // 눈금 밖 값: 두 점 바깥쪽이 아니라 안쪽 옆에 한 줄로(고르는·평가 둘 다 넘으면 겹치지 않게 한 글자로 묶는다)
    const vals=[[s.is.sharpe,"고르는"],[s.oos.sharpe,"평가"]].filter(([v])=>v!=null);
    const over=vals.filter(([v])=>clip(v));
    if(over.length){const left=over[0][0]<lo,xs=vals.map(([v])=>X(Math.max(lo,Math.min(hi,v))));
      const t=sv("text",{x:left?Math.max(...xs)+10:Math.min(...xs)-10,y:cy+4,"text-anchor":left?"start":"end"});
      t.textContent=(left?"◀ ":"")+over.map(([v,n])=>n+" "+v.toFixed(1)).join(" · ")+(left?"":" ▶");
      t.setAttribute("style","font-size:10px;fill:#bdbdbd");grp.append(t);}
    const go=()=>{const d=document.getElementById("s-"+s.key);if(d){d.open=true;d.scrollIntoView({behavior:"smooth",block:"start"});}};
    grp.addEventListener("click",go);grp.addEventListener("keydown",e=>{if(e.key==="Enter")go();});
    const tipf=e=>showTip(e,[el("div",{},el("b",{text:s.name})),line(fx(s.oos.sharpe),"평가 기간 샤프"),line(fx(s.is.sharpe),"고르는 기간 샤프"),line(pc(s.vt_oos.total),"평가 기간 수익(같은 위험)"),line(s.status_name,"판정")]);
    grp.addEventListener("pointermove",tipf);grp.addEventListener("pointerleave",hideTip);
    g.append(grp);y+=rh;
  });
  box.append(g);
}

// 수익 곡선(같은 위험)
function curve(box,s){
  const a=s.curve,b=(R.bench_curves||{}).bm_btc;if(!a||!a.t.length)return;
  const W=520,H=210,l=44,r=10,t=10,bt=24;
  const ts=a.t,map={};if(b)b.t.forEach((d,i)=>map[d]=b.v[i]);
  // BTC를 같은 날짜에서 1로 맞춘다
  let b0=null;const bv=ts.map(d=>{const v=map[d];if(v==null)return null;if(b0==null)b0=v;return v/b0;});
  const all=a.v.concat(bv.filter(v=>v!=null)).filter(v=>v>0);
  const lmin=Math.log(Math.min(...all)),lmax=Math.log(Math.max(...all));
  const X=i=>l+i/(ts.length-1)*(W-l-r),Y=v=>t+(lmax-Math.log(v))/((lmax-lmin)||1)*(H-t-bt);
  const g=sv("svg",{viewBox:`0 0 ${W} ${H}`,role:"img","aria-label":s.name+" 수익 곡선"});
  const split=ts.findIndex(d=>d>=R.split);
  if(split>0)g.append(sv("rect",{x:X(split),y:t,width:X(ts.length-1)-X(split),height:H-t-bt,fill:"rgba(255,214,10,.05)"}));
  [0.25,0.5,1,2,4,8,16,32].forEach(v=>{if(Math.log(v)<lmin-0.01||Math.log(v)>lmax+0.01)return;g.append(sv("line",{x1:l,x2:W-r,y1:Y(v),y2:Y(v),stroke:v===1?"#5c5c5c":"#1d1d1d"}));const tx=sv("text",{x:l-4,y:Y(v)+4,"text-anchor":"end"});tx.textContent=v+"배";g.append(tx);});
  const yrs={};ts.forEach((d,i)=>{const y=d.slice(0,4);if(!(y in yrs))yrs[y]=i;});
  Object.entries(yrs).forEach(([y,i])=>{const tx=sv("text",{x:X(i),y:H-6});tx.textContent=y;g.append(tx);});
  if(split>0){const tx=sv("text",{x:X(split)+4,y:t+12});tx.textContent="평가 기간";tx.setAttribute("style","fill:#b59d1a");g.append(tx);}
  const path=(vals,col,w)=>{let d="";vals.forEach((v,i)=>{if(v==null||v<=0)return;d+=(d?"L":"M")+X(i).toFixed(1)+","+Y(v).toFixed(1);});g.append(sv("path",{d,fill:"none",stroke:col,"stroke-width":w,"stroke-linejoin":"round"}));};
  path(bv,"#6b6b6b",2);path(a.v,"#ffd60a",2);
  const cross=sv("line",{y1:t,y2:H-bt,stroke:"#9c9c9c","stroke-width":1,visibility:"hidden"});g.append(cross);
  const hit=sv("rect",{x:l,y:t,width:W-l-r,height:H-t-bt,fill:"transparent"});g.append(hit);
  hit.addEventListener("pointermove",e=>{const bb=g.getBoundingClientRect();const px=(e.clientX-bb.left)/bb.width*W;const i=Math.max(0,Math.min(ts.length-1,Math.round((px-l)/(W-l-r)*(ts.length-1))));cross.setAttribute("x1",X(i));cross.setAttribute("x2",X(i));cross.setAttribute("visibility","visible");
    showTip(e,[el("div",{},el("b",{text:ts[i]})),line(fx(a.v[i],2)+"배",s.name),line(bv[i]==null?"–":fx(bv[i],2)+"배","BTC 그냥 들고 있기(같은 위험)")]);});
  hit.addEventListener("pointerleave",()=>{cross.setAttribute("visibility","hidden");hideTip();});
  box.append(el("div",{class:"legend"},el("span",{},el("i",{style:"background:#ffd60a"}),s.name),el("span",{},el("i",{style:"background:#6b6b6b"}),"BTC 그냥 들고 있기")),g);
}

// 매매 예시(봉 + 진입·정리)
function sampleChart(box,s){
  const m=s.sample;if(!m)return;
  const n=m.c.length,W=520,H=220,l=50,r=10,t=10,bt=22;
  const vals=m.h.concat(m.l).filter(v=>v!=null);const mn=Math.min(...vals),mx=Math.max(...vals);
  const X=i=>l+(i+0.5)/n*(W-l-r),Y=v=>t+(mx-v)/((mx-mn)||1)*(H-t-bt);
  const g=sv("svg",{viewBox:`0 0 ${W} ${H}`,role:"img","aria-label":"매매 예시"});
  for(let k=0;k<=3;k++){const v=mn+(mx-mn)*k/3;g.append(sv("line",{x1:l,x2:W-r,y1:Y(v),y2:Y(v),stroke:"#1d1d1d"}));const tx=sv("text",{x:l-4,y:Y(v)+4,"text-anchor":"end"});tx.textContent=v>=100?v.toFixed(0):v.toPrecision(4);g.append(tx);}
  [0,Math.floor(n/2),n-1].forEach(i=>{const tx=sv("text",{x:X(i),y:H-6,"text-anchor":i===0?"start":(i===n-1?"end":"middle")});tx.textContent=m.t[i];g.append(tx);});
  // 보유 구간 띠
  m.marks.forEach(k=>{g.append(sv("rect",{x:X(k.e)-W/n/2,y:t,width:Math.max(1,X(k.x)-X(k.e)+W/n),height:H-t-bt,fill:k.s>0?"rgba(255,92,92,.10)":"rgba(77,163,255,.10)"}));});
  const cw=Math.max(1,(W-l-r)/n*0.6);
  for(let i=0;i<n;i++){const up=m.c[i]>=m.o[i];const col=up?"#ff5c5c":"#4da3ff";
    if(n<=320){g.append(sv("line",{x1:X(i),x2:X(i),y1:Y(m.h[i]),y2:Y(m.l[i]),stroke:col,"stroke-width":1}));
      g.append(sv("rect",{x:X(i)-cw/2,y:Y(Math.max(m.o[i],m.c[i])),width:cw,height:Math.max(1,Math.abs(Y(m.o[i])-Y(m.c[i]))),fill:col}));}}
  m.marks.forEach(k=>{
    const ex=X(k.e),ey=k.s>0?Y(m.l[k.e])+10:Y(m.h[k.e])-10;
    const tri=k.s>0?`M${ex},${ey-6} L${ex-6},${ey+5} L${ex+6},${ey+5} Z`:`M${ex},${ey+6} L${ex-6},${ey-5} L${ex+6},${ey-5} Z`;
    const p=sv("path",{d:tri,fill:k.s>0?"#ff5c5c":"#4da3ff",stroke:"#0b0b0b","stroke-width":1.5});
    const xx=X(k.x),xy=Y(m.c[k.x]);
    const q=sv("circle",{cx:xx,cy:xy,r:4.5,fill:"#ffffff",stroke:"#0b0b0b","stroke-width":1.5});
    const tipf=e=>showTip(e,[el("div",{},el("b",{text:(k.s>0?"롱":"숏")+" "+pc(k.r)})),line(m.t[k.e],"진입"),line(m.t[k.x],"정리"+(k.why?" · "+k.why:""))]);
    [p,q].forEach(z=>{z.addEventListener("pointermove",tipf);z.addEventListener("pointerleave",hideTip);});
    g.append(p,q);
  });
  box.append(el("div",{class:"legend"},el("span",{text:`${m.coin} ${TF[m.tf]||m.tf}${m.utc?" (UTC 시각)":""}`}),el("span",{},el("b",{class:"dot",style:"background:#ff5c5c"}),"롱 진입 ▲"),el("span",{},el("b",{class:"dot",style:"background:#4da3ff"}),"숏 진입 ▼"),el("span",{},el("b",{class:"dot",style:"background:#fff"}),"정리")),g,
    el("p",{class:"sub muted",text:"최근 구간의 실제 매매 예시입니다(대표 변형). 띠 = 들고 있던 구간, 수익은 이 코인 한 번 거래의 비용 뒤 수익."}));
}

function tile(k,v,c){return el("div",{class:"tile"},el("div",{class:"k",text:k}),el("div",{class:"v "+(c||""),text:v}));}

function card(s){
  const d=el("details",{class:"st",id:"s-"+s.key});
  const sm=el("summary");
  const left=el("div",{},el("span",{class:"nm",text:s.name})," ",badge(s.status)," ",el("span",{class:"fam",text:`${FAM[s.family].name} · ${TF[s.tf]||s.tf} · ${UNI[s.universe]||s.universe}`}));
  const nums=el("div",{class:"nums"});nums.append("평가 기간 샤프 ",el("b",{class:cls(s.oos.sharpe),text:fx(s.oos.sharpe)})," · 수익(같은 위험) ",el("b",{class:cls(s.vt_oos.total),text:pc(s.vt_oos.total,0)}));
  sm.append(left,nums,el("div",{class:"one",text:s.summary}));d.append(sm);
  const body=el("div",{class:"body"});d.append(body);
  let built=false;
  d.addEventListener("toggle",()=>{if(!d.open||built)return;built=true;
    body.append(el("h3",{text:"이렇게 사고판다"}));const ul=el("ul",{class:"plain"});s.rules.forEach(t=>ul.append(el("li",{text:t})));body.append(ul);
    body.append(el("p",{class:"sub",text:`대표 변형: ${s.chosen} (변형 ${s.variants.length}개 중 고르는 기간에 가장 좋았던 것) · 등록 ${s.since}`}));
    const tl=el("div",{class:"tiles"});
    tl.append(tile("평가 기간 샤프",fx(s.oos.sharpe),cls(s.oos.sharpe)),tile("고르는 기간 샤프",fx(s.is.sharpe),cls(s.is.sharpe)),
      tile(s.vol_target?"평가 기간 수익(같은 위험)":"평가 기간 수익",pc(s.vt_oos.total,0),cls(s.vt_oos.total)),tile("최대 낙폭",pc(s.vt_oos.mdd,0),"dn"),
      tile("비용 두 배면 샤프",fx(s.oos_2x),cls(s.oos_2x)),tile("지정가(낙관) 샤프",fx(s.oos_maker),cls(s.oos_maker)));
    if(s.trades)tl.append(tile("거래 수(1년)",Math.round(s.trades.per_year).toLocaleString()),tile("평가 기간 승률",s.trades.win_oos==null?"–":Math.round(s.trades.win_oos*100)+"%"));
    if(s.fwd&&s.fwd.days)tl.append(tile(`등록 뒤 ${s.fwd.days}일`,pc(s.fwd.ret),cls(s.fwd.ret)));
    body.append(tl);
    const ck=el("div",{class:"checks"});s.checks.forEach(c=>ck.append(el("span",{class:c.startsWith("✓")?"ok":"no",text:c})));body.append(el("h3",{text:"판정 조건"}),ck);
    const cols=el("div",{class:"cols"});const c1=el("div"),c2=el("div");
    c1.append(el("h3",{text:"수익 곡선(같은 위험으로 맞춤, 로그 눈금)"}));curve(c1,s);
    if(s.sample){c2.append(el("h3",{text:"이렇게 매매했다(예시)"}));sampleChart(c2,s);}
    else{c2.append(el("h3",{text:"연도별 수익(같은 위험)"}));const tb=el("table",{class:"tbl"});tb.append(el("tr",{},el("th",{text:"연도"}),el("th",{text:"수익"})));Object.entries(s.years).forEach(([y,v])=>tb.append(el("tr",{},el("td",{text:y}),el("td",{class:cls(v),text:pc(v,0)}))));c2.append(tb);}
    cols.append(c1,c2);body.append(cols);
    body.append(el("h3",{text:"시사점"}));const ins=el("ul",{class:"plain"});(s.notes||[]).concat(s.insights).forEach(t=>ins.append(el("li",{text:t})));body.append(ins);
    if((s.ideas||[]).length){body.append(el("h3",{text:"디벨롭할 부분"}));const id=el("ul",{class:"plain"});s.ideas.forEach(t=>id.append(el("li",{text:t})));body.append(id);}
    body.append(el("h3",{text:"시험한 변형 전부"}));
    const tb=el("table",{class:"tbl"});tb.append(el("tr",{},el("th",{text:"변형"}),el("th",{text:"고르는 기간 샤프"}),el("th",{text:"평가 기간 샤프"}),el("th",{text:"평가 기간 수익(같은 위험)"}),el("th",{text:"최대 낙폭"}),el("th",{text:"거래"})));
    s.variants.forEach(v=>{const tr=el("tr",{class:v.label===s.chosen?"pick":""});tr.append(el("td",{text:v.label+(v.label===s.chosen?" ← 대표":"")}),el("td",{class:cls(v.is_sharpe),text:fx(v.is_sharpe)}),el("td",{class:cls(v.oos_sharpe),text:fx(v.oos_sharpe)}),el("td",{class:cls(v.oos_total),text:pc(v.oos_total,0)}),el("td",{text:pc(v.oos_mdd,0)}),el("td",{text:v.trades==null?"–":Math.round(v.trades).toLocaleString()}));tb.append(tr);});
    body.append(el("div",{class:"scroll"},tb));
    if(s.coins&&s.coins.by_coin){const bc=Object.entries(s.coins.by_coin);const top=bc.slice(0,5).filter(([k,v])=>v>0),bot=bc.slice(-3).filter(([k,v])=>v<0).reverse();
      body.append(el("p",{class:"sub",text:`평가 기간 코인별(계좌 대비, 배율 맞추기 전): 가장 많이 번 ${top.map(([k,v])=>k+" "+pc(v)).join(", ")||"없음"} · 가장 많이 잃은 ${bot.map(([k,v])=>k+" "+pc(v)).join(", ")||"없음"}`}));}
  });
  return d;
}

function cards(){
  const box=$("#cards");box.replaceChildren();
  R.families.forEach(f=>{const xs=S.filter(s=>s.family===f.key&&vis(s)).sort((a,b)=>(b.oos.sharpe||0)-(a.oos.sharpe||0));if(!xs.length)return;
    const sec=el("section",{class:"card"},el("h2",{text:f.name}),el("p",{class:"sub",text:f.desc}));
    if(R.family_notes&&R.family_notes[f.key])sec.append(el("p",{class:"sub",text:"→ "+R.family_notes[f.key]}));
    xs.forEach(s=>sec.append(card(s)));box.append(sec);});
}
function draw(){mkFilters();overview();cards();}
draw();
if(location.hash.startsWith("#s-")){const d=document.getElementById(location.hash.slice(1));if(d){d.open=true;d.scrollIntoView();}}
})();
</script>
</body>
</html>
"""
