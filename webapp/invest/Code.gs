/**
 * 투자 대시보드 웹앱 (구글 Apps Script, '나만' 접근으로 배포). 인생 대시보드와 따로 만드는 프로젝트다.
 *
 * 파일 두 개를 붙여 넣는다: 이 Code.gs와 index.html(저장소 webapp/invest/). 설치 방법: docs/INVEST_WEBAPP.md
 *
 * 탭 두 개(시장 대시보드는 공개 사이트 https://bodung2.github.io/boyee/ 에서 본다)
 *  🧪 전략 실험실: 집 PC가 매주 내 드라이브에 올리는 lab_summary.json(요약)·strategy_lab.html(전체 보고서, 공유 안 함).
 *     전략 카드를 누르면 '자동 투자로 채택'·'모의 운용 시작' 버튼. 모의 운용 결과와 4시간 추세 봇(모의)도 여기서 본다.
 *  🤖 자동 투자: 집 PC 봇 관리자(perp_bot/control.py)가 1분마다 올리는 bot_status.json을 보여 주고(잔고 그래프·수익률·
 *     전략별 장부·매매 이력), 버튼 명령을 bot_control.json에 적는다(PC가 1분 안에 처리).
 *     - 전략별 운용 금액·코인 하나 최대 금액·전략 손절선·(선택) 코인 손절·익절: set 명령.
 *       금액 합은 PC .env 상한(PERP_MAX_TOTAL_USD, 비우면 잔고) 안에서만. 손절을 느슨하게 하는 변경은 텔레그램 확인이 있어야 PC가 적용한다.
 *     - 새 진입 멈춤·다시 시작·전부 정리·위험 크기 100/50/25%.
 *     배율 한도(10배)·잔고 하한·API 키·실거래 켜기·출금은 여기서 못 바꾼다(PC .env와 코드에서만).
 *
 * 주소 뒤에 ?tab=lab 또는 ?tab=bot 을 붙이면 그 탭으로 바로 열린다(공개 사이트의 '전략 실험실 🔒'은 ?page=lab).
 * 데이터는 내 드라이브 파일만 읽고 쓰며, 저장소(공개)에는 이 코드만 있다.
 */
const LAB_FILE = 'strategy_lab.html';
const LAB_SUMMARY_FILE = 'lab_summary.json'; // 실험실 요약(집 PC가 매주 올림)
const BOT_CMD_FILE = 'bot_control.json';     // 집 PC 봇 관리자가 만든 파일. 여기서 명령을 적는다
const BOT_STATUS_FILE = 'bot_status.json';   // 봇 관리자가 1분마다 쓰는 상태
const BOT_COMMANDS = {pause: 1, resume: 1, closeall: 1, risk: 1, strategies: 1,
                      adopt: 1, drop: 1, set: 1, sim_start: 1, sim_stop: 1, sim_remove: 1};
const STRAT_RE = /^[a-z0-9_]{2,24}$/;   // 전략 키 모양만 본다(어떤 전략이 있는지·값의 범위는 PC가 다시 확인)
const BOT_RISKS = [1, 0.5, 0.25];
const SET_FIELDS = ['usd', 'coin_cap', 'stop_pct', 'coin_sl', 'coin_tp'];

function doGet(e) {
  return HtmlService.createHtmlOutputFromFile('index')
    .setTitle('투자 대시보드')
    .addMetaTag('viewport', 'width=device-width, initial-scale=1');
}

function latestFile_(name) {
  const files = DriveApp.getFilesByName(name);
  let latest = null;
  while (files.hasNext()) {
    const f = files.next();
    if (!f.isTrashed() && (!latest || f.getLastUpdated() > latest.getLastUpdated())) latest = f;
  }
  return latest;
}

function readJson_(name) {
  const f = latestFile_(name);
  if (!f) return null;
  try { return JSON.parse(f.getBlob().getDataAsString('UTF-8')); } catch (e) { return null; }
}

// ---------------------------------------------------------------- 🧪 전략 실험실

function getLab() {
  const f = latestFile_(LAB_FILE);
  if (!f) return null;
  const html = f.getBlob().getDataAsString('UTF-8');
  // 실험실 화면 위쪽의 공개 사이트 탭 줄은 이 웹앱의 탭과 겹치므로 뺀다
  return {html: html.replace(/<nav class="topnav"[\s\S]*?<\/nav>/, ''), updated: f.getLastUpdated().getTime()};
}

function getLabSummary() {
  return readJson_(LAB_SUMMARY_FILE);
}

// ---------------------------------------------------------------- 🤖 자동 투자

function getBot() {
  const ctl = readJson_(BOT_CMD_FILE);
  return {status: readJson_(BOT_STATUS_FILE), commands: ctl ? (ctl.commands || []).slice(-10) : null, now: Date.now()};
}

function botCommand(type, arg) {
  type = String(type || '');
  if (!BOT_COMMANDS[type]) throw new Error('모르는 명령입니다');
  if (type === 'risk') {
    arg = Number(arg);
    if (BOT_RISKS.indexOf(arg) < 0) throw new Error('위험 크기는 100·50·25%만 고를 수 있습니다');
  } else if (type === 'strategies') {
    if (!Array.isArray(arg) || arg.length > 8) throw new Error('전략 목록이 이상합니다');
    arg = arg.map(String);
    if (arg.some(function (k) { return !STRAT_RE.test(k); })) throw new Error('전략 이름이 이상합니다');
  } else if (type === 'drop' || type === 'sim_stop' || type === 'sim_remove') {
    arg = String(arg || '');
    if (!STRAT_RE.test(arg)) throw new Error('전략 이름이 이상합니다');
  } else if (type === 'adopt' || type === 'sim_start' || type === 'set') {
    if (!arg || typeof arg !== 'object' || Array.isArray(arg)) throw new Error('값이 이상합니다');
    const out = {key: String(arg.key || '')};
    if (!STRAT_RE.test(out.key)) throw new Error('전략 이름이 이상합니다');
    const fields = type === 'set' ? SET_FIELDS : ['usd'];
    fields.forEach(function (f) {
      if (!(f in arg)) return;
      const v = arg[f];
      if (v === null || v === '') { out[f] = null; return; }
      const n = Number(v);
      if (!isFinite(n) || n < 0 || n > 1e7) throw new Error('숫자 값이 이상합니다');
      out[f] = n;
    });
    arg = out;
  } else arg = null;
  const lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    const f = latestFile_(BOT_CMD_FILE);
    if (!f) throw new Error('집 PC의 봇 관리자가 아직 연결 파일을 만들지 않았습니다(PC에서 scripts\\run_perp_control.bat 실행)');
    let data = {};
    try { data = JSON.parse(f.getBlob().getDataAsString('UTF-8')) || {}; } catch (e) { data = {}; }
    const list = (data.commands || []).slice(-29);
    const cmd = {id: 'w' + Date.now() + Math.random().toString(36).slice(2, 6), type: type, arg: arg, at: Date.now()};
    list.push(cmd);
    f.setContent(JSON.stringify({commands: list}));
    return cmd;
  } finally {
    lock.releaseLock();
  }
}
