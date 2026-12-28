#!/usr/bin/env python
"""
실전 투입 GO/NO-GO 판정 리포트.

실행:
    python scripts/go_live_report.py
    또는 GitHub → Actions → "Go-Live Report" → Run workflow (로컬 설정 불필요)

기준과 계산은 src/trading/go_live.py에 있다. 이 스크립트는 데이터를 읽고 출력만 한다.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from src.common.env_loader import load_environment
from src.portfolio.constants import INITIAL_BALANCE, PortfolioState
from src.portfolio.repository_factory import get_repository
from src.portfolio.supabase_repository import SupabasePortfolioRepository
from src.portfolio.valuation import CachingPriceLookup, value_book, yahoo_last_close
from src.trading.deployment_pacing import CAMPAIGN_START_DATE
from src.trading.go_live import evaluate_go_live, render_report

REPORT_FILE = _PROJECT_ROOT / "data" / "go_live_report.txt"


def main() -> int:
    """리포트를 출력하고 파일로 저장한다.

    Returns:
        리포트를 만들었으면 0 (NO-GO여도 0), 실제 거래 기록을 읽을 수 없으면 1.
    """
    load_environment()
    repository = get_repository()
    if not isinstance(repository, SupabasePortfolioRepository):
        print("❌ Supabase에 연결할 수 없어 판정하지 않았습니다 (SUPABASE_URL과 키를 확인하세요).")
        return 1

    state: PortfolioState = {}
    repository.load_into(state)
    lookup = CachingPriceLookup(yahoo_last_close)
    today = datetime.now(UTC).date()
    report = render_report(
        evaluate_go_live(
            trades=repository.client.get_recent_trades(
                repository.user_id, CAMPAIGN_START_DATE.isoformat(), limit=1000
            ),
            valuations={c: value_book(book, c, lookup) for c, book in state["portfolio"].items()},
            initial_balance=INITIAL_BALANCE,
            today=today,
        ),
        today,
    )
    print(report)
    REPORT_FILE.parent.mkdir(parents=True, exist_ok=True)
    REPORT_FILE.write_text(report + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
