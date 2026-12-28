"""
운영 상태판(Status Board) 모듈.  (Phase 8: 실시간 모니터링 — 대시보드 탭의 데이터 계층)

목적:
    "자동매매가 매일 잘 돌고 있나? 안 돌면 왜 안 도나?"를 대시보드 한 화면에서 답한다.

문제:
    하트비트 파일(`data/heartbeat.json`)은 GitHub Actions 러너 안에만 생겼다가 사라져서
    Streamlit Cloud에서는 읽을 수 없다. 그래서 실행 결과를 Supabase `system_heartbeats`
    테이블에도 함께 기록하고(publish_heartbeat), 대시보드는 그 테이블과 `wallet_trades`를
    읽어 상태판을 만든다(load_status_board).

구조:
    AutoTrader.report_run ──write_heartbeat──▶ data/heartbeat.json (로컬/CLI 헬스체크)
                         └─publish_heartbeat─▶ Supabase system_heartbeats
    Streamlit 🩺 모니터링 탭 ◀── load_status_board ◀── system_heartbeats + wallet_trades

설계 노트
---------
- 판정 로직(build_status_board, classify_failure)은 순수 함수 → DB 없이 테스트 가능.
- DB 접근은 HeartbeatSource 프로토콜로 추상화(의존성 주입) → 테스트에서 가짜 주입.
- 모든 DB 호출 실패는 예외 대신 "데이터 없음"으로 처리해 대시보드가 죽지 않게 한다.
"""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from src.monitoring.heartbeat import DEFAULT_MAX_AGE_HOURS, HealthReport, Heartbeat, evaluate_heartbeat

logger = logging.getLogger(__name__)

AUTO_TRADER_COMPONENT = "auto_trader"
DEFAULT_LOOKBACK_DAYS = 7
MAX_ERROR_TEXT = 300

# 오류 메시지 → (원인 코드, 사용자에게 보여줄 조치 안내). 위에서부터 먼저 맞는 것을 쓴다.
_FAILURE_RULES: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("credit balance", "billing", "quota", "insufficient_quota", "resource_exhausted"),
     "ai_credit", "AI API 크레딧/무료 한도 소진 — 결제 콘솔에서 충전하거나 AI_PROVIDERS로 다른 모델 사용"),
    (("api key", "api_key", "authentication", "unauthorized", "401", "permission"),
     "ai_auth", "AI API 키가 없거나 잘못됨 — GitHub Secrets의 키 확인"),
    (("rate limit", "429", "overloaded", "529"),
     "ai_rate_limit", "AI API 호출 한도 초과/과부하 — 대부분 다음 실행에서 자동 회복"),
    (("timeout", "timed out", "connection", "network"),
     "network", "네트워크/시간 초과 — 일시적이면 다음 실행에서 회복"),
    (("nan", "현재가", "price"),
     "market_data", "시세 데이터 이상 — Yahoo Finance 응답 확인"),
)


#: 크레딧이 실제로 바닥났음을 뜻하는 문구만 (일시적인 호출 한도 429는 제외).
_CREDIT_EXHAUSTED_MARKERS = ("credit balance is too low", "insufficient_quota")


def is_credit_exhausted(error_text: str | None) -> bool:
    """오류가 AI 크레딧 소진인지 판별한다 (충전 전에는 다시 호출해도 결과가 같음).

    Examples:
        >>> is_credit_exhausted("400 Your credit balance is too low to access")
        True
        >>> is_credit_exhausted("429 rate limit")
        False
    """
    text = (error_text or "").lower()
    return any(marker in text for marker in _CREDIT_EXHAUSTED_MARKERS)


class HeartbeatSource(Protocol):
    """상태판이 필요로 하는 저장소 기능 (SupabaseClient가 구조적으로 만족)."""

    def get_heartbeat(self, component: str) -> dict[str, Any] | None:
        """컴포넌트의 마지막 실행 기록."""
        ...

    def get_recent_trades(self, user_id: int, since_iso: str, limit: int = 500) -> list[dict[str, Any]]:
        """기준 시각 이후 거래 목록."""
        ...


class HeartbeatSink(Protocol):
    """하트비트를 원격에 기록하는 기능 (SupabaseClient가 구조적으로 만족)."""

    def upsert_heartbeat(self, component: str, status: str, details: dict[str, Any], recorded_at: str) -> bool:
        """마지막 실행 기록 저장."""
        ...


@dataclass(frozen=True)
class FailureDiagnosis:
    """실패 원인 분류 결과.

    Attributes:
        code: "ai_credit" | "ai_auth" | "ai_rate_limit" | "network" | "market_data" | "unknown".
        hint: 사람이 바로 할 수 있는 조치 안내.
    """

    code: str
    hint: str


@dataclass(frozen=True)
class TradeStats:
    """최근 N일 자동매매 체결 집계."""

    days: int
    auto_trades: int
    forced_trades: int
    buys: int
    sells: int
    by_category: dict[str, int] = field(default_factory=dict)
    last_trade_at: str | None = None


@dataclass(frozen=True)
class StatusBoard:
    """대시보드 모니터링 탭에 그릴 전체 상태."""

    health: HealthReport
    last_run: dict[str, Any] | None
    diagnosis: FailureDiagnosis | None
    trades: TradeStats
    key_role: str
    data_available: bool


def classify_failure(error_text: str | None) -> FailureDiagnosis:
    """오류 문자열을 운영자가 이해할 수 있는 원인으로 분류한다 (순수 함수).

    Parameters:
        error_text: 실행 중 첫 오류 메시지 (없으면 None).

    Returns:
        FailureDiagnosis. 매칭되는 규칙이 없으면 code="unknown".

    Examples:
        >>> classify_failure("400 Your credit balance is too low").code
        'ai_credit'
        >>> classify_failure(None).code
        'unknown'
    """
    text = (error_text or "").lower()
    for keywords, code, hint in _FAILURE_RULES:
        if any(k in text for k in keywords):
            return FailureDiagnosis(code, hint)
    return FailureDiagnosis("unknown", "Actions 실행 로그에서 첫 오류를 확인하세요.")


