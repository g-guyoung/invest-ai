"""
오늘의 신호 요약 — 자동매매가 분석한 결과를 대시보드가 읽을 형태로 바꾼다.

저장 위치는 기존 하트비트 테이블(component="ml_signals")이다. 새 테이블을 만들지 않으므로
사용자가 SQL을 추가로 실행할 필요가 없다. 시세로 계산한 신호만 담고 잔액·보유 정보는 넣지 않는다.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import asdict
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from src.engine.base_analyzer import AnalyzerError
from src.engine.ml_analyzer import MLAnalyzer
from src.fetcher.base_fetcher import FetcherError
from src.fetcher.fetcher_registry import FetcherRegistry
from src.ml.features import HORIZON_DAYS
from src.monitoring.heartbeat import Heartbeat

if TYPE_CHECKING:
    from src.trading.auto_trader import WatchlistItem

logger = logging.getLogger(__name__)

ML_SIGNALS_COMPONENT = "ml_signals"


def build_snapshot(analyzer: MLAnalyzer, items: Iterable[WatchlistItem]) -> dict[str, Any]:
    """분석이 끝난 종목의 예측을 모은다.

    Parameters:
        analyzer: 이번 실행에 쓴 분석기.
        items: 감시 종목 (분석하지 못한 종목은 결과에서 빠진다).

    Returns:
        {"model_version", "horizon_days", "signals": [...]}.
    """
    signals = []
    for item in items:
        prediction = analyzer.predictions.get(item.yahoo_symbol)
        if prediction is None:
            continue
        detail = asdict(prediction)
        signals.append({
            "category": item.category, "symbol": item.display_symbol, "name": item.name,
            "confidence": max(prediction.p_sell, prediction.p_hold, prediction.p_buy), **detail,
        })
    return {"model_version": analyzer.bundle.version, "horizon_days": HORIZON_DAYS, "signals": signals}


def compute_live_snapshot(items: Iterable[WatchlistItem], analyzer: MLAnalyzer | None = None) -> dict[str, Any]:
    """저장된 기록이 없을 때 시세를 직접 조회해 신호를 계산한다 (매매는 하지 않음).

    종목마다 시세를 조회하므로 화면에서는 결과를 캐시해서 쓴다.

    Parameters:
        items: 계산할 종목.
        analyzer: 분석기 (생략 시 저장된 모델).

    Returns:
        build_snapshot()과 같은 형식. 조회·분석에 실패한 종목은 빠진다.

    Raises:
        AnalyzerError: 학습된 모델이 없는 경우.
    """
    model = analyzer or MLAnalyzer()
    targets = list(items)
    for item in targets:
        try:
            df = FetcherRegistry.get_ohlcv(symbol=item.yahoo_symbol, market="yahoo", interval="1d", limit=100)
            model.analyze(df, item.yahoo_symbol)
        except (FetcherError, AnalyzerError) as exc:
            logger.warning(f"{item.display_symbol} 신호 계산 실패: {exc}")
    return build_snapshot(model, targets)


def snapshot_heartbeat(snapshot: dict[str, Any], now: datetime | None = None) -> Heartbeat:
    """요약을 원격에 기록할 하트비트로 감싼다."""
    timestamp = (now or datetime.now(UTC)).isoformat(timespec="seconds")
    return Heartbeat(ML_SIGNALS_COMPONENT, timestamp, "ok", snapshot)
