"""2026-12-28 운영 보강 테스트 — 청산 규칙·AI 일시 중지·자산 기록·실전 판정·백업·화면 가공.

외부 API(Yahoo·Supabase·AI)는 호출하지 않는다.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from scripts.backup_db import backup
from src.common.env_loader import env_flag
from src.database.supabase_client import SupabaseClient, SupabaseError
from src.engine.base_analyzer import AnalysisResult, AnalyzerError, BaseAnalyzer, Signal
from src.engine.ensemble_analyzer import EnsembleAnalyzer, create_analyzer
from src.engine.indicators import add_indicators
from src.engine.rule_analyzer import RuleBasedAnalyzer
from src.execution.risk_guard import RiskGuard
from src.monitoring.heartbeat import evaluate_heartbeat
from src.monitoring.status_board import is_credit_exhausted
from src.portfolio import repository_factory
from src.portfolio import session_portfolio as sp
from src.portfolio.equity import compute_equity_stats, load_baselines, record_snapshot
from src.portfolio.supabase_repository import SupabasePortfolioRepository
from src.portfolio.valuation import Valuation
from src.trading import auto_trader as at
from src.trading.auto_trader import AutoTrader, TradeDecision, WatchlistItem, all_analyses_failed, report_run
from src.trading.deployment_pacing import (
    CAMPAIGN_DURATION_DAYS,
    CAMPAIGN_START_DATE,
    compute_deployment_status,
    pacing_adjusted_min_confidence,
)
from src.trading.exit_rules import ExitKind, ExitPolicy, evaluate_exit
from src.trading.go_live import evaluate_go_live, render_report
from src.ui.auth import verify_password
from src.ui.portfolio_view import build_return_series, build_trade_frame, holding_key

_APP = Path(__file__).resolve().parents[1] / "src" / "ui" / "streamlit_app.py"
KR, US, CRYPTO = sp.CATEGORIES
AFTER_CAMPAIGN = CAMPAIGN_START_DATE + timedelta(days=CAMPAIGN_DURATION_DAYS + 60)
AAPL = WatchlistItem(US, "AAPL", "AAPL", "Apple")
TSLA = WatchlistItem(US, "TSLA", "TSLA", "Tesla")
CREDIT_ERROR = "Claude 분석 실패: 400 Your credit balance is too low to access the Anthropic API."


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    """세션 저장소로 고정하고 관련 환경변수를 비운다."""
    for name in ("SUPABASE_URL", "SUPABASE_KEY", "SUPABASE_SERVICE_ROLE_KEY",
                 "KILL_SWITCH", "AI_CREDIT_PAUSE", "DASHBOARD_PASSWORD", "DASHBOARD_ALLOW_OPEN"):
        monkeypatch.delenv(name, raising=False)
    repository_factory.reset_cache()
    yield
    repository_factory.reset_cache()


def _ohlcv(last: float, n: int = 100, step: float = 0.0) -> pd.DataFrame:
    close = last - (n - 1 - np.arange(n, dtype=float)) * step
    return pd.DataFrame({
        "open": close, "high": close + 1, "low": close - 1, "close": close, "volume": np.full(n, 1e6),
    })


class _Analyzer(BaseAnalyzer):
    def __init__(self, signal: Signal = Signal.HOLD, error: str | None = None) -> None:
        self.signal, self.error, self.calls = signal, error, []

    def analyze(self, df, symbol, market_context=None):
        self.calls.append(symbol)
        if self.error:
            raise AnalyzerError(self.error)
        return AnalysisResult(signal=self.signal, confidence=0.9, reason="r", risk_score=0.1)


class _Store:
    def __init__(self, rows=(), boom=False) -> None:
        self.rows, self.boom, self.saved = list(rows), boom, []

    def upsert_equity_snapshot(self, user_id, category, snapshot_date, cash, holdings_value):
        if self.boom:
            raise RuntimeError("db down")
        self.saved.append((category, snapshot_date, cash + holdings_value))
        return True

    def get_equity_snapshots(self, user_id, since):
        if self.boom:
            raise RuntimeError("db down")
        return [r for r in self.rows if r["snapshot_date"] >= since]


def _snap(day: date, category: str, total: float) -> dict:
    return {"snapshot_date": day.isoformat(), "category": category, "cash": total, "holdings_value": 0}


def _prices(monkeypatch, prices: dict[str, float | None]) -> None:
    def get(*, symbol, **_):
        value = prices.get(symbol)
        return None if value is None else _ohlcv(value)

    monkeypatch.setattr("src.trading.auto_trader.FetcherRegistry.get_ohlcv", get)


def _preload(monkeypatch, *buys: tuple[str, str, float, float]) -> dict:
    """run_all이 만드는 빈 상태를 미리 보유 종목이 있는 상태로 채운다."""
    seed: dict = {}
    sp.init_portfolio(seed)
    for category, symbol, price, amount in buys:
        assert sp.buy(seed, category, symbol, symbol, price, amount)[0]

    monkeypatch.setattr(at.sp, "init_portfolio", lambda state: state.setdefault("portfolio", seed["portfolio"]))
    return seed["portfolio"]


# ── 청산 규칙 ────────────────────────────────────────────────
class TestExitRules:
    def test_percentage_stop_without_atr(self):
        assert evaluate_exit(100, 90, None, ExitPolicy()).kind is ExitKind.STOP_LOSS
        assert evaluate_exit(100, 90.1, None, ExitPolicy()) is None

    def test_atr_tightens_but_never_widens_stop(self):
        assert evaluate_exit(100, 96.9, 1.0, ExitPolicy()).trigger_price == 97
        assert evaluate_exit(100, 89, 50.0, ExitPolicy()).trigger_price == 90

    def test_take_profit_needs_atr(self):
        assert evaluate_exit(100, 106, 1.0, ExitPolicy()).kind is ExitKind.TAKE_PROFIT
        assert evaluate_exit(100, 500, None, ExitPolicy()) is None

    @pytest.mark.parametrize("price", [float("nan"), 0, -1, float("inf")])
    def test_bad_price_never_sells(self, price):
        assert evaluate_exit(100, price, 1.0, ExitPolicy()) is None

    def test_nan_atr_falls_back_to_percentage(self):
        assert evaluate_exit(100, 95, float("nan"), ExitPolicy()) is None

    def test_invalid_policy(self):
        with pytest.raises(ValueError):
            ExitPolicy(max_loss_pct=0)
        with pytest.raises(ValueError):
            ExitPolicy(atr_stop_multiple=0)


class TestAutoTraderExits:
    def test_stop_loss_runs_even_when_ai_is_out_of_credit(self, monkeypatch):
        book = _preload(monkeypatch, (US, "AAPL", 100, 100_000))
        _prices(monkeypatch, {"AAPL": 80, "TSLA": 50})
        analyzer = _Analyzer(error=CREDIT_ERROR)
        decisions = AutoTrader(analyzer, watchlist=[TSLA], today=AFTER_CAMPAIGN).run_all()

        assert decisions[0].exit_kind == "손절" and decisions[0].executed
        assert "AAPL" not in book[US]["holdings"]
        assert book[US]["cash"] == pytest.approx(980_000)

    def test_exited_symbol_not_rebought_same_run(self, monkeypatch):
        book = _preload(monkeypatch, (US, "AAPL", 100, 100_000))
        _prices(monkeypatch, {"AAPL": 80})
        analyzer = _Analyzer(Signal.BUY)
        decisions = AutoTrader(analyzer, watchlist=[AAPL], today=AFTER_CAMPAIGN).run_all()
        assert analyzer.calls == [] and decisions[1].skipped
        assert not book[US]["holdings"]

    def test_missing_price_keeps_holding_and_checks_the_rest(self, monkeypatch):
        book = _preload(monkeypatch, (US, "AAPL", 100, 100_000), (US, "TSLA", 100, 100_000))
        _prices(monkeypatch, {"AAPL": None, "TSLA": 80})
        AutoTrader(_Analyzer(), watchlist=[], today=AFTER_CAMPAIGN).run_all()
        assert set(book[US]["holdings"]) == {"AAPL"}


# ── AI 일시 중지 ─────────────────────────────────────────────
class TestAiPause:
    def test_only_first_symbol_is_tried(self, monkeypatch):
        _prices(monkeypatch, {"AAPL": 100, "TSLA": 100})
        analyzer = _Analyzer(error=CREDIT_ERROR)
        trader = AutoTrader(analyzer, watchlist=[AAPL, TSLA], today=AFTER_CAMPAIGN)
        decisions = trader.run_all()
        assert analyzer.calls == ["AAPL"] and decisions[1].skipped
        assert trader.ai_pause_reason
        assert all_analyses_failed(decisions)  # 설정이 없으면 여전히 실패로 드러난다

    def test_other_errors_do_not_pause(self, monkeypatch):
        _prices(monkeypatch, {"AAPL": 100, "TSLA": 100})
        analyzer = _Analyzer(error="429 rate limit")
        AutoTrader(analyzer, watchlist=[AAPL, TSLA], today=AFTER_CAMPAIGN).run_all()
        assert analyzer.calls == ["AAPL", "TSLA"]

    def test_ensemble_keeps_trying(self, monkeypatch):
        _prices(monkeypatch, {"AAPL": 100, "TSLA": 100})
        inner = _Analyzer(error=CREDIT_ERROR)
        AutoTrader(EnsembleAnalyzer([inner]), watchlist=[AAPL, TSLA], today=AFTER_CAMPAIGN).run_all()
        assert inner.calls == ["AAPL", "TSLA"]

    @pytest.mark.parametrize(("setting", "code"), [("true", 0), ("", 1), ("false", 1)])
    def test_exit_code_follows_setting(self, monkeypatch, setting, code):
        _prices(monkeypatch, {"AAPL": 100})
        monkeypatch.setenv("AI_CREDIT_PAUSE", setting)
        monkeypatch.setattr(at, "load_environment", lambda: None)
        monkeypatch.setattr(at, "create_analyzer", lambda: _Analyzer(error=CREDIT_ERROR))
        monkeypatch.setattr(at, "build_daily_watchlist", lambda sample_size: [AAPL])
        monkeypatch.setattr("src.trading.auto_trader_logger.log_auto_trade_result", lambda d: None)
        reported = {}
        monkeypatch.setattr(at, "report_run", lambda d, **kw: reported.update(kw))
        assert at.main() == code
        assert reported == {"failed": bool(code), "paused": not code}

    def test_portfolio_load_failure_is_reported_without_trading(self, monkeypatch):
        def boom(state):
            raise SupabaseError("지갑 조회 실패")

        analyzer = _Analyzer(Signal.BUY)
        monkeypatch.setattr(at, "load_environment", lambda: None)
        monkeypatch.setattr(at, "create_analyzer", lambda: analyzer)
        monkeypatch.setattr(at.sp, "init_portfolio", boom)
        monkeypatch.setattr("src.trading.auto_trader_logger.log_auto_trade_result", lambda d: None)
        reported = []
        monkeypatch.setattr(at, "report_run", lambda d, **kw: reported.append((d, kw)))
        assert at.main() == 1 and analyzer.calls == []
        assert "지갑 조회 실패" in reported[0][0][0].error

    @pytest.mark.parametrize(
        ("day", "executed", "sent"),
        [(date(2026, 12, 28), False, 1), (date(2026, 12, 29), False, 0), (date(2026, 12, 29), True, 1)],
    )
    def test_paused_alert_weekly_or_on_trade(self, monkeypatch, day, executed, sent):
        class _Notifier:
            alerts: list = []

            def send(self, alert):
                self.alerts.append(alert)

        notifier = _Notifier()
        notifier.alerts = []
        beats = []
        monkeypatch.setattr(at, "write_heartbeat", lambda c, s, d: beats.append((s, d)))
        monkeypatch.setattr(at, "publish_heartbeat", lambda b, s: True)
        decisions = [TradeDecision(item=AAPL, error=CREDIT_ERROR)]
        if executed:
            decisions.append(TradeDecision(item=TSLA, signal=Signal.SELL, executed=True, exit_kind="손절"))
        report_run(decisions, failed=False, paused=True, notifier=notifier, today=day)
        assert len(notifier.alerts) == sent
        assert beats[0][0] == "degraded" and beats[0][1]["ai_paused"]  # 기록은 항상 남는다

    def test_heartbeat_text(self):
        now = pd.Timestamp("2026-12-28T00:00:00Z").to_pydatetime()
        report = evaluate_heartbeat(
            {"timestamp": now.isoformat(), "status": "degraded", "details": {"ai_paused": True}}, now=now)
        assert report.healthy and "일시 중지" in report.reason

    def test_credit_detection(self):
        assert is_credit_exhausted("error: insufficient_quota")
        assert not is_credit_exhausted(None)


# ── 캠페인 종료 / Kill Switch ────────────────────────────────
class TestCampaignEnd:
    def test_no_forcing_after_end(self):
        last_day = CAMPAIGN_START_DATE + timedelta(days=CAMPAIGN_DURATION_DAYS - 1)
        on_last = compute_deployment_status(US, 1e6, 1e6, today=last_day)
        after = compute_deployment_status(US, 1e6, 1e6, today=last_day + timedelta(days=1))
        assert on_last.force_mode
        assert not after.force_mode and not after.behind_schedule
        assert pacing_adjusted_min_confidence(0.6, after) == 0.6

    def test_hold_signal_buys_nothing_after_end(self, monkeypatch):
        book = _preload(monkeypatch)
        _prices(monkeypatch, {"AAPL": 100})
        AutoTrader(_Analyzer(Signal.HOLD), watchlist=[AAPL], today=AFTER_CAMPAIGN).run_all()
        assert book[US]["cash"] == sp.INITIAL_BALANCE


def test_kill_switch_env_blocks_buys(monkeypatch, tmp_path):
    guard = RiskGuard(kill_switch_file=tmp_path / "none")
    assert not guard.is_kill_switch_on()
    monkeypatch.setenv("KILL_SWITCH", "TRUE")
    assert not guard.check_buy(10_000, 1e6, 1e6, 1e6).allowed


def test_env_flag(monkeypatch):
    monkeypatch.setenv("X_FLAG", "")
    assert env_flag("X_FLAG", default=True) and not env_flag("X_FLAG")
    monkeypatch.setenv("X_FLAG", "no")
    assert not env_flag("X_FLAG", default=True)


# ── 자산 기록 / 일일 손실 한도 ───────────────────────────────
class TestEquity:
    def test_stats(self):
        stats = compute_equity_stats([100, 120, 90, 110])
        assert stats.max_drawdown == 0.25 and stats.total_return == pytest.approx(0.1)
        assert compute_equity_stats([]).days == 0

    def test_baseline_ignores_today_and_stale(self):
        today = date(2026, 12, 28)
        store = _Store([_snap(today, US, 1), _snap(today - timedelta(days=2), US, 5),
                        _snap(today - timedelta(days=1), US, 7), _snap(today - timedelta(days=30), KR, 9)])
        assert load_baselines(store, 1, today) == {US: 7}
        assert load_baselines(_Store(boom=True), 1, today) == {}
        assert load_baselines(None, 1, today) == {}

    def test_record_skips_unpriced_and_survives_errors(self):
        store, today = _Store(), date(2026, 12, 28)
        assert not record_snapshot(store, 1, US, Valuation(1, 2, ("AAPL",)), today)
        assert record_snapshot(store, 1, US, Valuation(1, 2), today)
        assert store.saved == [(US, "2026-12-28", 3)]
        assert not record_snapshot(_Store(boom=True), 1, US, Valuation(1, 2), today)

    @pytest.mark.parametrize(("yesterday", "bought"), [(1_000_000, True), (1_050_000, False)])
    def test_daily_loss_limit_now_blocks_buys(self, monkeypatch, yesterday, bought):
        book = _preload(monkeypatch)
        _prices(monkeypatch, {"AAPL": 100})
        store = _Store([_snap(AFTER_CAMPAIGN - timedelta(days=1), US, yesterday)])
        decisions = AutoTrader(
            _Analyzer(Signal.BUY), watchlist=[AAPL], today=AFTER_CAMPAIGN,
            equity_store=store, price_lookup=lambda c, s: 100.0,
        ).run_all()
        assert decisions[0].executed is bought
        assert ("일일 손실" in decisions[0].message) is not bought
        assert bool(book[US]["holdings"]) is bought
        assert len(store.saved) == 3

    def test_session_fallback_records_nothing(self):
        assert at._equity_store() is None


# ── 규칙 분석기 ──────────────────────────────────────────────
class TestRuleAnalyzer:
    @staticmethod
    def _last(**override) -> pd.DataFrame:
        base = {"close": 100, "ma20": 95, "ma60": 90, "macd": 2, "macd_signal": 1, "rsi": 55,
                "momentum_10": 0.05, "volume_ratio": 1.5, "atr": 2}
        return pd.DataFrame([{**base, **override}])

    def test_buy_sell_hold(self):
        a = RuleBasedAnalyzer()
        buy = a.analyze(self._last(), "X")
        assert buy.signal is Signal.BUY and buy.confidence == 0.75 and buy.risk_score == 0.2
        sell = a.analyze(self._last(close=80, ma20=85, macd=0, momentum_10=-0.1), "X")
        assert sell.signal is Signal.SELL
        assert a.analyze(self._last(rsi=80, volume_ratio=0.5), "X").signal is Signal.HOLD

    def test_invalid_input(self):
        a = RuleBasedAnalyzer()
        with pytest.raises(AnalyzerError):
            a.analyze(pd.DataFrame(), "X")
        with pytest.raises(AnalyzerError):
            a.analyze(pd.DataFrame({"close": [1]}), "X")
        with pytest.raises(AnalyzerError):
            a.analyze(add_indicators(_ohlcv(100, n=30)), "X")  # 60일선 계산 불가

    def test_registered_and_works_on_real_indicators(self):
        analyzer = create_analyzer("rules")
        assert analyzer.analyze(add_indicators(_ohlcv(200, step=1)), "X").signal in set(Signal)


# ── 저장소: 못 읽음 ≠ 비어 있음 ──────────────────────────────
class _BrokenDB:
    def table(self, name):
        raise RuntimeError("timeout")


def _client(db) -> SupabaseClient:
    client = SupabaseClient.__new__(SupabaseClient)
    client.client = db
    return client


def test_load_refuses_to_guess_when_db_unreadable():
    state: dict = {}
    with pytest.raises(SupabaseError):
        SupabasePortfolioRepository(client=_client(_BrokenDB())).load_into(state)
    assert "portfolio" not in state


def test_load_refuses_when_rls_blocks_wallet_creation():
    class _Blocked:
        def get_wallet(self, *a, **k):
            return None

        def init_wallet(self, *a):
            return False

    with pytest.raises(SupabaseError, match="SERVICE_ROLE"):
        SupabasePortfolioRepository(client=_Blocked()).load_into({})


# ── 백업 ─────────────────────────────────────────────────────
class _PagedDB:
    def __init__(self, tables: dict[str, list[dict]]) -> None:
        self.tables = tables

    def table(self, name):
        if name not in self.tables:
            raise RuntimeError(f"relation {name} does not exist")
        self.rows = self.tables[name]
        return self

    def select(self, *_):
        return self

    def order(self, *_):
        return self

    def range(self, start, end):
        self.window = self.rows[start:end + 1]
        return self

    def execute(self):
        return type("R", (), {"data": self.window})()


class TestBackup:
    def test_all_pages_and_optional_tables(self, tmp_path):
        trades = [{"id": i} for i in range(2500)]
        db = _PagedDB({"wallets": [{"id": 1}], "wallet_holdings": [], "wallet_trades": trades})
        assert backup(_client(db), tmp_path) == {"wallets": 1, "wallet_holdings": 0, "wallet_trades": 2500}
        assert json.loads((tmp_path / "wallet_trades.json").read_text(encoding="utf-8")) == trades

    def test_empty_wallets_is_not_a_successful_backup(self, tmp_path):
        db = _PagedDB({"wallets": [], "wallet_holdings": [], "wallet_trades": []})
        with pytest.raises(SupabaseError):
            backup(_client(db), tmp_path / "x")
        assert not (tmp_path / "x").exists()


# ── 실전 판정 ────────────────────────────────────────────────
class TestGoLive:
    @staticmethod
    def _trades(forced: int = 0) -> list[dict]:
        rows = [{"category": c, "source": "AUTO_AI", "trade_type": "BUY", "ai_reason": "AI"}
                for c in sp.CATEGORIES for _ in range(5)]
        for row in rows[:forced]:
            row["ai_reason"] = "[1개월 소진 목표 강제매수] ..."
        return rows

    def _run(self, trades=None, total=1e6, unpriced=()):
        values = {c: Valuation(total, 0, tuple(unpriced)) for c in sp.CATEGORIES}
        return evaluate_go_live(self._trades() if trades is None else trades, values, 1e6, AFTER_CAMPAIGN)

    def test_go(self):
        checks = self._run()
        assert all(c.passed for c in checks) and "GO 후보" in render_report(checks, AFTER_CAMPAIGN)

    @pytest.mark.parametrize("kwargs", [
        {"total": 0.9e6},            # -10% 손실 — 예전 리포트는 통과시켰다
        {"trades": []},
        {"unpriced": ("SOFI",)},
    ])
    def test_no_go(self, kwargs):
        checks = self._run(**kwargs)
        assert not all(c.passed for c in checks) and "NO-GO" in render_report(checks, AFTER_CAMPAIGN)

    def test_forced_ratio_counted(self):
        assert not all(c.passed for c in self._run(self._trades(forced=8)))
        assert all(c.passed for c in self._run(self._trades(forced=7)))

    def test_bad_input(self):
        with pytest.raises(ValueError):
            evaluate_go_live([], {}, 1e6, AFTER_CAMPAIGN)


# ── 화면 가공 ────────────────────────────────────────────────
class TestViews:
    def test_holding_key(self):
        assert holding_key({"005930": {}}, "005930.KS") == "005930"
        assert holding_key({"005930.KS": {}}, "005930.KS") == "005930.KS"
        assert holding_key({}, "AAPL") == "AAPL"

    def test_trade_actor_labels(self):
        base = {"trade_type": "BUY", "source": "AUTO_AI", "symbol": "A", "executed_at": "2026-12-28T01:02:03"}
        frame = build_trade_frame([
            {**base, "ai_reason": "[손절] x"}, {**base, "ai_reason": "[1개월 소진 목표 강제매수] x"},
            {**base, "ai_reason": "좋아 보임"}, {**base, "source": "MANUAL"},
        ])
        assert frame["주체"].tolist() == ["손절", "강제매수", "AI", "수동"]
        assert frame["시각"][0] == "2026-12-28 01:02"
        assert build_trade_frame([]).empty

    def test_returns_start_at_zero_per_market(self):
        d = date(2026, 12, 1)
        wide = build_return_series([_snap(d, US, 100), _snap(d + timedelta(days=1), US, 110),
                                    _snap(d + timedelta(days=1), KR, 50)])
        assert wide[US].tolist() == pytest.approx([0, 10])
        assert wide[KR].dropna().tolist() == [0]
        assert build_return_series([]).empty

    def test_password(self, monkeypatch):
        assert not verify_password("")
        monkeypatch.setenv("DASHBOARD_PASSWORD", "비밀-1234")
        assert verify_password("비밀-1234") and not verify_password("비밀-123")


class TestDashboardApp:
    """실제 앱 스크립트를 Streamlit AppTest로 돌려 본다."""

    @pytest.fixture
    def app(self, monkeypatch):
        testing = pytest.importorskip("streamlit.testing.v1")
        monkeypatch.setattr("src.common.env_loader._LOADED", True)
        # 저장된 모델이 있어도 테스트가 시세를 조회하지 않게 한다.
        monkeypatch.setattr("src.ui.signals_tab._compute_signals", lambda: {"details": {"signals": []}})
        return testing.AppTest.from_file(str(_APP), default_timeout=30)

    def test_locked_until_password(self, app, monkeypatch):
        monkeypatch.setenv("DASHBOARD_PASSWORD", "pw")
        monkeypatch.setattr("src.ui.auth._FAILURE_DELAY_SECONDS", 0)
        app.run()
        assert not app.exception and not app.tabs
        app.text_input[0].set_value("wrong")
        app.button[0].click().run()
        assert app.error and not app.tabs
        app.text_input[0].set_value("pw")
        app.button[0].click().run()
        assert not app.exception and len(app.tabs) == 6

    def test_ai_called_only_on_click(self, app, monkeypatch):
        analyzer = _Analyzer(Signal.BUY)
        monkeypatch.setattr("src.engine.ensemble_analyzer.create_analyzer", lambda *a: analyzer)
        monkeypatch.setattr("src.fetcher.fetcher_registry.FetcherRegistry.get_ohlcv",
                            lambda **k: _ohlcv(100).assign(open_time=pd.date_range("2026-01-01", periods=100)))
        monkeypatch.setenv("DASHBOARD_ALLOW_OPEN", "true")
        app.run()
        app.sidebar.text_input[0].set_value("005930").run()
        assert not app.exception and analyzer.calls == []
        app.button(key="run_ai").click().run()
        assert not app.exception and len(analyzer.calls) == 1
        app.run()
        assert len(analyzer.calls) == 1
