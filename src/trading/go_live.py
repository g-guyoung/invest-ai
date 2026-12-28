"""
실전 투입 GO/NO-GO 판정 로직 (순수 계산).

목적:
    페이퍼 트레이딩 결과가 실제 돈을 넣어도 될 최소 기준을 넘는지 판정한다.
    데이터가 부족하거나 확인할 수 없으면 항상 NO-GO다.

2026-12-28 수정 — 기존 스크립트의 문제:
    - 문서에는 "손익률 > -5%" 기준이 있었지만 실제로는 검사하지 않았다.
    - 강제매수 여부를 읽는 필드가 로드되지 않아 강제매수 비중이 항상 0%로 통과했다.
    - 거래를 시장당 최근 20건만 셌다.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from src.portfolio.valuation import Valuation
from src.trading.deployment_pacing import CAMPAIGN_DURATION_DAYS, CAMPAIGN_START_DATE

MIN_TRADES_PER_CATEGORY = 5
MIN_ACCEPTABLE_RETURN = -0.05
MAX_FORCED_RATIO = 0.5


@dataclass(frozen=True)
class Check:
    """판정 항목 하나.

    Attributes:
        name: 기준 이름.
        passed: 통과 여부.
        detail: 실제 측정값 설명.
    """

    name: str
    passed: bool
    detail: str


def evaluate_go_live(
    trades: Sequence[Mapping[str, Any]],
    valuations: Mapping[str, Valuation],
    initial_balance: float,
    today: date,
) -> list[Check]:
    """모든 기준을 검사한다.

    Parameters:
        trades: 캠페인 시작 이후 wallet_trades 행 전체.
        valuations: 시장별 현재 평가 결과.
        initial_balance: 시장별 초기 자금 (모든 시장 동일).
        today: 판정 날짜.

    Returns:
        Check 목록. 전부 passed여야 GO 후보다.

    Raises:
        ValueError: initial_balance가 0 이하이거나 valuations가 비었을 때.
    """
    if initial_balance <= 0 or not valuations:
        raise ValueError("초기 자금과 평가 결과가 필요합니다.")

    elapsed = (today - CAMPAIGN_START_DATE).days + 1
    checks = [Check(
        f"캠페인 기간 완료 ({CAMPAIGN_DURATION_DAYS}일)",
        elapsed >= CAMPAIGN_DURATION_DAYS, f"{elapsed}일 경과",
    )]

    auto = [t for t in trades if str(t.get("source", "")).upper() == "AUTO_AI"]
    for category in valuations:
        count = sum(1 for t in auto if t.get("category") == category)
        checks.append(Check(
            f"{category} 자동매매 {MIN_TRADES_PER_CATEGORY}건 이상", count >= MIN_TRADES_PER_CATEGORY, f"{count}건",
        ))

    unpriced = [s for v in valuations.values() for s in v.cost_fallback_symbols]
    checks.append(Check(
        "모든 보유 종목의 현재가 확인", not unpriced,
        "확인 완료" if not unpriced else f"조회 실패: {', '.join(unpriced)}",
    ))

    # 시장마다 통화가 달라 금액을 더할 수 없으므로 수익률을 평균한다 (초기 자금 동일).
    returns = {c: v.total / initial_balance - 1 for c, v in valuations.items()}
    average = sum(returns.values()) / len(returns)
    checks.append(Check(
        f"평균 손익률 > {MIN_ACCEPTABLE_RETURN:.0%}", average > MIN_ACCEPTABLE_RETURN,
        f"{average:+.1%} (" + ", ".join(f"{c} {r:+.1%}" for c, r in returns.items()) + ")",
    ))

    buys = [t for t in auto if str(t.get("trade_type", "")).upper() == "BUY"]
    forced = sum(1 for t in buys if "강제매수" in str(t.get("ai_reason") or ""))
    ratio = forced / len(buys) if buys else 1.0
    checks.append(Check(
        f"자동 매수 중 강제매수 < {MAX_FORCED_RATIO:.0%}", ratio < MAX_FORCED_RATIO,
        f"{forced}/{len(buys)}건 ({ratio:.0%})" if buys else "자동 매수 기록 없음",
    ))
    return checks


def render_report(checks: Sequence[Check], today: date) -> str:
    """판정 결과를 사람이 읽는 텍스트로 만든다."""
    passed = bool(checks) and all(c.passed for c in checks)
    lines = [f"실전 투입 GO/NO-GO 판정 ({today.isoformat()})", ""]
    lines += [f"{'✅' if c.passed else '❌'} {c.name}: {c.detail}" for c in checks]
    lines += ["", "판정: 🟢 GO 후보" if passed else "판정: 🔴 NO-GO"]
    lines.append(
        "다음 단계: 전체 자금의 1~5%로 1~2주 실전 검증 후 단계적으로 확대"
        if passed else "❌ 항목이 해결될 때까지 실전 매매를 켜지 마세요."
    )
    return "\n".join(lines)
