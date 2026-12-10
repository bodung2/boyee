/**
 * 행발 기록 도우미 웹앱 = '학기말 종합 시스템' (구글 Apps Script, '실행: 나 / 액세스: Google 계정이 있는 모든 사용자'로 배포)
 *
 * - 계정(API 4): 첫 화면에서 비밀번호를 넣고 계정(상래·보영)을 고른다. 화면은 loadAll·saveUnits에 {acct, pw}를 함께 보내고,
 *   여기서 비밀번호(SHA-256)를 다시 확인한다. 계정마다 시트가 따로다 — 상래는 예전 시트(HAENGBAL_BOOK_ID) 그대로,
 *   보영은 '행발 기록 도우미 (데이터) - 보영'(HAENGBAL_BOOK_ID_BOYEONG, 처음 열 때 이 구글 계정 드라이브에 자동 생성).
 *   비밀번호 원문은 저장소에 두지 않는다(PW_HASH만).
 *
 * - 화면은 같은 프로젝트의 Index.html(= 저장소 haengbal/index.html 내용을 그대로 붙여 넣은 것).
 * - 기록은 이 구글 계정의 비공개 시트 '행발 기록 도우미 (데이터)'에만 저장된다(처음 열 때 자동 생성).
 *   저장소에는 이 코드와 화면만 있고 학생 기록은 올라가지 않는다.
 * - 화면은 클릭을 바로 반영하고, 바뀐 부분(학생 한 명·한 영역 단위)만 모아 뒤에서 saveUnits로 보낸다.
 * - 시트 탭: 학년도 / 기록 / 추가문장 / 숨긴문장 / 출결(월별) / 상담기록. A열 키, B열 원본(JSON)은 프로그램용, C열부터는 사람이 읽는 칸,
 *   맨 끝 '버전' 열은 저장할 때마다 바뀌는 번호. 시트를 직접 고치지 말고 화면에서 고친다.
 * - 여러 기기 보호(API 2): 화면은 자기가 마지막으로 본 버전(b)을 같이 보낸다. 시트의 버전이 그사이 바뀌었으면
 *   (다른 기기가 먼저 저장) 덮어쓰지 않고 시트의 값을 돌려준다. 그래서 오래 켜 둔 다른 기기의 옛 화면이
 *   새 기록을 덮어쓰지 못한다. 버전을 보내지 않는 옛 화면의 저장은 거절한다(새로고침하라고 알림).
 * - '이전 값' 탭: 줄을 고치거나 지우기 전의 원본을 시각과 함께 남긴다(실수로 덮어써도 되살릴 수 있게).
 * - 이 코드가 바뀌면 API_VERSION이 올라가고, 화면(NEED_API)이 '새로 붙여 넣기'를 알린다.
 * - 시트 위치는 스크립트 속성 HAENGBAL_BOOK_ID(행발 전용). 웹앱 오른쪽 위 '✓ 시트에 자동 저장'을 누르면 열린다.
 * 설치·갱신 방법: haengbal/README.md
 */
const API_VERSION = 4;
const BOOK_NAME = '행발 기록 도우미 (데이터)';
const PW_HASH = 'ff9982338c8a3319a485b66c436d1dae89ee7b2ae1dc6ffa1e6441d455917439';
const ACCTS = {
  '상래': { prop: 'HAENGBAL_BOOK_ID', name: BOOK_NAME },
  '보영': { prop: 'HAENGBAL_BOOK_ID_BOYEONG', name: BOOK_NAME + ' - 보영' },
};
const TABS = {
  Y: ['학년도', ['키', '원본', '학년도', '학생 수', '확정', '확정 시각']],
  R: ['기록', ['키', '원본', '학년도', '영역', '번호', '이름', '최종 문장', '수정 시각']],
  C: ['추가문장', ['키', '원본', '영역', '묶음', '문장']],
  H: ['숨긴문장', ['키', '원본', '영역', '문장']],
  A: ['출결', ['키', '원본', '학년도', '월', '출결 내용']],                  // API 3
  N: ['상담기록', ['키', '원본', '날짜', '학생', '분류', '내용']],
};
const HIST = ['이전 값', ['저장 시각', '키', '이전 원본', '이전 버전']];

