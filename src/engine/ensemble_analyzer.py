"""
앙상블 분석기 + 분석기 팩토리.  (Phase 7: Multi AI)

목적:
    여러 LLM(Claude·GPT·Gemini·로컬)의 신호를 신뢰도 가중 투표로 합쳐 하나의 신호를 낸다.
    한 모델의 편향·장애에 덜 흔들리고, 모델 간 의견 불일치를 신뢰도에 반영한다.

투표 규칙
---------
1. 성공한 분석기마다 자기 signal에 confidence만큼 표를 준다.
2. 최다 득표 signal이 승자. 동점이면 HOLD (애매하면 매매하지 않는다).
3. 최종 confidence = 승자 득표 합 ÷ 성공한 분석기 수
   → 모두 같은 의견이면 평균 신뢰도, 의견이 갈리면 그만큼 낮아진다.
4. risk_score = 성공한 분석기 중 최댓값 (보수적).
5. 성공한 분석기가 min_success 미만이면 AnalyzerError (전부 실패를 숨기지 않음).
"""

from __future__ import annotations

import logging
import os
from collections import defaultdict
from collections.abc import Callable, Sequence

import pandas as pd

from src.engine.base_analyzer import AnalysisResult, AnalyzerError, BaseAnalyzer, Signal

logger = logging.getLogger(__name__)


def _label(analyzer: BaseAnalyzer) -> str:
    """분석기 표시 이름 (provider_name이 없으면 클래스명)."""
    return str(getattr(analyzer, "provider_name", type(analyzer).__name__))


class EnsembleAnalyzer(BaseAnalyzer):
    """여러 분석기의 결과를 신뢰도 가중 투표로 합치는 분석기.

    Args:
        analyzers: 하위 분석기 목록 (1개 이상).
        min_success: 결과로 인정할 최소 성공 분석기 수 (기본 1).

    Raises:
        ValueError: analyzers가 비었거나 min_success가 범위를 벗어날 때.
    """

    provider_name = "Ensemble"

    def __init__(self, analyzers: Sequence[BaseAnalyzer], min_success: int = 1) -> None:
        if not analyzers:
            raise ValueError("EnsembleAnalyzer에는 분석기가 1개 이상 필요합니다.")
        if not 1 <= min_success <= len(analyzers):
            raise ValueError(f"min_success는 1~{len(analyzers)} 사이여야 합니다.")
        self.analyzers = list(analyzers)
        self.min_success = min_success
        #: 마지막 analyze() 호출의 분석기별 결과 (대시보드·로그용).
        self.last_votes: dict[str, AnalysisResult | str] = {}

    def analyze(self, df: pd.DataFrame, symbol: str, market_context: str | None = None) -> AnalysisResult:
        """모든 하위 분석기를 실행하고 투표 결과를 돌려준다.

        Parameters:
            df / symbol / market_context: BaseAnalyzer.analyze와 동일.

        Returns:
            합쳐진 AnalysisResult (reason에 모델별 의견 요약 포함).

        Raises:
            AnalyzerError: 성공한 분석기 수가 min_success 미만일 때.
        """
        results: list[tuple[str, AnalysisResult]] = []
        self.last_votes = {}
        for analyzer in self.analyzers:
            name = _label(analyzer)
            try:
                result = analyzer.analyze(df, symbol, market_context=market_context)
            except AnalyzerError as exc:
                logger.warning(f"앙상블: {name} 실패 — {exc}")
                self.last_votes[name] = f"ERROR: {exc}"
                continue
            results.append((name, result))
            self.last_votes[name] = result

        if len(results) < self.min_success:
            errors = "; ".join(f"{k}: {v}" for k, v in self.last_votes.items() if isinstance(v, str))
            raise AnalyzerError(
                f"앙상블 분석 실패: 성공 {len(results)}/{len(self.analyzers)} "
                f"(최소 {self.min_success} 필요) — {errors}"
            )
        return combine_votes(results)


