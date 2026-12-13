"""
알림(Notification) 모듈 — Slack / Discord 웹훅, Telegram 봇.  (Phase 8: 실시간 모니터링)

목적:
    "크레딧 소진으로 6일간 전부 실패했는데 아무도 몰랐다"(2026-11-25~30) 같은 사고를 막는다.
    자동매매 실행 결과·장애를 사용자의 메신저로 즉시 보낸다.

설계 노트
---------
- 알림 실패가 매매를 멈추면 안 된다 → `send()`는 예외를 던지지 않고 성공 여부(bool)만 돌려준다.
- 전송은 재시도(지수 백오프) 후 포기한다. 4xx(잘못된 URL·토큰)는 즉시 포기.
- 아무 채널도 설정하지 않으면 NullNotifier(아무것도 안 함) — 기존 동작과 동일.
- 비밀값(웹훅 URL, 봇 토큰)은 환경변수로만 받고 로그에 출력하지 않는다.

환경변수
--------
    NOTIFY_WEBHOOK_URL      Slack 또는 Discord Incoming Webhook URL
    NOTIFY_WEBHOOK_FORMAT   slack | discord (생략 시 URL로 자동 판별)
    TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID
    NOTIFY_MIN_LEVEL        INFO | WARNING | CRITICAL (기본 INFO)
"""

from __future__ import annotations

import logging
import os
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from enum import IntEnum
from typing import Any, Protocol

from src.common.retry import retry_with_backoff
from src.engine.llm_analyzer import is_non_retryable_api_error

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 10.0
_MAX_MESSAGE_CHARS = 3_500  # Telegram 4096 / Discord 2000(→ 분할 대신 절삭) 여유분


class AlertLevel(IntEnum):
    """알림 심각도 (숫자가 클수록 심각)."""

    INFO = 10
    WARNING = 20
    CRITICAL = 30

    @property
    def emoji(self) -> str:
        """메시지 앞에 붙일 아이콘."""
        return {AlertLevel.INFO: "ℹ️", AlertLevel.WARNING: "⚠️", AlertLevel.CRITICAL: "🚨"}[self]


@dataclass(frozen=True)
class Alert:
    """알림 한 건.

    Attributes:
        level: 심각도.
        title: 한 줄 제목.
        body: 본문 (여러 줄 가능).
    """

    level: AlertLevel
    title: str
    body: str = ""

    def render(self) -> str:
        """메신저에 보낼 평문 메시지 (길면 절삭)."""
        text = f"{self.level.emoji} [INVEST AI] {self.title}"
        if self.body:
            text += f"\n{self.body}"
        return text if len(text) <= _MAX_MESSAGE_CHARS else text[: _MAX_MESSAGE_CHARS - 1] + "…"


class _Response(Protocol):
    def raise_for_status(self) -> None: ...


class HTTPPoster(Protocol):
    """requests.Session.post 중 사용하는 부분 (테스트 대역 허용)."""

    def post(self, url: str, **kwargs: Any) -> _Response: ...


def _default_session() -> HTTPPoster:
    import requests

    session: HTTPPoster = requests.Session()  # type: ignore[assignment]
    return session


class BaseNotifier(ABC):
    """알림 채널 공통 인터페이스 (Strategy Pattern).

    Args:
        min_level: 이 수준 미만 알림은 보내지 않는다.
    """

    #: 로그에 표시할 채널 이름.
    channel_name = "base"

    def __init__(self, min_level: AlertLevel = AlertLevel.INFO) -> None:
        self.min_level = min_level

    def send(self, alert: Alert) -> bool:
        """알림을 보낸다. 실패해도 예외를 던지지 않는다.

        Parameters:
            alert: 보낼 알림.

        Returns:
            실제로 전송에 성공하면 True, 수준 미달로 생략·실패하면 False.
        """
        if alert.level < self.min_level:
            return False
        try:
            self._deliver(alert)
            return True
        except Exception as exc:  # noqa: BLE001 - 알림 실패가 매매 흐름을 깨면 안 된다
            logger.error(f"알림 전송 실패({self.channel_name}): {type(exc).__name__}: {exc}")
            return False

    @abstractmethod
    def _deliver(self, alert: Alert) -> None:
        """실제 전송 (하위 클래스 구현, 실패 시 예외)."""


class NullNotifier(BaseNotifier):
    """아무것도 보내지 않는 알림기 (채널 미설정 시 기본값)."""

    channel_name = "null"

    def send(self, alert: Alert) -> bool:
        """아무것도 하지 않고 False."""
        return False

    def _deliver(self, alert: Alert) -> None:  # pragma: no cover - send()가 호출하지 않음
        return None


