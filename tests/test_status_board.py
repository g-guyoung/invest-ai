"""Phase 6/8 테스트 — 운영 상태판(모니터링 탭 데이터), 원격 하트비트, Supabase 키 역할 판별."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from src.database.supabase_client import SupabaseClient, resolve_supabase_key, supabase_key_role
from src.engine.base_analyzer import Signal
from src.monitoring import heartbeat as hb
from src.monitoring.status_board import (
    build_status_board,
    classify_failure,
    load_status_board,
    publish_heartbeat,
    summarize_trades,
    truncate_error,
)
from src.trading.auto_trader import TradeDecision, WatchlistItem, report_run, summarize_run

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
ITEM = WatchlistItem(category="🇺🇸 미국 주식", display_symbol="AAPL", yahoo_symbol="AAPL", name="Apple")


def _jwt(role: str) -> str:
    """서명 없는 테스트용 JWT (역할 판별 로직만 검증)."""
    payload = base64.urlsafe_b64encode(json.dumps({"role": role}).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJIUzI1NiJ9.{payload}.sig"


def _beat(status: str = "ok", hours_ago: float = 1, **details: Any) -> dict[str, Any]:
    return {
        "component": "auto_trader",
        "timestamp": (NOW - timedelta(hours=hours_ago)).isoformat(),
        "status": status,
        "details": details,
    }


# ── 실패 원인 분류 ──────────────────────────────────────────────
class TestClassifyFailure:
    @pytest.mark.parametrize(
        ("text", "code"),
        [
            ("400 Your credit balance is too low to access the Anthropic API", "ai_credit"),
            ("429 RESOURCE_EXHAUSTED quota exceeded", "ai_credit"),
            ("401 invalid x-api-key", "ai_auth"),
            ("rate limit reached", "ai_rate_limit"),
            ("Read timed out", "network"),
            ("현재가가 비정상(NaN)", "market_data"),
            ("something odd", "unknown"),
            (None, "unknown"),
        ],
    )
    def test_codes(self, text, code):
        assert classify_failure(text).code == code

    def test_hint_is_actionable(self):
        assert "충전" in classify_failure("credit balance is too low").hint


# ── 거래 집계 ──────────────────────────────────────────────────
class TestSummarizeTrades:
    def test_counts_only_auto_trades(self):
        trades = [
            {"source": "AUTO_AI", "trade_type": "BUY", "category": "A", "executed_at": "2026-12-10T01:00:00",
             "ai_reason": "[1개월 소진 목표 강제매수] ..."},
            {"source": "AUTO_AI", "trade_type": "SELL", "category": "B", "executed_at": "2026-12-12T01:00:00"},
            {"source": "MANUAL", "trade_type": "BUY", "category": "A", "executed_at": "2026-12-14T01:00:00"},
        ]
        s = summarize_trades(trades, days=7)
        assert (s.auto_trades, s.buys, s.sells, s.forced_trades) == (2, 1, 1, 1)
        assert s.by_category == {"A": 1, "B": 1}
        assert s.last_trade_at == "2026-12-12T01:00:00"  # 수동 거래 시각은 무시

    def test_empty(self):
        s = summarize_trades([], days=7)
        assert s.auto_trades == 0 and s.last_trade_at is None


# ── 상태판 판정 ────────────────────────────────────────────────
class TestBuildStatusBoard:
    def test_healthy_run_has_no_diagnosis(self):
        board = build_status_board(_beat("ok"), [], key_role="service_role", now=NOW)
        assert board.health.healthy and board.diagnosis is None

    def test_failed_run_is_diagnosed(self):
        beat = _beat("failed", first_error="400 Your credit balance is too low")
        board = build_status_board(beat, [], key_role="anon", now=NOW)
        assert not board.health.healthy
        assert board.diagnosis is not None and board.diagnosis.code == "ai_credit"

    def test_degraded_run_is_healthy_but_diagnosed(self):
        board = build_status_board(_beat("degraded", first_error="timed out"), [], key_role="anon", now=NOW)
        assert board.health.healthy and board.diagnosis.code == "network"  # type: ignore[union-attr]

    def test_stale_run_is_unhealthy(self):
        board = build_status_board(_beat("ok", hours_ago=50), [], key_role="anon", now=NOW)
        assert not board.health.healthy and "시간 전" in board.health.reason

    def test_missing_heartbeat(self):
        board = build_status_board(None, [], key_role="missing", now=NOW)
        assert not board.health.healthy and board.diagnosis is None


class _Source:
    def __init__(self, beat=None, trades=None, boom: bool = False) -> None:
        self.beat, self.trades, self.boom = beat, trades or [], boom
        self.since: str | None = None

    def get_heartbeat(self, component: str):
        if self.boom:
            raise RuntimeError("db down")
        return self.beat

    def get_recent_trades(self, user_id: int, since_iso: str, limit: int = 500):
        self.since = since_iso
        return self.trades


class TestLoadStatusBoard:
    def test_reads_source_with_lookback(self):
        src = _Source(_beat("ok"), [{"source": "AUTO_AI", "trade_type": "BUY"}])
        board = load_status_board(src, key_role="service_role", lookback_days=7, now=NOW)
        assert board.data_available and board.trades.auto_trades == 1
        assert src.since == (NOW - timedelta(days=7)).isoformat()

    def test_no_source(self):
        board = load_status_board(None, key_role="missing", now=NOW)
        assert not board.data_available and not board.health.healthy

    def test_source_error_does_not_raise(self):
        board = load_status_board(_Source(boom=True), key_role="anon", now=NOW)
        assert not board.data_available


# ── 원격 하트비트 ──────────────────────────────────────────────
class _Sink:
    def __init__(self, ok: bool = True, boom: bool = False) -> None:
        self.ok, self.boom = ok, boom
        self.calls: list[tuple] = []

    def upsert_heartbeat(self, component, status, details, recorded_at):
        if self.boom:
            raise RuntimeError("network")
        self.calls.append((component, status, details, recorded_at))
        return self.ok


class TestPublishHeartbeat:
    BEAT = hb.Heartbeat("auto_trader", NOW.isoformat(), "ok", {"analyzed": 9})

    def test_publishes(self):
        sink = _Sink()
        assert publish_heartbeat(self.BEAT, sink) is True
        assert sink.calls == [("auto_trader", "ok", {"analyzed": 9}, NOW.isoformat())]

    def test_none_sink(self):
        assert publish_heartbeat(self.BEAT, None) is False

    def test_sink_error_swallowed(self):
        assert publish_heartbeat(self.BEAT, _Sink(boom=True)) is False


class TestRunReportPublishes:
    def test_first_error_recorded_and_truncated(self):
        err = TradeDecision(item=ITEM, error="x" * 1000)
        _, details, _ = summarize_run([err], failed=True)
        assert details["first_error"].endswith("…") and len(details["first_error"]) == 301

    def test_no_error_means_none(self):
        ok = TradeDecision(item=ITEM, signal=Signal.HOLD)
        assert summarize_run([ok], failed=False)[1]["first_error"] is None

    def test_report_run_publishes_to_sink(self, tmp_path, monkeypatch):
        f = tmp_path / "hb.json"
        sink = _Sink()
        monkeypatch.setattr("src.trading.auto_trader.write_heartbeat",
                            lambda c, s, d: hb.write_heartbeat(c, s, d, path=f))
        monkeypatch.setattr("src.trading.auto_trader._heartbeat_sink", lambda: sink)

        class _Quiet:
            def send(self, alert):
                return True

        report_run([TradeDecision(item=ITEM, error="credit balance is too low")], failed=True, notifier=_Quiet())
        assert sink.calls[0][1] == "failed"
        assert "credit balance" in sink.calls[0][2]["first_error"]

    def test_sink_skipped_without_supabase(self, monkeypatch):
        from src.trading.auto_trader import _heartbeat_sink

        monkeypatch.delenv("SUPABASE_URL", raising=False)
        assert _heartbeat_sink() is None


def test_truncate_error():
    assert truncate_error(None) is None
    assert truncate_error("short") == "short"


# ── Supabase 키 역할 / 선택 ─────────────────────────────────────
class TestSupabaseKeys:
    @pytest.mark.parametrize(
        ("key", "role"),
        [
            (None, "missing"),
            ("", "missing"),
            ("sb_secret_abc", "service_role"),
            ("sb_publishable_abc", "anon"),
            ("not-a-jwt", "unknown"),
            ("a.!!!.c", "unknown"),
        ],
    )
    def test_role_simple(self, key, role):
        assert supabase_key_role(key) == role

    def test_role_from_jwt(self):
        assert supabase_key_role(_jwt("service_role")) == "service_role"
        assert supabase_key_role(_jwt("anon")) == "anon"
        assert supabase_key_role(_jwt("authenticated")) == "unknown"

    def test_service_role_preferred(self, monkeypatch):
        monkeypatch.setenv("SUPABASE_KEY", "anon-key")
        monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "secret-key")
        assert resolve_supabase_key() == "secret-key"

    def test_falls_back_to_anon(self, monkeypatch):
        monkeypatch.setenv("SUPABASE_KEY", "anon-key")
        monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "")  # GitHub의 빈 Secret
        assert resolve_supabase_key() == "anon-key"

    def test_none_when_missing(self, monkeypatch):
        monkeypatch.delenv("SUPABASE_KEY", raising=False)
        monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
        assert resolve_supabase_key() is None


# ── Supabase 하트비트 CRUD (가짜 클라이언트) ─────────────────────
class _Query:
    def __init__(self, db: _DB, table: str) -> None:
        self.db, self.table, self.filters = db, table, {}

    def upsert(self, row, on_conflict=None):
        self.db.upserts.append((self.table, row, on_conflict))
        return self

    def select(self, *_):
        return self

    def eq(self, k, v):
        self.filters[k] = v
        return self

    def gte(self, k, v):
        self.filters[f"{k}>="] = v
        return self

    def order(self, *_, **__):
        return self

    def limit(self, *_):
        return self

    def execute(self):
        if self.db.boom:
            raise RuntimeError("db down")
        self.db.queries.append((self.table, dict(self.filters)))

        class R:
            data = self.db.rows

        return R()


class _DB:
    def __init__(self, rows=None, boom: bool = False) -> None:
        self.rows, self.boom = rows or [], boom
        self.upserts: list = []
        self.queries: list = []

    def table(self, name):
        return _Query(self, name)


def _client(db: _DB) -> SupabaseClient:
    c = SupabaseClient.__new__(SupabaseClient)
    c.client = db  # type: ignore[assignment]
    return c


class TestSupabaseHeartbeatCrud:
    def test_upsert(self):
        db = _DB()
        assert _client(db).upsert_heartbeat("auto_trader", "ok", {"a": 1}, "2026-12-15T00:00:00+00:00")
        table, row, conflict = db.upserts[0]
        assert table == "system_heartbeats" and conflict == "component" and row["status"] == "ok"

    def test_upsert_failure(self):
        assert _client(_DB(boom=True)).upsert_heartbeat("x", "ok", {}, "t") is False

    def test_get_maps_recorded_at_to_timestamp(self):
        db = _DB(rows=[{"component": "auto_trader", "status": "failed", "details": None,
                        "recorded_at": "2026-12-15T00:00:00+00:00"}])
        beat = _client(db).get_heartbeat("auto_trader")
        assert beat == {"component": "auto_trader", "timestamp": "2026-12-15T00:00:00+00:00",
                        "status": "failed", "details": {}}

    def test_get_missing_and_error(self):
        assert _client(_DB()).get_heartbeat("x") is None
        assert _client(_DB(boom=True)).get_heartbeat("x") is None

    def test_recent_trades(self):
        db = _DB(rows=[{"id": 1}])
        assert _client(db).get_recent_trades(1, "2026-12-08") == [{"id": 1}]
        assert db.queries[0] == ("wallet_trades", {"user_id": 1, "executed_at>=": "2026-12-08"})
        assert _client(_DB(boom=True)).get_recent_trades(1, "x") == []


# ── UI 표시 헬퍼 ───────────────────────────────────────────────
def test_format_kst():
    pytest.importorskip("streamlit")
    from src.ui.monitoring_tab import format_kst

    assert format_kst("2026-12-14T14:44:00+00:00") == "12/14 23:44 KST"
    assert format_kst("2026-12-14T14:44:00") == "12/14 23:44 KST"  # 시간대 없으면 UTC로 간주
    assert format_kst("garbage") == "garbage"
    assert format_kst(None) == "-"
