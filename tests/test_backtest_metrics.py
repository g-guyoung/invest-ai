"""백테스트 확장 지표(Calmar·Profit Factor·Expectancy)와 Monte Carlo 테스트."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from src.backtest.engine import _trade_stats, run_backtest
from src.backtest.monte_carlo import monte_carlo_trades


def _df(closes: list[float]) -> pd.DataFrame:
    return pd.DataFrame({
        "open_time": pd.date_range("2026-01-01", periods=len(closes), freq="D"),
        "close": closes,
    })


class TestTradeStats:
    def test_profit_factor_and_expectancy(self):
        pf, exp = _trade_stats([0.10, -0.05, 0.05, -0.05])
        assert pf == pytest.approx(1.5)
        assert exp == pytest.approx(0.0125)

    def test_no_losses_is_infinite(self):
        pf, _ = _trade_stats([0.1, 0.2])
        assert math.isinf(pf)

    def test_no_trades_is_nan(self):
        pf, exp = _trade_stats([])
        assert math.isnan(pf) and math.isnan(exp)


class TestRunBacktestMetrics:
    def test_two_round_trips(self):
        # 100→110 보유(+10%) 후 청산, 110→99 보유(-10%) 후 청산
        df = _df([100, 100, 110, 110, 110, 99, 99])
        pos = pd.Series([1, 1, 0, 0, 1, 0, 0], dtype=float)
        r = run_backtest(df, pos, fee=0.0, slippage=0.0)
        assert r.n_trades == 2
        assert r.trade_returns == pytest.approx([0.10, -0.10])
        assert r.profit_factor == pytest.approx(1.0)
        assert r.expectancy == pytest.approx(0.0)
        assert r.max_drawdown < 0 and not math.isnan(r.calmar)
        summary = r.summary()
        assert {"calmar", "profit_factor", "expectancy"} <= set(summary)

    def test_flat_has_nan_ratios(self):
        r = run_backtest(_df([100] * 10), pd.Series([0.0] * 10))
        assert math.isnan(r.calmar) and math.isnan(r.profit_factor)


class TestMonteCarlo:
    def test_deterministic_with_seed(self):
        trades = [0.05, -0.03, 0.08, -0.02, 0.01]
        a = monte_carlo_trades(trades, n_simulations=500, seed=7)
        b = monte_carlo_trades(trades, n_simulations=500, seed=7)
        assert a == b
        assert a.return_p5 <= a.return_p50 <= a.return_p95
        assert a.max_drawdown_p5 <= a.max_drawdown_p50 <= 0.0

    def test_all_winning_trades_never_lose(self):
        r = monte_carlo_trades([0.01, 0.02], n_simulations=200)
        assert r.prob_loss == 0.0 and r.max_drawdown_p5 == 0.0

    def test_all_losing_trades_always_lose(self):
        r = monte_carlo_trades([-0.01, -0.02], n_simulations=200, n_trades=5)
        assert r.prob_loss == 1.0 and r.n_trades == 5

    def test_matches_analytic_single_trade(self):
        r = monte_carlo_trades([0.1], n_simulations=10, n_trades=3)
        assert r.return_p50 == pytest.approx(1.1**3 - 1)

    @pytest.mark.parametrize(
        "trades,kwargs",
        [([], {}), ([np.nan], {}), ([-1.0], {}), ([0.1], {"n_simulations": 0}), ([0.1], {"n_trades": 0})],
    )
    def test_invalid_inputs(self, trades, kwargs):
        with pytest.raises(ValueError):
            monte_carlo_trades(trades, **kwargs)
