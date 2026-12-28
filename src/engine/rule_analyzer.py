"""
규칙 기반 분석기 — AI 토큰 없이 동작하는 BaseAnalyzer 구현.

목적:
    AI 크레딧이 없을 때도 `AI_PROVIDERS=rules`로 페이퍼 트레이딩을 이어갈 수 있게 한다.
    AI 신호가 단순 규칙보다 나은지 비교하는 기준선(baseline) 역할도 한다.

판정 방식:
    서로 다른 성격의 근거 5개를 강세(+1) / 약세(-1) / 중립(0)으로 채점해 합산한다.
    합이 +3 이상이면 BUY, -3 이하면 SELL, 그 외 HOLD.
    같은 입력에는 항상 같은 결과가 나온다 (외부 호출 없음).

주의: LLM이 아니므로 뉴스·실적·시장 맥락은 반영하지 않는다 (market_context 무시).
"""

from __future__ import annotations

import math
from typing import ClassVar

import pandas as pd

from src.engine.base_analyzer import AnalysisResult, AnalyzerError, BaseAnalyzer, Signal

DECISION_THRESHOLD = 3
_REQUIRED = ("close", "ma20", "ma60", "macd", "macd_signal", "rsi", "momentum_10", "volume_ratio", "atr")


def _vote(bullish: bool, bearish: bool) -> int:
    """강세면 +1, 약세면 -1, 둘 다 아니면 0."""
    return int(bullish) - int(bearish)


class RuleBasedAnalyzer(BaseAnalyzer):
    """기술적 지표 채점으로 신호를 내는 분석기."""

    provider_name: ClassVar[str] = "Rules"
    cost_free: ClassVar[bool] = True

    def analyze(self, df: pd.DataFrame, symbol: str, market_context: str | None = None) -> AnalysisResult:
        """마지막 봉의 지표를 채점해 신호를 돌려준다.

        Parameters:
            df: add_indicators()를 거친 DataFrame.
            symbol: 분석 대상 심볼.
            market_context: 사용하지 않음 (인터페이스 호환용).

        Returns:
            AnalysisResult. confidence는 근거가 한쪽으로 모일수록, risk_score는
            변동성(ATR/종가)이 클수록 높다.

        Raises:
            AnalyzerError: 데이터가 비었거나 지표가 없거나 아직 계산되지 않은(NaN) 경우.
        """
        if df.empty:
            raise AnalyzerError("빈 DataFrame은 분석할 수 없습니다.")
        missing = [c for c in _REQUIRED if c not in df.columns]
        if missing:
            raise AnalyzerError(f"지표 컬럼이 없습니다: {missing}")
        last = {c: float(df[c].iloc[-1]) for c in _REQUIRED}
        invalid = [c for c, v in last.items() if not math.isfinite(v)]
        if invalid or last["close"] <= 0:
            raise AnalyzerError(f"{symbol}: 지표를 계산할 데이터가 부족합니다 ({invalid or 'close'}).")

        momentum = last["momentum_10"]
        votes = {
            "추세(20일선/60일선)": _vote(last["ma20"] > last["ma60"], last["ma20"] < last["ma60"]),
            "가격 위치(20일선)": _vote(last["close"] > last["ma20"], last["close"] < last["ma20"]),
            "MACD": _vote(last["macd"] > last["macd_signal"], last["macd"] < last["macd_signal"]),
            # 과매수는 추격 매수를 막고, 과매도는 투매를 막는 역추세 근거.
            "RSI": _vote(last["rsi"] < 30, last["rsi"] > 70),
            # 거래량이 평균 이상 실린 움직임만 근거로 친다.
            "거래량 동반 모멘텀": _vote(
                momentum > 0 and last["volume_ratio"] > 1, momentum < 0 and last["volume_ratio"] > 1
            ),
        }
        score = sum(votes.values())
        if score >= DECISION_THRESHOLD:
            signal = Signal.BUY
        elif score <= -DECISION_THRESHOLD:
            signal = Signal.SELL
        else:
            signal = Signal.HOLD

        # |합| 3 → 0.65, 4 → 0.75. 규칙만으로 0.85를 넘는 확신은 주지 않는다.
        confidence = min(0.35 + 0.10 * abs(score), 0.85)
        risk = min(1.0, max(0.0, last["atr"] / last["close"] * 10))  # 일 변동폭 7% → 0.7
        detail = ", ".join(f"{name} {vote:+d}" for name, vote in votes.items())
        return AnalysisResult(
            signal=signal, confidence=round(confidence, 4), risk_score=round(risk, 4),
            reason=f"[규칙 기반, AI 미사용] 합계 {score:+d} — {detail}",
        )
