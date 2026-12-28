"""
"🔮 AI 신호" 탭 — 분류 모델의 오늘 신호와 검증 성적표.

데이터 출처 (분류 모델 쪽이 기록하고 이 화면은 읽기만 한다):
    - 오늘의 신호: Supabase system_heartbeats의 component="ml_signals".
      기록이 없거나 오래됐으면 저장된 모델로 화면에서 직접 계산한다 (비용 없음)
    - 성적표: 저장소의 models/metrics.json

원칙:
    성적은 학습에 쓰지 않은 기간(holdout) 값만 보여주고, 기준보다 나은지 확인되지 않은 모델은
    그 사실을 신호보다 먼저 보이게 한다. 파일·기록이 없거나 일부 키가 빠져도 화면은 죽지 않는다.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from src.engine.base_analyzer import AnalyzerError
from src.portfolio.constants import CATEGORIES
from src.portfolio.repository_factory import get_repository
from src.portfolio.supabase_repository import SupabasePortfolioRepository
from src.ui.monitoring_tab import format_kst
from src.ui.theme import BRAND, SIGNAL_STYLE

logger = logging.getLogger(__name__)

SIGNALS_COMPONENT = "ml_signals"
METRICS_PATH = Path(__file__).resolve().parents[2] / "models" / "metrics.json"
#: 신호가 이보다 오래되면 경고한다 (매일 실행 + GitHub 지연 여유).
STALE_HOURS = 36
_PROBABILITY_KEYS = {"BUY": "p_buy", "HOLD": "p_hold", "SELL": "p_sell"}
_CONFUSION_ORDER = ("SELL", "HOLD", "BUY")


def _number(value: Any) -> float | None:
    """유한한 숫자면 float, 아니면 None."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def build_signal_frame(signals: Sequence[Mapping[str, Any]]) -> pd.DataFrame:
    """모델 신호 목록을 화면용 표로 만든다.

    Parameters:
        signals: ml_signals 기록의 signals 목록.

    Returns:
        columns=[시장, 종목, 신호, 신뢰도, BUY, HOLD, SELL, 가격, 기준일].
        신뢰도와 확률은 %. 매수 → 매도 → 관망, 같은 신호 안에서는 신뢰도가 높은 순.
        알 수 없는 신호 값을 가진 행은 뺀다.
    """
    rows = []
    for s in signals:
        signal = str(s.get("signal") or "").upper()
        if signal not in SIGNAL_STYLE:
            logger.warning(f"알 수 없는 모델 신호를 건너뜀: {s.get('symbol')} {signal!r}")
            continue
        confidence = _number(s.get("confidence"))
        rows.append({
            "시장": s.get("category"),
            "종목": f"{s.get('name') or s.get('symbol')} ({s.get('symbol')})",
            "신호": SIGNAL_STYLE[signal][0],
            "신뢰도": None if confidence is None else confidence * 100,
            **{k: (_number(s.get(column)) or 0.0) * 100 for k, column in _PROBABILITY_KEYS.items()},
            "가격": _number(s.get("price")),
            "기준일": s.get("as_of"),
        })
    columns = ["시장", "종목", "신호", "신뢰도", *_PROBABILITY_KEYS, "가격", "기준일"]
    frame = pd.DataFrame(rows, columns=columns)
    order = {SIGNAL_STYLE[k][0]: i for i, k in enumerate(("BUY", "SELL", "HOLD"))}
    return (
        frame.assign(_order=frame["신호"].map(order))
        .sort_values(["_order", "신뢰도"], ascending=[True, False])
        .drop(columns="_order").reset_index(drop=True)
    )


def build_probability_figure(frame: pd.DataFrame) -> go.Figure:
    """종목별 매수/관망/매도 확률 누적 막대를 만든다."""
    fig = go.Figure()
    for key in ("BUY", "HOLD", "SELL"):
        label, color = SIGNAL_STYLE[key]
        fig.add_trace(go.Bar(
            y=frame["종목"], x=frame[key], name=label, orientation="h", width=0.6,
            marker={"color": color, "line": {"width": 2, "color": "#ffffff"}},
            text=[f"{v:.0f}%" if v >= 9 else "" for v in frame[key]], textposition="inside",
            insidetextanchor="middle", textangle=0,
            textfont={"color": "#1f2937" if key == "HOLD" else "#ffffff"},
            hovertemplate="%{y} " + label + " %{x:.1f}%<extra></extra>",
        ))
    fig.update_layout(
        barmode="stack", height=36 * len(frame) + 80, margin={"l": 10, "r": 10, "t": 30, "b": 10},
        legend={"orientation": "h", "y": 1.0, "yanchor": "bottom", "traceorder": "normal"},
        xaxis={"visible": False, "range": [0, 100]}, yaxis={"autorange": "reversed"},
    )
    return fig


