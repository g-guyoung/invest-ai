#!/usr/bin/env python
"""
1회성 데이터 복구: 2026-09-04 SOFI NaN 가격 매도 (미국 주식 지갑).

사고: SOFI가 NaN 가격으로 전량 매도되어 보유분은 사라지고 매도 대금은 현금에 들어오지 않았다.
같은 이름의 SQL 절차(repair_2026-09-04_sofi_nan.sql)를 검증 단계까지 포함해 자동화한 것이다.

실행:
    python scripts/repair_sofi_nan.py            # 진단만 (기본)
    python scripts/repair_sofi_nan.py --apply    # 복구

안전장치: 현재 현금이 거래 원장(초기자금 - 매수 + 매도)과 맞을 때만 고친다.
이미 복구됐으면 사라진 수량이 0이므로 아무것도 바꾸지 않는다.
"""

from __future__ import annotations

import argparse
import math
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from src.common.env_loader import load_environment
from src.database.supabase_client import SupabaseClient, SupabaseError
from src.fetcher.fetcher_registry import FetcherRegistry
from src.portfolio.constants import CATEGORIES

CATEGORY = "🇺🇸 미국 주식"
SYMBOL = "SOFI"
INCIDENT_DATE = date(2026, 9, 4)
NOTE = "[NaN 가격 사후 복구]"
#: 금액 컬럼이 소수 둘째 자리로 반올림되므로 거래 수만큼의 오차는 정상.
CASH_TOLERANCE = 5.0
#: 같은 버그의 두 번째 피해: 2026-08-29~31 사이 NaN 가격 "매수".
#: 현금만 빠지고 수량(NaN)과 거래 행은 저장되지 않았다. 근거: 8/28 DKNG 매수 뒤 현금 285,213.14의
#: 15.75%(신뢰도 0.62 매수 비중)가 정확히 44,921.07이고, 다음 매수(8/31 PLTR 37,846.00)는
#: 이 금액이 빠진 현금 240,292.07의 15.75%다. 산 것이 없으므로 돌려준다.
PHANTOM_BUY_AMOUNT = 44_921.07


@dataclass(frozen=True)
class RepairPlan:
    """복구 계획.

    Attributes:
        missing_qty: 원장에서 사라진 수량.
        broken_trade_id: 고칠 비정상 매도 행 (행이 없으면 None → 새로 기록).
        cash_before: 현재 현금.
        cash_after: 복구 후 현금.
        proceeds: 되살릴 매도 대금.
    """

    missing_qty: float
    broken_trade_id: int | None
    cash_before: float
    cash_after: float
    proceeds: float


def _number(value: Any) -> float:
    """DB 값을 float으로 바꾼다 (null은 NaN)."""
    return float("nan") if value is None else float(value)


def _is_valid(trade: Mapping[str, Any]) -> bool:
    """가격과 금액이 정상인 거래인지."""
    return all(math.isfinite(v) and v > 0 for v in (_number(trade["price"]), _number(trade["amount"])))


def plan_repair(
    trades: Sequence[Mapping[str, Any]],
    held_qty: float,
    cash: float,
    initial_balance: float,
    close: float,
) -> RepairPlan | None:
    """원장을 재계산해 복구 계획을 세운다 (순수 함수).

    Parameters:
        trades: 미국 주식 지갑의 전체 거래.
        held_qty: 현재 SOFI 보유 수량.
        cash: 현재 현금.
        initial_balance: 초기 자금.
        close: 사고일의 SOFI 종가.

    Returns:
        RepairPlan. 사라진 수량이 없으면 None.

    Raises:
        ValueError: 종가가 비정상이거나, 현금이 원장과 맞지 않거나, 사라진 수량이
            사고 매도 행과 달라 원인이 이 사고라고 확신할 수 없을 때.
    """
    if not math.isfinite(close) or close <= 0:
        raise ValueError(f"종가가 올바르지 않습니다: {close}")
    valid = [t for t in trades if _is_valid(t)]
    signed = {"BUY": 1.0, "SELL": -1.0}
    missing = sum(signed[t["trade_type"]] * _number(t["qty"]) for t in valid if t["symbol"] == SYMBOL) - held_qty
    if missing < 1e-4:
        return None

    ledger_cash = initial_balance - sum(signed[t["trade_type"]] * _number(t["amount"]) for t in valid)
    gap = ledger_cash - cash  # NaN이면 아래 비교가 모두 거짓이 되어 중단된다
    if not (abs(gap) <= CASH_TOLERANCE or abs(gap - PHANTOM_BUY_AMOUNT) <= CASH_TOLERANCE):
        raise ValueError(f"현금({cash:,.2f})이 원장({ledger_cash:,.2f})과 맞지 않아 자동 복구하지 않습니다.")

    broken = [t for t in trades if not _is_valid(t)]
    if len(broken) > 1 or any(t["symbol"] != SYMBOL or t["trade_type"] != "SELL" for t in broken):
        raise ValueError(f"예상과 다른 비정상 거래가 있습니다: {[t['id'] for t in broken]}")
    if broken and abs(_number(broken[0]["qty"]) - missing) > 1e-4:
        raise ValueError("비정상 매도 수량이 사라진 수량과 다릅니다.")

    proceeds = round(missing * close, 2)
    return RepairPlan(missing, broken[0]["id"] if broken else None, cash, round(ledger_cash + proceeds, 2), proceeds)


