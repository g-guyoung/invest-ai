"""
src/portfolio/valuation.py + AutoTrader 평가금액 기준 낙폭 검사 테스트.

핵심 회귀 시나리오: 원가 기준이면 손실 후 영구 차단되던 카테고리가,
시세 회복 시 평가금액 기준으로는 다시 매수 가능해야 한다.
"""

from __future__ import annotations

import math
from datetime import timedelta

import numpy as np
import pandas as pd
import pytest

from src.engine.base_analyzer import AnalysisResult, BaseAnalyzer, Signal
from src.portfolio import repository_factory
from src.portfolio import session_portfolio as sp
from src.portfolio.valuation import CachingPriceLookup, value_book, yahoo_last_close
from src.trading.auto_trader import AutoTrader, WatchlistItem
from src.trading.deployment_pacing import CAMPAIGN_START_DATE

CAT = "🇺🇸 미국 주식"


def _book(cash: float, holdings: dict) -> dict:
    return {"cash": cash, "holdings": holdings, "history": []}


# ── value_book ───────────────────────────────────────────────
class TestValueBook:
    def test_uses_market_price(self):
        book = _book(100.0, {"AAPL": {"qty": 2, "avg_price": 10.0}})
        v = value_book(book, CAT, lambda c, s: 15.0)
        assert v.holdings_value == 30.0
        assert v.total == 130.0
        assert v.cost_fallback_symbols == ()

    def test_override_skips_lookup(self):
        calls: list[str] = []

        def lookup(c: str, s: str) -> float:
            calls.append(s)
            return 1.0

        book = _book(0.0, {"AAPL": {"qty": 1, "avg_price": 10.0}})
        v = value_book(book, CAT, lookup, overrides={"AAPL": 50.0})
        assert v.total == 50.0
        assert calls == []

    @pytest.mark.parametrize("bad", [None, math.nan, 0.0, -1.0, math.inf])
    def test_invalid_price_falls_back_to_cost(self, bad):
        book = _book(0.0, {"SOFI": {"qty": 10, "avg_price": 7.0}})
        v = value_book(book, CAT, lambda c, s: bad)
        assert v.total == 70.0
        assert v.cost_fallback_symbols == ("SOFI",)

    def test_lookup_exception_falls_back_to_cost(self):
        def boom(c: str, s: str) -> float:
            raise ConnectionError("network down")

        book = _book(5.0, {"X": {"qty": 1, "avg_price": 3.0}})
        v = value_book(book, CAT, boom)
        assert v.total == 8.0
        assert v.cost_fallback_symbols == ("X",)

    def test_zero_qty_ignored_and_empty_book(self):
        assert value_book(_book(9.0, {"A": {"qty": 0, "avg_price": 99.0}}), CAT, lambda c, s: 1.0).total == 9.0
        assert value_book({}, CAT, lambda c, s: 1.0).total == 0.0


class TestCachingPriceLookup:
    def test_caches_including_failures(self):
        calls: list[str] = []

        def inner(c: str, s: str) -> float | None:
            calls.append(s)
            return None if s == "BAD" else 2.0

        lookup = CachingPriceLookup(inner)
        assert lookup(CAT, "A") == 2.0
        assert lookup(CAT, "A") == 2.0
        assert lookup(CAT, "BAD") is None
        assert lookup(CAT, "BAD") is None
        assert calls == ["A", "BAD"]

    def test_remember_and_clear(self):
        lookup = CachingPriceLookup(lambda c, s: 1.0)
        lookup.remember(CAT, "A", 42.0)
        lookup.remember(CAT, "B", math.nan)  # 무효 가격은 기억하지 않음
        assert lookup(CAT, "A") == 42.0
        assert lookup(CAT, "B") == 1.0
        lookup.clear()
        assert lookup(CAT, "A") == 1.0


