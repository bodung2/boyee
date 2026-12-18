# 투자 대시보드 웹앱 (나만 보는 시장 대시보드 + 자동 투자 조작판)

휴대폰·컴퓨터에서 여는 **내 구글 계정으로만 열리는 웹앱**입니다. 인생 대시보드와는 **따로 만드는 프로젝트**입니다(퀘스트·성장·기록 같은 탭이 없습니다).

| 탭 | 내용 | 어디서 오나 |
|---|---|---|
| 📊 시장 대시보드 | 자산군·미국 섹터·한국 종목·시황 기록 | 공개 사이트 https://bodung2.github.io/boyee/ 를 그대로 띄움(매일 자동 갱신) |
| 🧪 전략 실험실 | 코인 매매 방식 검증 결과·시사점·다음 실험 | 집 PC가 매주 내 드라이브에 올리는 `strategy_lab.html`(공유 안 함) |
| 🤖 자동 투자 | 코인 선물 봇(지금은 모의투자) 상태·포지션·거래, 조작 버튼 | 집 PC 봇 관리자가 1분마다 올리는 `bot_status.json`, 버튼은 `bot_control.json`에 적음 |

```
집 PC
  ├─ PerpBotControl(매시간 창 없이) → 드라이브 bot_status.json 갱신, bot_control.json의 버튼 명령 처리(1분 안)
  └─ StrategyLab(일요일 02:10)      → 드라이브 strategy_lab.html
구글 Apps Script 웹앱 (webapp/invest/Code.gs + index.html, '나만' 접근)
  └─ 위 파일을 읽어 보여 주고, 버튼을 bot_control.json에 적는다
```

## 1. 웹앱 만들기 (처음 한 번, 5분)

**집 PC가 구글 블로거 자동화에 로그인한 그 구글 계정**으로 진행합니다(PC가 올리는 드라이브 파일이 그 계정에 있습니다).

1. 컴퓨터 브라우저에서 <https://script.google.com> → **새 프로젝트**. 왼쪽 위 이름을 `투자 대시보드`로 바꿉니다.
2. **Code.gs**: 편집기에 있는 `function myFunction() {}`를 모두 지우고 저장소의 [`webapp/invest/Code.gs`](../webapp/invest/Code.gs)를 통째로 붙여 넣습니다.
3. **index.html**: 왼쪽 '파일' 옆 **＋ → HTML** → 이름에 `index`라고만 씁니다(`.html`은 저절로 붙음).
   안에 있는 기본 내용을 모두 지우고 [`webapp/invest/index.html`](../webapp/invest/index.html)을 통째로 붙여 넣습니다.
4. **Ctrl+S**로 저장(두 파일 모두).
5. 오른쪽 위 **배포 → 새 배포** → 톱니바퀴(유형 선택) → **웹 앱**.
   - 다음 사용자 인증 정보로 실행: **나**
   - 액세스 권한이 있는 사용자: **나만** ← 꼭 확인
6. **배포** → **액세스 승인** → 계정 선택. '확인되지 않은 앱'이 나오면 **고급 → 투자 대시보드(으)로 이동(안전하지 않음)** → **허용**.
   내가 만든 스크립트가 내 드라이브 파일을 읽고(봇 상태·실험실) 쓰겠다는(버튼 명령) 뜻입니다.
7. 나오는 **웹 앱 URL**(`https://script.google.com/macros/s/…/exec`)을 휴대폰에서 열고 **홈 화면에 추가**합니다.
   - 바로 그 탭으로 열기: 주소 뒤에 `?tab=bot`(자동 투자) 또는 `?tab=lab`(전략 실험실).

## 2. 집 PC 연결 (처음 한 번)

```powershell
cd $HOME\boyee
git pull
powershell -ExecutionPolicy Bypass -File scripts\setup_all_schedules.ps1 -Only PerpBotControl,StrategyLab
scripts\run_perp_control.bat
scripts\run_strategy_lab.bat
```