def fetch_close(day: date) -> float:
    """해당 날짜의 SOFI 종가를 Yahoo에서 조회한다.

    Raises:
        ValueError: 그 날짜의 봉이 없을 때.
    """
    df = FetcherRegistry.get_ohlcv(symbol=SYMBOL, market="yahoo", interval="1d", limit=250)
    if df is not None:
        for opened, close in zip(df["open_time"], df["close"], strict=True):
            if opened.date() == day:
                return float(close)
    raise ValueError(f"{day} {SYMBOL} 종가를 찾지 못했습니다.")


def apply_repair(client: SupabaseClient, plan: RepairPlan, close: float) -> None:
    """거래 행을 고치고 현금을 되돌린다.

    Raises:
        SupabaseError: 현금 갱신에 실패한 경우.
    """
    table = client.client.table("wallet_trades")
    fields = {"price": close, "amount": plan.proceeds, "ai_reason": NOTE}
    if plan.broken_trade_id is not None:
        table.update(fields).eq("id", plan.broken_trade_id).execute()
    else:
        table.insert({
            **fields, "user_id": 1, "category": CATEGORY, "symbol": SYMBOL, "name": "SoFi Technologies",
            "trade_type": "SELL", "qty": plan.missing_qty, "source": "AUTO_AI", "ai_signal": "SELL",
            "executed_at": INCIDENT_DATE.isoformat(),
        }).execute()
    if not client.update_wallet_cash(1, CATEGORY, plan.cash_after):
        raise SupabaseError(f"현금 갱신 실패 — wallets.cash를 {plan.cash_after}로 직접 맞춰야 합니다.")


def audit(client: SupabaseClient, trades: Sequence[Mapping[str, Any]]) -> None:
    """모든 시장의 현금·보유 수량을 거래 원장과 비교해 출력한다 (읽기 전용).

    Raises:
        SupabaseError: 지갑이나 보유 종목을 읽지 못한 경우.
    """
    for category in CATEGORIES:
        wallet = client.get_wallet(1, category, strict=True)
        if wallet is None:
            raise SupabaseError(f"{category} 지갑을 읽을 수 없습니다.")
        cash = _number(wallet["initial_balance"])
        quantities: dict[str, float] = {}
        for t in (t for t in trades if t["category"] == category and _is_valid(t)):
            sign = 1 if t["trade_type"] == "BUY" else -1
            cash -= sign * _number(t["amount"])
            quantities[t["symbol"]] = quantities.get(t["symbol"], 0.0) + sign * _number(t["qty"])
        for h in client.get_holdings(1, category, strict=True):
            quantities[h["symbol"]] = quantities.get(h["symbol"], 0.0) - _number(h["qty"])
        lost = {symbol: round(qty, 6) for symbol, qty in quantities.items() if not abs(qty) < 1e-4}
        print(f"감사 {category}: 현금 {_number(wallet['cash']):,.2f} / 원장 {cash:,.2f} / 수량 차이 {lost or '없음'}")


def main(argv: list[str] | None = None) -> int:
    """CLI 진입점. 정상(복구 불필요 포함)이면 0, 복구할 수 없으면 1."""
    parser = argparse.ArgumentParser(description="SOFI NaN 매도 복구")
    parser.add_argument("--apply", action="store_true", help="실제로 고친다 (없으면 진단만)")
    args = parser.parse_args(argv)
    load_environment()
    try:
        client = SupabaseClient()
        wallet = client.get_wallet(1, CATEGORY, strict=True)
        if wallet is None:
            raise SupabaseError("미국 주식 지갑을 읽을 수 없습니다.")
        held = sum(_number(h["qty"]) for h in client.get_holdings(1, CATEGORY, strict=True) if h["symbol"] == SYMBOL)
        all_trades = client.export_table("wallet_trades", "id")
        audit(client, all_trades)
        trades = [t for t in all_trades if t["category"] == CATEGORY]
        close = fetch_close(INCIDENT_DATE)
        plan = plan_repair(trades, held, _number(wallet["cash"]), _number(wallet["initial_balance"]), close)
        if plan is None:
            print("✅ 사라진 수량이 없습니다. 복구가 필요 없습니다.")
            return 0
        print(f"사라진 수량 {plan.missing_qty:,.4f}주 × {close:,.2f} = {plan.proceeds:,.2f}")
        print(f"현금 {plan.cash_before:,.2f} → {plan.cash_after:,.2f}")
        if not args.apply:
            print("진단만 했습니다. 고치려면 --apply")
            return 0
        apply_repair(client, plan, close)
    except (SupabaseError, ValueError) as exc:
        print(f"❌ {exc}")
        return 1
    print("✅ 복구 완료")
    return 0


if __name__ == "__main__":
    sys.exit(main())
