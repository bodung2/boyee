/**
 * 투자 대시보드 웹앱 (구글 Apps Script, '나만' 접근으로 배포). 인생 대시보드와 따로 만드는 프로젝트다.
 *
 * 파일 두 개를 붙여 넣는다: 이 Code.gs와 index.html(저장소 webapp/invest/). 설치 방법: docs/INVEST_WEBAPP.md
 *
 * 탭
 *  📊 시장 대시보드: 공개 사이트(https://bodung2.github.io/boyee/)를 그대로 띄운다(자산군·미국 섹터·한국 종목·시황 기록).
 *  🧪 전략 실험실: 집 PC가 매주 내 드라이브에 올리는 strategy_lab.html(공유 안 함). 이 웹앱이 '나만'이라 나만 본다.
 *  🤖 자동 투자: 집 PC 봇 관리자(perp_bot/control.py)가 1분마다 올리는 bot_status.json을 보여 주고,
 *     버튼 명령을 bot_control.json에 적는다(PC가 1분 안에 처리).
 *     - 운용할 전략 고르기(여러 개 가능, 계좌를 똑같이 나눔): strategies 명령. 전략 목록·검증은 PC(perp_bot/multi.py)가 정한다.
 *     - 새 진입 멈춤·다시 시작·전부 정리·위험 크기 100/50/25%(줄이는 쪽만).
 *     배율 상한·잔고 하한·API 키·실거래 켜기·출금은 여기서 못 바꾼다(PC .env에서만).
 *
 * 주소 뒤에 ?tab=lab 또는 ?tab=bot 을 붙이면 그 탭으로 바로 열린다(공개 사이트의 '전략 실험실 🔒'은 ?page=lab).
 * 데이터는 내 드라이브 파일만 읽고 쓰며, 저장소(공개)에는 이 코드만 있다.
 */
const LAB_FILE = 'strategy_lab.html';
const BOT_CMD_FILE = 'bot_control.json';     // 집 PC 봇 관리자가 만든 파일. 여기서 명령을 적는다
const BOT_STATUS_FILE = 'bot_status.json';   // 봇 관리자가 1분마다 쓰는 상태
const BOT_COMMANDS = {pause: 1, resume: 1, closeall: 1, risk: 1, strategies: 1};
const STRAT_RE = /^[a-z_]{2,20}$/;   // 전략 키 모양만 본다(어떤 전략이 있는지는 PC가 확인)
const BOT_RISKS = [1, 0.5, 0.25];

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
    if (!Array.isArray(arg) || arg.length > 6) throw new Error('전략 목록이 이상합니다');
    arg = arg.map(String);
    if (arg.some(function (k) { return !STRAT_RE.test(k); })) throw new Error('전략 이름이 이상합니다');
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