- `run_perp_control.bat`이 드라이브에 `bot_control.json`·`bot_status.json`을 만들면 🤖 탭에 1분 안에 상태가 나옵니다. 이후엔 매시간 예약 작업이 다시 띄웁니다.
- `run_strategy_lab.bat`이 실험실 화면을 올립니다. 이후엔 매주 일요일 자동입니다.
- `구글 드라이브 권한이 없습니다`가 나오면 `.venv\Scripts\python.exe -m blogger_autopost auth`로 다시 로그인한 뒤 다시 실행하세요.

## 3. 공개 사이트에 🔒 실험실 탭 붙이기 (선택)

웹앱 주소를 GitHub 저장소 **Settings → Secrets and variables → Actions → Variables**에 `MARKET_LAB_URL`로 넣으면
공개 시장 대시보드에 '전략 실험실 🔒' 탭이 생기고, 누르면 이 웹앱의 실험실 탭이 열립니다. 주소가 공개 페이지에 보여도 웹앱이 '나만'이라 다른 사람은 열 수 없습니다.

## 🤖 자동 투자 탭

- **보이는 것:** PC 응답 시각(초록 = 5분 안, 빨강 = PC가 꺼졌거나 관리자가 멈춤), 상태, 위험 크기, 평가 잔고, 포지션, 최근 조작·거래.
- **버튼(1분 안에 PC가 처리):** ⏸ 새 진입 멈춤 · ▶ 다시 시작 · ⏹ 전부 정리하고 멈춤 · 위험 100·50·25%.
- **일부러 없는 것:** 위험을 늘리는 버튼, 배율 상한(10배)·잔고 하한(400달러) 바꾸기, API 키·출금. 이것들은 PC의 코드·`.env`에서만 바뀝니다.
- PC가 꺼져 있을 때 누른 버튼은 10분 안에 PC가 다시 켜질 때만 처리하고, 그보다 오래된 버튼은 버립니다.
- 텔레그램 명령은 `docs/PERP_BOT.md`의 '봇 조작'을 보세요.

## 코드를 다시 붙여 넣어야 하는 때

`webapp/invest/Code.gs` 또는 `index.html`이 바뀐 업데이트일 때만(PR에 '투자 웹앱 다시 붙여 넣기'라고 적습니다):
바뀐 파일 내용을 통째로 바꿔 붙여 넣고 저장 → **배포 → 배포 관리** → 연필(수정) → 버전: **새 버전** → **배포**.
('새 배포'를 누르면 주소가 바뀌니 꼭 '배포 관리'에서 고치세요.)
시장 대시보드·실험실·봇 상태 내용은 자동으로 새로 보이므로 할 일이 없습니다.

## 문제가 생기면

| 화면 | 할 일 |
|---|---|
| 시장 대시보드 탭이 비어 있음 | 인터넷 연결 확인 후 새로고침. 공개 사이트(https://bodung2.github.io/boyee/)가 직접 열리는지 확인 |
| '아직 집 PC의 봇 관리자가 연결되지 않았어요' | 2번의 `run_perp_control.bat` 실행. 웹앱을 PC와 다른 구글 계정으로 만들었다면 그 계정으로 다시 만들기 |
| '아직 집 PC가 전략 실험실 화면을 올리지 않았어요' | 2번의 `run_strategy_lab.bat` 실행 |
| '죄송합니다. 지금은 파일을 열 수 없습니다' | 휴대폰 브라우저에 구글 계정이 여러 개 로그인돼 있을 때 생깁니다. 다른 계정에서 로그아웃하거나 그 계정만 로그인한 창에서 열기 |
| 'Script function not found: …' | Code.gs를 예전 것으로 붙여 넣었거나 저장 후 '새 버전' 배포를 안 한 것. '코드를 다시 붙여 넣어야 하는 때' 순서대로 |
