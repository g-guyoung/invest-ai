"""
분류 모델의 입력(특징)과 정답(라벨) 계산.

목적:
    학습과 매일의 예측이 **같은 함수**로 특징을 만들게 해서 둘이 어긋나는 일
    (train/serve skew)을 막는다.

설계 노트
---------
- 특징은 모두 비율·정규화 값이다. 가격 수준이 다른 종목(삼성전자/BTC)을 함께 학습하기 위함.
- 자동매매는 지표가 붙은 최근 50봉만 분석기에 넘긴다. 그래서 여기서 직접 계산하는
  특징은 과거 40봉까지만 본다 (60일선은 indicators가 미리 계산한 컬럼을 쓴다).
- 라벨은 변동성 대비 수익률로 정한다. 고정 % 기준이면 변동성이 큰 종목은 거의 다
  BUY/SELL, 작은 종목은 거의 다 HOLD가 되어 모델이 종목 구분만 배우게 된다.
"""

from __future__ import annotations

from datetime import UTC, datetime

import numpy as np
import pandas as pd

from src.execution.market_hours import KR_CATEGORY, US_CATEGORY, drop_incomplete_stock_candle

CRYPTO_CATEGORY = "₿ 암호화폐"

#: 라벨 순서 = 확률 배열의 열 순서. 바꾸면 저장된 모델과 맞지 않게 된다.
CLASSES: tuple[str, str, str] = ("SELL", "HOLD", "BUY")

HORIZON_DAYS = 5          # 며칠 뒤를 맞히는지 (거래일 기준 봉 수)
LABEL_VOL_MULTIPLE = 0.5  # 기간 변동성의 몇 배 이상 움직여야 BUY/SELL로 볼지

FEATURES: tuple[str, ...] = (
    "ret_1", "ret_3", "ret_5", "ret_10", "ret_20",
    "vol_5", "vol_20", "vol_ratio",
    "rsi", "stoch", "macd_hist", "bb_pos", "bb_width", "atr_pct",
    "gap_ma5", "gap_ma20", "gap_ma60", "trend",
    "volume_log", "volume_trend", "obv_flow",
    "dist_high_40", "dist_low_40", "body", "close_pos",
)

_REQUIRED = (
    "open", "high", "low", "close", "volume", "rsi", "stoch", "macd", "macd_signal",
    "bb_upper", "bb_lower", "bb_width", "atr", "ma5", "ma20", "ma60", "trend", "volume_ratio",
)


def category_of(symbol: str) -> str:
    """Yahoo 심볼로 시장 카테고리를 판별한다.

    Examples:
        >>> category_of("005930.KS") == KR_CATEGORY, category_of("BTC-USD") == CRYPTO_CATEGORY
        (True, True)
    """
    text = symbol.strip().upper()
    if text.endswith((".KS", ".KQ")):
        return KR_CATEGORY
    if text.endswith("-USD"):
        return CRYPTO_CATEGORY
    return US_CATEGORY


def drop_incomplete_candle(df: pd.DataFrame, category: str, now: datetime | None = None) -> pd.DataFrame:
    """아직 끝나지 않은 오늘 봉을 제거한다 (거래량·종가가 확정되지 않아 특징이 왜곡됨).

    Parameters:
        df: open_time 컬럼이 있는 일봉.
        category: 시장 카테고리. 암호화폐는 UTC 자정에 봉이 끝난다.
        now: 기준 시각 (테스트용).

    Returns:
        완성된 봉만 남긴 DataFrame.
    """
    if category != CRYPTO_CATEGORY:
        return drop_incomplete_stock_candle(df, category, now)
    today = pd.Timestamp((now or datetime.now(UTC)).astimezone(UTC).date())
    times = pd.to_datetime(df["open_time"])
    if times.dt.tz is not None:
        times = times.dt.tz_convert("UTC").dt.tz_localize(None)
    return df[times < today].reset_index(drop=True)


