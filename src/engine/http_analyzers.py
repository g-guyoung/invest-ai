"""
HTTP 기반 LLM 분석기 — OpenAI 호환(GPT·로컬 LLM) / Google Gemini.  (Phase 7: Multi AI)

목적:
    Claude 외의 모델로도 같은 프롬프트·같은 스키마로 신호를 받아, 모델별 성과 비교와
    앙상블 투표(EnsembleAnalyzer)를 가능하게 한다.

설계 노트
---------
- SDK를 추가로 설치하지 않고 `requests`로 REST API를 직접 호출한다 (의존성 최소화,
  테스트에서는 session을 가짜 객체로 주입).
- OpenAI Chat Completions 형식은 Ollama / vLLM / LM Studio 같은 로컬 서버도 지원하므로
  base_url만 바꾸면 "Local LLM"이 된다 → 클래스 하나로 두 용도를 처리 (DRY).
- 키·모델·주소는 전부 환경변수로 받는다 (코드에 비밀값 금지).
    OPENAI_API_KEY / OPENAI_MODEL / OPENAI_BASE_URL
    GEMINI_API_KEY / GEMINI_MODEL
    LOCAL_LLM_BASE_URL / LOCAL_LLM_MODEL / LOCAL_LLM_API_KEY(선택)
- 모델 기본값은 바뀔 수 있으므로 운영에서는 환경변수로 명시하는 것을 권장한다.
"""

from __future__ import annotations

import os
from typing import Any, ClassVar, Protocol

from config.settings import DEFAULT_BACKOFF_SECONDS, DEFAULT_MAX_RETRIES
from src.engine.base_analyzer import AnalyzerError
from src.engine.llm_analyzer import LLMAnalyzer

DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_GEMINI_MODEL = "gemini-2.0-flash"
DEFAULT_LOCAL_LLM_BASE_URL = "http://localhost:11434/v1"  # Ollama의 OpenAI 호환 엔드포인트
DEFAULT_TIMEOUT_SECONDS = 60.0


class _HTTPResponse(Protocol):
    """requests.Response에서 사용하는 부분만 정의한 프로토콜 (테스트 대역 허용)."""

    def raise_for_status(self) -> None: ...

    def json(self) -> Any: ...


class HTTPSession(Protocol):
    """requests.Session에서 사용하는 부분만 정의한 프로토콜."""

    def post(self, url: str, **kwargs: Any) -> _HTTPResponse: ...


def _default_session() -> HTTPSession:
    """기본 requests.Session을 만든다 (지연 임포트)."""
    import requests

    session: HTTPSession = requests.Session()  # type: ignore[assignment]
    return session


class OpenAICompatibleAnalyzer(LLMAnalyzer):
    """OpenAI Chat Completions 호환 API 분석기 (GPT, Ollama, vLLM, LM Studio).

    Args:
        api_key: API 키. 로컬 서버는 생략 가능(require_key=False).
        model: 모델명.
        base_url: API 기본 주소 (끝의 /는 무시).
        require_key: True면 키가 없을 때 AnalyzerError.
        provider_name: 로그·앙상블에 표시할 이름.
        session: HTTP 세션 (테스트 주입용).
        timeout: 요청 타임아웃(초).
        max_retries / backoff_seconds: 재시도 정책.

    Raises:
        AnalyzerError: require_key=True인데 키가 없을 때.
    """

    provider_name: ClassVar[str] = "OpenAI"

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        *,
        require_key: bool = True,
        provider_name: str | None = None,
        session: HTTPSession | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_seconds: float = DEFAULT_BACKOFF_SECONDS,
    ) -> None:
        super().__init__(max_retries=max_retries, backoff_seconds=backoff_seconds)
        self.api_key = api_key if api_key is not None else os.getenv("OPENAI_API_KEY")
        if require_key and not self.api_key:
            raise AnalyzerError("OPENAI_API_KEY가 설정되어 있지 않습니다. .env 파일에 키를 추가하세요.")
        self.model = model or os.getenv("OPENAI_MODEL") or DEFAULT_OPENAI_MODEL
        self.base_url = (base_url or os.getenv("OPENAI_BASE_URL") or DEFAULT_OPENAI_BASE_URL).rstrip("/")
        if provider_name:
            # 인스턴스별 표시 이름 (예: "Local(llama3.1)") — 클래스 기본값을 가린다.
            self.provider_name = provider_name  # type: ignore[misc]
        self.session = session or _default_session()
        self.timeout = timeout

    def _complete(self, prompt: str) -> str:
        """Chat Completions API를 호출해 첫 번째 응답 메시지 본문을 돌려준다.

        Raises:
            requests.HTTPError: HTTP 오류 (401/400은 재시도 없이 포기).
            ValueError: 응답 형식이 예상과 다를 때.
        """
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        response = self.session.post(
            f"{self.base_url}/chat/completions",
            headers=headers,
            json={
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.2,
            },
            timeout=self.timeout,
        )
        response.raise_for_status()
        data = response.json()
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ValueError(f"OpenAI 호환 응답 형식 오류: {str(data)[:200]}") from exc
        if not isinstance(content, str) or not content.strip():
            raise ValueError("OpenAI 호환 응답 본문이 비어 있습니다.")
        return content


