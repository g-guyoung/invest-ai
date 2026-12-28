"""
규칙 기반 청산(Exit) 모듈 — ATR 손절 / 익절.  (리스크 관리 고도화)

목적:
    보유 종목을 AI 신호와 무관하게 지킨다. AI 분석이 멈춰 있거나(크레딧 소진),
    보유 종목이 그날의 무작위 감시 목록에 뽑히지 않아도 손실이 한도를 넘으면 매도한다.

왜 필요한가:
    기존 AutoTrader는 "감시 목록에 뽑힌 종목이 AI에게 SELL을 받을 때"만 매도했다.
    2026-11-25 크레딧 소진 이후로는 보유 종목을 아무도 돌보지 않는 상태였다.

규칙:
    손절가 = max(평균단가 - atr_stop_multiple x ATR, 평균단가 x (1 - max_loss_pct))
             → 변동성에 맞추되, 어떤 경우에도 max_loss_pct보다 더 잃지 않게 한다.
    익절가 = 평균단가 + atr_target_multiple x ATR  (손절폭의 2배 이상을 목표)
    ATR을 구할 수 없으면 비율 손절만 적용하고 익절은 하지 않는다.

이 모듈은 순수 계산만 담당하고, 체결은 AutoTrader가 session_portfolio.sell()로 한다.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum


class ExitKind(str, Enum):
    """청산 사유."""

    STOP_LOSS = "손절"
    TAKE_PROFIT = "익절"


@dataclass(frozen=True)
class ExitPolicy:
    """시장별 청산 규칙.

    Attributes:
        max_loss_pct: 평균단가 대비 최대 허용 손실 (0.10 = 10%).
        atr_stop_multiple: 손절 폭 (ATR 배수).
        atr_target_multiple: 익절 폭 (ATR 배수).

    Raises:
        ValueError: 값이 허용 범위를 벗어난 경우.
    """

    max_loss_pct: float = 0.10
    atr_stop_multiple: float = 3.0
    atr_target_multiple: float = 6.0

    def __post_init__(self) -> None:
        if not 0 < self.max_loss_pct < 1:
            raise ValueError("max_loss_pct는 0과 1 사이여야 합니다.")
        if self.atr_stop_multiple <= 0 or self.atr_target_multiple <= 0:
            raise ValueError("ATR 배수는 0보다 커야 합니다.")


@dataclass(frozen=True)
class ExitSignal:
    """청산 판정 결과.

    Attributes:
        kind: 손절 또는 익절.
        trigger_price: 기준이 된 가격.
        reason: 거래 내역에 남길 설명.
    """

    kind: ExitKind
    trigger_price: float
    reason: str


#: 암호화폐는 변동성이 커서 같은 폭이면 잡음에 손절당한다 → 더 넓게.
EXIT_POLICIES: dict[str, ExitPolicy] = {
    "🇰🇷 한국 주식": ExitPolicy(max_loss_pct=0.10),
    "🇺🇸 미국 주식": ExitPolicy(max_loss_pct=0.10),
    "₿ 암호화폐": ExitPolicy(max_loss_pct=0.15),
}


def get_exit_policy(category: str) -> ExitPolicy:
    """카테고리의 청산 규칙을 돌려준다 (없으면 기본값)."""
    return EXIT_POLICIES.get(category, ExitPolicy())


def _positive(value: float | None) -> bool:
    """유한한 양수인지 (None·NaN·0·음수 거부)."""
    return value is not None and math.isfinite(value) and value > 0


def evaluate_exit(
    avg_price: float, price: float, atr: float | None, policy: ExitPolicy
) -> ExitSignal | None:
    """보유 종목 하나를 지금 청산해야 하는지 판정한다 (순수 함수).

    Parameters:
        avg_price: 평균 매수 단가.
        price: 현재가.
        atr: 최근 ATR. 없거나 비정상이면 None/NaN.
        policy: 적용할 청산 규칙.

    Returns:
        청산해야 하면 ExitSignal, 아니면 None. 가격이 비정상(NaN·0)이면 항상 None —
        잘못된 시세로 매도하는 사고(2026-09-04 SOFI)를 막는다.

    Examples:
        >>> evaluate_exit(100.0, 85.0, None, ExitPolicy()).kind.value
        '손절'
        >>> evaluate_exit(100.0, 99.0, 2.0, ExitPolicy()) is None
        True
    """
    if not _positive(avg_price) or not _positive(price):
        return None

    stop = avg_price * (1 - policy.max_loss_pct)
    target: float | None = None
    if atr is not None and _positive(atr):
        stop = max(stop, avg_price - policy.atr_stop_multiple * atr)
        target = avg_price + policy.atr_target_multiple * atr

    change = price / avg_price - 1
    if price <= stop:
        kind, trigger = ExitKind.STOP_LOSS, stop
    elif target is not None and price >= target:
        kind, trigger = ExitKind.TAKE_PROFIT, target
    else:
        return None
    return ExitSignal(
        kind, trigger,
        f"[{kind.value}] 평균단가 {avg_price:,.2f} → 현재가 {price:,.2f} "
        f"({change:+.1%}, 기준가 {trigger:,.2f})",
    )
