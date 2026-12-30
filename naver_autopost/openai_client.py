"""ChatGPT 교차 팩트체크(와 선택적 OpenAI 이미지 생성).

팩트체크 기본 경로는 Codex CLI(`codex exec`)다. "Sign in with ChatGPT"로 로그인하면 API 결제 없이
ChatGPT 구독 사용량으로 돈다. Codex를 쓸 수 없을 때 OPENAI_API_KEY가 있으면 OpenAI API로 넘어간다.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from .config import Config
from .content import IMAGE_MARKER, html_to_text
from .errors import ExternalAccountError

log = logging.getLogger(__name__)
API = "https://api.openai.com/v1"


class OpenAIError(RuntimeError):
    pass


class OpenAIAccountError(OpenAIError, ExternalAccountError):
    """키·잔액·권한 문제. 다시 시도해도 소용없으므로 바로 멈추고 알린다."""


_ACCOUNT_CODES = ("insufficient_quota", "credit_balance_exhausted", "billing", "invalid_api_key",
                  "must be verified", "organization")


def _post(cfg: Config, path: str, payload: dict, timeout: int) -> dict:
    if not cfg.openai_api_key:
        raise OpenAIError(".env에 OPENAI_API_KEY가 없습니다")
    req = urllib.request.Request(
        f"{API}{path}", data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {cfg.openai_api_key}", "Content-Type": "application/json"},
    )
    last: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:500]
            if e.code in (401, 403) or (e.code == 429 and any(c in body for c in _ACCOUNT_CODES[:3])):
                raise OpenAIAccountError(f"OpenAI 계정 문제(HTTP {e.code}) — 키·충전 잔액·조직 인증을 확인하세요: {body}") from e
            if e.code in (429, 500, 502, 503, 504) and attempt < 2:
                last = OpenAIError(f"HTTP {e.code}: {body}")
                time.sleep(10 * (attempt + 1))
                continue
            raise OpenAIError(f"HTTP {e.code}: {body}") from e
        except (urllib.error.URLError, TimeoutError) as e:
            last = e
            time.sleep(10 * (attempt + 1))
    raise OpenAIError(f"OpenAI 요청 실패: {last}")


# ---------------------------------------------------------------- 이미지

NO_TEXT = (" Absolutely no text, no letters, no numbers, no captions, no signage, no logos, no watermark anywhere"
           " in the image.")


def generate_image(cfg: Config, prompt: str, out: Path) -> Path:
    payload = {
        "model": cfg.openai_image_model,
        "prompt": prompt.strip() + NO_TEXT,
        "size": cfg.openai_image_size,
        "quality": cfg.openai_image_quality,
        "n": 1,
    }
    try:
        data = _post(cfg, "/images/generations", payload, timeout=300)
    except OpenAIError as e:
        # 임의 해상도를 지원하지 않는 모델이면 표준 가로형으로 다시 시도한다.
        if "size" in str(e).lower() and payload["size"] != "1536x1024":
            log.warning("이미지 크기 %s 거부됨 → 1536x1024로 재시도", payload["size"])
            payload["size"] = "1536x1024"
            data = _post(cfg, "/images/generations", payload, timeout=300)
        else:
            raise
    b64 = (data.get("data") or [{}])[0].get("b64_json")
    if not b64:
        raise OpenAIError(f"이미지 응답에 b64_json이 없습니다: {str(data)[:300]}")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(base64.b64decode(b64))
    return out


# ---------------------------------------------------------------- 팩트체크

FACTCHECK_INSTRUCTIONS = """너는 한국 교육 분야 팩트체커다. 아래 네이버 블로그 글은 사람 검토 없이 자동 발행될 예정이다.
웹 검색으로 1차 출처(정부·교육청·법령·공식 보고서·국제기구)를 직접 찾아, 글 속의 모든 수치·날짜·고시/법령·제도명·기관명·발달 관련 사실 진술을 하나씩 검증하라.
{extra}
규칙 — **확실히 틀린 것만** 지적한다:
- issues에는 신뢰 출처 원문과 **명백히 어긋나는** 사실만 넣는다(수치·날짜·명칭이 다름, 없는 제도·결정을 있다고 씀,
  출처 표기가 그 자료 내용과 다름). 반드시 올바른 값과, 그 값이 적힌 근거 URL을 함께 적는다.
