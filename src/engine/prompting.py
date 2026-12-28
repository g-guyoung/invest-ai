"""
AI 분석 프롬프트 생성·응답 파싱 공통 모듈 (모든 LLM 분석기가 공유).

목적:
    Claude / GPT / Gemini 등 분석기마다 프롬프트와 파서를 따로 두면 같은 입력에 서로 다른
    질문을 하게 되어 결과를 비교·앙상블할 수 없다. 프롬프트와 파서를 한 곳에 두어
    "모델만 바꾸고 질문은 같게" 만든다 (DRY, Phase 7 Multi AI의 전제).

신뢰도 캘리브레이션 (2026-12)
-----------------------------
2026-08~10 캠페인 765건 분석 중 71%가 confidence 정확히 0.55, 85%가 HOLD였다.
원인: 프롬프트가 "0.0~1.0 사이 숫자"만 요구해 모델이 근거 없이 중간값을 기본값처럼 썼다.
개선:
1. 신뢰도 구간별 의미를 명시한 **루브릭**을 제공한다 (언제 0.3, 언제 0.8인지).
2. 지표별 **강세/약세 근거 개수**(bullish_factors / bearish_factors)를 먼저 세게 해서
   신뢰도를 근거의 일치 정도에 묶는다 (chain-of-evidence).
3. "판단 회피용 기본값(0.5·0.55)을 쓰지 말 것"을 명시한다.
4. 응답 분포는 `confidence_distribution()`으로 측정해 회귀를 감시한다.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable

import pandas as pd

from src.engine.base_analyzer import AnalysisResult

#: 프롬프트에 요약해서 보여줄 인디케이터 컬럼 (있을 때만 표시).
PROMPT_INDICATOR_COLUMNS: tuple[str, ...] = (
    "rsi", "macd", "macd_signal", "ma5", "ma20", "ma60",
    "bb_upper", "bb_lower", "bb_width", "stoch", "atr",
    "momentum_10", "volume_ratio", "trend",
)

#: 신뢰도 루브릭 — 모델이 숫자를 고르는 기준. 테스트가 이 문구의 존재를 검증한다.
CONFIDENCE_RUBRIC = (
    "신뢰도(confidence) 기준 — 근거가 한 방향으로 얼마나 일치하는지로 정하세요:\n"
    "- 0.80~0.95: 추세·모멘텀·거래량 지표 대부분(4개 이상)이 같은 방향, 반대 근거 거의 없음\n"
    "- 0.65~0.79: 같은 방향 근거가 반대 근거보다 확실히 많음(2개 이상 차이)\n"
    "- 0.45~0.64: 근거가 엇갈림 — 이 구간이면 signal은 HOLD가 자연스럽다\n"
    "- 0.20~0.44: 데이터가 부족하거나 지표가 서로 크게 모순됨\n"
    "판단을 피하려고 0.5나 0.55 같은 기본값을 쓰지 마세요. 실제 근거 개수에 맞춰 소수 둘째 자리까지 고르세요."
)

_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.DOTALL)


def build_analysis_prompt(df: pd.DataFrame, symbol: str, market_context: str | None = None) -> str:
    """최신 지표 값을 요약해 LLM에게 보낼 분석 프롬프트를 만든다.

    Purpose:
        모든 LLM 분석기가 같은 질문을 하도록 프롬프트를 단일화한다.

    Parameters:
        df: add_indicators()를 거친 OHLCV DataFrame (close 컬럼 필수, 1행 이상).
        symbol: 분석 대상 심볼.
        market_context: 시장별 맥락 (market_profiles.MarketProfile.prompt_context).

    Returns:
        프롬프트 문자열.

    Raises:
        KeyError: close 컬럼이 없을 때.
        IndexError: df가 비어 있을 때.

    Examples:
        >>> df = pd.DataFrame({"close": [1.0, 2.0], "rsi": [50.0, 55.0]})
        >>> "rsi: 55.0000" in build_analysis_prompt(df, "X")
        True
    """
    latest = df.iloc[-1]
    recent_closes = ", ".join(f"{v:.2f}" for v in df["close"].tail(5))

    indicator_lines = "\n".join(
        f"- {col}: {latest[col]:.4f}"
        for col in PROMPT_INDICATOR_COLUMNS
        if col in latest.index and pd.notna(latest[col])
    )
    if not indicator_lines:
        indicator_lines = "(지표 데이터 부족 - 최근 데이터 구간이 너무 짧음)"

    context_line = f"\n시장 맥락: {market_context}\n" if market_context else ""

    return (
        f"당신은 신중한 퀀트 투자 분석가입니다. 아래 {symbol}의 최신 기술적 지표를 "
        "바탕으로 투자 신호를 판단하세요.\n"
        f"{context_line}\n"
        f"최근 종가 (오래된순): {recent_closes}\n"
        f"현재가: {latest['close']:.2f}\n\n"
        f"기술적 지표:\n{indicator_lines}\n\n"
        "판단 절차: ① 각 지표를 강세/약세/중립으로 분류하고 ② 강세·약세 근거 개수를 센 뒤 "
        "③ 아래 기준으로 신뢰도를 정하세요.\n\n"
        f"{CONFIDENCE_RUBRIC}\n\n"
        "다음 JSON 형식으로만 응답하세요. 다른 설명이나 마크다운 코드블록은 포함하지 마세요.\n"
        "{\n"
        '  "bullish_factors": 강세 근거 개수(정수),\n'
        '  "bearish_factors": 약세 근거 개수(정수),\n'
        '  "signal": "BUY 또는 SELL 또는 HOLD",\n'
        '  "confidence": 0.0에서 1.0 사이 숫자 (위 기준),\n'
        '  "reason": "판단 근거를 한국어로 2~3문장 (근거 개수 포함)",\n'
        '  "risk_score": 0.0에서 1.0 사이 숫자 (높을수록 위험 — 변동성·ATR·볼린저 폭 기준)\n'
        "}"
    )


def parse_analysis_response(raw_text: str) -> AnalysisResult:
    """LLM 응답 텍스트에서 JSON을 추출해 AnalysisResult로 검증한다.

    Purpose:
        LLM 출력은 신뢰할 수 없으므로 JSON 블록 추출 → Pydantic 검증을 강제한다.
        bullish/bearish_factors 같은 보조 필드는 무시한다 (스키마 호환).

    Parameters:
        raw_text: 모델 응답 본문.

    Returns:
        검증된 AnalysisResult.

    Raises:
        ValueError: JSON 블록이 없을 때.
        json.JSONDecodeError: JSON 파싱 실패.
        pydantic.ValidationError: 필수 필드 누락·범위 위반.

    Examples:
        >>> parse_analysis_response('{"signal":"BUY","confidence":0.8,"reason":"r","risk_score":0.2}').signal.value
        'BUY'
    """
    match = _JSON_BLOCK_RE.search(raw_text)
    if not match:
        raise ValueError(f"응답에서 JSON을 찾을 수 없습니다: {raw_text[:200]!r}")
    parsed = json.loads(match.group(0))
    allowed = {"signal", "confidence", "reason", "risk_score"}
    return AnalysisResult.model_validate({k: v for k, v in parsed.items() if k in allowed})


def confidence_distribution(confidences: Iterable[float], ndigits: int = 2) -> dict[str, float]:
    """신뢰도 분포의 쏠림 정도를 요약한다 (캘리브레이션 회귀 감시용).

    Purpose:
        "0.55에 71% 쏠림" 같은 판단 회피 상태를 숫자로 감지한다.
        scripts/analyze_auto_trading.py 리포트와 테스트에서 사용한다.

    Parameters:
        confidences: 신뢰도 값들.
        ndigits: 같은 값으로 볼 반올림 자릿수.

    Returns:
        {"count", "mode", "mode_share", "unique", "std"} — 비어 있으면 count=0.

    Examples:
        >>> confidence_distribution([0.55, 0.55, 0.8])["mode_share"]
        0.6667
    """
    values = [round(float(c), ndigits) for c in confidences]
    if not values:
        return {"count": 0, "mode": float("nan"), "mode_share": 0.0, "unique": 0, "std": 0.0}
    mode, mode_count = Counter(values).most_common(1)[0]
    mean = sum(values) / len(values)
    std = (sum((v - mean) ** 2 for v in values) / len(values)) ** 0.5
    return {
        "count": len(values),
        "mode": mode,
        "mode_share": round(mode_count / len(values), 4),
        "unique": len(set(values)),
        "std": round(std, 4),
    }


#: 한 값에 이 비율 이상 몰리면 "판단 회피" 경고 (scripts/analyze_auto_trading.py).
CONFIDENCE_COLLAPSE_THRESHOLD = 0.5