def load_metrics(path: Path = METRICS_PATH) -> dict[str, Any]:
    """모델 성적표 파일을 읽는다.

    Parameters:
        path: metrics.json 경로.

    Returns:
        내용. 파일이 없거나 깨졌으면 빈 dict.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning(f"모델 성적표를 읽지 못함: {exc}")
        return {}
    return data if isinstance(data, dict) else {}


def is_stale(recorded_at: str | None, now: datetime | None = None) -> bool:
    """신호 기록이 STALE_HOURS보다 오래됐는지 확인한다 (시각을 알 수 없으면 True)."""
    try:
        recorded = datetime.fromisoformat(str(recorded_at))
    except ValueError:
        return True
    if recorded.tzinfo is None:
        recorded = recorded.replace(tzinfo=UTC)
    return ((now or datetime.now(UTC)) - recorded).total_seconds() > STALE_HOURS * 3600


def build_confusion_figure(matrix: Sequence[Sequence[float]]) -> go.Figure:
    """혼동 행렬(행=실제, 열=예측)을 행 비율로 칠한 표를 만든다."""
    labels = [SIGNAL_STYLE[k][0] for k in _CONFUSION_ORDER]
    shares = [[v / (sum(row) or 1) for v in row] for row in matrix]
    fig = go.Figure(go.Heatmap(
        z=shares, x=[f"예측 {name}" for name in labels], y=[f"실제 {name}" for name in labels],
        colorscale=[[0, "#eef6fd"], [1, BRAND]], zmin=0, zmax=1, showscale=False, xgap=2, ygap=2,
        text=[[f"{int(v):,}건<br>{s:.0%}" for v, s in zip(row, share, strict=True)]
              for row, share in zip(matrix, shares, strict=True)],
        texttemplate="%{text}", textfont={"color": "#111827"},
        hovertemplate="%{y} → %{x}<br>%{text}<extra></extra>",
    ))
    fig.update_layout(height=280, margin={"l": 10, "r": 10, "t": 10, "b": 10},
                      yaxis={"autorange": "reversed"}, xaxis={"side": "top"})
    return fig


@st.cache_data(ttl=300, show_spinner=False)
def _load_signals() -> dict[str, Any] | None:
    """모델 신호 기록을 읽는다 (5분 캐시, 없으면 None)."""
    repo = get_repository()
    if not isinstance(repo, SupabasePortfolioRepository):
        return None
    return repo.client.get_heartbeat(SIGNALS_COMPONENT)


@st.cache_data(ttl=1800, show_spinner=False)
def _compute_signals() -> dict[str, Any]:
    """저장된 모델로 후보 종목 전체의 신호를 계산한다 (30분 캐시, 실패는 캐시하지 않음).

    Raises:
        AnalyzerError: 학습된 모델이 없거나 계산에 성공한 종목이 하나도 없는 경우.
    """
    # 지연 임포트: 저장된 기록이 있을 때는 모델 라이브러리를 불러오지 않는다.
    from src.ml.snapshot import compute_live_snapshot
    from src.trading.auto_trader import CANDIDATE_POOLS

    details = compute_live_snapshot([item for pool in CANDIDATE_POOLS.values() for item in pool])
    if not details["signals"]:
        raise AnalyzerError("시세를 가져온 종목이 없습니다.")
    return {"timestamp": datetime.now(UTC).isoformat(), "details": details}


def current_signals() -> Mapping[str, Any] | None:
    """보여줄 신호를 고른다.

    Returns:
        최신 저장 기록, 없거나 오래됐으면 직접 계산한 결과. 계산도 못 하면 저장 기록(없으면 None).
    """
    record = _load_signals()
    if record and (record.get("details") or {}).get("signals") and not is_stale(record.get("timestamp")):
        return record
    try:
        with st.spinner("최신 시세로 신호를 계산하는 중... (1분쯤 걸릴 수 있어요)"):
            return _compute_signals()
    except Exception as exc:
        logger.warning(f"모델 신호를 계산하지 못함: {exc}")
        return record


def _render_signals(record: Mapping[str, Any] | None) -> None:
    """오늘의 신호 영역."""
    details = (record or {}).get("details") or {}
    frame = build_signal_frame(details.get("signals") or [])
    if record is None or frame.empty:
        st.info("아직 보여줄 모델 신호가 없습니다. 모델 학습이 끝나면 여기에 나옵니다.")
        return
    horizon = details.get("horizon_days")
    st.caption(" · ".join(filter(None, [
        f"{format_kst(record.get('timestamp'))} 계산",
        f"앞으로 {horizon}거래일 예측" if horizon else None,
        f"모델 {details['model_version']}" if details.get("model_version") else None,
    ])))
    if is_stale(record.get("timestamp")):
        st.warning(f"신호가 {STALE_HOURS}시간 넘게 갱신되지 않았습니다. 모니터링 탭에서 자동매매 상태를 확인하세요.")

    counts = frame["신호"].value_counts()
    for column, key in zip(st.columns(3), ("BUY", "HOLD", "SELL"), strict=True):
        label = SIGNAL_STYLE[key][0]
        column.metric(label, f"{int(counts.get(label, 0))}종목")

    present = [c for c in CATEGORIES if c in set(frame["시장"])]
    chosen = st.multiselect("시장", present, placeholder="전체", key="signal_markets")
    shown = frame[frame["시장"].isin(chosen)] if chosen else frame
    st.plotly_chart(build_probability_figure(shown), key="signal_probabilities")
    with st.expander("표로 보기"):
        table = shown.rename(columns={k: f"{SIGNAL_STYLE[k][0]} 확률" for k in _PROBABILITY_KEYS})
        st.dataframe(table.round(2), hide_index=True)


def _render_market_metrics(market: Mapping[str, Any]) -> None:
    """시장 하나의 성적표."""
    holdout = market.get("holdout") or {}
    if market.get("edge_verified"):
        st.success("학습에 쓰지 않은 기간에서 단순 기준보다 나은 결과를 냈습니다. 앞으로의 수익을 보장하지는 않습니다.")
    else:
        st.warning("이 시장에서는 단순 기준보다 낫다고 확인되지 않았습니다. 신호는 참고용으로만 보세요.")

    accuracy, baseline = _number(holdout.get("accuracy")), _number(holdout.get("baseline_accuracy"))
    balanced = _number(holdout.get("balanced_accuracy"))
    buy = holdout.get("buy") or {}
    hit, buy_return = _number(buy.get("hit_rate")), _number(buy.get("mean_return_net"))  # 거래 비용을 뺀 값
    average = _number(holdout.get("all_mean_return"))
    cards: list[tuple[str, str, str]] = []
    if accuracy is not None:
        cards.append(("정확도", f"{accuracy:.1%}",
                      "" if baseline is None else f"가장 흔한 답만 찍으면 {baseline:.1%}"))
    if balanced is not None:
        cards.append(("균형 정확도", f"{balanced:.1%}", "무작위로 찍으면 33.3%"))
    if hit is not None:
        cards.append(("매수 신호 적중률", f"{hit:.1%}", f"매수 신호 {int(buy.get('n') or 0):,}건"))
    if buy_return is not None:
        cards.append(("매수 신호 뒤 수익 (비용 제외)", f"{buy_return:+.2%}",
                      "" if average is None else f"아무 때나 샀다면 {average:+.2%}"))
    if cards:
        for column, (label, value, note) in zip(st.columns(len(cards)), cards, strict=True):
            column.metric(label, value)
            column.caption(note)
    if holdout.get("start"):
        st.caption(f"검증 기간 {holdout['start']} ~ {holdout.get('end', '')} · {int(holdout.get('n') or 0):,}건")

    left, right = st.columns(2)
    matrix = holdout.get("confusion")
    if matrix:
        with left:
            st.markdown("**실제와 예측 비교**")
            st.plotly_chart(build_confusion_figure(matrix), key="model_confusion")
    features = (market.get("top_features") or [])[:8]
    if features:
        with right:
            st.markdown("**모델이 많이 본 지표**")
            fig = go.Figure(go.Bar(
                x=[f["importance"] for f in features], y=[f["name"] for f in features],
                orientation="h", width=0.5, marker={"color": BRAND},
                hovertemplate="%{y} %{x:.4f}<extra></extra>",
            ))
            fig.update_layout(height=280, margin={"l": 10, "r": 10, "t": 10, "b": 10},
                              yaxis={"autorange": "reversed"}, xaxis={"showgrid": False})
            st.plotly_chart(fig, key="model_features")


def render_signals_tab() -> None:
    """AI 신호 탭 전체를 그린다."""
    st.markdown("#### 🔮 오늘의 모델 신호")
    _render_signals(current_signals())
    st.divider()
    st.markdown("#### 📋 모델 성적표")
    metrics = load_metrics()
    markets = metrics.get("markets") or {}
    if not markets:
        st.info("아직 학습된 모델이 없습니다. 학습이 끝나면 검증 성적이 여기에 나옵니다.")
        return
    options = [c for c in CATEGORIES if c in markets] or list(markets)
    chosen = st.radio("성적표 시장", options, horizontal=True, label_visibility="collapsed", key="metrics_market")
    if metrics.get("trained_at"):
        st.caption(f"마지막 학습 {str(metrics['trained_at'])[:10]}")
    _render_market_metrics(markets[chosen])