class _HTTPNotifier(BaseNotifier):
    """HTTP POST 기반 알림기 공통 (재시도·타임아웃)."""

    def __init__(
        self,
        *,
        session: HTTPPoster | None = None,
        min_level: AlertLevel = AlertLevel.INFO,
        max_retries: int = 3,
        backoff_seconds: float = 1.0,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        super().__init__(min_level=min_level)
        self.session = session or _default_session()
        self.max_retries = max_retries
        self.backoff_seconds = backoff_seconds
        self.timeout = timeout

    def _post(self, url: str, payload: dict[str, Any]) -> None:
        def _once() -> None:
            self.session.post(url, json=payload, timeout=self.timeout).raise_for_status()

        retry_with_backoff(
            _once,
            max_retries=self.max_retries,
            backoff_seconds=self.backoff_seconds,
            logger=logger,
            action_name=f"알림 전송({self.channel_name})",
            give_up=is_non_retryable_api_error,
        )


class WebhookNotifier(_HTTPNotifier):
    """Slack / Discord Incoming Webhook 알림기.

    Args:
        url: 웹훅 URL (비밀값 — 로그 출력 금지).
        fmt: "slack" 또는 "discord". 생략 시 URL에 discord가 있으면 discord.
        **kwargs: _HTTPNotifier 옵션.

    Raises:
        ValueError: url이 비었거나 fmt가 잘못됐을 때.
    """

    def __init__(self, url: str, fmt: str | None = None, **kwargs: Any) -> None:
        if not url:
            raise ValueError("웹훅 URL이 비어 있습니다.")
        resolved = (fmt or ("discord" if "discord" in url.lower() else "slack")).lower()
        if resolved not in {"slack", "discord"}:
            raise ValueError(f"지원하지 않는 웹훅 형식: {resolved}")
        super().__init__(**kwargs)
        self.url = url
        self.fmt = resolved
        self.channel_name = f"webhook:{resolved}"

    def _deliver(self, alert: Alert) -> None:
        text = alert.render()
        payload = {"content": text[:2000]} if self.fmt == "discord" else {"text": text}
        self._post(self.url, payload)


class TelegramNotifier(_HTTPNotifier):
    """Telegram Bot API 알림기.

    Args:
        bot_token: 봇 토큰 (비밀값).
        chat_id: 받을 채팅 ID.
        **kwargs: _HTTPNotifier 옵션.

    Raises:
        ValueError: 토큰이나 chat_id가 비었을 때.
    """

    channel_name = "telegram"

    def __init__(self, bot_token: str, chat_id: str, **kwargs: Any) -> None:
        if not bot_token or not chat_id:
            raise ValueError("TELEGRAM_BOT_TOKEN과 TELEGRAM_CHAT_ID가 모두 필요합니다.")
        super().__init__(**kwargs)
        self._url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        self.chat_id = chat_id

    def _deliver(self, alert: Alert) -> None:
        self._post(self._url, {"chat_id": self.chat_id, "text": alert.render(), "disable_web_page_preview": True})


class CompositeNotifier(BaseNotifier):
    """여러 채널에 동시에 보내는 알림기 (하나라도 성공하면 성공).

    Args:
        notifiers: 하위 알림기 목록.
    """

    channel_name = "composite"

    def __init__(self, notifiers: Sequence[BaseNotifier]) -> None:
        super().__init__(min_level=AlertLevel.INFO)
        self.notifiers = list(notifiers)

    def send(self, alert: Alert) -> bool:
        """모든 하위 채널로 보낸다 (각 채널의 min_level 적용)."""
        results = [n.send(alert) for n in self.notifiers]
        return any(results)

    def _deliver(self, alert: Alert) -> None:  # pragma: no cover - send()를 재정의함
        return None


def build_notifier_from_env(session: HTTPPoster | None = None) -> BaseNotifier:
    """환경변수 설정으로 알림기를 만든다 (Factory).

    Parameters:
        session: HTTP 세션 (테스트 주입용).

    Returns:
        설정된 채널이 없으면 NullNotifier, 1개면 그 알림기, 여러 개면 CompositeNotifier.
        잘못된 설정은 경고 로그 후 해당 채널만 제외한다.
    """
    level_name = os.getenv("NOTIFY_MIN_LEVEL", "INFO").upper()
    min_level = AlertLevel.__members__.get(level_name, AlertLevel.INFO)
    notifiers: list[BaseNotifier] = []

    url = os.getenv("NOTIFY_WEBHOOK_URL", "").strip()
    if url:
        try:
            notifiers.append(WebhookNotifier(url, os.getenv("NOTIFY_WEBHOOK_FORMAT") or None,
                                             session=session, min_level=min_level))
        except ValueError as exc:
            logger.warning(f"웹훅 알림 설정 오류, 제외: {exc}")

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if token or chat_id:
        try:
            notifiers.append(TelegramNotifier(token, chat_id, session=session, min_level=min_level))
        except ValueError as exc:
            logger.warning(f"Telegram 알림 설정 오류, 제외: {exc}")

    if not notifiers:
        return NullNotifier()
    return notifiers[0] if len(notifiers) == 1 else CompositeNotifier(notifiers)
