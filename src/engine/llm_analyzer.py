"""
LLM 분석기 공통 기반 클래스 (Template Method).

목적:
    Claude / OpenAI(GPT) / Gemini / 로컬 LLM 분석기가 공통으로 하는 일
    — 입력 검증 → 프롬프트 생성 → (재시도) 모델 호출 → JSON 파싱·검증 → 도메인 예외 변환 —
    을 한 곳에 구현하고, 각 분석기는 "프롬프트를 보내 텍스트를 받는" `_complete()`만 구현한다.

구조
----
    BaseAnalyzer (interface)
        └── LLMAnalyzer (template: analyze)
              ├── ClaudeAnalyzer      (anthropic SDK)
              ├── OpenAICompatibleAnalyzer (HTTP, GPT·Ollama·vLLM·LM Studio)
              └── GeminiAnalyzer      (HTTP)
        └── EnsembleAnalyzer (여러 분석기 투표)
"""

from __future__ import annotations

import logging
from abc import abstractmethod
from typing import ClassVar

import pandas as pd

from config.settings import DEFAULT_BACKOFF_SECONDS, DEFAULT_MAX_RETRIES
from src.common.retry import retry_with_backoff
from src.engine.base_analyzer import AnalysisResult, AnalyzerError, BaseAnalyzer
from src.engine.prompting import build_analysis_prompt, parse_analysis_response

logger = logging.getLogger(__name__)

# 다시 시도해도 결과가 바뀌지 않는 HTTP 상태 (요청 오류·크레딧 부족·인증·권한·모델 없음).
# 408(타임아웃)·409·429(속도 제한)·5xx는 일시적일 수 있으므로 재시도 대상으로 남긴다.
NON_RETRYABLE_STATUS = frozenset({400, 401, 403, 404, 413, 422})


def is_non_retryable_api_error(exc: BaseException) -> bool:
    """API 예외가 재시도해도 소용없는 종류인지 판별한다.

    Purpose:
        크레딧 부족(400)·잘못된 키(401)는 몇 번을 다시 보내도 같은 결과다.
        즉시 포기해 비용·시간을 아끼고 로그를 짧게 유지한다.

    Parameters:
        exc: 호출 중 발생한 예외. anthropic SDK 예외는 `status_code`,
            requests.HTTPError는 `response.status_code`를 가진다.

    Returns:
        재시도하지 말아야 하면 True. 상태 코드가 없으면(네트워크 오류·파싱 실패) False.

    Examples:
        >>> class E(Exception): status_code = 401
        >>> is_non_retryable_api_error(E())
        True
        >>> is_non_retryable_api_error(ConnectionError())
        False
    """
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    return isinstance(status, int) and status in NON_RETRYABLE_STATUS


class LLMAnalyzer(BaseAnalyzer):
    """프롬프트 → 텍스트 응답 방식 LLM 분석기의 공통 구현.

    Args:
        max_retries: 호출·파싱 실패 시 최대 시도 횟수.
        backoff_seconds: 재시도 초기 대기(초, 지수 증가).
    """

    #: 로그·오류 메시지·앙상블 근거에 표시할 제공자 이름.
    provider_name: ClassVar[str] = "LLM"

    def __init__(
        self,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_seconds: float = DEFAULT_BACKOFF_SECONDS,
    ) -> None:
        self.max_retries = max_retries
        self.backoff_seconds = backoff_seconds

    @abstractmethod
    def _complete(self, prompt: str) -> str:
        """프롬프트를 모델에 보내 응답 텍스트를 돌려준다 (하위 클래스 구현).

        Raises:
            Exception: 네트워크/HTTP/응답 형식 오류. 재시도는 상위에서 처리한다.
        """

    def analyze(self, df: pd.DataFrame, symbol: str, market_context: str | None = None) -> AnalysisResult:
        """OHLCV+지표 DataFrame을 분석해 투자 신호를 반환한다.

        Parameters:
            df: add_indicators()를 거친 DataFrame (1행 이상, close 컬럼 필수).
            symbol: 분석 대상 심볼.
            market_context: 시장 맥락 (market_profiles 참고).

        Returns:
            AnalysisResult.

        Raises:
            AnalyzerError: 입력이 잘못됐거나 max_retries회 모두 실패한 경우.
        """
        if df.empty:
            raise AnalyzerError("빈 DataFrame은 분석할 수 없습니다.")
        if "close" not in df.columns:
            raise AnalyzerError("DataFrame에 close 컬럼이 없습니다.")

        prompt = build_analysis_prompt(df, symbol, market_context=market_context)

        def _call_and_parse() -> AnalysisResult:
            return parse_analysis_response(self._complete(prompt))

        try:
            return retry_with_backoff(
                _call_and_parse,
                max_retries=self.max_retries,
                backoff_seconds=self.backoff_seconds,
                retry_exceptions=(Exception,),
                logger=logger,
                action_name=f"{self.provider_name} 분석({symbol})",
                give_up=is_non_retryable_api_error,
            )
        except Exception as exc:
            raise AnalyzerError(
                f"{self.provider_name} 분석이 {self.max_retries}회 모두 실패했습니다: {exc}"
            ) from exc
