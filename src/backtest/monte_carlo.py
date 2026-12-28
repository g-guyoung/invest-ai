"""
Monte Carlo 거래 순서 재표본(bootstrap) 분석.

목적:
    백테스트 한 번의 결과는 "그 순서대로 거래가 일어난 한 가지 경우"일 뿐이다.
    같은 거래 수익률 분포에서 순서를 무작위로 다시 뽑아(복원 추출) 수천 번 시뮬레이션하면,
    "운이 나쁘면 얼마나 잃을 수 있는가(최악 낙폭·손실 확률)"를 숫자로 본다.
    실전 투입 전 GO/NO-GO 판단과 포지션 크기 결정의 근거로 쓴다.

데이터 흐름:
    BacktestResult.trade_returns ──▶ monte_carlo_trades ──▶ MonteCarloResult(분위수·손실확률)
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class MonteCarloResult:
    """Monte Carlo 결과 요약.

    Attributes:
        n_simulations: 시뮬레이션 횟수.
        n_trades: 경로당 거래 수.
        return_p5 / return_p50 / return_p95: 총수익률 5%·50%·95% 분위수.
        max_drawdown_p5 / max_drawdown_p50: 최대 낙폭 분위수 (음수, p5가 더 나쁜 쪽).
        prob_loss: 총수익률이 0 미만인 경로 비율.
    """

    n_simulations: int
    n_trades: int
    return_p5: float
    return_p50: float
    return_p95: float
    max_drawdown_p5: float
    max_drawdown_p50: float
    prob_loss: float

    def summary(self) -> dict[str, float]:
        """리포트용 dict."""
        return {k: float(v) for k, v in self.__dict__.items()}


def monte_carlo_trades(
    trade_returns: Sequence[float],
    *,
    n_simulations: int = 2_000,
    n_trades: int | None = None,
    seed: int | None = 42,
) -> MonteCarloResult:
    """거래별 수익률을 복원 추출로 재배열해 성과 분포를 추정한다.

    Purpose:
        거래 순서 운(sequence risk)을 정량화한다.

    Parameters:
        trade_returns: 거래별 수익률 (0.05 = +5%). 비용 반영된 값.
        n_simulations: 시뮬레이션 경로 수 (100 이상 권장).
        n_trades: 경로당 거래 수 (생략 시 원본 거래 수).
        seed: 난수 시드 (재현성). None이면 매번 다름.

    Returns:
        MonteCarloResult.

    Raises:
        ValueError: 거래가 없거나, 수익률이 -100% 이하이거나, 횟수가 1 미만일 때.

    Examples:
        >>> r = monte_carlo_trades([0.1, -0.05, 0.02], n_simulations=200)
        >>> 0.0 <= r.prob_loss <= 1.0
        True
    """
    returns = np.asarray(list(trade_returns), dtype=float)
    if returns.size == 0:
        raise ValueError("거래가 없어 Monte Carlo를 실행할 수 없습니다.")
    if not np.all(np.isfinite(returns)) or np.any(returns <= -1.0):
        raise ValueError("거래 수익률은 유한하고 -100%보다 커야 합니다.")
    if n_simulations < 1:
        raise ValueError("n_simulations는 1 이상이어야 합니다.")
    length = n_trades if n_trades is not None else int(returns.size)
    if length < 1:
        raise ValueError("n_trades는 1 이상이어야 합니다.")

    rng = np.random.default_rng(seed)
    # (경로 수 × 거래 수) 행렬로 한 번에 계산 — 벡터화.
    samples = rng.choice(returns, size=(n_simulations, length), replace=True)
    equity = np.cumprod(1.0 + samples, axis=1)
    equity = np.concatenate([np.ones((n_simulations, 1)), equity], axis=1)  # 시작점 1.0
    peaks = np.maximum.accumulate(equity, axis=1)
    max_dd = (equity / peaks - 1.0).min(axis=1)
    total = equity[:, -1] - 1.0

    return MonteCarloResult(
        n_simulations=n_simulations,
        n_trades=length,
        return_p5=float(np.percentile(total, 5)),
        return_p50=float(np.percentile(total, 50)),
        return_p95=float(np.percentile(total, 95)),
        max_drawdown_p5=float(np.percentile(max_dd, 5)),
        max_drawdown_p50=float(np.percentile(max_dd, 50)),
        prob_loss=float(np.mean(total < 0)),
    )
