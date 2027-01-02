"""블로그 글 종류(프로필)별 설정. 새 종류를 추가하려면 여기에 하나 더 등록한다."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Profile:
    name: str
    label: str
    write_skill: str
    factcheck_skill: str
    thumbnail_style: str        # "edu"(가운데 정렬) | "childhood"·"bold"(질문형·다크, 좌상단 고정 레이아웃) | "photo"(직접 찍은 사진 위 글씨)
    illustrations: bool         # AI 이미지(기본: Codex/ChatGPT 구독)로 본문 일러스트 생성
    extra_forbidden: tuple[str, ...] = ()
    # 레인별 블로그 카테고리(없으면 NAVER_CATEGORY_<프로필> 하나를 쓴다). 마지막 "*"는 나머지 레인.
    lane_categories: tuple[tuple[str, str], ...] = ()
    # 이웃 후보 추천(neighbors): 콘텐츠 관리 시트의 탭 이름, 비슷한 블로그를 찾는 기본 검색어
    neighbor_tab: str = ""
    neighbor_keywords: tuple[str, ...] = ()
    neighbor_audience: str = "학부모·교사"     # 이웃 후보를 고를 때 '같은 관심사의 독자'
    neighbor_owner: str = "교사 SR(꾸쓰쌤)"    # 이웃 추천 프롬프트에서 블로그 주인을 부르는 말
    neighbor_exclude: str = ""                 # 이웃 후보에서 더 빼야 할 블로그 유형
    min_sources: int = 10       # 구조 검증: 출처 최소 개수
    min_primary: int = 2        # 구조 검증: 1차 출처 최소 개수
    min_claims: int = 5         # 구조 검증: 검증 대상 사실 최소 개수
    auto_related: bool = False  # 글 끝 '함께 보면 좋은 글'이 비면 발행 이력에서 자동으로 채운다
    min_body_chars: int = 1500  # 구조 검증: 본문 최소 글자 수
    max_title: int = 100        # 구조 검증: 제목 최대 글자 수(모바일 홈피드에서 잘리지 않게 줄이는 블로그도 있다)
    use_persona: bool = True    # 교사 페르소나(꾸쓰) 파일을 글쓰기에 넘길지. 신원을 감추는 블로그는 False
    social: bool = True         # 블로그 발행 뒤 인스타·쓰레드 초안을 만들지
    title_pattern: str = ""     # 구조 검증: 제목이 이 정규식을 포함해야 한다(시황 글의 'M월 D일 시황' 등)
    off_topic: str = ""         # 구조 검증: 제목·주제가 이 정규식에 걸리면 다른 블로그 몫이라 쓰지 않는다
    off_topic_note: str = ""    # 그때 글쓰기에 돌려줄 설명
    lanes: str = ""             # 구조 검증: 이 프로필이 쓰는 레인(비면 제한 없음)
    lanes_note: str = ""        # 다른 레인이면 글쓰기에 돌려줄 설명
    same_blog_as: str = ""      # 다른 프로필과 같은 블로그에 올린다(블로그 주소·로그인 브라우저를 그 프로필 것으로)
    experience_notes: bool = False   # 블로그 주인의 경험 메모(persona/경험메모.txt)를 글쓰기에 넘길지
    photo_store: bool = False   # 사진 창고의 실제 사진을 골라 쓴다. 투자 블로그에는 켜지 않는다(글쓴이가 드러날 수 있음)
    max_illustrations: int = 9  # 본문 AI 그림 최대 장수(ILLUSTRATION_COUNT와 둘 중 작은 값)
    formats: bool = False       # 글 형식(F1~F4)을 골라 쓰는 블로그: 형식별 뼈대 검사, 긴 문단 나누기(naver_autopost/formats.py)
    dedupe_days: int = 0        # 이 일수 안에 자동 발행한 글과 사실상 같은 주제면 발행 전에 막는다(0이면 안 봄)
    photos: bool = False        # 블로그 주인이 직접 찍은 사진(places_inbox 폴더)으로 쓰는 글. 새 폴더가 있는 날만 발행
    worksheet: bool = False     # 글 쓰기 전에 무료 활동지 한 세트(worksheets 패키지)를 먼저 만들어 그 나눔글을 쓴다
    summary_card: bool = True   # 본문에 요약 카드([[IMAGE:card]])를 넣는다(직관형 나눔글은 넣지 않음)


PROFILES: dict[str, Profile] = {
    "edu": Profile(
        name="edu", label="교육 정책",
        write_skill="edu-auto-post", factcheck_skill="edu-auto-factcheck",
        thumbnail_style="edu", illustrations=True,
        # 2026-11-22 블로그 주인 결정: A·C·E는 '교육 정책 인사이트', B는 '교직 꿀팁', D(초·중·고 학부모)는 '교육정보'
        lane_categories=(("B", "교직 꿀팁"), ("D", "교육정보"), ("*", "교육 정책 인사이트")),
        # 유아(영유아·유치원·어린이집) 주제는 유아 블로그 몫이다(같은 독자를 두 블로그가 나눠 갖지 않게)
        off_topic=r"유아|유치원|어린이집|영유아|누리과정",
        off_topic_note="유아(영유아·유치원·어린이집·누리과정) 주제는 유아 블로그가 씁니다. 초·중·고 주제로 바꾸세요",
        # 교직 실무(B)는 '교직 꿀팁' 매일 글(edu_series)이 따로 쓴다(2027-01-02부터 매일, 그 전에는 월·수·금 시리즈)
        lanes="ACDE",
        lanes_note="교직 실무(B)는 '교직 꿀팁' 매일 글이 따로 씁니다. A·C·D·E 갈래 주제로 바꾸세요",
        neighbor_tab="교육 이웃 후보",
        neighbor_keywords=("교육정책", "고교학점제", "초등 교사", "교직 생활", "학부모 교육정보",
                           "경기도교육청", "수업 나눔", "교사 연수", "초등 학부모", "2022 개정 교육과정"),
    ),
    # 교육 블로그 '교직 꿀팁'(교직 실무, B 레인): 매일 한 편 더(2027-01-02 블로그 주인 결정 — 월·수·금 '저경력 교사 필수'
    # 시리즈는 검색 유입이 거의 없어 접고, 교사가 실제로 검색하는 실무 주제를 검색어형 제목으로 매일 쓴다).
    # 프로필 이름·발행 이력(published_edu_series.json)은 그대로 둔다. 규정 수치를 다루므로 1차 출처 기준을 올리고
    # 더 엄격한 팩트체크 스킬을 쓴다. 같은 블로그(교육)·같은 로그인 브라우저를 쓴다.
    "edu_series": Profile(
        name="edu_series", label="교직 꿀팁",
        write_skill="edu-series-post", factcheck_skill="edu-series-factcheck",
        thumbnail_style="edu_scene", illustrations=True,   # 2026-11-23: 투자 블로그처럼 본문 그림 위에 글씨
        lane_categories=(("*", "교직 꿀팁"),),
        off_topic=r"유아|유치원|어린이집|영유아|누리과정",
        off_topic_note="유아 주제는 유아 블로그가 씁니다. 초·중·고 교사 실무 주제로 바꾸세요",
        # 제목은 교사가 실제로 치는 검색어로 시작한다(스킬이 정한다). 시리즈 번호 형식은 2027-01-02에 없앴다.
        max_title=50,
        min_sources=10, min_primary=4, min_claims=8,
        social=False, same_blog_as="edu",
    ),
    "childhood": Profile(
        name="childhood", label="유아교육",
        write_skill="childhood-auto-post", factcheck_skill="childhood-auto-factcheck",
        thumbnail_style="childhood", illustrations=True,
        # 발달 안전 가드레일 + 겸직 허가 전 판매 링크 금지(early-childhood-insight-extraction)
        extra_forbidden=(
            "정상/지연", "통과해야", "못하면 발달", "smartstore.naver.com", "coupang.com",
            "구매 링크", "구매하기", "K-DST 문항", "ASQ 문항",
            "모든 선택에는 장단점", "정리해 봅니다",       # 글마다 되풀이되던 틀 문구(2027-01 중간정산)
        ),
        experience_notes=True,   # 정보글에 사람 냄새: 주인이 적은 진짜 경험만 골라 쓴다(2027-01 중간정산)
        photo_store=True, max_illustrations=1,    # 2027-01 블로그 주인 결정: AI 그림은 1장까지, 나머지는 실제 사진
        formats=True, min_body_chars=1200,    # 질문에 답하고 끝내는 짧은 글을 분량 때문에 버리지 않는다
        dedupe_days=60,     # 11~12월에 같은 주제를 3~4주 만에 다시 쓴 일이 네 번(다시 쓴 글이 덜 읽힘)
        neighbor_tab="유아 이웃 후보",
        neighbor_keywords=("누리과정", "유아 발달", "유치원 놀이", "초등 입학 준비", "한글 떼기",
                           "유아 수학 놀이", "엄마표 놀이", "유아 독서", "유아 활동지", "어린이집 생활"),
    ),
    # 아이와 가볼 곳: 블로그 주인이 아이들과 직접 다녀온 장소를 직접 찍은 사진 + 메모로 소개한다(유아 블로그에 올림).
    # places_inbox\<장소 이름>\ 폴더에 사진과 메모.txt를 넣어 두면 그날 저녁 한 편 발행하고 폴더를 _발행됨으로 옮긴다.
    # 경험은 메모에 적힌 것만 쓴다(AI 티가 안 나는 글의 핵심). 사진은 위치 정보를 지우고 얼굴을 흐려서 올린다.
    "place": Profile(
        name="place", label="아이와 가볼 곳",
        write_skill="childhood-place-post", factcheck_skill="childhood-place-factcheck",
        thumbnail_style="photo", illustrations=False, photos=True,
        extra_forbidden=(
            "정상/지연", "통과해야", "못하면 발달", "smartstore.naver.com", "coupang.com",
            "구매 링크", "구매하기",
            "우리 동네", "집 근처", "집에서 차로", "집에서 걸어서",     # 사는 곳이 드러나지 않게
            "확인하지 못했", "열리지 않아", "기사 기준",                  # 자료 조사 과정을 본문에 쓰지 않게(AI 티)
        ),
        min_sources=2, min_primary=1, min_claims=3, min_body_chars=1200, max_title=45,
        social=False, same_blog_as="childhood",   # 함께 보면 좋은 글은 스킬이 직접 고른다
    ),
    # 무료 활동지 나눔(2026-11-22 블로그 주인 결정, 주 3회): 유아 블로그에 1~2장짜리 무료 활동지와 나눔글을 올린다.
    # 활동지는 worksheets 패키지가 먼저 만든다(설계 → 원화 보관함의 그림 재사용·없는 것만 새로 → 코드로 그리기 →
    # Claude 검수 → 드라이브 공유 링크). 판매 링크·구매 표현은 겸직 허가 전까지 금지(무료 나눔만).
    "worksheet": Profile(
        name="worksheet", label="무료 활동지",
        write_skill="worksheet-post", factcheck_skill="worksheet-factcheck",
        thumbnail_style="childhood", illustrations=False, worksheet=True, summary_card=False,
        extra_forbidden=(
            "정상/지연", "통과해야", "못하면 발달", "smartstore.naver.com", "coupang.com", "kmong.com",
            "크몽", "구매 링크", "구매하기", "판매 중", "결제",
        ),
        # 블로그 주인이 직접 올리던 나눔글과 같은 형식: [유아 무료 활동지 나눔] 제목, 직관형 본문, PDF 첨부파일
        title_pattern=r"^\[유아 무료 활동지 나눔\]",
        min_sources=1, min_primary=0, min_claims=1, min_body_chars=500, max_title=45,
        social=False, same_blog_as="childhood",
    ),
    # 투자 블로그: 티스토리 '숫자로 보는 한국'(stats-auto-post)의 '통념 × 공식 숫자' 방식을 돈·부동산·일상 주제로 옮긴 글.
    # 홈피드·검색 유입용 후킹 제목/썸네일. 글쓴이 신원(교사)은 드러내지 않는다.
    "invest": Profile(
        name="invest", label="돈·생활 숫자",
        write_skill="invest-auto-post", factcheck_skill="invest-auto-factcheck",
        thumbnail_style="bold", illustrations=True,
        extra_forbidden=(
            "매수 추천", "매도 추천", "종목 추천", "지금 사야", "무조건 오른다", "수익 보장", "원금 보장",
            "리딩방", "목표주가", "집값 무조건", "지금이 매수 타이밍", "현직 교사", "교사인 제가", "저는 교사", "우리 반",   # 신원 노출 방지
        ),
        min_sources=6, use_persona=False, social=False, max_title=28, auto_related=True, min_body_chars=3000,
        # 이웃 추천: 신원(교사)을 드러내지 않는 블로그라 주인을 중립적으로 부른다
        neighbor_tab="투자 이웃 후보",
        neighbor_keywords=("재테크", "연봉 실수령액", "청약", "내집마련", "국민연금", "연말정산",
                           "가계부", "절약", "부동산 통계", "경제 공부"),
        neighbor_audience="재테크·내집마련·연금에 관심 있는 직장인",
        neighbor_owner="블로그 주인",
        neighbor_exclude="리딩방·종목 추천·유료 회원 모집·코인 홍보·대출 중개 블로그",
    ),
    # 매일 시황: 투자 블로그에 하루 한 편 더. 글감은 시장 대시보드의 오늘 요약(brief.json) + 그날의 공식 발표·뉴스.
    # 제목은 반드시 'M월 D일 시황'으로 시작한다(대시보드 '시황 기록'이 이 제목으로 날짜별 링크를 붙인다).
    "market": Profile(
        name="market", label="매일 시황",
        write_skill="market-auto-post", factcheck_skill="market-auto-factcheck",
        thumbnail_style="bold", illustrations=False,
        extra_forbidden=(
            "매수 추천", "매도 추천", "종목 추천", "지금 사야", "지금 팔아야", "무조건 오른다", "수익 보장", "원금 보장",
            "리딩방", "목표주가", "지금이 매수 타이밍", "현직 교사", "교사인 제가", "저는 교사", "우리 반",
        ),
        min_sources=4, use_persona=False, social=False, max_title=40, auto_related=True, min_body_chars=1800,
        title_pattern=r"^\d{1,2}월 \d{1,2}일 시황",
        same_blog_as="invest",
        neighbor_tab="", neighbor_owner="블로그 주인",
    ),
}

DEFAULT_PROFILE = "childhood"


def get(name: str) -> Profile:
    try:
        return PROFILES[name]
    except KeyError:
        raise SystemExit(f"알 수 없는 프로필: {name} (가능: {', '.join(PROFILES)})")
