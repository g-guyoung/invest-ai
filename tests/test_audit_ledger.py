"""scripts/audit_ledger.py 테스트 (DB 없음)."""

from __future__ import annotations

import pytest

from scripts.audit_ledger import find_mismatches

BUY = {"trade_type": "BUY", "symbol": "SOFI", "qty": 10, "amount": 200}
SELL = {"trade_type": "SELL", "symbol": "SOFI", "qty": 10, "amount": 250}


def _wallet(cash):
    return {"cash": cash, "initial_balance": 1000}


def test_consistent():
    assert find_mismatches(_wallet(800), [{"symbol": "SOFI", "qty": 10}], [BUY]) == []
    assert find_mismatches(_wallet(1050.01), [], [BUY, SELL]) == []


@pytest.mark.parametrize(("cash", "trades", "count"), [
    (800, [BUY], 1),                                  # 보유분이 사라짐 (SOFI 사고)
    (700, [BUY, SELL], 1),                            # 현금이 사라짐 (유령 매수)
    (float("nan"), [], 1),
    (1050, [BUY, {**SELL, "amount": None}], 1),       # 금액이 비어 있는 거래
])
def test_mismatch(cash, trades, count):
    assert len(find_mismatches(_wallet(cash), [], trades)) == count
