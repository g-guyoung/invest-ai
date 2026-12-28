#!/usr/bin/env python
"""
원장 감사: 지갑의 현금·보유 수량이 거래 기록과 맞는지 매일 확인한다 (읽기 전용).

배경: 2026-08-29~31과 09-04에 NaN 가격 매매로 미국 주식 지갑에서 현금 244,092.62가 사라졌지만
12-28까지 아무도 몰랐다. 거래 기록으로 다시 계산해 보면 바로 드러나는 오류였다.

실행:
    python scripts/audit_ledger.py    (Watchdog 워크플로가 매일 실행)
종료 코드: 모두 맞으면 0, 어긋나거나 읽지 못하면 1.
"""

from __future__ import annotations

import math
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from src.common.env_loader import load_environment
from src.database.supabase_client import SupabaseClient, SupabaseError
from src.portfolio.constants import CATEGORIES

#: 금액이 소수 둘째 자리로 반올림돼 저장되므로 이만큼의 차이는 정상.
CASH_TOLERANCE = 5.0
QTY_TOLERANCE = 1e-4
USER_ID = 1


def find_mismatches(
    wallet: Mapping[str, Any], holdings: Sequence[Mapping[str, Any]], trades: Sequence[Mapping[str, Any]]
) -> list[str]:
    """시장 하나의 지갑을 거래 기록으로 재계산해 어긋난 점을 찾는다 (순수 함수).

    Parameters:
        wallet: wallets 행.
        holdings: 그 시장의 wallet_holdings 행 목록.
        trades: 그 시장의 wallet_trades 행 목록.

    Returns:
        문제 설명 목록. 모두 맞으면 빈 리스트. NaN·null 값도 문제로 본다.

    Examples:
        >>> find_mismatches({"cash": 100, "initial_balance": 100}, [], [])
        []
    """
    def number(value: Any) -> float:
        return math.nan if value is None else float(value)

    cash = number(wallet["initial_balance"])
    quantities: dict[str, float] = {}
    for t in trades:
        sign = 1 if t["trade_type"] == "BUY" else -1
        cash -= sign * number(t["amount"])
        quantities[t["symbol"]] = quantities.get(t["symbol"], 0.0) + sign * number(t["qty"])
    for h in holdings:
        quantities[h["symbol"]] = quantities.get(h["symbol"], 0.0) - number(h["qty"])

    actual = number(wallet["cash"])
    # `not (차이 <= 한도)` 형태라야 NaN도 걸린다.
    problems = [] if abs(actual - cash) <= CASH_TOLERANCE else [f"현금 {actual:,.2f} ≠ 거래 기록 {cash:,.2f}"]
    problems += [f"{s} 수량이 {q:+,.4f} 어긋남" for s, q in quantities.items() if not abs(q) <= QTY_TOLERANCE]
    return problems


def main() -> int:
    """모든 시장을 감사하고 결과를 출력한다."""
    load_environment()
    failed = False
    try:
        client = SupabaseClient()
        trades = client.export_table("wallet_trades", "id")
        for category in CATEGORIES:
            wallet = client.get_wallet(USER_ID, category, strict=True)
            if wallet is None:
                raise SupabaseError(f"{category} 지갑을 읽을 수 없습니다 (DB 키 권한을 확인하세요).")
            problems = find_mismatches(
                wallet, client.get_holdings(USER_ID, category, strict=True),
                [t for t in trades if t["category"] == category and t["user_id"] == USER_ID],
            )
            failed = failed or bool(problems)
            print(f"{'❌' if problems else '✅'} {category}: {'; '.join(problems) or '거래 기록과 일치'}")
    except SupabaseError as exc:
        print(f"❌ 감사 실패: {exc}")
        return 1
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