- 원문(첨부 파일·법령안 등)을 열지 못했거나 찾지 못해 **확인만 안 된** 사실은 지적하지 않는다(summary에 개수만 적는다).
- 의견·해석·표현·문체, 더 정확하게 쓸 수 있다는 제안, 사소한 반올림·띄어쓰기는 지적하지 않는다.
- 글쓴이(현직 초등교사·두 아이 아빠) 본인의 경험·생각을 1인칭으로 쓴 문장("저는 ~했어요", "제 생각에는")은
  웹으로 검증할 대상이 아니므로 지적하지 않는다. 그 문장 안에 들어 있는 일반 사실(제도·수치)만 검증한다.
- 확신이 없으면 지적하지 않는다(근거 URL 없는 지적 금지).

오직 아래 JSON 하나만 출력하라(코드블록 없이):
{{"verdict": "pass" | "fix",
  "checked": 검증한 사실 수,
  "issues": [{{"text": "본문 속 문제 문장(그대로)", "problem": "무엇이 틀렸나", "correction": "고친 문장 또는 '삭제'", "evidence_url": "https://..."}}],
  "summary": "한 줄 요약"}}
verdict 기준: 확실히 틀린 사실이 없으면 pass, 하나라도 있으면 fix."""

CHILDHOOD_EXTRA = """추가로 유아 발달 안전 기준을 점검하라: '정상/지연' 진단·판정 표현, 'N세면 ~해야/통과' 식 기준 제시, K-DST·ASQ 등 검사 문항 복제,
조바심 조장, 판매·구매 링크가 있으면 issues에 포함하고 correction에 안전한 표현을 제시하라."""


INVEST_EXTRA = """이 글은 돈·부동산·생활비 통계 글이다. 평균/중앙값, 가구/개인, 총자산/순자산, 명목/실질, %/%p, 기준 시점 혼동과
직접 계산한 값(배수·증감률·상위 %)을 특히 확인하라. 특정 종목·상품·단지 매수/매도 권유, 수익·원금 보장, 집값 전망 단정 표현이 있으면 issues에 포함하라."""

MARKET_EXTRA = """이 글은 매일 시황 글이다. 출처가 '시장 대시보드 오늘 요약'(brief.json)인 숫자(200일선 위 비율, 지도 칸별 종목 수,
섹터 사분면, 거래대금 몇 배, 하락 위험 신호의 상태와 과거 비율 등)는 블로그 주인이 공개 시세로 직접 계산한 값이라 Claude 검수가 그 파일과 따로 대조한다.
그 숫자는 웹에서 같은 값을 못 찾았다는 이유로 지적하지 말고, 서로 모순될 때만 지적하라. 대신 지수 종가·등락률, 공식 발표·기업 실적 숫자,
다가오는 일정(금통위·FOMC·CPI 등) 날짜, 근거 없는 인과 설명('A 때문에 B'), 종목 매수/매도 권유를 특히 확인하라."""

PLACE_EXTRA = """이 글은 블로그 주인이 아이들과 직접 다녀온 장소를 소개하는 후기다. 방문한 날의 경험·아이 반응·느낌·대기 시간 같은
1인칭 문장은 검증 대상이 아니다(지적하지 않는다). 대신 운영시간·휴관일·요금·할인 대상·예약 방법·주차·주소·시설 이름·대상 연령 같은
장소 정보를 공식 홈페이지 기준으로 확인하라. 방문 뒤 바뀐 요금·운영시간, 문을 닫거나 이전한 시설은 반드시 지적하라. 특별전·행사·프로그램은 이름·기간·대상 연령을 확인하고, 오늘 기준 이미 끝난 행사를 지금 하는 것처럼 쓴 문장도 지적하라."""


def _output_text(resp: dict) -> str:
    if resp.get("output_text"):
        return resp["output_text"]
    parts = []
    for item in resp.get("output", []):
        if item.get("type") == "message":
            for c in item.get("content", []):
                if c.get("type") == "output_text":
                    parts.append(c.get("text", ""))
    return "\n".join(parts)


def _extract_json(text: str) -> dict:
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        raise OpenAIError(f"ChatGPT 응답에서 JSON을 찾지 못했습니다: {text[:300]}")
    return json.loads(text[start:end + 1])


def _article(post: dict) -> str:
    body = html_to_text(IMAGE_MARKER.sub("", post["body_html"]))
    return (
        f"[제목] {post['title']}\n"
        f"[썸네일 문구] {json.dumps(post.get('thumbnail', {}), ensure_ascii=False)}\n"
        f"[요약 카드] {json.dumps(post.get('card', {}), ensure_ascii=False)}\n"
        f"[글쓴이가 제시한 출처]\n" + "\n".join(
            f"- {s.get('publisher', '')} | {s.get('title', '')} | {s.get('date', '')} | {s.get('url', '')}"
            for s in post.get("sources", [])
        ) + f"\n\n[본문]\n{body}"
    )


def _instructions(cfg: Config) -> str:
    extra = {"childhood": CHILDHOOD_EXTRA, "invest": INVEST_EXTRA, "market": MARKET_EXTRA,
             "place": PLACE_EXTRA, "worksheet": CHILDHOOD_EXTRA}.get(cfg.profile.name, "")
    return FACTCHECK_INSTRUCTIONS.format(extra=extra)


def _checked(result: dict, backend: str) -> dict:
    result.setdefault("issues", [])
    if result.get("verdict") not in ("pass", "fix", "fail"):
        raise OpenAIError(f"알 수 없는 verdict: {result.get('verdict')} ({result.get('summary', '')})")
    log.info("ChatGPT 팩트체크(%s): %s, 지적 %d건", backend, result["verdict"], len(result["issues"]))
    return result


def factcheck_api(cfg: Config, post: dict) -> dict:
    payload = {
        "model": cfg.openai_factcheck_model,
        "tools": [{"type": "web_search"}],
        "instructions": _instructions(cfg),
        "input": _article(post),
    }
    resp = _post(cfg, "/responses", payload, timeout=900)
    return _checked(_extract_json(_output_text(resp)), f"API {cfg.openai_factcheck_model}")


# ---------------------------------------------------------------- Codex CLI (ChatGPT 구독)

class CodexUnavailable(OpenAIError):
    """Codex를 쓸 수 없음(미설치·미로그인·사용 한도·웹 검색 불가)."""


CODEX_SEARCH_NOTE = """
[실행 조건] 반드시 웹 검색 도구로 출처 원문을 직접 확인하라. 웹 검색 도구 자체를 쓸 수 없는 환경일 때만 검증하지 말고
{"verdict": "error", "summary": "no web search"} 만 출력하라(일부 원문을 못 연 것은 error가 아니다 — 지적하지 않는다).
파일을 만들거나 명령을 실행하지 말 것."""

# 설치된 Codex 버전마다 웹 검색 켜는 옵션 위치가 달라 차례로 시도한다(.env의 CODEX_ARGS가 있으면 그것만 쓴다).
CODEX_SEARCH_VARIANTS = (
    ("exec", "--search"),
    ("--search", "exec"),
    ("exec", "-c", "tools.web_search=true"),
)
_CLI_USAGE_ERROR = re.compile(r"unexpected argument|unrecognized|Usage:", re.I)
_LOGIN_OR_LIMIT = re.compile(r"not logged in|login|usage limit|rate limit|quota|401|unauthorized|"
                            r"out of credits|credit|refill|billing", re.I)


def _codex_variants(cfg: Config) -> list[tuple[str, ...]]:
    if cfg.codex_args:
        args = tuple(shlex.split(cfg.codex_args))
        return [args if "exec" in args else ("exec", *args)]
    return list(CODEX_SEARCH_VARIANTS)


_ERROR_LINE = re.compile(r"error|failed|limit|disconnected|timed out|unauthorized|refused", re.I)
# 사용자 Codex 설정에 붙은 MCP 서버(OAuth) 연결 실패 줄. 12/25~29 알림이 이 줄로만 채워져 진짜 원인이 안 보였다.
_MCP_NOISE = re.compile(r"rmcp::|AuthRequired|www_authenticate|resource_metadata", re.I)


def no_mcp_args() -> list[str]:
    """자동 글쓰기·팩트체크·그림은 사용자가 Codex에 붙인 MCP 서버를 쓰지 않는다.
    그 서버의 로그인이 끝나면 Codex 실행이 통째로 실패할 수 있어 끈다(CODEX_KEEP_MCP=1이면 그대로 둔다)."""
    return [] if os.environ.get("CODEX_KEEP_MCP", "").strip() in ("1", "true") else ["-c", "mcp_servers={}"]


def _codex_error_detail(cfg: Config, proc: subprocess.CompletedProcess) -> str:
    """Codex는 진행 기록 전체를 stderr로 내보내므로 끝부분만으로는 원인이 안 보인다.
    전체 출력을 logs/codex_last_error.log에 남기고, 오류로 보이는 줄만 골라 돌려준다."""
    out = f"--- stdout ---\n{proc.stdout or ''}\n--- stderr ---\n{proc.stderr or ''}"
    try:
        cfg.log_dir.mkdir(parents=True, exist_ok=True)
        (cfg.log_dir / "codex_last_error.log").write_text(out, encoding="utf-8")
    except OSError:
        pass
    lines: list[str] = []
    for ln in out.splitlines():
        ln = ln.strip()
        # Codex가 되풀이해 보여 주는 우리 지시문(verdict JSON 예시 등)은 오류가 아니다
        if not _ERROR_LINE.search(ln) or len(ln) >= 400 or '"verdict"' in ln or ln in lines:
            continue
        lines.append(ln)
    real = [ln for ln in lines if not _MCP_NOISE.search(ln)]
    if real:
        lines = real
    else:
        lines = [ln[:160] for ln in lines]
    return (" | ".join(lines[-3:]) or (proc.stderr or "").strip()[-300:]) + " (전체: logs/codex_last_error.log)"


# 12/21·12/29: 계정에서 모델이 빠지면 "The '<모델>' model is not supported when using Codex with a ChatGPT
# account"(model_not_found)로 모든 Codex 작업이 실패했다. 그때는 계정이 쓸 수 있는 모델 목록에서 하나를 고른다.
MODEL_UNSUPPORTED = re.compile(r"model is not supported|model_not_found|model_not_in_accessible_catalog|"
                               r"unsupported model", re.I)


def _codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def catalog_models() -> list[str]:
    """Codex가 계정에 맞춰 받아 둔 모델 목록(CODEX_HOME/models_cache.json)의 이름들. 앞쪽일수록 우선."""
    found: list[tuple[float, int, str]] = []

    def walk(node):
        if isinstance(node, dict):
            slug = node.get("slug")
            hidden = str(node.get("visibility", "")).lower() in ("hide", "hidden", "none")
            if isinstance(slug, str) and slug and not hidden:
                pri = node.get("priority")
                found.append((pri if isinstance(pri, (int, float)) else 1e9, len(found), slug))
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    for path in sorted(_codex_home().glob("models*.json")):
        try:
            walk(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    names: list[str] = []
    for _, _, slug in sorted(found):
        if slug not in names:
            names.append(slug)
    return names


# 한 번 실행(블로그 한 편) 안에서 알게 된 '안 되는 모델'·'되는 모델'. 12/30: 목록 첫 모델도 계정에 없어
# 그림은 매번 같은 실패를 되풀이했다. 되는 모델을 찾으면 글쓰기·팩트체크·그림 모두 그 모델을 바로 쓴다.
_BAD_MODELS: set[str] = set()
_GOOD_MODEL = ""


def remember_model(model: str, ok: bool) -> None:
    global _GOOD_MODEL
    if not model:
        return
    if ok:
        _GOOD_MODEL = model
    else:
        _BAD_MODELS.add(model)
        if _GOOD_MODEL == model:
            _GOOD_MODEL = ""


def usable_model(model: str) -> str:
    """이미 안 된다고 알게 된 모델이면, 이번 실행에서 된 모델로 바꿔 준다."""
    return _GOOD_MODEL if model in _BAD_MODELS and _GOOD_MODEL else model


def pick_fallback_model(bad: str, tried: set[str] | None = None) -> str:
    """쓸 수 없던 모델(bad) 대신 쓸 모델. 이번 실행에서 된 모델 → CODEX_FALLBACK_MODEL → 계정 모델 목록 순."""
    skip = {bad, *(tried or set()), *_BAD_MODELS}
    for m in [_GOOD_MODEL, (os.environ.get("CODEX_FALLBACK_MODEL") or "").strip(), *catalog_models()]:
        if m and m not in skip:
            return m
    return ""


def _bad_model(detail: str, current: str) -> str:
    m = re.search(r"The '([^']+)' model is not supported", detail)
    return m.group(1) if m else current


def run_codex(cfg: Config, prompt: str, cwd: Path | None = None, sandbox: str = "read-only",
              timeout: int | None = None, images: list[Path] | None = None) -> str:
    """Codex CLI를 웹 검색을 켜고 실행해 마지막 답변을 돌려준다.
    기본은 읽기 전용 임시 폴더. cwd·sandbox="workspace-write"를 주면 그 폴더에 파일을 쓸 수 있다.
    images를 주면 그 그림들을 첫 메시지에 붙여 보여 준다.
    모델을 계정이 지원하지 않으면 계정 모델 목록에서 다른 모델로 세 번까지 바꿔 본다."""
    model = usable_model(getattr(cfg, "codex_model", "") or "")
    tried: set[str] = set()
    switched = False
    for _ in range(4):
        try:
            out = _run_codex_once(cfg, prompt, cwd, sandbox, timeout, images, model)
            if switched:
                remember_model(model, True)
            return out
        except CodexUnavailable as e:
            if not MODEL_UNSUPPORTED.search(str(e)):
                raise
            bad = _bad_model(str(e), model)
            remember_model(bad, False)
            tried |= {bad, model}
            switched = True
            nxt = pick_fallback_model(bad, tried)
            if not nxt:
                raise CodexUnavailable(f"Codex 모델 '{bad}'을(를) 이 계정에서 쓸 수 없고 대신 쓸 모델을 찾지 못했습니다. "
                                       f"PC에서 codex를 열어 /model로 모델을 고르세요. {e}") from e
            log.warning("Codex 모델 '%s'을(를) 쓸 수 없어 '%s'(으)로 다시 합니다", bad or "(기본값)", nxt)
            model = nxt
    return _run_codex_once(cfg, prompt, cwd, sandbox, timeout, images, model)


def _run_codex_once(cfg: Config, prompt: str, cwd: Path | None, sandbox: str, timeout: int | None,
                    images: list[Path] | None, model: str) -> str:
    timeout = timeout or cfg.codex_timeout
    exe = shutil.which(cfg.codex_bin)
    if not exe:
        raise CodexUnavailable(f"'{cfg.codex_bin}' 명령을 찾지 못했습니다(Codex CLI 미설치)")
    retried = False
    with tempfile.TemporaryDirectory() as tmp:
        last_msg = Path(tmp) / "last.txt"
        for variant in _codex_variants(cfg):
            # --image는 값을 여러 개 받으므로 뒤에 바로 다른 옵션이 오게 둔다(stdin 표시 "-"를 그림으로 먹지 않게).
            image_args = [a for p in images or [] for a in ("--image", str(p))]
            cmd = [exe, *variant, *image_args, "--skip-git-repo-check", "--sandbox", sandbox,
                   "--output-last-message", str(last_msg), *no_mcp_args()]
            if model:
                cmd += ["--model", model]
            effort = getattr(cfg, "codex_effort", "")
            if effort:
                cmd += ["-c", f"model_reasoning_effort={effort}"]
            cmd.append("-")                      # 프롬프트는 stdin으로
            # API 키가 환경에 있으면 Codex가 구독 대신 API 결제로 돌 수 있어 빼고 넘긴다.
            env = {k: v for k, v in os.environ.items() if k not in ("OPENAI_API_KEY", "CODEX_API_KEY")}
            try:
                proc = subprocess.run(cmd, input=prompt, cwd=str(cwd or tmp), env=env, capture_output=True,
                                      text=True, encoding="utf-8", errors="replace", timeout=timeout)
            except subprocess.TimeoutExpired as e:
                raise CodexUnavailable(f"Codex 시간 초과({timeout}초)") from e
            err = (proc.stderr or "")[-800:]
            if proc.returncode != 0 and _CLI_USAGE_ERROR.search(err) and not last_msg.exists():
                log.info("Codex 옵션 조합 %s 미지원 → 다음 조합", " ".join(variant))
                continue
            if proc.returncode != 0:
                detail = _codex_error_detail(cfg, proc)
                if _LOGIN_OR_LIMIT.search(detail):
                    raise CodexUnavailable(f"Codex 로그인·사용 한도·크레딧 문제(exit {proc.returncode}): {detail}")
                if not retried:                  # 연결 끊김 같은 일시적 오류는 한 번 더 해 본다
                    retried = True
                    log.warning("Codex 실행 오류(exit %s) → 한 번 더 시도: %s", proc.returncode, detail)
                    last_msg.unlink(missing_ok=True)
                    proc = subprocess.run(cmd, input=prompt, cwd=str(cwd or tmp), env=env, capture_output=True,
                                          text=True, encoding="utf-8", errors="replace", timeout=timeout)
                    if proc.returncode == 0:
                        log.info("Codex 실행 옵션: %s", " ".join(variant))
                        return last_msg.read_text(encoding="utf-8") if last_msg.exists() else proc.stdout
                    detail = _codex_error_detail(cfg, proc)
                kind = "로그인·사용 한도·크레딧 문제" if _LOGIN_OR_LIMIT.search(detail) else "실행 오류"
                raise CodexUnavailable(f"Codex {kind}(exit {proc.returncode}): {detail}")
            log.info("Codex 실행 옵션: %s", " ".join(variant))
            return last_msg.read_text(encoding="utf-8") if last_msg.exists() else proc.stdout
    raise CodexUnavailable("설치된 Codex에서 웹 검색 옵션을 켜지 못했습니다. .env의 CODEX_ARGS를 확인하세요")


def factcheck_codex(cfg: Config, post: dict) -> dict:
    prompt = _instructions(cfg) + CODEX_SEARCH_NOTE + "\n\n" + _article(post)
    result = _extract_json(run_codex(cfg, prompt))
    if result.get("verdict") == "error":
        summary = str(result.get("summary", ""))
        if "no web search" in summary.lower() or not summary.strip():
            raise CodexUnavailable(f"Codex에서 웹 검색을 쓸 수 없습니다: {summary}")
        # 웹 검색은 했지만 일부 원문을 못 열어 판정을 보류한 경우: 확인이 안 된 것은 틀린 것이 아니므로
        # 확실한 지적이 있을 때만 수정 요청(fix)으로, 없으면 통과로 본다.
        result["verdict"] = "fix" if result.get("issues") else "pass"
        log.warning("Codex가 일부 사실을 확인하지 못해 판정을 보류했습니다 → %s로 처리: %s", result["verdict"], summary)
    return _checked(result, "Codex/ChatGPT 구독")


CODEX_SELFTEST = """웹 검색 도구로 대한민국 교육부 누리집(moe.go.kr)의 가장 최근 보도자료 1건을 찾아라.
웹 검색을 쓸 수 없으면 {"ok": false, "reason": "no web search"} 만 출력하라.
찾았으면 {"ok": true, "title": "보도자료 제목", "date": "YYYY-MM-DD", "url": "https://..."} JSON 하나만 출력하라."""


def codex_selftest(cfg: Config) -> dict:
    return _extract_json(run_codex(cfg, CODEX_SELFTEST))


def factcheck(cfg: Config, post: dict) -> dict:
    """ChatGPT 교차 팩트체크. 기본은 Codex(구독), 안 되면 API 키가 있을 때만 API로."""
    if cfg.factcheck_backend == "codex":
        try:
            return factcheck_codex(cfg, post)
        except CodexUnavailable as e:
            if cfg.openai_api_key:
                log.warning("%s → OpenAI API로 팩트체크합니다", e)
                try:
                    return factcheck_api(cfg, post)
                except OpenAIError as api_err:
                    # 대체 수단까지 막혔으면 진짜 원인(Codex)을 먼저 알린다.
                    raise CodexAccountError(f"ChatGPT(Codex) 팩트체크 실패: {e}\n"
                                            f"대체 OpenAI API도 실패: {str(api_err)[:200]}") from api_err
            raise CodexAccountError(f"ChatGPT(Codex) 팩트체크를 할 수 없습니다: {e}") from e
    return factcheck_api(cfg, post)


class CodexAccountError(OpenAIError, ExternalAccountError):
    pass
