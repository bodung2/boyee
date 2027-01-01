/* 입력 양식(.xlsx) 읽기. 외부 라이브러리 없이 브라우저 기능만 쓴다(통신 없음).
   parseXlsx(ArrayBuffer) → {시트이름: 행배열[행][열]} · toInput(sheets) → {input, errors} */
(function (root) {
'use strict';
const E = root.Engine;
const MAX = 30 * 1024 * 1024;
async function unzip(buf) {
  const v = new DataView(buf), n = buf.byteLength; let p = n - 22;
  while (p >= 0 && p > n - 70000 && v.getUint32(p, true) !== 0x06054b50) p--;
  if (p < 0 || v.getUint32(p, true) !== 0x06054b50) throw new Error('xlsx');
  let o = v.getUint32(p + 16, true); const cnt = v.getUint16(p + 10, true), dec = new TextDecoder(), files = {};
  for (let i = 0; i < cnt; i++) { if (v.getUint32(o, true) !== 0x02014b50) throw new Error('xlsx');
    const nl = v.getUint16(o + 28, true), name = dec.decode(new Uint8Array(buf, o + 46, nl)).replace(/\\/g, '/');
    files[name] = { how: v.getUint16(o + 10, true), size: v.getUint32(o + 20, true), full: v.getUint32(o + 24, true), at: v.getUint32(o + 42, true) };
    o += 46 + nl + v.getUint16(o + 30, true) + v.getUint16(o + 32, true); }
  return async name => { const f = files[name]; if (!f) return null; if (f.full > MAX) throw new Error('big');
    const s = f.at + 30 + v.getUint16(f.at + 26, true) + v.getUint16(f.at + 28, true), data = new Uint8Array(buf, s, f.size);
    if (f.how === 0) return dec.decode(data); if (f.how !== 8) throw new Error('xlsx');
    return new Response(new Blob([data]).stream().pipeThrough(new DecompressionStream('deflate-raw'))).text(); };
}
const tags = (x, t) => [...x.getElementsByTagNameNS('*', t)];
const xml = t => new DOMParser().parseFromString(t, 'application/xml');
async function parseXlsx(buf) {
  const get = await unzip(buf), wbx = await get('xl/workbook.xml'); if (!wbx) throw new Error('xlsx');
  const wb = xml(wbx), rel = {}; for (const r of tags(xml(await get('xl/_rels/workbook.xml.rels')), 'Relationship')) rel[r.getAttribute('Id')] = r.getAttribute('Target');
  const sst = await get('xl/sharedStrings.xml'), str = sst ? tags(xml(sst), 'si').map(s => tags(s, 't').filter(t => t.parentNode.localName !== 'rPh').map(t => t.textContent).join('')) : [], out = {};
  for (const s of tags(wb, 'sheet')) { const name = s.getAttribute('name'); if (!/^[1-5]_/.test(name)) { out[name] = []; continue; }
    const id = [...s.attributes].find(a => a.localName === 'id' && a.name.includes(':')).value, t = rel[id], doc = xml(await get(t[0] === '/' ? t.slice(1) : 'xl/' + t)), rows = [];
    for (const c of tags(doc, 'c')) { const m = /^([A-Z]+)(\d+)$/.exec(c.getAttribute('r') || ''); if (!m) continue; const ty = c.getAttribute('t'), ve = tags(c, 'v')[0];
      let val = ty === 'inlineStr' ? tags(c, 't').map(x => x.textContent).join('') : ve ? ve.textContent : ''; if (ty === 's' && ve) val = str[+val]; else if ((!ty || ty === 'n') && val !== '') val = +val;
      if (val === '' || val == null) continue; let col = 0; for (const ch of m[1]) col = col * 26 + ch.charCodeAt(0) - 64; (rows[m[2] - 1] = rows[m[2] - 1] || [])[col - 1] = val; }
    out[name] = rows; }
  return out;
}
/* 날짜: 엑셀 일련번호, 2020-03-01 · 2020.3.1 · 20200301 · 2020년 3월 1일 */
function toDay(v) { if (typeof v === 'number' && v > 10000 && v < 80000) return Math.floor(v) - 25569;
  const m = /^\s*(\d{4})\D*(\d{1,2})\D+(\d{1,2})\D*$/.exec(String(v)) || /^\s*(\d{4})(\d\d)(\d\d)\s*$/.exec(String(v)); if (!m) return null;
  const d = E.D(+m[1], +m[2], +m[3]); return +m[2] >= 1 && +m[2] <= 12 && E.fmt(d) === [m[1], m[2].padStart(2, '0'), m[3].padStart(2, '0')].join('.') ? d : null; }
const txt = v => v == null ? '' : String(v).trim();
const colName = i => String.fromCharCode(65 + i);

function toInput(sheets) {
  const errors = [], err = (sheet, cell, msg) => errors.push({ sheet, cell, msg }), key = n => Object.keys(sheets).find(s => s.startsWith(n + '_'));
  const need = ['1', '2', '3', '4', '5'].filter(n => !key(n));
  if (need.length) return { input: null, errors: [{ sheet: '파일', cell: '', msg: sheets['기초'] ? '예전 계산표(연도별 시트 방식)입니다. 이 프로그램의 입력 양식을 내려받아 옮겨 적어 주세요.' : '이 프로그램의 입력 양식이 아닙니다. 시트 이름을 바꾸거나 지웠다면 양식을 다시 내려받아 주세요.' }] };
  const table = (n, heads) => { const sh = key(n), R = sheets[sh]; for (let r = 0; r < Math.min(R.length, 15); r++) { const row = [...(R[r] || [])].map(x => txt(x).replace(/\s+/g, '')), ix = heads.map(h => row.indexOf(h.replace(/\s+/g, '')));
      if (ix.every(i => i >= 0)) { const out = []; for (let k = r + 1; k < R.length; k++) { const v = ix.map(i => (R[k] || [])[i]); if (v.some(x => txt(x) !== '')) out.push({ v, cell: j => colName(ix[j]) + (k + 1), sh }); } return out; } }
    err(sh, '', `표 머리글(${heads.join(', ')})을 찾지 못했습니다. 양식의 제목 줄을 지우지 마세요.`); return []; };
  const num = (r, j, lo, hi, what, whole) => { const v = r.v[j]; if (txt(v) === '') return null; const x = typeof v === 'number' ? v : Number(txt(v).replace(/[점회%명위등\s]/g, '')); if (!isFinite(x) || x < lo || x > hi || (whole && x % 1)) { err(r.sh, r.cell(j), `${E.josa(what, '은는')} ${lo}~${hi} 사이 ${whole ? '정수' : '숫자'}로 적어 주세요. (지금 값: ${txt(v)})`); return null; } return x; };
  const day = (r, j, what, req) => { const v = r.v[j]; if (txt(v) === '') { if (req) err(r.sh, r.cell(j), `${E.josa(what, '이가')} 비어 있습니다.`); return null; } const d = toDay(v); if (d == null) err(r.sh, r.cell(j), `${E.josa(what, '을를')} 날짜로 읽지 못했습니다. 2020-03-01처럼 적어 주세요. (지금 값: ${txt(v)})`); return d; };
  const oneOf = (r, j, list, what, req) => { const v = txt(r.v[j]); if (!v) { if (req) err(r.sh, r.cell(j), `${E.josa(what, '이가')} 비어 있습니다.`); return null; } if (!list.includes(v)) { err(r.sh, r.cell(j), `${E.josa(what, '은는')} 목록에서 골라 주세요. (지금 값: ${v})`); return null; } return v; };

  const kv = {}; for (const r of table('1', ['항목', '입력'])) { const k = txt(r.v[0]); if (k) kv[k.replace(/\s+/g, '')] = r; }
  const g = name => kv[name.replace(/\s+/g, '')] || { v: ['', ''], sh: key('1'), cell: () => '' };
  const N = (k, lo, hi, w) => num(g(k), 1, lo, hi, k, w);
  const base = { gubun: oneOf(g('평정 구분'), 1, ['교감 자격연수', '교감 승진'], '평정 구분') || '교감 자격연수', kind: oneOf(g('교사 구분'), 1, ['초등', '특수', '유치원'], '교사 구분') || '초등',
    year: N('평정 연도(2월 말)', 2026, 2045, true), first: day(g('1급 정교사 자격 취득일'), 1, '1급 정교사 자격 취득일'),
    history: { 예: true, 아니오: false }[oneOf(g('한국사 요건 충족'), 1, ['예', '아니오'], '한국사 요건 충족')] ?? null,
    license: N('자격연수 성적', 0, 100), expect: N('앞으로 받을 근평 예상 점수', 0, 100), goal: N('목표 점수', 0, 210.5),
    oldHead: N('1997년까지 부장 점수(종전)', 0, 1.43), oldIsland: N('1997년까지 도서벽지 점수(종전)', 0, 2), oldRural: N('1997년까지 농어촌 점수(종전)', 0, 10),
    demo: ['수업실기대회 1등급 횟수', '수업실기대회 2등급 횟수', '수업실기대회 3등급 횟수', '수업실기대회 2002~2004년 횟수'].map(k => N(k, 0, 20, true) || 0) };
  if (base.year == null) base.year = 2027;
  const periods = []; for (const r of table('2', ['항목', '시작일', '종료일'])) { const kind = oneOf(r, 0, Object.keys(E.KINDS), '항목', true), s = day(r, 1, '시작일', true), e = day(r, 2, '종료일'); if (!kind || s == null || (e == null && txt(r.v[2]) !== '')) continue;
    if (e != null && e < s) { err(r.sh, r.cell(2), '종료일이 시작일보다 빠릅니다.'); continue; } periods.push({ kind, s, e }); }
  const years = {}; for (const r of table('3', ['학년도', '직무연수학점', '학교폭력가산점', '근평점수', '근평순위', '근평인원'])) { if (r.v.slice(1).every(x => txt(x) === '')) continue; const y = num(r, 0, 1970, 2050, '학년도', true); if (y == null) { if (txt(r.v[0]) === '') err(r.sh, r.cell(0), '학년도가 비어 있습니다.'); continue; }
    if (years[y]) { err(r.sh, r.cell(0), `${y}학년도가 두 번 적혀 있습니다.`); continue; }
    const q = { credit: num(r, 1, 0, 100, '직무연수 학점'), violence: oneOf(r, 2, ['예', '아니오'], '학교폭력 가산점') === '예', merit: num(r, 3, 0, 100, '근평 점수'), rank: num(r, 4, 1, 110, '근평 순위', true), n: num(r, 5, 1, 110, '근평 인원', true) };
    if (q.rank && q.n && q.rank > q.n) err(r.sh, r.cell(4), '순위가 인원보다 큽니다.'); if (!q.rank !== !q.n) err(r.sh, r.cell(q.rank ? 5 : 4), '근평 순위와 인원은 함께 적어 주세요.'); years[y] = q; }
  const courses = []; for (const r of table('4', ['이수일', '시간', '성적'])) { const d = day(r, 0, '이수일', true), h = num(r, 1, 1, 2000, '시간'), score = num(r, 2, 0, 100, '성적'); if (h == null && txt(r.v[1]) === '') err(r.sh, r.cell(1), '시간이 비어 있습니다.'); if (d != null && h != null) courses.push({ day: d, hours: h, score }); }
  const contests = []; for (const r of table('5', ['입상 학년도', '대회 규모', '등급', '공동 인원'])) { const y = num(r, 0, 1970, 2050, '입상 학년도', true), scope = oneOf(r, 1, ['전국', '시도'], '대회 규모', true), gr = oneOf(r, 2, ['1등급', '2등급', '3등급'], '등급', true), pp = oneOf(r, 3, ['1인', '2인', '3인', '4인 이상'], '공동 인원', true); if (y == null && txt(r.v[0]) === '') err(r.sh, r.cell(0), '입상 학년도가 비어 있습니다.'); if (y != null && scope && gr && pp) contests.push({ year: y, scope, grade: +gr[0], people: +pp[0] }); }
  const degrees = []; for (const r of table('5', ['학위', '직무 관련', '취득일'])) { const type = oneOf(r, 0, ['석사', '박사'], '학위', true), rel = oneOf(r, 1, ['예', '아니오'], '직무 관련', true), d = day(r, 2, '취득일', true); if (type && rel && d != null) degrees.push({ type, related: rel === '예', day: d }); }
  if (!periods.some(p => E.KINDS[p.kind].career)) err(key('2'), '', "경력이 하나도 없습니다. '교사 근무(정규)'를 첫 임용일부터 한 줄로 적어 주세요.");
  return { input: { base, periods, years, courses, contests, degrees }, errors };
}
root.Reader = { parseXlsx, toInput, toDay };
})(typeof self !== 'undefined' ? self : this);