class TestYahooLastClose:
    def test_returns_last_finite_close(self, monkeypatch):
        df = pd.DataFrame({"close": [1.0, 2.0, np.nan]})
        monkeypatch.setattr("src.fetcher.fetcher_registry.FetcherRegistry.get_ohlcv", lambda **kw: df)
        assert yahoo_last_close(CAT, "AAPL") == 2.0

    def test_returns_none_on_error_or_empty(self, monkeypatch):
        def boom(**kw):
            raise RuntimeError("x")

        monkeypatch.setattr("src.fetcher.fetcher_registry.FetcherRegistry.get_ohlcv", boom)
        assert yahoo_last_close(CAT, "AAPL") is None
        monkeypatch.setattr("src.fetcher.fetcher_registry.FetcherRegistry.get_ohlcv", lambda **kw: pd.DataFrame())
        assert yahoo_last_close(CAT, "AAPL") is None

    def test_maps_display_symbol_to_yahoo(self, monkeypatch):
        seen: dict = {}

        def fake(**kw):
            seen.update(kw)
            return pd.DataFrame({"close": [3.0]})

        monkeypatch.setattr("src.fetcher.fetcher_registry.FetcherRegistry.get_ohlcv", fake)
        yahoo_last_close("🇰🇷 한국 주식", "005930")
        assert seen["symbol"] == "005930.KS"


# ── AutoTrader 회귀: 평가금액 기준 낙폭 ─────────────────────────
class _Buy(BaseAnalyzer):
    def analyze(self, df, symbol, market_context=None):
        return AnalysisResult(signal=Signal.BUY, confidence=0.9, reason="매수", risk_score=0.2)


@pytest.fixture(autouse=True)
def _session_repo(monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    repository_factory.reset_cache()
    yield
    repository_factory.reset_cache()


def _ohlcv(last: float) -> pd.DataFrame:
    n = 60
    close = np.full(n, last)
    return pd.DataFrame({
        "open_time": pd.date_range("2026-01-01", periods=n, freq="D"),
        "open": close, "high": close, "low": close, "close": close,
        "volume": np.full(n, 1e6),
    })


def _state_after_loss() -> dict:
    """원가 기준으로는 낙폭 -20%인 장부: 현금 20만 + PLTR 원가 60만(시세는 별도)."""
    state: dict = {}
    sp.init_portfolio(state)
    book = state["portfolio"][CAT]
    book["cash"] = 200_000.0
    book["holdings"] = {"PLTR": {"name": "Palantir", "qty": 1000.0, "avg_price": 600.0}}
    return state


ITEM = WatchlistItem(CAT, "AAPL", "AAPL", "Apple")
TODAY = CAMPAIGN_START_DATE + timedelta(days=1)


def test_recovered_market_value_allows_buy(monkeypatch):
    """PLTR 시세가 원가 600 → 750으로 회복: 평가 총자산 95만(-5%) → 매수 허용."""
    monkeypatch.setattr("src.trading.auto_trader.FetcherRegistry.get_ohlcv", lambda **kw: _ohlcv(100.0))
    trader = AutoTrader(analyzer=_Buy(), watchlist=[ITEM], today=TODAY, price_lookup=lambda c, s: 750.0)
    decision = trader.run_once(_state_after_loss(), ITEM)
    assert decision.executed is True, decision.message


def test_real_market_loss_still_blocks(monkeypatch):
    """시세가 원가보다 더 떨어졌으면(600 → 500, 평가 70만 = -30%) 여전히 차단."""
    monkeypatch.setattr("src.trading.auto_trader.FetcherRegistry.get_ohlcv", lambda **kw: _ohlcv(100.0))
    trader = AutoTrader(analyzer=_Buy(), watchlist=[ITEM], today=TODAY, price_lookup=lambda c, s: 500.0)
    decision = trader.run_once(_state_after_loss(), ITEM)
    assert decision.executed is False
    assert "낙폭" in decision.message


def test_price_lookup_failure_falls_back_to_cost(monkeypatch):
    """시세 조회 실패 시 원가(-20%)로 평가 → 차단 (안전한 쪽으로 폴백)."""
    monkeypatch.setattr("src.trading.auto_trader.FetcherRegistry.get_ohlcv", lambda **kw: _ohlcv(100.0))
    trader = AutoTrader(analyzer=_Buy(), watchlist=[ITEM], today=TODAY, price_lookup=lambda c, s: None)
    decision = trader.run_once(_state_after_loss(), ITEM)
    assert decision.executed is False
    assert "낙폭" in decision.message