def build_features(df: pd.DataFrame) -> pd.DataFrame:
    """지표가 붙은 일봉에서 모델 입력을 만든다.

    Parameters:
        df: add_indicators()를 거친 DataFrame (시간 오름차순, 한 종목).

    Returns:
        FEATURES 열을 가진 DataFrame (df와 같은 인덱스). 계산할 과거가 부족한 행은 NaN.

    Raises:
        ValueError: 필요한 컬럼이 없는 경우.
    """
    missing = [c for c in _REQUIRED if c not in df.columns]
    if missing:
        raise ValueError(f"특징 계산에 필요한 컬럼이 없습니다: {missing}")

    close, high, low, volume = df["close"], df["high"], df["low"], df["volume"]
    ret = close.pct_change()
    out = pd.DataFrame(index=df.index)
    for n in (1, 3, 5, 10, 20):
        out[f"ret_{n}"] = close / close.shift(n) - 1
    out["vol_5"] = ret.rolling(5).std()
    out["vol_20"] = ret.rolling(20).std()
    out["vol_ratio"] = out["vol_5"] / out["vol_20"]
    out["rsi"] = df["rsi"] / 100
    out["stoch"] = df["stoch"] / 100
    out["macd_hist"] = (df["macd"] - df["macd_signal"]) / close
    out["bb_pos"] = (close - df["bb_lower"]) / (df["bb_upper"] - df["bb_lower"])
    out["bb_width"] = df["bb_width"]
    out["atr_pct"] = df["atr"] / close
    for n in (5, 20, 60):
        out[f"gap_ma{n}"] = close / df[f"ma{n}"] - 1
    out["trend"] = df["trend"]
    out["volume_log"] = np.log1p(df["volume_ratio"].clip(lower=0))
    out["volume_trend"] = volume.rolling(5).mean() / volume.rolling(20).mean() - 1
    # OBV는 시작점에 따라 값이 달라지므로 "최근 10일 순매수 거래량 비중"으로 바꿔 쓴다.
    out["obv_flow"] = (np.sign(ret) * volume).rolling(10).sum() / volume.rolling(10).sum()
    out["dist_high_40"] = close / high.rolling(40).max() - 1
    out["dist_low_40"] = close / low.rolling(40).min() - 1
    span = (high - low).where(high > low)
    out["body"] = ((close - df["open"]) / span).fillna(0.0)
    out["close_pos"] = ((close - low) / span).fillna(0.5)
    return out[list(FEATURES)].replace([np.inf, -np.inf], np.nan)


def forward_returns(df: pd.DataFrame, horizon: int = HORIZON_DAYS) -> pd.Series:
    """신호 다음 봉 시가에 사서 horizon봉째 종가에 파는 수익률.

    신호가 나온 봉의 종가로 샀다고 가정하면 실제로는 불가능한 체결이 되므로 다음 시가를 쓴다.

    Returns:
        df와 같은 인덱스의 수익률. 미래가 아직 없는 마지막 horizon봉은 NaN.
    """
    entry = df["open"].shift(-1)
    exit_price = df["close"].shift(-horizon)
    return (exit_price / entry - 1).where((entry > 0) & (exit_price > 0))


def make_labels(
    fwd: pd.Series, daily_vol: pd.Series, horizon: int = HORIZON_DAYS, multiple: float = LABEL_VOL_MULTIPLE
) -> pd.Series:
    """미래 수익률을 0=SELL, 1=HOLD, 2=BUY로 바꾼다 (계산할 수 없으면 NaN).

    Parameters:
        fwd: forward_returns() 결과.
        daily_vol: 그 시점까지의 일 변동성 (vol_20).
        horizon: 예측 기간.
        multiple: 기간 변동성 대비 문턱.

    Examples:
        >>> make_labels(pd.Series([0.1, 0.0, -0.1]), pd.Series([0.02] * 3)).tolist()
        [2.0, 1.0, 0.0]
    """
    threshold = multiple * daily_vol * np.sqrt(horizon)
    labels = pd.Series(1.0, index=fwd.index)
    labels[fwd > threshold] = 2.0
    labels[fwd < -threshold] = 0.0
    return labels.where(fwd.notna() & threshold.notna() & (threshold > 0))
