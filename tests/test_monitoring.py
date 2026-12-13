"""Phase 8 모니터링 테스트 — 알림(웹훅·텔레그램), 하트비트/헬스체크, AutoTrader 실행 보고."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from src.engine.base_analyzer import Signal
from src.monitoring import heartbeat as hb
from src.notification.notifier import (
    Alert,
    AlertLevel,
    CompositeNotifier,
    NullNotifier,
    TelegramNotifier,
    WebhookNotifier,
    build_notifier_from_env,
)
from src.trading.auto_trader import TradeDecision, WatchlistItem, report_run, summarize_run


class _Resp:
    def __init__(self, status: int = 200) -> None:
        self.status_code = status

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            err = RuntimeError(f"HTTP {self.status_code}")
            err.response = self  # type: ignore[attr-defined]
            raise err


class _Session:
    def __init__(self, *statuses: int) -> None:
        self.statuses = list(statuses) or [200]
        self.calls: list[dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> _Resp:
        self.calls.append({"url": url, **kwargs})
        return _Resp(self.statuses.pop(0) if self.statuses else 200)


ALERT = Alert(AlertLevel.WARNING, "제목", "본문")


# ── 알림 ──────────────────────────────────────────────────────
class TestNotifier:
    def test_slack_payload(self):
        s = _Session()
        assert WebhookNotifier("https://hooks.slack.com/x", session=s).send(ALERT) is True
        assert s.calls[0]["json"]["text"].startswith("⚠️ [INVEST AI] 제목\n본문")

    def test_discord_autodetected(self):
        s = _Session()
        n = WebhookNotifier("https://discord.com/api/webhooks/x", session=s)
        n.send(ALERT)
        assert n.fmt == "discord" and "content" in s.calls[0]["json"]

    def test_telegram_payload(self):
        s = _Session()
        TelegramNotifier("TOKEN", "42", session=s).send(ALERT)
        assert s.calls[0]["url"].endswith("/botTOKEN/sendMessage")
        assert s.calls[0]["json"]["chat_id"] == "42"

    def test_min_level_filters(self):
        s = _Session()
        n = WebhookNotifier("https://hooks.slack.com/x", session=s, min_level=AlertLevel.CRITICAL)
        assert n.send(ALERT) is False and s.calls == []

    def test_retries_server_error_then_succeeds(self):
        s = _Session(500, 200)
        assert WebhookNotifier("https://hooks.slack.com/x", session=s, backoff_seconds=0).send(ALERT) is True
        assert len(s.calls) == 2

    def test_client_error_gives_up_without_raising(self):
        s = _Session(404, 200)
        assert WebhookNotifier("https://hooks.slack.com/x", session=s, backoff_seconds=0).send(ALERT) is False
        assert len(s.calls) == 1

    def test_invalid_config(self):
        with pytest.raises(ValueError):
            WebhookNotifier("")
        with pytest.raises(ValueError):
            WebhookNotifier("https://x", fmt="teams")
        with pytest.raises(ValueError):
            TelegramNotifier("", "1")

    def test_long_message_truncated(self):
        text = Alert(AlertLevel.INFO, "t", "x" * 10_000).render()
        assert len(text) <= 3_500 and text.endswith("…")

    def test_composite_any_success(self):
        ok, bad = _Session(), _Session(400)
        c = CompositeNotifier([
            WebhookNotifier("https://hooks.slack.com/a", session=bad, backoff_seconds=0),
            WebhookNotifier("https://hooks.slack.com/b", session=ok),
        ])
        assert c.send(ALERT) is True


class TestNotifierFactory:
    def _clear(self, monkeypatch):
        for k in ("NOTIFY_WEBHOOK_URL", "NOTIFY_WEBHOOK_FORMAT", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "NOTIFY_MIN_LEVEL"):
            monkeypatch.delenv(k, raising=False)

    def test_nothing_configured_is_null(self, monkeypatch):
        self._clear(monkeypatch)
        n = build_notifier_from_env()
        assert isinstance(n, NullNotifier) and n.send(ALERT) is False

    def test_both_channels_composite_with_level(self, monkeypatch):
        self._clear(monkeypatch)
        monkeypatch.setenv("NOTIFY_WEBHOOK_URL", "https://hooks.slack.com/x")
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
        monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
        monkeypatch.setenv("NOTIFY_MIN_LEVEL", "critical")
        n = build_notifier_from_env(session=_Session())
        assert isinstance(n, CompositeNotifier) and len(n.notifiers) == 2
        assert all(x.min_level == AlertLevel.CRITICAL for x in n.notifiers)

    def test_half_configured_telegram_is_skipped(self, monkeypatch):
        self._clear(monkeypatch)
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
        assert isinstance(build_notifier_from_env(), NullNotifier)


# ── 하트비트 ──────────────────────────────────────────────────
NOW = datetime(2026, 12, 14, 0, 30, tzinfo=UTC)


class TestHeartbeat:
    def test_write_and_check_healthy(self, tmp_path):
        f = tmp_path / "hb.json"
        hb.write_heartbeat("auto_trader", "ok", {"analyzed": 9}, path=f, now=NOW)
        hb.write_heartbeat("btc_bot", "ok", path=f, now=NOW)  # 다른 컴포넌트는 보존
        report = hb.check("auto_trader", path=f, now=NOW + timedelta(hours=3))
        assert report.healthy and report.age_hours == pytest.approx(3.0)
        assert hb.check("btc_bot", path=f, now=NOW).healthy

    def test_stale_is_unhealthy(self, tmp_path):
        f = tmp_path / "hb.json"
        hb.write_heartbeat("auto_trader", "ok", path=f, now=NOW)
        assert not hb.check("auto_trader", path=f, now=NOW + timedelta(hours=30)).healthy

    def test_failed_is_unhealthy_degraded_is_healthy(self):
        rec = {"timestamp": NOW.isoformat(), "status": "failed"}
        assert not hb.evaluate_heartbeat(rec, now=NOW).healthy
        rec["status"] = "degraded"
        assert "일부 실패" in hb.evaluate_heartbeat(rec, now=NOW).reason

    def test_missing_or_corrupt(self, tmp_path):
        f = tmp_path / "hb.json"
        assert not hb.check("auto_trader", path=f).healthy
        f.write_text("{not json", encoding="utf-8")
        assert not hb.check("auto_trader", path=f).healthy
        assert not hb.evaluate_heartbeat({"timestamp": "어제"}).healthy

    def test_invalid_status_rejected(self, tmp_path):
        with pytest.raises(ValueError):
            hb.write_heartbeat("x", "great", path=tmp_path / "hb.json")

    def test_cli_exit_codes(self, tmp_path, capsys):
        f = tmp_path / "hb.json"
        assert hb.main(["--file", str(f)]) == 1
        hb.write_heartbeat("auto_trader", "ok", path=f)
        assert hb.main(["--file", str(f), "--check"]) == 0
        assert "✅" in capsys.readouterr().out


# ── AutoTrader 실행 보고 ───────────────────────────────────────
ITEM = WatchlistItem("₿ 암호화폐", "BTC-USD", "BTC", "Bitcoin")


class _Capture(NullNotifier):
    def __init__(self) -> None:
        super().__init__()
        self.sent: list[Alert] = []

    def send(self, alert: Alert) -> bool:
        self.sent.append(alert)
        return True


class TestRunReport:
    def test_summarize_statuses(self):
        ok = TradeDecision(item=ITEM, signal=Signal.BUY, executed=True, message="매수 완료")
        err = TradeDecision(item=ITEM, error="credit balance is too low")
        assert summarize_run([ok], failed=False)[0] == "ok"
        status, details, body = summarize_run([ok, err], failed=False)
        assert status == "degraded" and details["errors"] == 1 and "credit balance" in body
        assert summarize_run([err], failed=True)[0] == "failed"

    def test_report_writes_heartbeat_and_alerts_critical(self, tmp_path, monkeypatch):
        f = tmp_path / "hb.json"
        monkeypatch.setattr("src.trading.auto_trader.write_heartbeat",
                            lambda c, s, d: hb.write_heartbeat(c, s, d, path=f))
        cap = _Capture()
        report_run([TradeDecision(item=ITEM, error="401")], failed=True, notifier=cap)
        assert cap.sent[0].level == AlertLevel.CRITICAL
        assert hb._read_all(f)["auto_trader"]["status"] == "failed"