function doGet() {
  return HtmlService.createHtmlOutputFromFile('Index')
    .setTitle('학기말 종합 시스템')
    .addMetaTag('viewport', 'width=device-width, initial-scale=1');
}

/** 화면이 보낸 {acct, pw}를 확인하고 그 계정 정보를 돌려준다. */
function acct_(auth) {
  const a = auth && ACCTS[auth.acct];
  if (!a) throw new Error('계정을 알 수 없습니다. 새로고침한 뒤 계정을 다시 골라 주세요.');
  const d = Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, String(auth.pw || ''), Utilities.Charset.UTF_8);
  const hex = d.map(b => ((b + 256) % 256).toString(16).padStart(2, '0')).join('');
  if (hex !== PW_HASH) throw new Error('비밀번호가 맞지 않습니다. 새로고침한 뒤 다시 들어와 주세요.');
  return a;
}

function book_(a) {
  const props = PropertiesService.getScriptProperties();
  if (a.prop !== 'HAENGBAL_BOOK_ID') {          // 상래 말고 다른 계정: 자기 시트만 쓴다
    const id = props.getProperty(a.prop);
    if (id) {
      try { return SpreadsheetApp.openById(id); } catch (e) { /* 지워졌으면 새로 만든다 */ }
    }
    const ss = SpreadsheetApp.create(a.name);
    props.setProperty(a.prop, ss.getId());
    return ss;
  }
  // 시트 위치는 행발 전용 이름(HAENGBAL_BOOK_ID)으로 저장한다. 예전 'BOOK_ID'는 대시보드 코드와 이름이 같아
  // 다른 프로젝트에서 복사해 만든 경우 대시보드 시트를 같이 쓰는 문제가 있었다 — 행발 시트일 때만 이어 쓴다.
  const id = props.getProperty('HAENGBAL_BOOK_ID');
  if (id) {
    try { return SpreadsheetApp.openById(id); } catch (e) { /* 지워졌으면 새로 만든다 */ }
  }
  const old = props.getProperty('BOOK_ID');
  if (old) {
    try {
      const ss = SpreadsheetApp.openById(old);
      if (ss.getName() === BOOK_NAME) { props.setProperty('HAENGBAL_BOOK_ID', old); return ss; }
    } catch (e) { /* 없음 */ }
  }
  const ss = SpreadsheetApp.create(BOOK_NAME);
  props.setProperty('HAENGBAL_BOOK_ID', ss.getId());
  return ss;
}

function sheet_(ss, name, head, hide) {
  let sh = ss.getSheetByName(name);
  if (!sh) {
    sh = ss.insertSheet(name);
    sh.getRange(1, 1, 1, head.length).setValues([head]).setFontWeight('bold');
    sh.setFrozenRows(1);
    sh.getRange('A:Z').setNumberFormat('@');   // 문장이 숫자·수식으로 바뀌지 않게
    if (hide) sh.hideColumns(1, 2);
    const first = ss.getSheetByName('Sheet1') || ss.getSheetByName('시트1');
    if (first && ss.getSheets().length > 1 && first.getLastRow() === 0) ss.deleteSheet(first);
  }
  return sh;
}

function tab_(ss, p) {
  const [name, head] = TABS[p];
  const sh = sheet_(ss, name, head, true);
  const vc = head.length + 1;                     // 버전 열(예전 시트에는 머리글이 없으면 붙인다)
  if (sh.getRange(1, vc).getValue() !== '버전') sh.getRange(1, vc).setValue('버전').setFontWeight('bold');
  return sh;
}

