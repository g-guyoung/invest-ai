"""
포트폴리오 평가(Mark-to-Market) 모듈.

목적: 보유 종목을 "매수 원가"가 아니라 "현재 시세"로 평가해 총자산을 계산한다.

왜 필요한가
-----------
RiskGuard의 최대 낙폭(MDD) 검사는 `현금 + 보유 평가금액`을 초기자금과 비교한다.
과거 AutoTrader는 보유분을 **원가(qty × avg_price)** 로 계산했는데, 이 방식에서는

- 시세가 올라도 낙폭이 줄어들지 않고,
- 한 번 손실(예: 2026-09 SOFI NaN 사고로 현금 유실)이 나면 원가 기준 총자산이 영원히
  회복되지 않아 해당 카테고리 매수가 **영구 차단**된다 (9/6~10/28 미국 주식 143건 차단).

평가금액 기준으로 바꾸면 시세 회복이 곧바로 낙폭 회복으로 반영된다.

설계 노트
---------
- 시세 조회는 `PriceLookup` 함수(카테고리, 표시 심볼 → 가격)로 주입한다 (DI).
  테스트에서는 dict 기반 람다를, 운영에서는 Yahoo 최근 종가 조회를 쓴다.
- 시세를 못 가져온 종목은 원가로 폴백하고, 어느 종목이 폴백됐는지 함께 반환한다
  (조용한 폴백 금지 — 호출자가 로그로 남길 수 있게).
- 비정상 가격(NaN/0/음수/inf)은 "못 가져온 것"과 동일하게 취급한다.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

#: (카테고리, 표시 심볼) → 현재가. 조회 실패 시 None.
PriceLookup = Callable[[str, str], float | None]


def _valid_price(price: Any) -> bool:
    """가격이 유한한 양수인지 검사한다 (NaN·inf·0·음수·None 거부)."""
    try:
        value = float(price)
    except (TypeError, ValueError):
        return False
    return math.isfinite(value) and value > 0


@dataclass(frozen=True)
class Valuation:
    """카테고리 평가 결과.

    Attributes:
        cash: 보유 현금.
        holdings_value: 보유 종목 평가금액 합계.
        cost_fallback_symbols: 시세 조회 실패로 원가 평가한 종목 목록.
    """

    cash: float
    holdings_value: float
    cost_fallback_symbols: tuple[str, ...] = field(default_factory=tuple)

    @property
    def total(self) -> float:
        """총자산 (현금 + 평가금액)."""
        return self.cash + self.holdings_value


def value_book(
    book: Mapping[str, Any],
    category: str,
    price_lookup: PriceLookup,
    overrides: Mapping[str, float] | None = None,
) -> Valuation:
    """한 카테고리 장부(book)를 현재 시세로 평가한다.

    Purpose:
        RiskGuard 낙폭·일일손실 검사에 쓰일 평가 기준 총자산을 계산한다.

    Parameters:
        book: session_portfolio 장부 dict — `{"cash": float, "holdings": {symbol: {"qty", "avg_price", ...}}}`.
        category: 시장 카테고리 (price_lookup에 전달).
        price_lookup: (카테고리, 심볼) → 현재가 함수.
        overrides: 이미 알고 있는 현재가 {심볼: 가격} — 지금 분석 중인 종목처럼
            추가 조회가 필요 없는 경우 사용한다.

    Returns:
        Valuation(현금, 평가금액, 원가 폴백 종목 목록).

    Raises:
        없음. 개별 종목 조회 예외는 원가 폴백으로 처리한다.

    Examples:
        >>> book = {"cash": 100.0, "holdings": {"AAPL": {"qty": 2, "avg_price": 10.0}}}
        >>> value_book(book, "US", lambda c, s: 15.0).total
        130.0
    """
    known = dict(overrides or {})
    holdings_value = 0.0
    fallbacks: list[str] = []

    for symbol, holding in book.get("holdings", {}).items():
        qty = float(holding.get("qty", 0) or 0)
        if qty <= 0:
            continue

        price: float | None = known.get(symbol)
        if not _valid_price(price):
            try:
                price = price_lookup(category, symbol)
            except Exception as exc:  # noqa: BLE001 - 시세 조회 실패는 원가 폴백 (평가 중단 금지)
                logger.warning(f"{symbol} 시세 조회 실패, 원가로 평가: {exc}")
                price = None

        if not _valid_price(price):
            price = float(holding.get("avg_price", 0) or 0)
            fallbacks.append(symbol)

        holdings_value += qty * float(price or 0.0)

    return Valuation(
        cash=float(book.get("cash", 0.0)),
        holdings_value=holdings_value,
        cost_fallback_symbols=tuple(fallbacks),
    )


class CachingPriceLookup:
    """한 번의 실행 동안 같은 종목 시세를 중복 조회하지 않도록 캐시하는 래퍼.

    AutoTrader는 종목 9개를 돌면서 매번 장부 전체를 평가하므로, 캐시가 없으면
    같은 보유 종목 시세를 여러 번 조회하게 된다 (외부 API 호출 낭비).

    Args:
        inner: 실제 시세 조회 함수.
    """

    def __init__(self, inner: PriceLookup) -> None:
        self._inner = inner
        self._cache: dict[tuple[str, str], float | None] = {}

    def __call__(self, category: str, symbol: str) -> float | None:
        """캐시된 시세를 반환하고, 없으면 조회해 저장한다 (실패도 캐시)."""
        key = (category, symbol)
        if key not in self._cache:
            self._cache[key] = self._inner(category, symbol)
        return self._cache[key]

    def remember(self, category: str, symbol: str, price: float) -> None:
        """이미 알고 있는 시세를 캐시에 넣는다 (예: 방금 분석한 종목의 종가)."""
        if _valid_price(price):
            self._cache[(category, symbol)] = float(price)

    def clear(self) -> None:
        """캐시를 비운다 (실행 단위가 바뀔 때)."""
        self._cache.clear()


def yahoo_last_close(category: str, symbol: str) -> float | None:
    """Yahoo Finance에서 종목의 최근 유효 종가를 조회한다 (운영 기본 PriceLookup).

    Parameters:
        category: 시장 카테고리 (표시 심볼 → Yahoo 심볼 변환에 사용).
        symbol: 포트폴리오 표시 심볼 (예: "005930", "AAPL", "BTC").

    Returns:
        최근 유효 종가. 조회 실패·데이터 없음이면 None.
    """
    # 지연 임포트: 테스트·순수 계산 경로에서 yfinance/네트워크 의존을 피한다.
    from src.fetcher.fetcher_registry import FetcherRegistry
    from src.ui.symbol_catalog import normalize_symbol

    info = normalize_symbol(symbol, category)
    if info is None:
        return None
    try:
        df = FetcherRegistry.get_ohlcv(symbol=info["yahoo_symbol"], market="yahoo", interval="1d", limit=5)
    except Exception as exc:  # noqa: BLE001 - 조회 실패는 None으로 알리고 호출자가 폴백
        logger.warning(f"{symbol} 최근 종가 조회 실패: {exc}")
        return None
    if df is None or df.empty or "close" not in df.columns:
        return None
    closes = [float(v) for v in df["close"].tolist() if _valid_price(v)]
    return closes[-1] if closes else None
