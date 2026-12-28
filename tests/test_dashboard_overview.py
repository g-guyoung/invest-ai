"""한눈에 보기·AI 신호 탭과 기본 잠금 테스트 (외부 API 호출 없음)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from src.engine.base_analyzer import AnalyzerError
from src.portfolio import repository_factory
from src.portfolio.constants import CATEGORIES
from src.ui import signals_tab
from src.ui.overview_tab import (
    MAX_HOLDING_BARS,
    average_return,
    build_allocation_figure,
    build_holdings_figure,
    build_market_view,
)
from src.ui.signals_tab import (
    STALE_HOURS,
    build_confusion_figure,
    build_probability_figure,
    build_signal_frame,
    is_stale,
    load_metrics,
)
from src.ui.theme import change_text

KR, US, CRYPTO = CATEGORIES
_APP = Path(__file__).resolve().parents[1] / "src" / "ui" / "streamlit_app.py"


def _book(cash: float, **holdings: tuple[float, float]) -> dict:
    return {"cash": cash, "history": [], "holdings": {
        s: {"name": f"{s}사", "qty": q, "avg_price": p} for s, (q, p) in holdings.items()}}


def _signal(symbol: str, signal: str, confidence: float, **extra) -> dict:
    return {"category": KR, "symbol": symbol, "name": symbol, "signal": signal, "confidence": confidence,
            "p_buy": 0.5, "p_hold": 0.3, "p_sell": 0.2, "price": 10, "as_of": "2026-12-28", **extra}


class TestOverviewData:
    def test_market_view_uses_current_price(self):
        view = build_market_view(US, _book(900_000, AAPL=(1000, 100)), lambda c, s: 120.0)
        assert view.total == 1_020_000 and view.return_pct == pytest.approx(2.0)
        assert view.holdings[0].pnl_pct == pytest.approx(20.0) and view.unpriced == ()

    @pytest.mark.parametrize("price", [None, float("nan"), 0.0])
    def test_missing_price_falls_back_to_cost_and_is_reported(self, price):
        view = build_market_view(US, _book(900_000, AAPL=(1000, 100)), lambda c, s: price)
        assert view.total == 1_000_000 and view.unpriced == ("AAPL사",)
        assert build_holdings_figure([view]) is None

    def test_average_return_weights_markets_equally(self):
        views = [build_market_view(c, _book(cash), lambda c, s: None)
                 for c, cash in zip(CATEGORIES, (1_300_000, 1_000_000, 1_000_000), strict=True)]
        assert average_return(views) == pytest.approx(10.0)
        assert average_return([]) == 0.0

    def test_allocation_handles_empty_wallet(self):
        fig = build_allocation_figure([build_market_view(KR, _book(0), lambda c, s: None)])
        assert [t.x[0] for t in fig.data] == [0.0, 0.0]

    def test_holdings_figure_keeps_biggest_moves(self):
        book = _book(0, **{f"S{i}": (1, 100) for i in range(MAX_HOLDING_BARS + 3)})
        view = build_market_view(US, book, lambda c, s: 100.0 + int(s[1:]))
        bars = build_holdings_figure([view]).data[0]
        assert len(bars.x) == MAX_HOLDING_BARS and min(bars.x) == pytest.approx(3.0)

    def test_change_text_edge_cases(self):
        assert change_text(float("nan")) == "-" and change_text(-0.001) == "0.00%"


class TestSignals:
    def test_order_and_unknown_signal(self):
        frame = build_signal_frame([
            _signal("A", "HOLD", 0.9), _signal("B", "BUY", 0.5), _signal("C", "SELL", 0.6),
            _signal("D", "buy", 0.7), _signal("E", "???", 0.7),
        ])
        assert [s.split()[0] for s in frame["종목"]] == ["D", "B", "C", "A"]
        assert frame["신뢰도"].iloc[0] == pytest.approx(70)

    def test_missing_fields_do_not_crash(self):
        frame = build_signal_frame([{"symbol": "A", "signal": "BUY", "confidence": "x"}])
        assert len(frame) == 1 and len(build_probability_figure(frame).data) == 3
        assert build_signal_frame([]).empty

    def test_stale(self):
        now = datetime(2026, 12, 28, tzinfo=UTC)
        assert not is_stale((now - timedelta(hours=STALE_HOURS - 1)).isoformat(), now)
        assert is_stale((now - timedelta(hours=STALE_HOURS + 1)).isoformat(), now)
        assert is_stale(None, now) and is_stale("어제", now)

    def test_load_metrics(self, tmp_path):
        path = tmp_path / "metrics.json"
        assert load_metrics(path) == {}
        path.write_text("{깨짐", encoding="utf-8")
        assert load_metrics(path) == {}
        path.write_text("[1]", encoding="utf-8")
        assert load_metrics(path) == {}
        path.write_text('{"markets": {}}', encoding="utf-8")
        assert load_metrics(path) == {"markets": {}}

    def test_confusion_normalises_rows(self):
        z = build_confusion_figure([[1, 1, 2], [0, 0, 0], [0, 0, 5]]).data[0].z
        assert list(z[0]) == [0.25, 0.25, 0.5] and list(z[1]) == [0, 0, 0]


class TestCurrentSignals:
    """저장 기록 → 직접 계산 → 옛 기록 순서로 고른다."""

    FRESH = {"timestamp": datetime.now(UTC).isoformat(), "details": {"signals": [_signal("A", "BUY", 0.5)]}}
    OLD = {**FRESH, "timestamp": "2026-01-01T00:00:00+00:00"}
    LIVE = {**FRESH, "live": True}

    @pytest.mark.parametrize(("stored", "expected"), [(FRESH, FRESH), (OLD, LIVE), (None, LIVE)])
    def test_prefers_fresh_record(self, monkeypatch, stored, expected):
        monkeypatch.setattr(signals_tab, "_load_signals", lambda: stored)
        monkeypatch.setattr(signals_tab, "_compute_signals", lambda: self.LIVE)
        assert signals_tab.current_signals() is expected

    @pytest.mark.parametrize("stored", [OLD, None])
    def test_compute_failure_keeps_stored(self, monkeypatch, stored):
        def fail():
            raise AnalyzerError("모델 없음")
        monkeypatch.setattr(signals_tab, "_load_signals", lambda: stored)
        monkeypatch.setattr(signals_tab, "_compute_signals", fail)
        assert signals_tab.current_signals() is stored


class TestApp:
    @pytest.fixture
    def app(self, monkeypatch):
        testing = pytest.importorskip("streamlit.testing.v1")
        for name in ("SUPABASE_URL", "SUPABASE_KEY", "SUPABASE_SERVICE_ROLE_KEY",
                     "DASHBOARD_PASSWORD", "DASHBOARD_ALLOW_OPEN"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr("src.common.env_loader._LOADED", True)
        # 저장된 모델이 있어도 테스트가 시세를 조회하지 않게 한다.
        monkeypatch.setattr("src.ui.signals_tab._compute_signals", lambda: {"details": {"signals": []}})
        repository_factory.reset_cache()
        yield testing.AppTest.from_file(str(_APP), default_timeout=30)
        repository_factory.reset_cache()

    def test_locked_when_password_missing(self, app):
        app.run()
        assert not app.exception and not app.tabs and not app.metric
        assert "DASHBOARD_PASSWORD" in app.info[0].value

    def test_tabs_render_signals_and_metrics(self, app, monkeypatch, tmp_path):
        monkeypatch.setenv("DASHBOARD_ALLOW_OPEN", "true")
        path = tmp_path / "metrics.json"
        path.write_text(json.dumps({"trained_at": "2026-12-28", "markets": {KR: {
            "edge_verified": False,
            "holdout": {"accuracy": 0.4, "confusion": [[1, 2, 3]] * 3, "buy": {"n": 3, "hit_rate": 0.5}},
            "top_features": [{"name": "rsi", "importance": 0.1}],
        }}}), encoding="utf-8")
        monkeypatch.setattr(signals_tab.load_metrics, "__defaults__", (path,))
        monkeypatch.setattr(signals_tab, "_load_signals", lambda: {
            "timestamp": datetime.now(UTC).isoformat(), "details": {"signals": [_signal("A", "BUY", 0.5)]}})
        app.run()
        assert not app.exception and len(app.tabs) == 6
        assert any("확인되지 않았습니다" in w.value for w in app.warning)
        assert {"매수", "정확도", "매수 신호 적중률"} <= {m.label for m in app.metric}
