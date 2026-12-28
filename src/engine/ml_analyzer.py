"""
분류 모델 분석기 — 과거 시세로 학습한 모델로 BUY/SELL/HOLD를 분류한다.

목적:
    LLM 크레딧 없이 매일 신호를 낸다 (`AI_PROVIDERS=ml`). 다른 분석기와 같은 BaseAnalyzer라
    자동매매·대시보드·앙상블이 코드 변경 없이 쓸 수 있다.

신뢰도의 뜻:
    고른 답의 보정된 확률이다. 세 가지 중 하나를 고르므로 무작위가 0.33이고, 0.4~0.5가 보통이다.
    LLM이 스스로 매긴 0.6~0.9와는 척도가 달라서 `min_confidence`로 자체 기준을 알려 준다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import ClassVar

import pandas as pd

from src.engine.base_analyzer import AnalysisResult, AnalyzerError, BaseAnalyzer, Signal
from src.engine.indicators import add_indicators
from src.ml.features import CLASSES, FEATURES, HORIZON_DAYS, build_features, category_of, drop_incomplete_candle
from src.ml.model_store import MODEL_DIR, ModelStoreError, load_bundle
from src.ml.training import apply_temperature

_SIGNAL_TEXT = {"BUY": "상승", "HOLD": "큰 변화 없음", "SELL": "하락"}


@dataclass(frozen=True)
class Prediction:
    """종목 하나의 예측 상세 (대시보드 기록용)."""

    signal: str
    p_sell: float
    p_hold: float
    p_buy: float
    risk_score: float
    as_of: str
    price: float


class MLAnalyzer(BaseAnalyzer):
    """학습된 분류 모델로 신호를 내는 분석기.

    Args:
        model_dir: 모델 폴더.

    Raises:
        AnalyzerError: 모델이 없거나 현재 환경과 맞지 않는 경우.
    """

    provider_name: ClassVar[str] = "ML"
    cost_free: ClassVar[bool] = True
    #: 세 답 중 가장 높은 확률은 항상 1/3 이상이다 → 모델이 고른 답을 그대로 따른다.
    min_confidence: ClassVar[float | None] = round(1 / len(CLASSES), 4)

    def __init__(self, model_dir: Path = MODEL_DIR) -> None:
        try:
            self.bundle = load_bundle(model_dir)
        except ModelStoreError as exc:
            raise AnalyzerError(str(exc)) from exc
        #: 이번 실행에서 분석한 심볼 → 예측 상세.
        self.predictions: dict[str, Prediction] = {}

    def analyze(
        self, df: pd.DataFrame, symbol: str, market_context: str | None = None, *, now: datetime | None = None
    ) -> AnalysisResult:
        """마지막으로 완성된 봉을 기준으로 신호를 분류한다.

        Parameters:
            df: 일봉. 지표 컬럼이 없으면 직접 계산한다 (이때는 60봉 이상 필요).
            symbol: 심볼. df에 symbol 컬럼이 있으면 시장 판별에는 그쪽을 쓴다
                (화면은 "BTC"처럼 줄인 이름을 넘기기 때문).
            market_context: 사용하지 않음 (인터페이스 호환용).
            now: 기준 시각 (테스트용).

        Returns:
            AnalysisResult.

        Raises:
            AnalyzerError: 데이터가 부족하거나 이 시장의 모델이 없는 경우.
        """
        if df.empty:
            raise AnalyzerError("빈 DataFrame은 분석할 수 없습니다.")
        source_symbol = str(df["symbol"].iloc[-1]) if "symbol" in df.columns else symbol
        category = category_of(source_symbol)
        estimator = self.bundle.estimators.get(category)
        if estimator is None:
            raise AnalyzerError(f"{category} 시장의 학습된 모델이 없습니다.")

        try:
            enriched = df if "ma60" in df.columns else add_indicators(df)
            candles = drop_incomplete_candle(enriched, category, now)
            features = build_features(candles)
        except (KeyError, ValueError) as exc:
            raise AnalyzerError(f"{symbol}: 특징을 계산하지 못했습니다 — {exc}") from exc
        if features.empty or features.iloc[-1].isna().any():
            raise AnalyzerError(f"{symbol}: 분류에 필요한 과거 데이터가 부족합니다 (60봉 이상 필요).")

        row = features.iloc[[-1]][list(FEATURES)].to_numpy(dtype=float)
        proba = apply_temperature(estimator.predict_proba(row), self.bundle.temperatures[category])[0]
        by_class = dict(zip(CLASSES, (float(p) for p in proba), strict=True))
        label = max(by_class, key=lambda c: by_class[c])
        last = candles.iloc[-1]
        # 규칙 분석기와 같은 척도: 하루 변동폭 7% → 0.7
        risk = round(min(1.0, max(0.0, float(last["atr"]) / float(last["close"]) * 10)), 4)
        as_of = pd.Timestamp(last["open_time"]).date().isoformat()
        self.predictions[symbol] = Prediction(
            signal=label, p_sell=round(by_class["SELL"], 4), p_hold=round(by_class["HOLD"], 4),
            p_buy=round(by_class["BUY"], 4), risk_score=risk, as_of=as_of, price=float(last["close"]),
        )
        caution = "" if self.bundle.edge_verified.get(category) else " 과거 검증에서 뚜렷한 우위는 확인되지 않음."
        return AnalysisResult(
            signal=Signal(label), confidence=round(by_class[label], 4), risk_score=risk,
            reason=(
                f"[분류 모델 {self.bundle.version}] 앞으로 {HORIZON_DAYS}거래일 {_SIGNAL_TEXT[label]} 예상 — "
                f"상승 {by_class['BUY']:.0%} / 유지 {by_class['HOLD']:.0%} / 하락 {by_class['SELL']:.0%} "
                f"({as_of} 종가 기준).{caution}"
            ),
        )
