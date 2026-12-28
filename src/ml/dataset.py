"""
학습 데이터 수집 — 후보 종목의 과거 일봉을 모아 (특징, 라벨) 표로 만든다.

데이터 흐름:
    Yahoo 일봉 → 완성 봉만 → add_indicators → build_features + make_labels → 시장별 표

한계: 지금 거래되는 종목만 모으므로 상장폐지된 종목이 빠져 있다(생존 편향).
    과거 성과가 실제보다 좋아 보일 수 있다.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta

import pandas as pd

from src.common.retry import retry_with_backoff
from src.engine.indicators import add_indicators
from src.fetcher.base_fetcher import FetcherError
from src.fetcher.fetcher_registry import FetcherRegistry
from src.ml.features import FEATURES, build_features, drop_incomplete_candle, forward_returns, make_labels

logger = logging.getLogger(__name__)

HISTORY_YEARS = 10
MIN_BARS = 250  # 이보다 짧은 종목은 제외

PriceLoader = Callable[[str], pd.DataFrame]


def load_history(symbol: str, years: int = HISTORY_YEARS) -> pd.DataFrame:
    """Yahoo에서 여러 해의 일봉을 가져온다.

    Raises:
        FetcherError: 조회에 실패한 경우.
    """
    end = datetime.now(UTC).date() + timedelta(days=1)
    start = end - timedelta(days=365 * years)
    return FetcherRegistry.get_ohlcv(
        symbol=symbol, market="yahoo", interval="1d", limit=400 * years,
        start_date=start.isoformat(), end_date=end.isoformat(),
    )


def _load_with_retry(symbol: str) -> pd.DataFrame:
    """load_history에 지수 백오프 재시도를 붙인 것."""
    return retry_with_backoff(
        lambda: load_history(symbol), max_retries=3, backoff_seconds=2,
        retry_exceptions=(FetcherError,), logger=logger, action_name=f"{symbol} 과거 시세 조회",
    )


def build_samples(df: pd.DataFrame, symbol: str, category: str, now: datetime | None = None) -> pd.DataFrame:
    """한 종목의 일봉을 학습 표로 바꾼다.

    Parameters:
        df: 원본 일봉.
        symbol: 심볼 (표에 남길 이름).
        category: 시장 카테고리.
        now: 기준 시각 (미완성 봉 제거용).

    Returns:
        columns=[date, symbol, *FEATURES, label, fwd]. 특징이나 라벨이 없는 행은 뺀다.
    """
    candles = drop_incomplete_candle(df, category, now)
    # 거래정지일은 거래량 0에 같은 가격이 반복된다 → 학습할 정보가 없고 변동성만 왜곡한다.
    candles = candles[(candles["volume"] > 0) & (candles["close"] > 0)].reset_index(drop=True)
    enriched = add_indicators(candles)
    features = build_features(enriched)
    fwd = forward_returns(enriched)
    times = pd.to_datetime(enriched["open_time"])
    if times.dt.tz is not None:
        times = times.dt.tz_localize(None)
    table = features.assign(
        date=times.dt.normalize(), symbol=symbol, fwd=fwd, label=make_labels(fwd, features["vol_20"])
    )
    table = table.dropna(subset=[*FEATURES, "label", "fwd"])
    return table[["date", "symbol", *FEATURES, "label", "fwd"]].astype({"label": int})


def build_market_dataset(
    category: str, symbols: Sequence[str], loader: PriceLoader | None = None, now: datetime | None = None
) -> pd.DataFrame:
    """시장 하나의 학습 표를 만든다.

    Parameters:
        category: 시장 카테고리.
        symbols: Yahoo 심볼 목록.
        loader: 심볼 → 일봉 함수 (생략 시 Yahoo, 3회 재시도).
        now: 기준 시각.

    Returns:
        날짜순으로 정렬된 표.

    Raises:
        FetcherError: 종목의 절반 이상을 못 가져온 경우. 일부만으로 학습한 모델이
            기존 모델을 조용히 대체하지 않게 한다.
    """
    load = loader or _load_with_retry
    tables: list[pd.DataFrame] = []
    failed: list[str] = []
    for symbol in symbols:
        try:
            df = load(symbol)
        except FetcherError as exc:
            logger.warning(f"{symbol}: 과거 시세 조회 실패 — {exc}")
            failed.append(symbol)
            continue
        if len(df) < MIN_BARS:
            logger.info(f"{symbol}: 일봉 {len(df)}개뿐이라 학습에서 제외")
            continue
        tables.append(build_samples(df, symbol, category, now))
    if not tables or len(failed) * 2 >= len(symbols):
        raise FetcherError(f"{category}: 학습 데이터가 부족합니다 (실패 {len(failed)}/{len(symbols)})")
    return pd.concat(tables).sort_values(["date", "symbol"]).reset_index(drop=True)