/** 화면이 열릴 때: 모든 기록 {키: 원본}과 버전 {키: 번호}. 버전이 없는 예전 줄은 0. */
function loadAll(auth) {
  const ss = book_(acct_(auth));
  const units = {}, vers = {};
  Object.keys(TABS).forEach(p => {
    const sh = tab_(ss, p);
    const n = sh.getLastRow();
    if (n < 2) return;
    const w = TABS[p][1].length + 1;
    sh.getRange(2, 1, n - 1, w).getValues().forEach(r => {
      if (!r[0]) return;
      units[r[0]] = String(r[1]);
      vers[r[0]] = Number(r[w - 1]) || 0;
    });
  });
  return { api: API_VERSION, units: units, vers: vers, url: ss.getUrl(), app: ScriptApp.getService().getUrl() };
}

/**
 * 바뀐 것만 저장한다. list = [{k: 키, v: 원본(JSON) 또는 null(지우기), b: 화면이 마지막으로 본 버전, c: [사람이 읽는 칸...]}]
 * 시트의 버전이 b와 다르면(다른 기기가 먼저 저장) 덮어쓰지 않고 conflicts로 시트의 값을 돌려준다.
 */
function saveUnits(list, auth) {
  const a = acct_(auth);
  const lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    const ss = book_(a);
    const last = {};
    (list || []).forEach(u => { last[u.k] = u; });   // 같은 키가 두 번 오면 마지막 것만
    const items = Object.keys(last).map(k => last[k]);
    if (items.some(u => u.b === undefined)) {
      throw new Error('화면이 옛 버전입니다. 이 창을 새로고침한 뒤 다시 고쳐 주세요(다른 기기의 새 기록을 덮어쓰지 않도록 저장을 막았습니다).');
    }
    const groups = {};
    items.forEach(u => {
      const p = String(u.k).charAt(0);
      if (!TABS[p]) throw new Error('알 수 없는 키: ' + u.k);
      (groups[p] = groups[p] || []).push(u);
    });
    const now = Date.now(), stamp = new Date().toLocaleString('ko-KR');
    const vers = {}, conflicts = [], hist = [];
    Object.keys(groups).forEach(p => {
      const sh = tab_(ss, p);
      const width = TABS[p][1].length, w = width + 1;
      const n = sh.getLastRow();
      const rows = n > 1 ? sh.getRange(2, 1, n - 1, w).getValues() : [];
      const at = {};
      rows.forEach((r, i) => { if (r[0]) at[r[0]] = { row: i + 2, v: String(r[1]), ver: Number(r[w - 1]) || 0 }; });
      const adds = [], dels = [];
      groups[p].forEach(u => {
        const cur = at[u.k];
        const curVer = cur ? cur.ver : 0;
        if ((Number(u.b) || 0) !== curVer) {           // 그사이 다른 기기가 저장함 → 시트 값을 따른다
          conflicts.push({ k: u.k, v: cur ? cur.v : null, ver: curVer });
          return;
        }
        if (cur && (u.v === null || u.v === undefined || u.v !== cur.v)) hist.push([stamp, u.k, cur.v, cur.ver]);
        if (u.v === null || u.v === undefined) {
          if (cur) dels.push(cur.row);
          vers[u.k] = 0;
          return;
        }
        const vals = [u.k, u.v].concat(u.c || []);
        while (vals.length < width) vals.push('');
        vals.length = width;
        vals.push(String(now));
        if (cur) sh.getRange(cur.row, 1, 1, w).setValues([vals]);
        else adds.push(vals);
        vers[u.k] = now;
      });
      if (adds.length) sh.getRange(sh.getLastRow() + 1, 1, adds.length, w).setValues(adds);
      dels.sort((a, b) => b - a).forEach(r => sh.deleteRow(r));
    });
    if (hist.length) {
      const hs = sheet_(ss, HIST[0], HIST[1], false);
      hs.getRange(hs.getLastRow() + 1, 1, hist.length, HIST[1].length).setValues(hist);
    }
    return { ok: true, api: API_VERSION, vers: vers, conflicts: conflicts };
  } finally {
    lock.releaseLock();
  }
}
