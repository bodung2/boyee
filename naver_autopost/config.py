"""설정: 프로젝트 루트의 .env 파일과 환경변수에서 읽는다."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from . import profiles
from .profiles import Profile

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """.env를 읽는다. 같은 키가 여러 번 있으면 값이 채워진 마지막 줄을 쓴다
    (예시의 빈 줄 아래에 키를 한 줄 더 적어도 동작하도록). 시스템 환경변수가 있으면 그것이 우선."""
    if not path.exists():
        return
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'").strip()
        if value or key not in values:
            values[key] = value
    for key, value in values.items():
        if not os.environ.get(key):
            os.environ[key] = value


def _bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


@dataclass
class Config:
    profile: Profile
    blog_id: str
    category: str
    browser_channel: str
    headless: bool
    profile_dir: Path
    output_dir: Path
    history_file: Path
    data_dir: Path
    log_dir: Path
    claude_bin: str
    claude_model: str          # 글쓰기·Claude 팩트체크
    claude_model_light: str    # ChatGPT 지적 반영·소셜 초안(단순 작업)
    generate_timeout: int
    max_attempts: int
    openai_api_key: str
    image_backend: str
    gemini_api_key: str
    gemini_image_model: str
    factcheck_backend: str
    codex_bin: str
    codex_args: str
    codex_model: str
    codex_effort: str          # 팩트체크 추론 강도(low/medium/high), 비우면 Codex 기본값
    codex_timeout: int
    codex_image_timeout: int
    openai_image_model: str
    openai_image_size: str
    openai_image_quality: str
    openai_factcheck_model: str
    gpt_factcheck: bool
    gpt_check_rounds: int
    illustration_count: int
    infographic: bool
    infographic_skill: str
    infographic_timeout: int
    social_draft: bool
    social_account: str
    threads_token: str
    threads_user_id: str
    threads_with_image: bool
    instagram_token: str
    instagram_user_id: str
    instagram_api_version: str
    imgbb_api_key: str
    style_mode: str
    limit_wait_max_min: int
    retry_time: str
    telegram_bot_token: str
    telegram_chat_id: str
    places_inbox: Path = ROOT / "places_inbox"   # 장소 글: 사진·메모 폴더를 넣는 곳(사진 프로필만 씀)

    def category_for(self, lane: str | None) -> str:
        """글의 레인에 맞는 블로그 카테고리. .env의 NAVER_CATEGORY_<프로필>_<레인>이 있으면 그것을 쓴다."""
        lane = (lane or "").strip().upper()[:1]
        name = self.profile.name.upper()
        if self.profile.lane_categories:
            override = os.environ.get(f"NAVER_CATEGORY_{name}_{lane}") if lane else None
            if override:
                return override.strip()
            table = dict(self.profile.lane_categories)
            return (table.get(lane) or os.environ.get(f"NAVER_CATEGORY_{name}") or table.get("*", "")).strip()
        return self.category

    @classmethod
    def load(cls, profile_name: str = profiles.DEFAULT_PROFILE) -> "Config":
        _load_dotenv(ROOT / ".env")
        env = os.environ.get
        profile = profiles.get(profile_name)
        data_dir = Path(env("DATA_DIR", str(ROOT / "data")))
        # 같은 블로그에 올리는 프로필(시황 → 투자): 따로 적지 않으면 그 블로그의 주소·로그인 브라우저를 쓴다
        base = profile.same_blog_as.upper()
        own = profile.name.upper()
        # 로그인 브라우저는 블로그(네이버 계정)마다 하나: 같은 블로그에 올리는 프로필은 그 블로그 것을 같이 쓴다
        blog_of = profile.same_blog_as or profile.name
        is_default_blog = blog_of == profiles.DEFAULT_PROFILE

        def per_blog(key: str) -> str | None:
            return env(f"{key}_{own}") or (env(f"{key}_{base}") if base else None)
        return cls(
            profile=profile,
            blog_id=(per_blog("NAVER_BLOG_ID") or env("NAVER_BLOG_ID", "")).strip(),
            category=(env(f"NAVER_CATEGORY_{own}") or {"market": "매일 시황", "place": "아이와 가볼 곳",
                                                       "worksheet": "유아 교육자료"}.get(profile.name)
                      or env("NAVER_CATEGORY", "")).strip(),
            browser_channel=env("BROWSER_CHANNEL", "chrome").strip(),
            headless=_bool("HEADLESS", False),
            # 네이버 계정마다 자동화용 크롬 저장 공간을 따로 둔다(로그인 충돌 방지).
            profile_dir=Path(per_blog("BROWSER_PROFILE_DIR")
                             or (env("BROWSER_PROFILE_DIR") if is_default_blog else None)
                             or str(ROOT / (".browser-profile" if is_default_blog else f".browser-profile-{blog_of}"))),
            output_dir=Path(env("OUTPUT_DIR", str(ROOT / "output"))) / profile.name,
            history_file=data_dir / f"published_{profile.name}.json",
            data_dir=data_dir,
            log_dir=Path(env("LOG_DIR", str(ROOT / "logs"))),
            claude_bin=env("CLAUDE_BIN", "claude").strip(),
            # 비용 절약: 글쓰기·팩트체크는 sonnet, 단순 작업은 haiku(Claude Code 모델 별칭 = 최신 버전)
            claude_model=(env("CLAUDE_MODEL") or "sonnet").strip(),
            claude_model_light=(env("CLAUDE_MODEL_LIGHT") or "haiku").strip(),
            generate_timeout=int(env("GENERATE_TIMEOUT_SEC", "3600")),
            max_attempts=int(env("MAX_ATTEMPTS", "2")),
            openai_api_key=env("OPENAI_API_KEY", "").strip(),
            image_backend=env("IMAGE_BACKEND", "codex").strip().lower(),
            gemini_api_key=env("GEMINI_API_KEY", "").strip(),
            gemini_image_model=env("GEMINI_IMAGE_MODEL", "gemini-3.1-flash-image").strip(),
            factcheck_backend=env("FACTCHECK_BACKEND", "codex").strip().lower(),
            codex_bin=env("CODEX_BIN", "codex").strip(),
            codex_args=env("CODEX_ARGS", "").strip(),
            codex_model=env("CODEX_MODEL", "").strip(),
            codex_effort=(env("CODEX_REASONING_EFFORT") or "medium").strip(),
            codex_timeout=int(env("CODEX_TIMEOUT_SEC", "1200")),
            codex_image_timeout=int(env("CODEX_IMAGE_TIMEOUT_SEC", "360")),
            openai_image_model=env("OPENAI_IMAGE_MODEL", "gpt-image-2").strip(),
            openai_image_size=env("OPENAI_IMAGE_SIZE", "1536x864").strip(),
            openai_image_quality=env("OPENAI_IMAGE_QUALITY", "medium").strip(),
            openai_factcheck_model=env("OPENAI_FACTCHECK_MODEL", "gpt-5.5").strip(),
            gpt_factcheck=_bool("GPT_FACTCHECK", True),
            gpt_check_rounds=max(1, int(env("GPT_CHECK_ROUNDS", "2"))),
            illustration_count=int(env("ILLUSTRATION_COUNT", "2")),
            infographic=(_bool("INFOGRAPHIC", True) and not profile.photos    # 사진 글·활동지 나눔글에는 인포그래픽을 넣지 않는다
                         and not profile.worksheet),
            infographic_skill=env("INFOGRAPHIC_SKILL", "onepage").strip(),
            infographic_timeout=int(env("INFOGRAPHIC_TIMEOUT_SEC", "900")),
            # 소셜 계정은 블로그마다 따로: THREADS_ACCESS_TOKEN_EDU / THREADS_ACCESS_TOKEN_CHILDHOOD …
            # (다른 계정에 잘못 올라가지 않도록 프로필 이름이 붙은 값만 읽는다)
            social_draft=_bool("SOCIAL_DRAFT", True) and profile.social,
            social_account=(env(f"SOCIAL_ACCOUNT_{profile.name.upper()}") or "").strip(),
            threads_token=(env(f"THREADS_ACCESS_TOKEN_{profile.name.upper()}") or "").strip(),
            threads_user_id=(env(f"THREADS_USER_ID_{profile.name.upper()}") or "").strip(),
            threads_with_image=_bool("THREADS_WITH_IMAGE", True),
            instagram_token=(env(f"INSTAGRAM_ACCESS_TOKEN_{profile.name.upper()}") or "").strip(),
            instagram_user_id=(env(f"INSTAGRAM_USER_ID_{profile.name.upper()}") or "").strip(),
            instagram_api_version=env("INSTAGRAM_API_VERSION", "v23.0").strip(),
            imgbb_api_key=env("IMGBB_API_KEY", "").strip(),
            style_mode=env("STYLE_MODE", "native").strip().lower(),
            limit_wait_max_min=int(env("CLAUDE_LIMIT_WAIT_MAX_MIN", "330")),
            # 아침 발행이 막히면 이 시각에 예약 작업이 한 번 더 돌린다(setup_windows.ps1 -RetryTime과 같게). off면 끔
            # 기본값: 교육 11:00(06:00 발행), 교직 꿀팁 20:30(16:30 발행), 유아 15:00(12:00 발행), 투자 10:00(07:00 발행), 시황 19:30(17:30 발행)
            retry_time=(env(f"RETRY_TIME_{profile.name.upper()}")
                        or {"childhood": "15:00", "invest": "10:00", "market": "19:30", "place": "off",
                            "worksheet": "off", "edu_series": "20:30"}.get(profile.name, "11:00")).strip(),
            telegram_bot_token=env("TELEGRAM_BOT_TOKEN", "").strip(),
            telegram_chat_id=env("TELEGRAM_CHAT_ID", "").strip(),
            places_inbox=Path(env("PLACES_INBOX") or str(ROOT / "places_inbox")),
        )
