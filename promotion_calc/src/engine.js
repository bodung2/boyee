/* 경기도 초등(유·특) 교감 승진평정 계산 엔진. 화면·파일과 무관한 순수 계산만 한다.
   기준: 경기도교육청 「2026.2.28.자 교육공무원 승진규정에 따른 평정업무 처리요령(유치원, 초등, 특수, 보건)」
   규칙이 바뀌면 RULES만 고치고 tests/test_promotion_calc.py를 돌린다. */
(function (root) {
'use strict';
/* ---------- 날짜 ---------- */
const DAY = 86400000;
const D = (y, m, d) => Math.round(Date.UTC(y, m - 1, d) / DAY);
const ymd = n => { const t = new Date(n * DAY); return [t.getUTCFullYear(), t.getUTCMonth() + 1, t.getUTCDate()]; };
const fmt = n => ymd(n).map((x, i) => i ? String(x).padStart(2, '0') : x).join('.');
const addM = (n, k) => { const [y, m, d] = ymd(n); const t = y * 12 + m - 1 + k; const Y = Math.floor(t / 12), M = t - Y * 12 + 1;
  return Math.min(D(Y, M, d), D(Y, M + 1, 1) - 1); };
/* [s, e) 기간을 '만 개월 + 나머지 일'로 (승진규정: 월 단위, 1개월 미만은 일 단위) */
function md(s, e) { if (e <= s) return [0, 0]; const a = ymd(s), b = ymd(e);
  let m = Math.max(0, (b[0] - a[0]) * 12 + b[1] - a[1]); while (m > 0 && addM(s, m) > e) m--; while (addM(s, m + 1) <= e) m++;
  return [m, e - addM(s, m)]; }
const S = x => D(...x.split('-').map(Number));

/* ---------- 기간 집합 연산: [[s,e),...] ---------- */
const merge = L => { const r = []; for (const [s, e] of L.filter(x => x[1] > x[0]).sort((a, b) => a[0] - b[0])) {
  const t = r[r.length - 1]; if (t && s <= t[1]) t[1] = Math.max(t[1], e); else r.push([s, e]); } return r; };
const clip = (L, a, b) => L.map(([s, e]) => [Math.max(s, a), Math.min(e, b)]).filter(x => x[1] > x[0]);
const minus = (L, X) => { let r = L; for (const [a, b] of X) r = r.flatMap(([s, e]) => [[s, Math.min(e, a)], [Math.max(s, b), e]]).filter(x => x[1] > x[0]); return r; };
/* 30일 = 1개월 환산 단위(일). 월평정점 ÷ 30 = 일평정점 */
const units = L => L.reduce((t, [s, e]) => { const [m, d] = md(s, e); return t + m * 30 + d; }, 0);
const human = u => { const m = Math.floor(u / 30), d = u % 30, y = Math.floor(m / 12); return [y && y + '년', m % 12 && m % 12 + '개월', d && d + '일'].filter(Boolean).join(' ') || '0일'; };
/* 받침에 맞는 조사: josa('담임','은는') → '담임은' */
const josa = (w, pair) => { const c = w.replace(/\([^)]*\)$/, '').slice(-1).charCodeAt(0), f = c >= 0xAC00 && c <= 0xD7A3 ? (c - 0xAC00) % 28 > 0 : false; return w + pair[f ? 0 : 1]; };
const r3 = x => Math.round((x + 1e-9) * 1000) / 1000;
const r5 = x => Math.round((x + 1e-11) * 1e5) / 1e5;

/* ---------- 규칙 ---------- */
const LATE = S('2028-03-01');      // 이날 이후 평정은 종료된 가산점을 60% 수준으로 낮춰 인정
const END22 = '2022-03-01';        // 2022.2.28. 경력까지만 인정
const NEW20 = '2020-03-01';
/* rate/cap: [2028.2.29.까지 평정, 2028.3.1.이후 평정] 또는 값 하나. from/to: 인정되는 경력 기간 [from, to) */
const ITEMS = {
  부장:       { name: '보직교사(부장) 기본', area: '부장·전문직', rate: .027, cap: 2, from: '1998-01-01', old: '종전부장' },
  전문직:     { name: '교육전문직원 경력', area: '부장·전문직', rate: .012, cap: .75, from: '2025-03-01' },
  벽지가:     { name: '도서벽지 가지역', area: '지역', rate: .045, cap: 2, from: '1998-01-01' },
  벽지나:     { name: '도서벽지 나지역', area: '지역', rate: .036, cap: 2, from: '1998-01-01' },
  벽지다:     { name: '도서벽지 다지역', area: '지역', rate: .027, cap: 2, from: '1998-01-01' },
  벽지라:     { name: '도서벽지 라지역', area: '지역', rate: .018, cap: 2, from: '1998-01-01' },
  면:         { name: '농어촌 면지역', area: '지역', rate: .018, cap: 2, from: '1998-01-01' },
  접경:       { name: '접경지역(2014.2.28.까지)', area: '지역', rate: .018, cap: 2, from: '2004-01-01', to: '2014-03-01' },
  읍:         { name: '농어촌 읍지역', area: '지역', rate: .015, cap: 2, from: '1998-01-01' },
  동:         { name: '농어촌 동지역(2009.2.28.까지)', area: '지역', rate: .015, cap: 2, from: '1998-01-01', to: '2009-03-01' },
  감접경:     { name: '교육감지정 접경·교육특별', area: '지역', rate: .015, cap: 2, from: '2013-03-01' },
  공단:       { name: '공단지역(2009.3.1.이후)', area: '지역', rate: .012, cap: 2, from: '2009-03-01' },
  연구장관:   { name: '연구학교(장관 지정)', area: '연구학교', rate: .018, cap: 1 },
  연구교육감: { name: '연구·선도·중심학교(교육감 지정)', area: '연구학교', rate: .018, cap: 1 },
  연구교육장: { name: '연구학교(교육장 지정)', area: '연구학교', rate: .009, cap: 1, from: '2003-01-01' },
  체험:       { name: '체험학습장', area: '연구학교', rate: [.0144, .0108], cap: 1, to: END22 },
  특별학급:   { name: '특별학급', area: '연구학교', rate: [.0144, .0108], cap: 1, to: END22 },
  재외:       { name: '재외국민교육기관 파견', area: '재외파견', rate: .015, cap: .5, onLeave: true },
  돌봄:       { name: '돌봄교실·교과특성화·자율체육·종일반', area: '선택3점', rate: [.012, .009], cap: [1.28, .96], from: '2004-09-01', to: END22 },
  청소년:     { name: '청소년단체 지도', area: '선택3점', rate: [.0048, .0036], cap: [.51, .38], from: '2008-01-01', to: END22, months: true, capKey: '청소년' },
  청소년전:   { name: '청소년단체 지도(2007년까지)', area: '선택3점', rate: [.0072, .0054], cap: [.51, .38], from: '2002-01-01', to: '2008-01-01', months: true, capKey: '청소년' },
  영재:       { name: '영재·영재학급·발명교실', area: '선택3점', rate: [.0096, .0072], cap: [.57, .43], from: '2007-03-01', to: END22 },
  진로센터:   { name: '진로직업특수교육지원센터', area: '선택3점', rate: .012, cap: .72, from: '2014-03-01' },
  직업거점:   { name: '통합형직업교육거점학교', area: '선택3점', rate: .012, cap: .72, from: '2014-03-01' },
  장애대회:   { name: '장애학생 체육·기능대회 지도', area: '선택3점', rate: [.0096, .0072], cap: [1.4, 1.05], from: '2014-03-01', to: END22 },
  특수센터:   { name: '교육지원청 특수교육지원센터', area: '선택3점', rate: .027, cap: 2, from: '2017-03-01', capKey: '특수센터' },
  특수센터전: { name: '특수교육지원센터(2017.2.28.까지)', area: '선택3점', rate: .012, cap: .72, from: '2013-03-01', to: '2017-03-01', capKey: '특수센터전' },
  초과부장:   { name: '보직교사 초과 경력', area: '선택3점', rate: .021, cap: 1.4, from: NEW20 },
  담임:       { name: '담임교사 경력', area: '선택3점', rate: .009, cap: 1.62, from: NEW20 },
};
const AREAS = { '부장·전문직': 2, 지역: 2, 연구학교: 1, 재외파견: .5, 선택3점: 3 };

/* 엑셀 '항목' 목록(표시 이름) → 처리 */
const KINDS = {
  '교사 근무(정규)': { career: '가' }, '군 복무': { career: '가', army: true }, '교육전문직원 근무': { career: '가', item: ['전문직'] },
  '기간제·강사 근무': { career: '나' },
  '휴직: 경력 전부 인정(육아·병역·공상 등)': { leave: 1 }, '휴직: 경력 50% 인정(유학·연수)': { leave: .5 },
  '휴직·정직·직위해제: 경력 불인정': { leave: 0 }, '파견(연수·교류 등)': { dispatch: true },
  '부장(보직교사)': { item: ['부장'] }, '담임': { item: ['담임'] },
  '도서벽지 가지역': { item: ['벽지가'] }, '도서벽지 나지역': { item: ['벽지나'] }, '도서벽지 다지역': { item: ['벽지다'] }, '도서벽지 라지역': { item: ['벽지라'] },
  '농어촌 면지역': { item: ['면'] }, '농어촌 읍지역': { item: ['읍'] }, '농어촌 동지역(2009.2.28.까지)': { item: ['동'] },
  '접경지역(2014.2.28.까지)': { item: ['접경'] }, '교육감지정 접경·교육특별': { item: ['감접경'] }, '공단지역(2009.3.1.이후)': { item: ['공단'] },
  '연구학교: 장관 지정': { item: ['연구장관'] }, '연구·선도·중심학교: 교육감 지정': { item: ['연구교육감'] }, '연구학교: 교육장 지정': { item: ['연구교육장'] },
  '체험학습장': { item: ['체험'] }, '특별학급': { item: ['특별학급'] }, '재외국민교육기관 파견': { item: ['재외'] },
  '돌봄교실·교과특성화·자율체육·종일반': { item: ['돌봄'] }, '청소년단체 지도': { item: ['청소년전', '청소년'] },
  '영재·영재학급·발명교실': { item: ['영재'] }, '진로직업특수교육지원센터': { item: ['진로센터'] }, '통합형직업교육거점학교': { item: ['직업거점'] },
  '장애학생 체육·기능대회 지도': { item: ['장애대회'] }, '교육지원청 특수교육지원센터': { item: ['특수센터전', '특수센터'] },
};

/* 같은 기간에 함께 인정되지 않는 조합. [묶음, 시행일, 끝, 특수교사만] — 묶음 안에서는 하나만 */
const EXCL = [
  [['연구장관', '연구교육감', '연구교육장', '체험', '특별학급']],
  [['벽지가', '벽지나', '벽지다', '벽지라', '면', '읍', '동', '접경', '감접경', '공단']],
  [['전문직', '벽지가', '벽지나', '벽지다', '벽지라']],
  [['체험', '돌봄', '청소년', '청소년전'], '2007-03-01'],
  [['체험', '돌봄', '청소년', '영재'], '2013-03-01'],
  [['초과부장', '담임', '체험', '돌봄', '청소년', '영재'], NEW20],
  [['담임', '특별학급'], NEW20],
  [['진로센터', '직업거점', '장애대회', '돌봄'], '2017-03-01', null, true],
  [['담임', '초과부장', '진로센터', '직업거점', '특수센터'], '2023-03-01', null, true],
  ...['면', '읍', '동', '접경', '벽지가', '벽지나', '벽지다', '벽지라'].map(x => [['영재', x], null, '2009-03-01']),
].map(([set, a, b, sp]) => ({ set: new Set(set), a: a ? S(a) : -1e9, b: b ? S(b) : 1e9, sp: !!sp }));
const clash = (a, b, day, special) => a !== b && EXCL.some(x => day >= x.a && day < x.b && (!x.sp || special) && x.set.has(a) && x.set.has(b));

/* 근무성적 조정점 조견표(요령 별표 2, 3~110명): 인원마다 수·우·미양 [인원, 급간×100] */
const RANK = '1,0,1,0,1,0;1,0,2,100,1,0;2,100,2,100,1,0;2,100,2,100,2,100;2,100,3,79,2,100;2,100,3,79,3,80;3,80,3,79,3,80;3,80,4,60,3,80;3,80,5,63,3,80;4,74,5,63,3,80;4,74,5,63,4,74;4,74,6,59,4,74;5,69,6,59,4,74;5,69,6,59,5,69;5,69,7,56,5,69;5,69,7,56,6,66;6,66,7,56,6,66;6,66,8,53,6,66;6,66,9,51,6,66;7,64,9,51,6,66;7,64,9,51,7,64;7,64,10,50,7,64;8,62,10,50,7,64;8,62,10,50,8,62;8,62,11,45,8,62;8,62,11,45,9,55;9,55,11,45,9,55;9,55,12,41,9,55;9,55,13,38,9,55;10,50,13,38,9,55;10,50,13,38,10,50;10,50,14,35,10,50;11,45,14,35,10,50;11,45,14,35,11,45;11,45,15,33,11,45;11,45,15,33,12,41;12,41,15,33,12,41;12,41,16,31,12,41;12,41,17,29,12,41;13,38,17,29,12,41;13,38,17,29,13,38;13,38,18,27,13,38;14,35,18,27,13,38;14,35,18,27,14,35;14,35,19,26,14,35;14,35,19,26,15,33;15,33,19,26,15,33;15,33,20,25,15,33;15,33,21,23,15,33;16,31,21,23,15,33;16,31,21,23,16,31;16,31,22,22,16,31;17,29,22,22,16,31;17,29,22,22,17,29;17,29,23,21,17,29;17,29,23,21,18,27;18,27,23,21,18,27;18,27,24,20,18,27;18,27,25,20,18,27;19,26,25,20,18,27;19,26,25,20,19,26;19,26,26,19,19,26;20,25,26,19,19,26;20,25,26,19,20,25;20,25,27,18,20,25;20,25,27,18,21,23;21,23,27,18,21,23;21,23,28,17,21,23;21,23,29,17,21,23;22,22,29,17,21,23;22,22,29,17,22,22;22,22,30,16,22,22;23,21,30,16,22,22;23,21,30,16,23,21;23,21,31,16,23,21;23,21,31,16,24,20;24,20,31,16,24,20;24,20,32,15,24,20;24,20,33,15,24,20;25,20,33,15,24,20;25,20,33,15,25,20;25,20,34,14,25,20;26,19,34,14,25,20;26,19,34,14,26,19;26,19,35,14,26,19;26,19,35,14,27,18;27,18,35,14,27,18;27,18,36,13,27,18;27,18,37,13,27,18;28,17,37,13,27,18;28,17,37,13,28,17;28,17,38,13,28,17;29,17,38,13,28,17;29,17,38,13,29,17;29,17,39,12,29,17;29,17,39,12,30,16;30,16,39,12,30,16;30,16,40,12,30,16;30,16,41,12,30,16;31,16,41,12,30,16;31,16,41,12,31,16;31,16,42,11,31,16;32,15,42,11,31,16;32,15,42,11,32,15;32,15,43,11,32,15;32,15,43,11,33,15;33,15,43,11,33,15;33,15,44,11,33,15'.split(';').map(x => x.split(',').map(Number));
function rankScore(rank, n) { if (n === 1 && rank === 1) return 100; const g = RANK[n - 3]; if (!g || !(rank >= 1 && rank <= n)) return null;
  let k = rank - 1; for (const [i, top] of [[0, 100], [2, 94.99], [4, 89.99]]) { if (k < g[i]) return Math.round((top * 100 - k * g[i + 1])) / 100; k -= g[i]; } return null; }

const evalEnd = y => D(y, 3, 1);                       // y년 2월 말일 평정 → 배타적 끝
const at = (v, late) => Array.isArray(v) ? v[late ? 1 : 0] : v;

/* ---------- 계산 ---------- */
/* input: { base:{gubun, kind, year, first, history, license, expect, oldHead, oldIsland, oldRural, demo:[1등급,2등급,3등급,종전]},
   periods:[{kind,s,e}] (e는 마지막 날 포함, 없으면 계속), years:{학년도:{credit, violence, merit, rank, n}},
   courses:[{day,hours,score}], contests:[{year,scope,grade,people}], degrees:[{type,related,day}] } */
function evaluate(input, year) {
  const b = input.base, end = evalEnd(year), late = end - 1 >= LATE, special = b.kind === '특수';
  const notes = [], note = (lv, t) => { if (!notes.some(x => x.t === t)) notes.push({ lv, t }); };
  const P = input.periods.filter(p => KINDS[p.kind] && p.s < end).map(p => ({ k: KINDS[p.kind], kind: p.kind, s: p.s, e: Math.min(p.e == null ? end : p.e + 1, end) }));
  const pick = f => merge(P.filter(f).map(p => [p.s, p.e]));

  /* 1) 경력 70점 — 평정일에서 거꾸로 기본 15년, 그 앞 초과 5년 */
  const lv0 = pick(p => p.k.leave === 0), lvH = minus(pick(p => p.k.leave === .5), lv0), lvAll = pick(p => p.k.leave != null);
  let army = pick(p => p.k.army);
  if (units(army) > 36 * 30) { note('info', '군 복무 기간은 최대 3년까지만 경력으로 계산했습니다.'); let left = 1080; army = army.map(([s, e]) => { const u = Math.min(units([[s, e]]), left); left -= u; return [s, Math.min(e, addM(s, Math.floor(u / 30)) + u % 30)]; }); }
  const ga = merge([...pick(p => p.k.career === '가' && !p.k.army), ...army]), na = minus(pick(p => p.k.career === '나'), ga);
  const seg = [];
  for (const [L, g] of [[ga, '가'], [na, '나']]) { const W = minus(L, lv0); for (const [s, e] of minus(W, lvH)) seg.push({ e, g, u: units([[s, e]]) });
    for (const [a, z] of lvH) for (const [s, e] of clip(W, a, z)) seg.push({ e, g, u: Math.floor(units([[s, e]]) / 2) }); }
  seg.sort((x, y) => y.e - x.e);
  const use = { b: { 가: 0, 나: 0 }, x: { 가: 0, 나: 0 } }; let B = 5400, X = 1800;
  for (const q of seg) { let u = q.u; const t = Math.min(u, B); use.b[q.g] += t; B -= t; u -= t; const v = Math.min(u, X); use.x[q.g] += v; X -= v; }
  const CR = { b: { 가: [.3555, .0118, 64], 나: [.3333, .0111, 60] }, x: { 가: [.1, .0033, 6], 나: [.0833, .0027, 5] } };
  const part = (k, full) => { let t = 0; for (const g of ['가', '나']) { const u = use[k][g], [m, d, max] = CR[k][g]; if (u === full) return max; t += Math.floor(u / 30) * m + u % 30 * d; } return Math.min(t, CR[k].가[2]); };
  const cb = part('b', 5400), cx = part('x', 1800), career = r3(cb + cx);

  /* 2) 근무성적 100점 — 최근 5개 학년도 중 유리한 3개, 가까운 순 34·33·33% */
  const merits = []; for (let y = year - 1; y >= year - 5; y--) { const q = input.years[y] || {}; let v = q.merit, src = '입력';
    if (v == null && q.rank && q.n) { v = rankScore(q.rank, q.n); src = `${q.n}명 중 ${q.rank}위`; if (v == null) note('warn', `${y}학년도 근평: ${q.n}명 중 ${q.rank}위는 조견표로 환산할 수 없어 점수를 직접 적어야 합니다.`); }
    if (v == null && b.expect != null && y > lastMerit(input)) { v = b.expect; src = '예상값'; }
    if (v != null) merits.push({ y, v, src }); }
  let merit = 0, chosen = [];
  const combos = merits.length <= 3 ? [merits] : merits.flatMap((a, i) => merits.slice(i + 1).flatMap((c, j) => merits.slice(i + j + 2).map(d => [a, c, d])));
  for (const c of combos) { const t = c.reduce((q, x, i) => q + x.v * [.34, .33, .33][i], 0); if (t > merit) { merit = t; chosen = c; } }
  merit = r3(merit);
  if (merits.length < 3) note('warn', `근평이 최근 5개 학년도(${year - 5}~${year - 1}) 안에 ${merits.length}개뿐이라 3개가 안 됩니다. 빈 자리는 0점으로 계산했습니다.`);
  if (chosen.some(x => x.src === '예상값')) note('info', '아직 나오지 않은 학년도의 근평은 적어 주신 예상값으로 채웠습니다.');

  /* 3) 연수성적 30점 */
  const q = b.license, lic = q == null || q < 60 ? 0 : r5(9 - (100 - Math.max(q, 80)) * (b.gubun === '교감 승진' ? .05 : .025));
  if (q == null) note('warn', '자격연수 성적이 비어 있어 0점으로 계산했습니다.');
  const back = addM(end, year <= 2026 ? -122 : -120);
  const C = input.courses.filter(c => c.hours >= 60 && c.day < end && c.day >= back);
  const scored = C.filter(c => c.score != null).sort((a, z) => z.score - a.score)[0];
  const conv = !scored ? 0 : scored.score > 95 ? 100 : scored.score > 90 ? 95 : scored.score > 85 ? 90 : 85;
  const cScore = r5(6 * conv / 100), cCount = Math.min(2, C.length - (scored ? 1 : 0)) * 6;
  const dead = input.courses.filter(c => c.hours >= 60 && c.day < back).length, shrt = input.courses.filter(c => c.hours < 60).length;
  if (dead) note('warn', `60시간 연수 ${dead}건은 이수한 지 10년이 지나 ${year}년 평정에서 빠졌습니다.`);
  if (shrt) note('info', `60시간이 안 되는 연수 ${shrt}건은 직무연수성적에 쓸 수 없습니다. 학점으로는 '3_연도별' 시트에 적으세요.`);
  if (cScore + cCount < 18) note('todo', `직무연수성적은 10년 안의 60시간 이상 연수 3건(1건은 95점 초과)이 있어야 18점입니다. 지금 인정되는 연수는 ${C.length}건입니다.`);

  const byYear = {}; for (const c of input.contests) { if (c.year >= year) continue;
    const v = ({ 전국: [1.5, 1.25, 1], 시도: [1, .75, .5] }[c.scope] || [])[c.grade - 1] * (c.people >= 4 ? .3 : { 1: 1, 2: .7, 3: .5 }[c.people]); if (v > (byYear[c.year] || 0)) byYear[c.year] = r5(v); }
  if (new Set(input.contests.map(c => c.year)).size < input.contests.length) note('info', '한 학년도에 연구대회 입상이 여러 건이면 가장 높은 1건만 반영했습니다.');
  const contest = Object.values(byYear).reduce((a, z) => a + z, 0);
  const dg = t => Math.max(0, ...input.degrees.filter(x => x.type === t && x.day < end).map(x => t === '박사' ? (x.related ? 3 : 1.5) : (x.related ? 1.5 : 1)));
  if (input.degrees.filter(x => x.type === '석사').length > 1) note('info', '석사 학위는 1개만 반영했습니다. 2005년 1학기 이전 입학자는 2개까지 인정되니 따로 확인하세요.');
  const degree = dg('석사') + dg('박사'), research = Math.min(3, r5(contest + degree));

  /* 4) 기간으로 계산하는 가산점 */
  const offAdd = lvAll, offDuty = merge([...lvAll, ...pick(p => p.k.dispatch)]), raw = {};
  for (const p of P) for (const id of p.k.item || []) { const r = ITEMS[id], lo = Math.max(r.from ? S(r.from) : -1e9, id === '부장' && b.first != null ? b.first : -1e9), hi = r.to ? S(r.to) : 1e9;
    const ok = clip([[p.s, p.e]], lo, hi), whole = (p.k.item || []).length > 1;
    if (!whole && units(ok) < units([[p.s, p.e]])) note('info', `${r.name}: ${fmt(p.s)}~${fmt(p.e - 1)} 가운데 인정되는 기간${ok.length ? `(${fmt(ok[0][0])}~${fmt(ok[0][1] - 1)})만` : '이 없어 0점으로'} 계산했습니다.`);
    (raw[id] = raw[id] || []).push(...ok); }
  for (const id in raw) { const off = ITEMS[id].onLeave ? [] : ['부장', '담임'].includes(id) ? offDuty : offAdd, L = merge(raw[id]), K = minus(L, off);
    if (units(K) < units(L)) note('info', `${ITEMS[id].name}: 휴직${off === offDuty ? '·파견' : ''} 기간은 가산점에서 뺐습니다.`); raw[id] = K; }
  if (b.kind === '유치원' && raw.담임) { delete raw.담임; note('info', '담임교사 경력 가산점은 유치원 교사에게 적용되지 않아 뺐습니다.'); }
  if (raw.부장 && b.first == null) note('warn', '1급 정교사 자격 취득일이 없어, 2급 때 맡은 부장 경력이 섞였는지 확인하지 못했습니다.');
  /* 기본 부장 2.00점을 채우는 날부터 초과 부장 */
  const oldHead = Math.min(b.oldHead || 0, 1.43);
  if (raw.부장) { const need = Math.max(0, 2 - oldHead); let left = Math.floor(need / .027 + 1e-9) * 30 + Math.ceil((need - Math.floor(need / .027 + 1e-9) * .027) / .0009 - 1e-9);
    const A = [], Z = []; for (const [s, e] of raw.부장) { const u = units([[s, e]]); if (u <= left) { A.push([s, e]); left -= u; } else { const c = addM(s, Math.floor(left / 30)) + left % 30; if (c > s) A.push([s, c]); Z.push([c, e]); left = 0; } }
    raw.부장 = A; const Z2 = clip(Z, S(NEW20), 1e9); if (Z2.length) raw.초과부장 = Z2; }

  const pts = (id, L) => { const r = ITEMS[id]; let u = units(L); if (r.months) u = L.reduce((t, [s, e]) => t + md(s, e)[0] * 30, 0); return { u, p: r5(Math.floor(u / 30) * at(r.rate, late) + u % 30 * at(r.rate, late) / 30) }; };
  const fixed = { 지역: Math.min(2, b.oldIsland || 0) + (b.oldRural || 0), '부장·전문직': oldHead };
  const demo = Math.min(1, [.2, .17, .13, .12].reduce((t, v, i) => t + v * ((b.demo || [])[i] || 0), 0)); fixed.선택3점 = demo;
  const score = sets => { const item = {}, area = {}, capUsed = {};
    for (const id in sets) { const r = ITEMS[id], { u, p } = pts(id, sets[id]), key = r.capKey || id, cap = at(r.cap, late), got = Math.max(0, Math.min(p, r5(cap - (capUsed[key] || 0)))); capUsed[key] = (capUsed[key] || 0) + got; item[id] = { u, raw: p, got: r5(got), cap }; }
    let total = 0; for (const a in AREAS) { const sum = r5(Object.keys(item).filter(i => ITEMS[i].area === a).reduce((t, i) => t + item[i].got, 0) + (fixed[a] || 0)); area[a] = { sum, got: Math.min(AREAS[a], sum), cap: AREAS[a] }; total += area[a].got; }
    return { item, area, total: r5(total) }; };

  /* 중복 불가 기간은 가장 유리한 조합으로: 우선순위를 바꿔 가며 총점이 가장 큰 것을 고른다 */
  const ids = Object.keys(raw).filter(i => raw[i].length), cuts = new Set(EXCL.flatMap(x => [x.a, x.b]));
  for (const i of ids) for (const [s, e] of raw[i]) { cuts.add(s); cuts.add(e); }
  if (ids.length) { const lo = Math.min(...ids.map(i => raw[i][0][0])), [y0] = ymd(lo); for (let m = D(y0, 1, 1); m < end; m = addM(m, 1)) cuts.add(m); }
  const T = [...cuts].filter(x => Math.abs(x) < 1e8).sort((a, z) => a - z), steps = [], hot = new Set(), pairs = {};
  for (let i = 0; i + 1 < T.length; i++) { const s = T[i], e = T[i + 1], A = ids.filter(x => raw[x].some(([a, z]) => a <= s && z >= e)); if (!A.length) continue;
    const C2 = A.filter(x => A.some(z => clash(x, z, s, special))); C2.forEach(x => hot.add(x)); steps.push({ s, e, A, C2 });
    for (const x of C2) for (const z of C2) if (x < z && clash(x, z, s, special)) (pairs[x + '|' + z] = pairs[x + '|' + z] || []).push([s, e]); }
  const base = [...hot].sort((a, z) => at(ITEMS[z].rate, late) - at(ITEMS[a].rate, late)); let orders = [[]];
  if (base.length && base.length <= 6) { const perm = a => a.length < 2 ? [a] : a.flatMap((x, i) => perm([...a.slice(0, i), ...a.slice(i + 1)]).map(p => [x, ...p])); orders = perm(base); } else if (base.length) orders = base.map((x) => [x, ...base.filter(z => z !== x)]);
  let best = null, bestSets = {};
  for (const o of orders) { const sets = {}, acc = {}; for (const st of steps) { const ok = st.A.filter(x => !st.C2.includes(x));
      const full = x => (acc[x] || 0) >= at(ITEMS[x].cap, late);
      for (const x of [...o.filter(x => st.C2.includes(x) && !full(x)), ...o.filter(x => st.C2.includes(x) && full(x))]) if (!ok.some(z => clash(x, z, st.s, special))) ok.push(x);
      for (const x of ok) { (sets[x] = sets[x] || []).push([st.s, st.e]); acc[x] = (acc[x] || 0) + (st.e - st.s) / 30.4369 * at(ITEMS[x].rate, late); } }
    for (const x in sets) sets[x] = merge(sets[x]); const r = score(sets); if (!best || r.total > best.total + 1e-9) { best = r; bestSets = sets; } }
  best = best || score({});
  for (const k in pairs) { const [x, z] = k.split('|'), L = merge(pairs[k]), u = units(L), lost = i => units(raw[i]) - units(bestSets[i] || []); const keep = lost(x) <= lost(z) ? x : z;
    note('info', `${josa(ITEMS[x].name, '과와')} ${josa(ITEMS[z].name, '은는')} 같은 기간에 함께 인정되지 않습니다. 겹친 ${human(u)}은 총점이 높은 쪽(주로 ${ITEMS[keep].name})으로 계산했습니다.`); }

  /* 5) 학점·학교폭력 */
  let credit = 0, violence = 0, over = false;
  for (const y in input.years) if (+y < year) { const v = input.years[y]; if (v.credit) { credit += Math.min(.08, v.credit * .02); if (v.credit > 4) over = true; } if (v.violence && +y >= 2013) violence += .1; }
  if (over) note('info', '직무연수 학점은 한 해 4학점(0.08점)까지만 인정해 계산했습니다.');
  credit = Math.min(1, r5(credit)); violence = Math.min(1, r5(violence));

  if (b.gubun !== '교감 승진') { if (b.history === false) note('todo', '한국사 요건(한국사능력검정 3급 이상 또는 관련 연수 60시간)이 없으면 점수와 상관없이 교감 자격연수 대상이 될 수 없습니다.');
    if (b.history == null) note('warn', '한국사 요건 충족 여부가 비어 있습니다.');
    if (b.first != null && addM(b.first, 36) > end) note('todo', '1급 정교사 자격 취득 뒤 교육경력 3년이 되지 않아 이 평정일에는 대상이 아닙니다.'); }
  if (year > 2026) note('info', `${year}.2월 말 평정은 2026.2.28.자 요령의 기준이 그대로 이어진다고 보고 계산했습니다.`);

  const bonus = r3(Object.values(best.area).reduce((t, a) => t + a.got, 0) + credit + violence), training = r3(lic + cScore + cCount + research);
  const rows = [];
  const add = (group, name, got, cap, info, left) => rows.push({ group, name, got: r3(got), cap, info: info || '', left: left || '' });
  add('경력', '기본경력 15년', cb, 64, human(use.b.가 + use.b.나), B ? human(B) + ' 더' : ''); add('경력', '초과경력 5년', cx, 6, human(use.x.가 + use.x.나), X ? human(X) + ' 더' : '');
  add('근무성적', '최근 5년 중 유리한 3년', merit, 100, chosen.map(x => `${x.y}학년도 ${x.v}`).join(', '));
  add('연수성적', '자격연수', lic, 9, q == null ? '' : `성적 ${q}점`); add('연수성적', '직무연수 성적', cScore, 6, scored ? `${scored.score}점 → 환산 ${conv}` : '성적이 있는 연수 없음', cScore < 6 ? '95점 초과 연수' : '');
  add('연수성적', '직무연수 이수 2회', cCount, 12, `${cCount / 6}회`, cCount < 12 ? `${2 - cCount / 6}건 더` : ''); add('연수성적', '연구실적(대회·학위)', research, 3, `대회 ${r3(contest)} + 학위 ${degree}`, research < 3 ? r3(3 - research) + '점 더' : '');
  add('공통가산점', '직무연수 학점', credit, 1, '', credit < 1 ? `${Math.ceil(r5(1 - credit) / .08 - 1e-9)}년 더` : ''); add('공통가산점', '학교폭력 기여', violence, 1, `${Math.round(violence * 10)}회`, violence < 1 ? `${Math.round((1 - violence) * 10)}회 더` : '');
  const GN = { 연구학교: '공통가산점', 재외파견: '공통가산점' };
  const areaRows = Object.keys(AREAS).map(a => ({ area: a, ...best.area[a], items: Object.keys(best.item).filter(i => ITEMS[i].area === a && (best.item[i].u || raw[i])).map(i => ({ id: i, name: ITEMS[i].name, ...best.item[i], rate: at(ITEMS[i].rate, late) })), fixed: r5(fixed[a] || 0) }));
  const LABEL = { '부장·전문직': ['부장 기본(+전문직)', .027], 지역: ['도서벽지·농어촌·공단', 0], 연구학교: ['연구학교·체험학습장 등', .018], 재외파견: ['재외국민교육기관 파견', 0], 선택3점: ['담임·초과부장 등 묶음', .009] };
  for (const a of areaRows) { if (a.area === '재외파견' && !a.got) continue; const gap = r5(a.cap - a.got), rate = a.area === '지역' ? Math.max(0, ...a.items.filter(i => i.id !== '동' && i.id !== '접경').map(i => i.rate)) : LABEL[a.area][1];
    const time = (g, r) => human(Math.ceil(g / r * 30 - 1e-6)) + ' 더', home = 1.62 - (best.item.담임 ? best.item.담임.got : 0), near = a.items.find(i => i.rate === rate);
    const need = gap <= 0 ? '' : a.area === '선택3점' ? (gap <= home ? `담임 ${time(gap, .009)}` : `담임만으로는 ${r3(home)}점까지 가능. 나머지는 초과 부장 등으로`) : rate ? time(gap, rate) + (a.area === '지역' ? `(${near.name} 기준)` : '') : r3(gap) + '점 더';
    add(GN[a.area] || '선택가산점', LABEL[a.area][0], a.got, a.cap, a.items.map(i => `${i.name} ${human(i.u)}`).concat(a.area === '선택3점' && demo ? [`수업실기 ${r3(demo)}점`] : a.fixed && a.area !== '선택3점' ? [`종전 ${a.fixed}점`] : []).join(', '), need); }
  return { year, date: fmt(end - 1), career, merit, merits, chosen, training, bonus, total: r3(career + merit + training + bonus), noMerit: r3(career + training + bonus), rows, areas: areaRows, notes,
    max: { career: 70, merit: 100, training: 30, bonus: 10.5, total: 210.5 } };
}
const lastMerit = input => Math.max(-1, ...Object.keys(input.years).filter(y => input.years[y].merit != null || input.years[y].rank).map(Number));

const api = { evaluate, KINDS, ITEMS, AREAS, rankScore, D, fmt, md, addM, human, units, josa };
if (typeof module !== 'undefined') module.exports = api; else root.Engine = api;
})(typeof self !== 'undefined' ? self : this);
