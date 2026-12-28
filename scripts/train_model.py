"""
분류 모델 학습 실행기.

    python scripts/train_model.py             # 학습 후 models/에 저장
    python scripts/train_model.py --dry-run   # 성적만 출력

매주 .github/workflows/train_model.yml이 자동 실행한다.
세 시장이 모두 성공해야 저장한다. 하나라도 실패하면 기존 모델을 그대로 쓴다.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from src.fetcher.base_fetcher import FetcherError
from src.ml.dataset import build_market_dataset
from src.ml.model_store import save_bundle
from src.ml.training import TrainedMarket, train_market
from src.trading.auto_trader import CANDIDATE_POOLS

logger = logging.getLogger(__name__)


def format_report(metrics_by_market: dict[str, dict[str, Any]]) -> str:
    """시장별 성적표를 마크다운 표로 만든다."""
    def pct(value: float | None, digits: int = 1) -> str:
        return "-" if value is None else f"{value:.{digits}%}"

    lines = [
        "| 시장 | 모델 | 평가 기간 | 정확도 (기준) | 로그 손실 (기준) | BUY 신호 | BUY 5일 수익 (비용 차감) | 전체 평균 | 우위 하위 5% | 우위 확인 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for category, m in metrics_by_market.items():
        h, buy = m["holdout"], m["holdout"]["buy"]
        lines.append(
            f"| {category} | {m['model']} | {h['start']}~{h['end']} ({h['n']:,}건) "
            f"| {pct(h['accuracy'])} ({pct(h['baseline_accuracy'])}) "
            f"| {h['log_loss']:.4f} ({h['baseline_log_loss']:.4f}) | {buy['n']:,}건 "
            f"| {pct(buy['mean_return_net'], 2)} | {pct(h['all_mean_return'], 2)} "
            f"| {pct(h['edge_lower_bound'], 2)} | {'예' if m['edge_verified'] else '아니오'} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """모든 시장을 학습한다.

    Returns:
        성공 0, 실패 1 (이때 기존 모델 파일은 바뀌지 않는다).
    """
    parser = argparse.ArgumentParser(description="매매 신호 분류 모델 학습")
    parser.add_argument("--dry-run", action="store_true", help="저장하지 않고 성적만 출력")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    markets: dict[str, TrainedMarket] = {}
    for category, pool in CANDIDATE_POOLS.items():
        try:
            data = build_market_dataset(category, [i.yahoo_symbol for i in pool])
            markets[category] = train_market(data, category)
        except (FetcherError, ValueError) as exc:
            logger.error("%s 학습 실패 — 기존 모델을 유지합니다: %s", category, exc)
            return 1

    print(format_report({k: m.metrics for k, m in markets.items()}))
    if not args.dry_run:
        logger.info("모델 저장 완료: %s", save_bundle(markets))
    return 0


if __name__ == "__main__":
    sys.exit(main())