def local_llm_analyzer(session: HTTPSession | None = None) -> OpenAICompatibleAnalyzer:
    """로컬 LLM(Ollama 등 OpenAI 호환 서버) 분석기를 환경변수 설정으로 만든다.

    Parameters:
        session: HTTP 세션 (테스트 주입용).

    Returns:
        OpenAICompatibleAnalyzer — 키 없이 동작.

    Examples:
        LOCAL_LLM_BASE_URL=http://localhost:11434/v1, LOCAL_LLM_MODEL=llama3.1
    """
    model = os.getenv("LOCAL_LLM_MODEL") or "llama3.1"
    return OpenAICompatibleAnalyzer(
        api_key=os.getenv("LOCAL_LLM_API_KEY", ""),
        model=model,
        base_url=os.getenv("LOCAL_LLM_BASE_URL") or DEFAULT_LOCAL_LLM_BASE_URL,
        require_key=False,
        provider_name=f"Local({model})",
        session=session,
    )


class GeminiAnalyzer(LLMAnalyzer):
    """Google Gemini generateContent API 분석기.

    Args:
        api_key: GEMINI_API_KEY (생략 시 환경변수).
        model: 모델명 (생략 시 GEMINI_MODEL, 없으면 기본값).
        session / timeout / max_retries / backoff_seconds: 위와 동일.

    Raises:
        AnalyzerError: 키가 없을 때.
    """

    provider_name: ClassVar[str] = "Gemini"

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        *,
        base_url: str = DEFAULT_GEMINI_BASE_URL,
        session: HTTPSession | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_seconds: float = DEFAULT_BACKOFF_SECONDS,
    ) -> None:
        super().__init__(max_retries=max_retries, backoff_seconds=backoff_seconds)
        self.api_key = api_key or os.getenv("GEMINI_API_KEY")
        if not self.api_key:
            raise AnalyzerError("GEMINI_API_KEY가 설정되어 있지 않습니다. .env 파일에 키를 추가하세요.")
        self.model = model or os.getenv("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL
        self.base_url = base_url.rstrip("/")
        self.session = session or _default_session()
        self.timeout = timeout

    def _complete(self, prompt: str) -> str:
        """generateContent를 호출해 첫 후보의 텍스트 파트를 이어붙여 돌려준다.

        키는 URL 쿼리가 아니라 `x-goog-api-key` 헤더로 보낸다 (로그·프록시에 키가 남지 않게).

        Raises:
            requests.HTTPError: HTTP 오류.
            ValueError: 응답에 텍스트가 없을 때 (안전 필터 차단 등).
        """
        response = self.session.post(
            f"{self.base_url}/models/{self.model}:generateContent",
            headers={"Content-Type": "application/json", "x-goog-api-key": str(self.api_key)},
            json={
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.2},
            },
            timeout=self.timeout,
        )
        response.raise_for_status()
        data = response.json()
        try:
            parts = data["candidates"][0]["content"]["parts"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ValueError(f"Gemini 응답 형식 오류: {str(data)[:200]}") from exc
        text = "\n".join(p["text"] for p in parts if isinstance(p, dict) and isinstance(p.get("text"), str))
        if not text.strip():
            raise ValueError("Gemini 응답에 텍스트가 없습니다.")
        return text
