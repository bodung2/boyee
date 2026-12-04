/**
 * 반편성 도우미 웹앱 (구글 Apps Script)
 *
 * - 화면은 같은 프로젝트의 Index.html(= 저장소 banpyeon/index.html 내용을 그대로 붙여 넣은 것).
 * - 자료는 배포한 계정(마스터)의 비공개 시트 '반편성 도우미 (데이터)'에만 저장된다(처음 열 때 자동 생성).
 *   저장소에는 이 코드와 화면만 있고 학생 이름·점수는 올라가지 않는다.
 * - 마스터 = 이 스크립트를 배포한 계정. 학년도 추가·학년별 학급 수·학년도 확정/해제·편성 잠금 해제는 마스터만 한다.
 *   다른 선생님에게 주소를 공유하면(배포 액세스: 'Google 계정이 있는 모든 사용자') 그분들은 자료 올리기·편성·끌어서 수정·내려받기만 한다.
 * - 시트 탭
 *   설정: A1 = 설정(JSON). 사람이 보기 쉬운 표는 3행부터.
 *   편성: 한 줄 = 한 학년도·한 학년 편성. A 키, B 조각 수, C~H 사람이 읽는 칸, I열부터 원본(JSON) 조각.
 *   'YYYY N학년' 탭: 그 편성의 결과 명단(보기용, 저장할 때마다 새로 씀).
 *   시트를 직접 고치지 말고 화면에서 고친다.
 * - 이 코드가 바뀌면 API_VERSION이 올라가고, 화면(NEED_API)이 '새로 붙여 넣기'를 알린다.
 * 설치·갱신 방법: banpyeon/README.md
 */
const API_VERSION = 1;
const BOOK_NAME = '반편성 도우미 (데이터)';
const PLAN_TAB = '편성';
const CONF_TAB = '설정';
const PLAN_HEAD = ['키', '조각', '학년도', '학년', '학생 수', '상태', '수정 시각', '수정한 사람'];
const CHUNK = 45000;   // 셀 한 칸 한도(5만 자)보다 작게 나눠 담는다

function doGet() {
  return HtmlService.createHtmlOutputFromFile('Index')
    .setTitle('반편성 도우미')
    .addMetaTag('viewport', 'width=device-width, initial-scale=1');
}

/* ---------- 시트 ---------- */
function book_() {
  const props = PropertiesService.getScriptProperties();
  const id = props.getProperty('BOOK_ID');
  if (id) {
    try { return SpreadsheetApp.openById(id); } catch (e) { /* 지워졌으면 새로 만든다 */ }
  }
  const ss = SpreadsheetApp.create(BOOK_NAME);
  props.setProperty('BOOK_ID', ss.getId());
  return ss;
}

function sheet_(ss, name, head) {
  let sh = ss.getSheetByName(name);
  if (!sh) {
    sh = ss.insertSheet(name);
    if (head) {
      sh.getRange(1, 1, 1, head.length).setValues([head]).setFontWeight('bold');
      sh.setFrozenRows(1);
    }
    sh.getRange('A:Z').setNumberFormat('@');
    const first = ss.getSheetByName('Sheet1') || ss.getSheetByName('시트1');
    if (first && ss.getSheets().length > 1 && first.getLastRow() === 0) ss.deleteSheet(first);
  }
  return sh;
}

function planSheet_(ss) {
  const sh = sheet_(ss, PLAN_TAB, PLAN_HEAD);
  if (!sh.isColumnHiddenByUser(1)) sh.hideColumns(1, 2);
  return sh;
}

/* ---------- 누구인가 ---------- */
function who_() {
  const me = String(Session.getActiveUser().getEmail() || '').toLowerCase();
  const owner = String(Session.getEffectiveUser().getEmail() || '').toLowerCase();
  const extra = String(PropertiesService.getScriptProperties().getProperty('MASTERS') || '')
    .toLowerCase().split(/[,\s]+/).filter(String);
  return { me: me, master: !!me && (me === owner || extra.indexOf(me) >= 0) };
}

function needMaster_() {
  if (!who_().master) throw new Error('마스터 계정만 할 수 있습니다.');
}

/* ---------- 설정 ---------- */
function readConfig_(ss) {
  const sh = sheet_(ss, CONF_TAB, null);
  const v = String(sh.getRange(1, 1).getValue() || '');
  if (!v) return { years: {}, school: '' };
  try { return JSON.parse(v); } catch (e) { return { years: {}, school: '' }; }
}

function writeConfig_(ss, conf) {
  const sh = sheet_(ss, CONF_TAB, null);
  sh.clearContents();
  sh.getRange(1, 1).setValue(JSON.stringify(conf));
  const rows = [['학년도', '1학년', '2학년', '3학년', '4학년', '5학년', '6학년', '학급 정원', '확정']];
  Object.keys(conf.years || {}).sort().forEach(y => {
    const c = conf.years[y], g = c.grades || {};
    rows.push([y, g[1] || '', g[2] || '', g[3] || '', g[4] || '', g[5] || '', g[6] || '', c.cap || '', c.locked ? '확정' : '']);
  });
  sh.getRange(3, 1, rows.length, rows[0].length).setValues(rows);
  sh.getRange(3, 1, 1, rows[0].length).setFontWeight('bold');
}

