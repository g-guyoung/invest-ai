"""
학습된 모델의 저장과 불러오기.

    models/signal_classifier.joblib   모델 (시장별 분류기 + 보정 계수)
    models/metrics.json               성적표 (사람·대시보드용)

보안: joblib은 불러올 때 코드를 실행할 수 있다. 이 저장소가 직접 학습해 커밋한 파일만
    읽으며, 외부에서 받은 파일을 이 경로에 두면 안 된다.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import joblib
import sklearn

from src.ml.features import CLASSES, FEATURES, HORIZON_DAYS
from src.ml.training import TrainedMarket

MODEL_DIR = Path(__file__).resolve().parents[2] / "models"
MODEL_FILE = "signal_classifier.joblib"
METRICS_FILE = "metrics.json"


class ModelStoreError(Exception):
    """모델 파일이 없거나 현재 코드와 맞지 않음."""


@dataclass(frozen=True)
class ModelBundle:
    """배포 단위 — 시장별 분류기와 버전 정보.

    Attributes:
        version: 학습 날짜 (YYYY-MM-DD).
        estimators: 카테고리 → 분류기.
        temperatures: 카테고리 → 확률 보정 계수.
        edge_verified: 카테고리 → 최종 평가에서 우위가 확인됐는지.
        features: 학습에 쓴 특징 이름 (순서 포함).
        sklearn_version: 학습에 쓴 scikit-learn 버전.
    """

    version: str
    estimators: dict[str, Any]
    temperatures: dict[str, float]
    edge_verified: dict[str, bool]
    features: tuple[str, ...] = FEATURES
    sklearn_version: str = field(default=sklearn.__version__)


def save_bundle(markets: dict[str, TrainedMarket], directory: Path = MODEL_DIR, now: datetime | None = None) -> str:
    """모델과 성적표를 함께 저장한다.

    Parameters:
        markets: 카테고리 → 학습 결과.
        directory: 저장 폴더.
        now: 학습 시각 (테스트용).

    Returns:
        모델 버전 문자열.
    """
    trained_at = now or datetime.now(UTC)
    version = trained_at.date().isoformat()
    bundle = ModelBundle(
        version=version,
        estimators={k: m.estimator for k, m in markets.items()},
        temperatures={k: m.temperature for k, m in markets.items()},
        edge_verified={k: bool(m.metrics["edge_verified"]) for k, m in markets.items()},
    )
    report = {
        "version": version,
        "trained_at": trained_at.isoformat(timespec="seconds"),
        "horizon_days": HORIZON_DAYS,
        "classes": list(CLASSES),
        "sklearn_version": sklearn.__version__,
        "markets": {k: m.metrics for k, m in markets.items()},
    }
    directory.mkdir(parents=True, exist_ok=True)
    # 클래스 경로가 바뀌어도 읽을 수 있도록 dict로 저장한다.
    joblib.dump(dict(vars(bundle)), directory / MODEL_FILE, compress=3)
    (directory / METRICS_FILE).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return version


def load_bundle(directory: Path = MODEL_DIR) -> ModelBundle:
    """저장된 모델을 불러오고 현재 코드와 맞는지 확인한다.

    Raises:
        ModelStoreError: 파일이 없거나, 읽을 수 없거나, 특징·scikit-learn 버전이 다른 경우.
    """
    path = directory / MODEL_FILE
    if not path.exists():
        raise ModelStoreError("학습된 모델이 없습니다. `python scripts/train_model.py`로 먼저 학습하세요.")
    try:
        bundle = ModelBundle(**joblib.load(path))
    except Exception as exc:
        raise ModelStoreError(f"모델 파일을 읽지 못했습니다: {exc}") from exc
    if tuple(bundle.features) != FEATURES:
        raise ModelStoreError("모델이 현재 코드와 다른 특징으로 학습됐습니다. 다시 학습하세요.")
    if bundle.sklearn_version.split(".")[:2] != sklearn.__version__.split(".")[:2]:
        raise ModelStoreError(
            f"scikit-learn 버전이 다릅니다 (모델 {bundle.sklearn_version}, 설치 {sklearn.__version__}). "
            "requirements.txt 버전으로 맞추거나 다시 학습하세요."
        )
    return bundle


def load_metrics(directory: Path = MODEL_DIR) -> dict[str, Any] | None:
    """성적표를 읽는다 (아직 학습 전이거나 읽을 수 없으면 None)."""
    try:
        return json.loads((directory / METRICS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
