"""분류 모델 테스트 — 특징·라벨, 누수 방지 분할, 학습·저장, 분석기, 자동매매 연결 (네트워크 없음)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from unittest.mock import patch

import joblib
import numpy as np
import pandas as pd
import pytest

from src.engine.base_analyzer import AnalysisResult, AnalyzerError, BaseAnalyzer, Signal
from src.engine.ensemble_analyzer import EnsembleAnalyzer, create_analyzer
from src.engine.indicators import add_indicators
from src.engine.ml_analyzer import MLAnalyzer
from src.execution.market_hours import KR_CATEGORY, US_CATEGORY
from src.fetcher.base_fetcher import FetcherError
from src.ml import model_store, training
from src.ml.dataset import build_market_dataset, build_samples
from src.ml.features import (
    CRYPTO_CATEGORY,
    build_features,
    category_of,
    drop_incomplete_candle,
    forward_returns,
    make_labels,
)
from src.ml.snapshot import build_snapshot, compute_live_snapshot, snapshot_heartbeat
from src.trading import auto_trader as at

NOW = datetime(2026, 12, 28, 6, 0, tzinfo=UTC)


def _candles(n: int = 700, seed: int = 0, symbol: str = "BTC-USD", end: str = "2026-12-27") -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.03, n)))
    open_ = np.r_[close[0], close[:-1]]
    return pd.DataFrame({
        "open_time": pd.date_range(end=end, periods=n, freq="D"),
        "open": open_,
        "high": np.maximum(open_, close) * (1 + rng.uniform(0, 0.02, n)),
        "low": np.minimum(open_, close) * (1 - rng.uniform(0, 0.02, n)),
        "close": close,
        "volume": rng.uniform(1e3, 1e4, n),
        "symbol": symbol,
    })


@pytest.fixture(scope="module")
def dataset() -> pd.DataFrame:
    frames = {f"C{i}-USD": _candles(seed=i, symbol=f"C{i}-USD") for i in range(3)}
    return build_market_dataset(CRYPTO_CATEGORY, list(frames), frames.__getitem__, NOW)


@pytest.fixture(scope="module")
def trained(dataset: pd.DataFrame) -> training.TrainedMarket:
    return training.train_market(dataset, CRYPTO_CATEGORY)


@pytest.fixture
def model_dir(trained, tmp_path):
    model_store.save_bundle({CRYPTO_CATEGORY: trained}, tmp_path, NOW)
    return tmp_path


# ── 특징·라벨 ───────────────────────────────────────────────

@pytest.mark.parametrize(("symbol", "expected"), [
    ("005930.KS", KR_CATEGORY), ("035720.kq", KR_CATEGORY), ("BTC-USD", CRYPTO_CATEGORY), ("U", US_CATEGORY),
])
def test_category_of(symbol, expected):
    assert category_of(symbol) == expected


def test_features_do_not_see_the_future():
    df = _candles(200)
    full = build_features(add_indicators(df))
    cut = build_features(add_indicators(df.iloc[:150]))
    pd.testing.assert_frame_equal(full.iloc[:150], cut)


def test_features_match_between_training_and_daily_run():
    """학습(긴 과거)과 매일 실행(100봉 조회 → 50봉 전달)의 마지막 행이 같아야 한다."""
    df = _candles(700)
    train_row = build_features(add_indicators(df)).iloc[-1]
    daily = add_indicators(df.tail(100).reset_index(drop=True)).tail(50)
    daily_row = build_features(daily).iloc[-1]
    np.testing.assert_allclose(train_row.to_numpy(), daily_row.to_numpy(), rtol=1e-2, atol=1e-3)


def test_features_are_scale_free():
    df = _candles(200)
    scaled = df.assign(**{c: df[c] * 1000 for c in ("open", "high", "low", "close", "volume")})
    np.testing.assert_allclose(
        build_features(add_indicators(df)).iloc[-1], build_features(add_indicators(scaled)).iloc[-1], rtol=1e-6
    )


def test_features_reject_missing_columns():
    with pytest.raises(ValueError, match="컬럼"):
        build_features(_candles(100))


def test_forward_returns_enter_at_next_open():
    df = pd.DataFrame({"open": [1.0, 10.0, 11.0, 12.0], "close": [9.0, 10.5, 12.0, 15.0]})
    fwd = forward_returns(df, horizon=2)
    assert fwd.iloc[0] == pytest.approx(12.0 / 10.0 - 1)
    assert fwd.iloc[2:].isna().all()


def test_labels_leave_unknown_as_nan():
    labels = make_labels(pd.Series([0.1, np.nan, 0.1]), pd.Series([0.02, 0.02, 0.0]))
    assert labels.iloc[0] == 2
    assert labels.iloc[1:].isna().all()


def test_drop_incomplete_crypto_candle_uses_utc_day():
    df = _candles(10, end="2026-12-28")
    assert drop_incomplete_candle(df, CRYPTO_CATEGORY, NOW)["open_time"].max() == pd.Timestamp("2026-12-27")
    aware = df.assign(open_time=df["open_time"].dt.tz_localize("UTC"))
    assert len(drop_incomplete_candle(aware, CRYPTO_CATEGORY, NOW)) == 9


def test_samples_skip_halted_days():
    df = _candles(300)
    df.loc[200:204, "volume"] = 0
    dates = build_samples(df, "BTC-USD", CRYPTO_CATEGORY, NOW)["date"]
    assert not dates.isin(df.loc[200:204, "open_time"]).any()


# ── 데이터 수집 실패 ────────────────────────────────────────

def test_dataset_tolerates_one_failure_but_not_half():
    def loader(bad: set[str]):
        def load(symbol: str) -> pd.DataFrame:
            if symbol in bad:
                raise FetcherError("down")
            return _candles(300, symbol=symbol)
        return load

    symbols = ["A-USD", "B-USD", "C-USD", "D-USD"]
    ok = build_market_dataset(CRYPTO_CATEGORY, symbols, loader({"A-USD"}), NOW)
    assert ok["symbol"].nunique() == 3
    with pytest.raises(FetcherError, match="부족"):
        build_market_dataset(CRYPTO_CATEGORY, symbols, loader({"A-USD", "B-USD"}), NOW)


# ── 검증 분할·성적 ──────────────────────────────────────────

def test_splits_are_purged(dataset):
    dates = np.sort(dataset["date"].unique())
    train, holdout = training.split_holdout(dataset)
    pairs = [(train, holdout), *training.walk_forward_folds(train)]
    for a, b in pairs:
        gap = np.searchsorted(dates, b["date"].min()) - np.searchsorted(dates, a["date"].max())
        assert gap > training.HORIZON_DAYS


def test_temperature_softens_overconfident_model():
    y = np.array([0, 1, 2] * 100)
    wrong = np.tile([0.98, 0.01, 0.01], (300, 1))
    t = training.fit_temperature(wrong, y)
    assert t > 5
    assert training.apply_temperature(wrong, t).max() < 0.7


def test_random_walk_has_no_verified_edge(trained):
    """무작위 가격에서 우위가 있다고 나오면 검증에 누수가 있다는 뜻이다."""
    assert trained.metrics["edge_verified"] is False
    assert trained.metrics["holdout"]["n"] > 0
    json.dumps(trained.metrics)  # 저장 가능한 타입만


def test_real_pattern_is_verified():
    rng = np.random.default_rng(1)
    dates = np.repeat(pd.date_range("2024-01-01", periods=400), 5)
    y = rng.integers(0, 3, len(dates))
    holdout = pd.DataFrame({"date": dates, "label": y, "fwd": (y - 1) * 0.05})
    proba = np.full((len(y), 3), 0.1)
    proba[np.arange(len(y)), y] = 0.8
    metrics, verified = training.evaluate(proba, holdout, np.full(3, 1 / 3), cost=0.002)
    assert verified is True
    assert metrics["accuracy"] == 1.0
    assert metrics["buy"]["mean_return_net"] == pytest.approx(0.048)


def test_no_buy_signals_is_not_an_edge():
    holdout = pd.DataFrame({"date": pd.date_range("2024-01-01", periods=90), "label": [0, 1, 2] * 30, "fwd": 0.01})
    metrics, verified = training.evaluate(np.tile([0.2, 0.6, 0.2], (90, 1)), holdout, np.full(3, 1 / 3), 0.002)
    assert verified is False
    assert metrics["buy"] == {"n": 0, "hit_rate": None, "mean_return": None, "mean_return_net": None}


def test_training_rejects_small_data(dataset):
    with pytest.raises(ValueError, match="부족"):
        training.train_market(dataset.head(100), CRYPTO_CATEGORY)


# ── 저장·불러오기 ───────────────────────────────────────────

def test_store_roundtrip(model_dir):
    bundle = model_store.load_bundle(model_dir)
    assert bundle.version == "2026-12-28"
    metrics = model_store.load_metrics(model_dir)
    assert metrics is not None
    assert metrics["markets"][CRYPTO_CATEGORY]["holdout"]["n"] > 0


def test_missing_or_incompatible_model(model_dir, tmp_path_factory):
    empty = tmp_path_factory.mktemp("empty")
    assert model_store.load_metrics(empty) is None
    with pytest.raises(AnalyzerError, match="학습된 모델이 없습니다"):
        MLAnalyzer(empty)

    path = model_dir / model_store.MODEL_FILE
    payload = joblib.load(path)
    for change, message in [({"sklearn_version": "0.1.0"}, "scikit-learn"), ({"features": ("x",)}, "다른 특징")]:
        joblib.dump({**payload, **change}, path)
        with pytest.raises(model_store.ModelStoreError, match=message):
            model_store.load_bundle(model_dir)
    path.write_bytes(b"broken")
    with pytest.raises(model_store.ModelStoreError, match="읽지 못"):
        model_store.load_bundle(model_dir)


def test_committed_model_loads():
    """저장소에 커밋된 모델이 현재 코드·라이브러리로 읽혀야 한다."""
    if not (model_store.MODEL_DIR / model_store.MODEL_FILE).exists():
        pytest.skip("아직 학습된 모델이 없음")
    assert set(model_store.load_bundle().estimators) == {KR_CATEGORY, US_CATEGORY, CRYPTO_CATEGORY}


# ── 분석기 ──────────────────────────────────────────────────

def test_analyzer_returns_valid_result(model_dir):
    analyzer = MLAnalyzer(model_dir)
    result = analyzer.analyze(_candles(120), "BTC", now=NOW)
    p = analyzer.predictions["BTC"]
    assert p.p_buy + p.p_hold + p.p_sell == pytest.approx(1.0, abs=1e-3)
    assert result.confidence == pytest.approx(max(p.p_buy, p.p_hold, p.p_sell))
    assert result.signal.value == p.signal
    assert p.as_of == "2026-12-27"
    assert "우위는 확인되지 않음" in result.reason


def test_analyzer_accepts_autotrader_input(model_dir):
    df = add_indicators(_candles(100)).tail(50)
    assert MLAnalyzer(model_dir).analyze(df, "BTC-USD", now=NOW).confidence >= 1 / 3


@pytest.mark.parametrize(("df", "message"), [
    (_candles(120).head(0), "빈 DataFrame"),
    (_candles(30), "부족"),
    (_candles(120, symbol="AAPL"), "학습된 모델이 없습니다"),
    (_candles(120).drop(columns="volume"), "특징을 계산하지"),
])
def test_analyzer_errors(model_dir, df, message):
    with pytest.raises(AnalyzerError, match=message):
        MLAnalyzer(model_dir).analyze(df, "BTC", now=NOW)


# ── 자동매매 연결 ───────────────────────────────────────────

class _AlwaysBuy(BaseAnalyzer):
    min_confidence = 0.33

    def analyze(self, df, symbol, market_context=None):
        return AnalysisResult(signal=Signal.BUY, confidence=0.4, reason="x", risk_score=0.1)


def _run_buys(times: int, analyzer: BaseAnalyzer) -> tuple[dict, list[at.TradeDecision]]:
    item = at.WatchlistItem(CRYPTO_CATEGORY, "BTC-USD", "BTC", "Bitcoin")
    trader = at.AutoTrader(analyzer, watchlist=[item], today=date(2026, 12, 28), price_lookup=lambda c, s: 100.0)
    state: dict = {}
    with patch.object(at.FetcherRegistry, "get_ohlcv", return_value=_candles(100)):
        return state, [trader.run_once(state, item) for _ in range(times)]


def test_autotrader_uses_analyzer_scale_and_caps_symbol():
    state, decisions = _run_buys(8, _AlwaysBuy())
    assert decisions[0].executed  # 시장 기본값 0.6이면 신뢰도 0.4는 관망이었을 것
    assert "종목당 한도" in decisions[-1].message
    book = state["portfolio"][CRYPTO_CATEGORY]
    price = float(_candles(100)["close"].iloc[-1])
    assert book["holdings"]["BTC"]["qty"] * price <= at.sp.INITIAL_BALANCE * 0.2 * 1.01


def test_other_analyzers_keep_market_minimum():
    class _LowConfidence(_AlwaysBuy):
        min_confidence = None

    _, decisions = _run_buys(1, _LowConfidence())
    assert "신뢰도 부족" in decisions[0].message


def test_snapshot_published_only_for_ml(model_dir):
    class _Sink:
        saved: tuple | None = None

        def upsert_heartbeat(self, component, status, details, recorded_at):
            self.saved = (component, status, details)
            return True

    item = at.WatchlistItem(CRYPTO_CATEGORY, "BTC-USD", "BTC", "Bitcoin")
    other = at.WatchlistItem(CRYPTO_CATEGORY, "ETH-USD", "ETH", "Ethereum")
    analyzer, sink = MLAnalyzer(model_dir), _Sink()
    assert at.publish_ml_signals(_AlwaysBuy(), [item], sink) is False
    assert at.publish_ml_signals(analyzer, [item], sink) is False  # 아직 분석 전
    analyzer.analyze(_candles(120), "BTC-USD", now=NOW)
    assert at.publish_ml_signals(EnsembleAnalyzer([_AlwaysBuy(), analyzer]), [item, other], sink) is True
    assert sink.saved is not None
    component, status, details = sink.saved
    assert (component, status) == ("ml_signals", "ok")
    assert [s["symbol"] for s in details["signals"]] == ["BTC"]
    json.dumps(snapshot_heartbeat(build_snapshot(analyzer, [item])).details)


def test_live_snapshot_skips_failed_symbols(model_dir):
    items = [
        at.WatchlistItem(CRYPTO_CATEGORY, "BTC-USD", "BTC", "Bitcoin"),
        at.WatchlistItem(CRYPTO_CATEGORY, "ETH-USD", "ETH", "Ethereum"),
    ]

    def fetch(symbol: str, **_: object) -> pd.DataFrame:
        if symbol == "ETH-USD":
            raise FetcherError("down")
        return _candles(100)

    with patch.object(at.FetcherRegistry, "get_ohlcv", side_effect=fetch):
        snapshot = compute_live_snapshot(items, MLAnalyzer(model_dir))
    assert [s["symbol"] for s in snapshot["signals"]] == ["BTC"]


def test_factory_and_placeholder(model_dir, tmp_path_factory, monkeypatch):
    monkeypatch.setenv("AI_PROVIDERS", "ml")
    with patch("src.engine.ml_analyzer.MLAnalyzer", lambda: MLAnalyzer(model_dir)):
        assert isinstance(create_analyzer(), MLAnalyzer)
    empty = tmp_path_factory.mktemp("none")
    with patch("src.engine.ml_analyzer.MLAnalyzer", lambda: MLAnalyzer(empty)):
        analyzer = at._create_analyzer_or_placeholder()
    assert analyzer.cost_free is False
    with pytest.raises(AnalyzerError, match="학습된 모델이 없습니다"):
        analyzer.analyze(pd.DataFrame(), "BTC-USD")


# ── 학습 스크립트 ───────────────────────────────────────────

def test_train_script_saves_only_when_all_markets_succeed(trained, capsys):
    from scripts import train_model

    with (
        patch.object(train_model, "build_market_dataset", return_value=None),
        patch.object(train_model, "train_market", return_value=trained),
        patch.object(train_model, "save_bundle", return_value="v") as save,
    ):
        assert train_model.main(["--dry-run"]) == 0
        save.assert_not_called()
        assert "BUY 신호" in capsys.readouterr().out
        assert train_model.main([]) == 0
        save.assert_called_once()

    with (
        patch.object(train_model, "build_market_dataset", side_effect=FetcherError("down")),
        patch.object(train_model, "save_bundle") as save,
    ):
        assert train_model.main([]) == 1
        save.assert_not_called()