def summarize_trades(trades: list[dict[str, Any]], *, days: int) -> TradeStats:
    """거래 목록을 자동매매 기준으로 집계한다 (순수 함수).

    Parameters:
        trades: wallet_trades 행 목록 (최신순 가정 아님).
        days: 집계 기간(표시용).

    Returns:
        TradeStats. source가 AUTO_AI인 거래만 센다(수동 거래 제외).

    Examples:
        >>> summarize_trades([{"source": "AUTO_AI", "trade_type": "BUY", "category": "A",
        ...                    "executed_at": "2026-12-01T00:00:00"}], days=7).auto_trades
        1
    """
    auto = [t for t in trades if str(t.get("source", "")).upper() == "AUTO_AI"]
    forced = sum(1 for t in auto if "강제매수" in str(t.get("ai_reason") or ""))
    types = Counter(str(t.get("trade_type", "")).upper() for t in auto)
    by_cat = Counter(str(t.get("category", "?")) for t in auto)
    timestamps = [str(t["executed_at"]) for t in auto if t.get("executed_at")]
    return TradeStats(
        days=days,
        auto_trades=len(auto),
        forced_trades=forced,
        buys=types.get("BUY", 0),
        sells=types.get("SELL", 0),
        by_category=dict(by_cat),
        last_trade_at=max(timestamps) if timestamps else None,
    )


def build_status_board(
    heartbeat: dict[str, Any] | None,
    trades: list[dict[str, Any]],
    *,
    key_role: str,
    data_available: bool = True,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    max_age_hours: float = DEFAULT_MAX_AGE_HOURS,
    now: datetime | None = None,
) -> StatusBoard:
    """하트비트·거래 기록으로 상태판을 만든다 (순수 함수).

    Parameters:
        heartbeat: 마지막 실행 기록 (heartbeat.py와 같은 키), 없으면 None.
        trades: 최근 거래 목록.
        key_role: supabase_key_role() 결과.
        data_available: DB에서 데이터를 읽을 수 있었는지.
        lookback_days: 거래 집계 기간.
        max_age_hours: 이보다 오래된 실행 기록은 비정상.
        now: 기준 시각.

    Returns:
        StatusBoard. 실행이 실패/일부실패면 diagnosis에 원인 분류를 담는다.
    """
    health = evaluate_heartbeat(heartbeat, max_age_hours=max_age_hours, now=now)
    diagnosis: FailureDiagnosis | None = None
    if heartbeat and heartbeat.get("status") in {"failed", "degraded"}:
        details = heartbeat.get("details") or {}
        diagnosis = classify_failure(details.get("first_error") if isinstance(details, dict) else None)
    return StatusBoard(
        health=health,
        last_run=heartbeat,
        diagnosis=diagnosis,
        trades=summarize_trades(trades, days=lookback_days),
        key_role=key_role,
        data_available=data_available,
    )


def load_status_board(
    source: HeartbeatSource | None,
    *,
    key_role: str,
    user_id: int = 1,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    now: datetime | None = None,
) -> StatusBoard:
    """저장소에서 데이터를 읽어 상태판을 만든다 (실패해도 예외를 던지지 않음).

    Parameters:
        source: SupabaseClient 등. None이면 "데이터 없음" 상태판.
        key_role: supabase_key_role() 결과.
        user_id: 사용자 ID.
        lookback_days: 거래 집계 기간.
        now: 기준 시각.

    Returns:
        StatusBoard.
    """
    current = now or datetime.now(UTC)
    if source is None:
        return build_status_board(None, [], key_role=key_role, data_available=False,
                                  lookback_days=lookback_days, now=current)
    since = (current - timedelta(days=lookback_days)).isoformat()
    try:
        heartbeat = source.get_heartbeat(AUTO_TRADER_COMPONENT)
        trades = source.get_recent_trades(user_id, since)
    except Exception as exc:  # noqa: BLE001 - 모니터링 화면은 어떤 오류에도 죽지 않아야 함
        logger.warning(f"상태판 데이터 조회 실패: {exc}")
        return build_status_board(None, [], key_role=key_role, data_available=False,
                                  lookback_days=lookback_days, now=current)
    return build_status_board(heartbeat, trades, key_role=key_role,
                              lookback_days=lookback_days, now=current)


def publish_heartbeat(beat: Heartbeat, sink: HeartbeatSink | None) -> bool:
    """하트비트를 원격 저장소에 기록한다 (best-effort, 예외 없음).

    Parameters:
        beat: write_heartbeat()가 돌려준 기록.
        sink: SupabaseClient 등. None이면 아무것도 하지 않음.

    Returns:
        기록 성공 여부.
    """
    if sink is None:
        return False
    try:
        return sink.upsert_heartbeat(beat.component, beat.status, beat.details, beat.timestamp)
    except Exception as exc:  # noqa: BLE001 - 모니터링 기록 실패가 매매를 막으면 안 됨
        logger.warning(f"원격 하트비트 기록 실패: {exc}")
        return False


def truncate_error(text: str | None, limit: int = MAX_ERROR_TEXT) -> str | None:
    """오류 메시지를 저장 가능한 길이로 자른다.

    Examples:
        >>> truncate_error("abc", 2)
        'ab…'
    """
    if not text:
        return None
    return text if len(text) <= limit else text[:limit] + "…"
