"""
Claude API 기반 AI 분석기.

목적: 기술적 지표가 추가된 OHLCV DataFrame을 Claude에게 보내
    {signal, confidence, reason, risk_score} 형태의 투자 신호를 받는다.

설계 노트
---------
- LLMAnalyzer(Template Method)를 상속한다. 입력 검증·프롬프트·재시도·파싱은 공통 구현을
  쓰고, 이 클래스는 Anthropic SDK 호출(`_complete`)만 담당한다 (Phase 7 Multi AI와 동일 구조).
- API 키는 .env의 ANTHROPIC_API_KEY, 모델은 CLAUDE_MODEL(선택)에서 읽는다.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any, ClassVar

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from config.settings import DEFAULT_BACKOFF_SECONDS, DEFAULT_MAX_RETRIES
from src.engine.base_analyzer import AnalyzerError
from src.engine.llm_analyzer import LLMAnalyzer, is_non_retryable_api_error

__all__ = ["DEFAULT_CLAUDE_MODEL", "ClaudeAnalyzer", "is_non_retryable_api_error"]

logger = logging.getLogger(__name__)

DEFAULT_CLAUDE_MODEL = "claude-sonnet-5"


class ClaudeAnalyzer(LLMAnalyzer):
    """Claude API로 OHLCV+기술지표 데이터를 분석하는 AI 분석기."""

    provider_name: ClassVar[str] = "Claude"

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_seconds: float = DEFAULT_BACKOFF_SECONDS,
        max_tokens: int = 1024,
        client: Any | None = None,
    ) -> None:
        """ClaudeAnalyzer를 초기화한다.

        Args:
            api_key: Anthropic API 키. 생략 시 환경변수 ANTHROPIC_API_KEY를 사용한다.
            model: 사용할 Claude 모델명. 생략 시 CLAUDE_MODEL 환경변수, 없으면 DEFAULT_CLAUDE_MODEL.
            max_retries: API 호출/응답 파싱 실패 시 최대 재시도 횟수.
            backoff_seconds: 재시도 간 초기 대기 시간(초).
            max_tokens: 응답 최대 토큰 수.
            client: 외부에서 주입할 Anthropic 클라이언트 (테스트 시 mock 주입용).
                지정하면 api_key/anthropic 패키지 설치 여부를 검사하지 않는다.

        Raises:
            AnalyzerError: client가 없고, API 키도 찾을 수 없거나 anthropic
                패키지가 설치되어 있지 않은 경우.
        """
        super().__init__(max_retries=max_retries, backoff_seconds=backoff_seconds)
        self.model = model or os.getenv("CLAUDE_MODEL") or DEFAULT_CLAUDE_MODEL
        self.max_tokens = max_tokens

        if client is not None:
            self.client = client
            return

        resolved_key = api_key or os.getenv("ANTHROPIC_API_KEY")
        if not resolved_key:
            raise AnalyzerError(
                "ANTHROPIC_API_KEY가 설정되어 있지 않습니다. .env 파일에 키를 추가하세요."
            )
        try:
            import anthropic
        except ImportError as exc:
            raise AnalyzerError(
                "anthropic 패키지가 설치되어 있지 않습니다. `pip install anthropic`을 실행하세요."
            ) from exc

        self.client = anthropic.Anthropic(api_key=resolved_key)

    def _complete(self, prompt: str) -> str:
        """Anthropic Messages API로 프롬프트를 보내 텍스트 응답을 받는다.

        Claude 응답은 Thinking 블록 등 text가 아닌 블록을 포함할 수 있으므로
        type이 "text"인 블록만 골라 이어붙인다 (첫 블록을 무조건 텍스트로
        가정하면 ThinkingBlock에서 AttributeError가 발생한다).

        Raises:
            ValueError: 텍스트 블록이 하나도 없을 때.
        """
        response = self.client.messages.create(
            model=self.model,
            max_tokens=self.max_tokens,
            messages=[{"role": "user", "content": prompt}],
        )
        text_parts = [
            block.text for block in response.content
            if getattr(block, "type", None) == "text"
        ]
        if not text_parts:
            raise ValueError("Claude 응답에서 텍스트 블록을 찾을 수 없습니다.")
        return "\n".join(text_parts)


if __name__ == "__main__":
    from src.engine.indicators import add_indicators
    from src.fetcher.binance_fetcher import BinanceFetcher

    logging.basicConfig(level=logging.INFO)
    fetcher = BinanceFetcher()
    ohlcv = add_indicators(fetcher.get_klines(symbol="BTCUSDT", interval="1d", limit=100))

    analyzer = ClaudeAnalyzer()
    result = analyzer.analyze(ohlcv, symbol="BTCUSDT")
    print(result.model_dump_json(indent=2))