/* ---------- 편성 줄 ---------- */
function planRows_(sh) {
  const n = sh.getLastRow();
  if (n < 2) return {};
  const w = Math.max(sh.getLastColumn(), PLAN_HEAD.length);
  const vals = sh.getRange(2, 1, n - 1, w).getValues();
  const out = {};
  vals.forEach((r, i) => {
    const k = String(r[0] || '');
    if (!k) return;
    const parts = Number(r[1]) || 0;
    // 조각마다 앞에 '~'를 붙여 두었다('='·'+'로 시작하는 조각이 수식으로 읽히지 않게)
    const json = r.slice(PLAN_HEAD.length, PLAN_HEAD.length + parts).map(x => String(x).slice(1)).join('');
    out[k] = { row: i + 2, json: json };
  });
  return out;
}

function revOf_(json) {
  try { return Number(JSON.parse(json).rev) || 0; } catch (e) { return 0; }
}

/** 화면이 처음 열릴 때: 설정과 모든 편성. */
function loadAll() {
  const ss = book_();
  const w = who_();
  const rows = planRows_(planSheet_(ss));
  const plans = {};
  Object.keys(rows).forEach(k => { plans[k] = rows[k].json; });
  return {
    api: API_VERSION, me: w.me, master: w.master,
    config: readConfig_(ss), plans: plans,
    url: w.master ? ss.getUrl() : '',
  };
}

/** 한 편성만 다시 받기(다른 기기·다른 선생님이 고친 것 확인용). */
function loadPlan(key) {
  const rows = planRows_(planSheet_(book_()));
  return { api: API_VERSION, key: key, json: rows[key] ? rows[key].json : '', config: readConfig_(book_()) };
}

/** 설정 저장(마스터만). */
function saveConfig(conf) {
  needMaster_();
  const lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    writeConfig_(book_(), conf);
    return { ok: true, api: API_VERSION };
  } finally { lock.releaseLock(); }
}

/**
 * 편성 저장. baseRev가 시트의 rev와 다르면(그 사이 다른 사람이 저장) 저장하지 않고 시트 것을 돌려준다.
 * json = 편성 전체(JSON 문자열, rev는 baseRev+1로 들어 있음), view = 결과 탭에 쓸 표(2차원 배열), json이 null이면 지우기.
 */
function savePlan(key, json, baseRev, view) {
  const lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    const ss = book_();
    const w = who_();
    const conf = readConfig_(ss);
    const year = String(key).split('|')[0];
    const grade = String(key).split('|')[1];
    if (conf.years && conf.years[year] && conf.years[year].locked && !w.master) {
      throw new Error(year + '학년도는 확정되어 고칠 수 없습니다.');
    }
    const sh = planSheet_(ss);
    const rows = planRows_(sh);
    const cur = rows[key];
    const curRev = cur ? revOf_(cur.json) : 0;
    if (cur && !w.master) {
      let was = {};
      try { was = JSON.parse(cur.json); } catch (e) { /* 무시 */ }
      if (was.locked) throw new Error('확정된 편성은 마스터만 풀거나 고칠 수 있습니다.');
    }
    if (cur && curRev !== Number(baseRev || 0)) {
      return { ok: false, conflict: true, json: cur.json, api: API_VERSION };
    }
    const tabName = year + ' ' + grade + '학년';
    if (json === null) {
      if (cur) sh.deleteRow(cur.row);
      const t = ss.getSheetByName(tabName);
      if (t) ss.deleteSheet(t);
      return { ok: true, api: API_VERSION };
    }
    const parts = [];
    for (let i = 0; i < json.length; i += CHUNK) parts.push('~' + json.slice(i, i + CHUNK));
    let p = {};
    try { p = JSON.parse(json); } catch (e) { throw new Error('편성 자료가 깨졌습니다.'); }
    const now = Utilities.formatDate(new Date(), Session.getScriptTimeZone(), 'yyyy-MM-dd HH:mm:ss');
    const head = [key, parts.length, year, grade + '학년', (p.students || []).length,
      p.locked ? '확정' : (p.assigned ? '배정됨' : '자료만'), now, w.me || '(알 수 없음)'];
    const vals = head.concat(parts);
    const row = cur ? cur.row : sh.getLastRow() + 1;
    if (cur) {
      const w0 = sh.getLastColumn();
      if (w0 > vals.length) sh.getRange(row, vals.length + 1, 1, w0 - vals.length).clearContent();
    }
    sh.getRange(row, 1, 1, vals.length).setNumberFormat('@').setValues([vals]);
    if (view && view.length) {
      const t = sheet_(ss, tabName, null);
      t.clearContents();
      const width = view.reduce((m, r) => Math.max(m, r.length), 0);
      const grid = view.map(r => { const x = r.slice(); while (x.length < width) x.push(''); return x; });
      t.getRange(1, 1, grid.length, width).setValues(grid);
      t.getRange(1, 1, 1, width).setFontWeight('bold');
      t.setFrozenRows(1);
    }
    return { ok: true, rev: p.rev, api: API_VERSION };
  } finally { lock.releaseLock(); }
}
