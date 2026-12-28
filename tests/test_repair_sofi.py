"""scripts/repair_sofi_nan.py — 복구 계획 계산 테스트 (DB·네트워크 없음)."""

from __future__ import annotations

import pytest

from scripts.repair_sofi_nan import plan_repair


def _t(id_, kind, qty, price, symbol="SOFI"):
    return {"id": id_, "symbol": symbol, "trade_type": kind, "qty": qty, "price": price,
            "amount": None if price is None else qty * float(price)}


BUY = _t(1, "BUY", 100, 20)          # 초기자금 10000에서 2000 사용
OTHER = _t(2, "BUY", 10, 50, "AAPL")  # 500 사용


def test_null_or_nan_sell_is_repaired():
    for bad in (_t(3, "SELL", 100, None), _t(3, "SELL", 100, "NaN")):
        plan = plan_repair([BUY, OTHER, bad], 0, 7500, 10_000, 25)
        assert plan.broken_trade_id == 3 and plan.proceeds == 2500 and plan.cash_after == 10_000


def test_missing_sell_row_is_recreated():
    plan = plan_repair([BUY], 0, 8000, 10_000, 25)
    assert plan.broken_trade_id is None and plan.missing_qty == 100


def test_already_repaired_or_still_held_does_nothing():
    assert plan_repair([BUY, _t(3, "SELL", 100, 25)], 0, 10_500, 10_000, 25) is None
    assert plan_repair([BUY], 100, 8000, 10_000, 25) is None


@pytest.mark.parametrize(("trades", "cash", "close"), [
    ([BUY], 9000, 25),                                              # 현금이 원장과 다름
    ([BUY], float("nan"), 25),
    ([BUY], 8000, float("nan")),
    ([BUY, _t(3, "SELL", 40, None)], 8000, 25),                     # 수량 불일치
    ([BUY, _t(3, "SELL", 100, None), _t(4, "SELL", 1, None, "AAPL")], 8000, 25),
])
def test_refuses_when_unsure(trades, cash, close):
    with pytest.raises(ValueError):
        plan_repair(trades, 0, cash, 10_000, close)


def test_phantom_buy_is_refunded_too():
    big = _t(1, "BUY", 1000, 20)
    plan = plan_repair([big], 0, 80_000 - 44_921.07, 100_000, 25)
    assert plan.cash_after == 105_000