def combine_votes(results: Sequence[tuple[str, AnalysisResult]]) -> AnalysisResult:
    """(이름, 결과) 목록을 신뢰도 가중 투표로 합친다 (순수 함수).

    Parameters:
        results: 성공한 분석 결과 목록 (1개 이상).

    Returns:
        합쳐진 AnalysisResult.

    Raises:
        ValueError: results가 비었을 때.

    Examples:
        >>> r = AnalysisResult(signal=Signal.BUY, confidence=0.8, reason="x", risk_score=0.3)
        >>> combine_votes([("A", r), ("B", r)]).confidence
        0.8
    """
    if not results:
        raise ValueError("투표할 결과가 없습니다.")

    votes: dict[Signal, float] = defaultdict(float)
    for _, r in results:
        votes[r.signal] += r.confidence

    best = max(votes.values())
    leaders = [s for s, v in votes.items() if v == best]
    winner = leaders[0] if len(leaders) == 1 else Signal.HOLD
    confidence = round(min(votes.get(winner, 0.0) / len(results), 1.0), 4)
    risk = max(r.risk_score for _, r in results)
    summary = " | ".join(f"[{name}] {r.signal.value} {r.confidence:.2f}: {r.reason}" for name, r in results)
    tie_note = " (동점 → HOLD)" if len(leaders) > 1 else ""
    return AnalysisResult(
        signal=winner,
        confidence=confidence,
        reason=f"앙상블 {len(results)}개 모델 투표 → {winner.value}{tie_note}. {summary}",
        risk_score=risk,
    )


# ── 팩토리 ──────────────────────────────────────────────────────

def _claude() -> BaseAnalyzer:
    from src.engine.claude_analyzer import ClaudeAnalyzer

    return ClaudeAnalyzer()


def _openai() -> BaseAnalyzer:
    from src.engine.http_analyzers import OpenAICompatibleAnalyzer

    return OpenAICompatibleAnalyzer()


def _gemini() -> BaseAnalyzer:
    from src.engine.http_analyzers import GeminiAnalyzer

    return GeminiAnalyzer()


def _local() -> BaseAnalyzer:
    from src.engine.http_analyzers import local_llm_analyzer

    return local_llm_analyzer()


def _rules() -> BaseAnalyzer:
    from src.engine.rule_analyzer import RuleBasedAnalyzer

    return RuleBasedAnalyzer()


def _ml() -> BaseAnalyzer:
    from src.engine.ml_analyzer import MLAnalyzer

    return MLAnalyzer()


#: AI_PROVIDERS에 쓸 수 있는 이름 → 생성 함수 (Plugin Registry).
ANALYZER_BUILDERS: dict[str, Callable[[], BaseAnalyzer]] = {
    "claude": _claude,
    "openai": _openai,
    "gemini": _gemini,
    "local": _local,
    "ml": _ml,  # 시세로 학습한 분류 모델 (토큰 비용 0)
    "rules": _rules,  # AI 미사용 (토큰 비용 0)
}


def create_analyzer(providers: str | None = None, min_success: int | None = None) -> BaseAnalyzer:
    """설정에 맞는 분석기를 만든다 (단일 모델 또는 앙상블).

    Purpose:
        AutoTrader·대시보드가 어떤 모델을 쓸지 코드 수정 없이 환경변수로 고르게 한다.

    Parameters:
        providers: 쉼표 구분 제공자 목록 (예: "claude,gemini"). 생략 시 AI_PROVIDERS,
            그것도 없으면 "claude" (기존 동작과 동일).
        min_success: 앙상블 최소 성공 수. 생략 시 AI_ENSEMBLE_MIN_SUCCESS 또는 1.

    Returns:
        제공자가 1개면 해당 분석기, 2개 이상이면 EnsembleAnalyzer.

    Raises:
        AnalyzerError: 알 수 없는 제공자이거나, 하나도 생성하지 못했을 때.
            (키가 없는 제공자는 건너뛰고 경고 — 남은 제공자로 계속)

    Examples:
        AI_PROVIDERS=claude,openai → EnsembleAnalyzer([Claude, OpenAI])
    """
    raw = providers if providers is not None else os.getenv("AI_PROVIDERS", "claude")
    names = [n.strip().lower() for n in raw.split(",") if n.strip()]
    if not names:
        names = ["claude"]

    unknown = [n for n in names if n not in ANALYZER_BUILDERS]
    if unknown:
        raise AnalyzerError(f"알 수 없는 AI 제공자: {unknown} (사용 가능: {sorted(ANALYZER_BUILDERS)})")

    built: list[BaseAnalyzer] = []
    for name in dict.fromkeys(names):  # 순서 유지 중복 제거
        try:
            built.append(ANALYZER_BUILDERS[name]())
        except AnalyzerError as exc:
            if len(names) == 1:
                raise
            logger.warning(f"AI 제공자 '{name}' 생성 실패, 제외: {exc}")

    if not built:
        raise AnalyzerError(f"사용 가능한 AI 분석기가 없습니다 (요청: {names}).")
    if len(built) == 1:
        return built[0]

    resolved_min = min_success if min_success is not None else int(os.getenv("AI_ENSEMBLE_MIN_SUCCESS", "1"))
    return EnsembleAnalyzer(built, min_success=max(1, min(resolved_min, len(built))))
