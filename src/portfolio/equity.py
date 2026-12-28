"""
자산 기록(Equity Snapshot) 모듈.

목적:
    하루 한 번 카테고리별 평가금액을 남겨 (1) 일일 손실 한도의 기준값,
    (2) 자산 곡선, (3) 실제 최대 낙폭(MDD)을 계산한다.

왜 필요한가:
    RiskGuard에는 일일 손실 한도(3%)가 있었지만 비교할 "직전 평가금액"이 어디에도 없어
    AutoTrader가 값을 넘기지 못했고, 그래서 한 번도 동작한 적이 없었다.

설계 노트:
    - 저장소는 EquityStore 프로토콜로 주입한다 (SupabaseClient가 구조적으로 만족).
    - 저장·조회 실패(테이블 미생성 포함)는 매매를 막지 않는다. 기준값이 없으면
      일일 손실 검사만 생략되고 낙폭·비중 검사는 그대로 동작한다.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Protocol

from src.portfolio.valuation import Valuation

logger = logging.getLogger(__name__)

#: 이보다 오래된 기록은 "하루 손실"의 기준으로 쓰지 않는다 (주말·연휴 여유 포함).
MAX_BASELINE_AGE_DAYS = 4


class EquityStore(Protocol):
    """자산 기록 저장소가 제공해야 하는 기능."""

    def upsert_equity_snapshot(
        self, user_id: int, category: str, snapshot_date: str, cash: float, holdings_value: float
    ) -> bool:
        """하루치 기록 저장 (같은 날은 덮어씀)."""
        ...

    def get_equity_snapshots(self, user_id: int, since: str) -> list[dict[str, Any]]:
        """기준일 이후 기록 (날짜 오름차순)."""
        ...


@dataclass(frozen=True)
class EquityStats:
    """자산 곡선 요약.

    Attributes:
        days: 기록 일수.
        total_return: 첫 기록 대비 수익률.
        max_drawdown: 고점 대비 최대 하락률 (0 이상).
    """

    days: int
    total_return: float
    max_drawdown: float


def compute_equity_stats(totals: Sequence[float]) -> EquityStats:
    """평가금액 시계열에서 수익률과 최대 낙폭을 계산한다 (순수 함수).

    Parameters:
        totals: 날짜순 평가금액.

    Returns:
        EquityStats. 기록이 없거나 첫 값이 0 이하면 수익률·낙폭은 0.

    Examples:
        >>> compute_equity_stats([100.0, 120.0, 90.0]).max_drawdown
        0.25
    """
    if not totals or totals[0] <= 0:
        return EquityStats(len(totals), 0.0, 0.0)
    peak, worst = totals[0], 0.0
    for value in totals:
        peak = max(peak, value)
        worst = max(worst, (peak - value) / peak)
    return EquityStats(len(totals), totals[-1] / totals[0] - 1, worst)


def load_baselines(store: EquityStore | None, user_id: int, today: date) -> dict[str, float]:
    """카테고리별 직전 평가금액(오늘 이전 가장 최근 기록)을 읽는다.

    Parameters:
        store: 저장소. None이면 빈 dict.
        user_id: 사용자 ID.
        today: 기준 날짜. 오늘 기록은 제외한다.

    Returns:
        {카테고리: 평가금액}. 최근 MAX_BASELINE_AGE_DAYS일 안에 기록이 없으면 빠진다.
    """
    if store is None:
        return {}
    since = (today - timedelta(days=MAX_BASELINE_AGE_DAYS)).isoformat()
    try:
        rows = store.get_equity_snapshots(user_id, since)
    except Exception as exc:  # noqa: BLE001 - 기록 조회 실패가 매매를 막으면 안 됨
        logger.warning(f"직전 평가금액 조회 실패: {exc}")
        return {}
    baselines: dict[str, float] = {}
    for row in sorted(rows, key=lambda r: str(r["snapshot_date"])):
        if str(row["snapshot_date"])[:10] < today.isoformat():
            baselines[str(row["category"])] = float(row["cash"]) + float(row["holdings_value"])
    return baselines


def record_snapshot(
    store: EquityStore | None, user_id: int, category: str, valuation: Valuation, today: date
) -> bool:
    """오늘의 평가금액을 저장한다 (예외 없음).

    Parameters:
        store: 저장소. None이면 아무것도 하지 않는다.
        user_id: 사용자 ID.
        category: 시장 카테고리.
        valuation: value_book() 결과.
        today: 기록 날짜.

    Returns:
        저장 성공 여부. 시세 조회에 실패해 원가로 평가한 종목이 있으면 저장하지 않는다 —
        왜곡된 값이 다음 날 손실 한도와 자산 곡선의 기준이 되기 때문.
    """
    if store is None:
        return False
    if valuation.cost_fallback_symbols:
        logger.warning(f"[{category}] 시세 누락({', '.join(valuation.cost_fallback_symbols)}) — 자산 기록 생략")
        return False
    try:
        return store.upsert_equity_snapshot(
            user_id, category, today.isoformat(), valuation.cash, valuation.holdings_value
        )
    except Exception as exc:  # noqa: BLE001 - 기록 실패가 매매를 막으면 안 됨
        logger.warning(f"자산 기록 저장 실패({category}): {exc}")
        return False
