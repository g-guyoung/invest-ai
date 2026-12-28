"""
분류 모델 학습과 검증.

검증 설계 (주가 데이터에서 성적이 부풀려지는 흔한 원인을 막는다)
---------------------------------------------------------------
1. 시간순 분할: 무작위로 섞으면 같은 날의 다른 종목이 학습·평가에 나뉘어 답이 샌다.
2. 퍼지(purge): 라벨이 미래 5일을 보므로, 경계 앞 며칠은 학습에서 뺀다.
3. 최종 평가 기간(최근 20%)은 모델 선택·확률 보정에 쓰지 않는다.
4. 비교 기준: 과거 비율만 외우는 "기준 모델"과 비교하고, BUY 신호 수익은 거래비용을 뺀 뒤
   같은 기간 아무 때나 샀을 때와 비교한다. 우연인지도 부트스트랩으로 확인한다.

    전체 기간 ─┬─ 학습 80% ── walk-forward 4회 → 모델 선택 + 온도 보정
               └─ 최근 20% ── 성적표(metrics) 한 번만 계산
    통과 여부와 관계없이 마지막에 전체 데이터로 다시 학습해 배포용 모델을 만든다.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import pairwise
from typing import Any

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.inspection import permutation_importance
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, balanced_accuracy_score, confusion_matrix, log_loss
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import QuantileTransformer, StandardScaler

from src.execution.market_hours import KR_CATEGORY, US_CATEGORY
from src.ml.features import CLASSES, CRYPTO_CATEGORY, FEATURES, HORIZON_DAYS

logger = logging.getLogger(__name__)

SEED = 42
HOLDOUT_FRACTION = 0.2
N_FOLDS = 4
PURGE_DATES = HORIZON_DAYS + 1
MIN_SAMPLES = 1_000
_LABELS = list(range(len(CLASSES)))

#: 왕복 거래비용 가정 (수수료 + 세금 + 슬리피지).
ROUND_TRIP_COST: dict[str, float] = {KR_CATEGORY: 0.003, US_CATEGORY: 0.0015, CRYPTO_CATEGORY: 0.002}


def _logistic() -> Any:
    """선형 모델 — 신호가 약한 데이터에서 과최적화가 적은 기준 후보."""
    return make_pipeline(
        QuantileTransformer(output_distribution="normal", n_quantiles=500, random_state=SEED),
        StandardScaler(),
        LogisticRegression(C=0.01, max_iter=500),
    )


def _boosting() -> Any:
    """그래디언트 부스팅 — 지표 사이의 비선형 관계를 본다 (강하게 규제)."""
    return HistGradientBoostingClassifier(
        learning_rate=0.03, max_iter=120, max_leaf_nodes=8, min_samples_leaf=200,
        l2_regularization=10.0, max_features=0.5, random_state=SEED,
    )


CANDIDATES: dict[str, Callable[[], Any]] = {
    "logistic_regression": _logistic,
    "hist_gradient_boosting": _boosting,
}


@dataclass(frozen=True)
class TrainedMarket:
    """시장 하나의 학습 결과.

    Attributes:
        estimator: 전체 데이터로 다시 학습한 분류기.
        temperature: 확률 보정 계수 (1보다 크면 과신을 낮춘 것).
        metrics: 성적표 (models/metrics.json의 시장별 항목).
    """

    estimator: Any
    temperature: float
    metrics: dict[str, Any]


def apply_temperature(proba: np.ndarray, temperature: float) -> np.ndarray:
    """확률을 온도로 보정한다. 온도가 클수록 1/3에 가깝게 완만해진다.

    Examples:
        >>> apply_temperature(np.array([[0.2, 0.2, 0.6]]), 1.0).round(2).tolist()
        [[0.2, 0.2, 0.6]]
    """
    logits = np.log(np.clip(proba, 1e-9, 1.0)) / temperature
    exp = np.exp(logits - logits.max(axis=1, keepdims=True))
    return exp / exp.sum(axis=1, keepdims=True)


def fit_temperature(proba: np.ndarray, y: np.ndarray) -> float:
    """검증 구간 예측으로 로그 손실이 가장 작은 온도를 고른다."""
    grid = np.geomspace(0.5, 10.0, 60)
    losses = [log_loss(y, apply_temperature(proba, t), labels=_LABELS) for t in grid]
    return float(grid[int(np.argmin(losses))])


def split_holdout(data: pd.DataFrame, fraction: float = HOLDOUT_FRACTION) -> tuple[pd.DataFrame, pd.DataFrame]:
    """날짜 기준으로 (학습, 최종 평가)로 나눈다. 경계 앞 PURGE_DATES일은 버린다."""
    dates = np.sort(data["date"].unique())
    cut = int(len(dates) * (1 - fraction))
    return data[data["date"] < dates[cut - PURGE_DATES]], data[data["date"] >= dates[cut]]


def walk_forward_folds(data: pd.DataFrame, n_folds: int = N_FOLDS) -> Iterator[tuple[pd.DataFrame, pd.DataFrame]]:
    """과거로 학습하고 바로 다음 구간으로 검증하는 묶음을 차례로 만든다."""
    dates = np.sort(data["date"].unique())
    edges = np.linspace(len(dates) // 3, len(dates), n_folds + 1).astype(int)
    for start, end in pairwise(edges):
        train = data[data["date"] < dates[start - PURGE_DATES]]
        valid = data[(data["date"] >= dates[start]) & (data["date"] <= dates[end - 1])]
        yield train, valid


def _xy(data: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    return data[list(FEATURES)].to_numpy(dtype=float), data["label"].to_numpy(dtype=int)


def _select_model(train: pd.DataFrame) -> tuple[str, float, dict[str, float]]:
    """walk-forward 로그 손실이 가장 낮은 후보와 온도를 고른다."""
    folds = [(_xy(a), _xy(b)) for a, b in walk_forward_folds(train)]
    truth = np.concatenate([y for _, (_, y) in folds])
    scores: dict[str, float] = {}
    temperatures: dict[str, float] = {}
    for name, build in CANDIDATES.items():
        proba = np.vstack([build().fit(x, y).predict_proba(xv) for (x, y), (xv, _) in folds])
        temperatures[name] = fit_temperature(proba, truth)
        scores[name] = float(log_loss(truth, apply_temperature(proba, temperatures[name]), labels=_LABELS))
    best = min(scores, key=lambda n: scores[n])
    logger.info("후보별 walk-forward 로그 손실: %s → %s 선택", scores, best)
    return best, temperatures[best], scores


def edge_lower_bound(
    holdout: pd.DataFrame, is_buy: np.ndarray, cost: float, *, block: int = 20, n_boot: int = 1_000
) -> float | None:
    """"BUY 신호 평균(비용 차감) − 전체 평균"의 부트스트랩 하위 5% 값을 구한다.

    같은 시기의 수익률은 서로 비슷하게 움직이므로, 표본을 하나씩이 아니라 20일 묶음으로 뽑는다.

    Returns:
        하위 5% 값. 0보다 크면 우연으로 보기 어렵다. 비교할 신호가 없으면 None.
    """
    dates = np.sort(holdout["date"].unique())
    groups = np.searchsorted(dates, holdout["date"].to_numpy()) // block
    fwd = holdout["fwd"].to_numpy(dtype=float)
    size = int(groups.max()) + 1
    total_sum = np.bincount(groups, fwd, size)
    total_n = np.bincount(groups, minlength=size)
    buy_sum = np.bincount(groups, (fwd - cost) * is_buy, size)
    buy_n = np.bincount(groups, is_buy, size)

    picks = np.random.default_rng(SEED).integers(0, size, (n_boot, size))
    n_buy = buy_n[picks].sum(axis=1)
    valid = n_buy > 0
    if valid.mean() < 0.95:
        return None
    diff = buy_sum[picks].sum(axis=1)[valid] / n_buy[valid] - (
        total_sum[picks].sum(axis=1) / total_n[picks].sum(axis=1)
    )[valid]
    return float(np.quantile(diff, 0.05))


def evaluate(
    proba: np.ndarray, holdout: pd.DataFrame, prior: np.ndarray, cost: float
) -> tuple[dict[str, Any], bool]:
    """최종 평가 기간의 성적표를 만든다.

    Parameters:
        proba: 보정된 확률 (열 순서 = CLASSES).
        holdout: 평가 표.
        prior: 학습 구간의 라벨 비율 (기준 모델).
        cost: 왕복 거래비용.

    Returns:
        (성적표, 우위 확인 여부). 우위는 로그 손실이 기준보다 낮고, 비용을 뺀 BUY 수익이
        전체 평균보다 통계적으로 높을 때만 True.
    """
    y = holdout["label"].to_numpy(dtype=int)
    fwd = holdout["fwd"].to_numpy(dtype=float)
    pred = proba.argmax(axis=1)
    is_buy = pred == CLASSES.index("BUY")
    loss = float(log_loss(y, proba, labels=_LABELS))
    base_loss = float(log_loss(y, np.tile(prior, (len(y), 1)), labels=_LABELS))
    lower = edge_lower_bound(holdout, is_buy, cost)
    n_buy = int(is_buy.sum())
    metrics: dict[str, Any] = {
        "start": holdout["date"].min().date().isoformat(),
        "end": holdout["date"].max().date().isoformat(),
        "n": len(y),
        "accuracy": round(float(accuracy_score(y, pred)), 4),
        "baseline_accuracy": round(float((y == int(prior.argmax())).mean()), 4),
        "balanced_accuracy": round(float(balanced_accuracy_score(y, pred)), 4),
        "log_loss": round(loss, 4),
        "baseline_log_loss": round(base_loss, 4),
        "confusion": confusion_matrix(y, pred, labels=_LABELS).tolist(),
        "buy": {
            "n": n_buy,
            "hit_rate": round(float((fwd[is_buy] > 0).mean()), 4) if n_buy else None,
            "mean_return": round(float(fwd[is_buy].mean()), 5) if n_buy else None,
            "mean_return_net": round(float(fwd[is_buy].mean()) - cost, 5) if n_buy else None,
        },
        "all_hit_rate": round(float((fwd > 0).mean()), 4),
        "all_mean_return": round(float(fwd.mean()), 5),
        "edge_lower_bound": None if lower is None else round(lower, 5),
    }
    return metrics, loss < base_loss and lower is not None and lower > 0


def _top_features(estimator: Any, holdout: pd.DataFrame, limit: int = 8) -> list[dict[str, Any]]:
    """값을 섞었을 때 로그 손실이 가장 많이 나빠지는 특징."""
    sample = holdout.sample(min(len(holdout), 3_000), random_state=SEED)
    x, y = _xy(sample)
    result = permutation_importance(estimator, x, y, scoring="neg_log_loss", n_repeats=5, random_state=SEED)
    order = np.argsort(result.importances_mean)[::-1][:limit]
    return [{"name": FEATURES[i], "importance": round(float(result.importances_mean[i]), 6)} for i in order]


def train_market(data: pd.DataFrame, category: str) -> TrainedMarket:
    """시장 하나의 모델을 고르고, 평가하고, 전체 데이터로 다시 학습한다.

    Parameters:
        data: dataset.build_market_dataset() 결과.
        category: 시장 카테고리 (거래비용 결정).

    Returns:
        TrainedMarket.

    Raises:
        ValueError: 표본이 부족하거나 세 라벨이 모두 있지 않은 경우.
    """
    if len(data) < MIN_SAMPLES or data["label"].nunique() < len(CLASSES):
        raise ValueError(f"{category}: 학습 표본이 부족합니다 ({len(data)}건)")

    train, holdout = split_holdout(data)
    name, temperature, scores = _select_model(train)
    x_train, y_train = _xy(train)
    candidate = CANDIDATES[name]().fit(x_train, y_train)
    prior = np.bincount(y_train, minlength=len(CLASSES)) / len(y_train)
    proba = apply_temperature(candidate.predict_proba(_xy(holdout)[0]), temperature)
    cost = ROUND_TRIP_COST.get(category, 0.002)
    holdout_metrics, verified = evaluate(proba, holdout, prior, cost)

    metrics = {
        "model": name,
        "temperature": round(temperature, 3),
        "n_samples": len(data),
        "n_symbols": int(data["symbol"].nunique()),
        "train_start": data["date"].min().date().isoformat(),
        "train_end": data["date"].max().date().isoformat(),
        "label_share": {c: round(float((data["label"] == i).mean()), 4) for i, c in enumerate(CLASSES)},
        "cv_log_loss": {k: round(v, 4) for k, v in scores.items()},
        "round_trip_cost": cost,
        "holdout": holdout_metrics,
        "edge_verified": verified,
        "top_features": _top_features(candidate, holdout),
        "features": list(FEATURES),
    }
    return TrainedMarket(CANDIDATES[name]().fit(*_xy(data)), temperature, metrics)
