"""
포트폴리오 탭의 자산 곡선과 거래 기록 화면.

데이터 가공(순수 함수)과 그리기(render_*)를 분리해 가공 로직은 Streamlit 없이 테스트한다.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from src.portfolio.constants import CATEGORIES
from src.portfolio.equity import compute_equity_stats
from src.portfolio.repository_factory import get_repository
from src.portfolio.supabase_repository import SupabasePortfolioRepository

logger = logging.getLogger(__name__)

#: 시장마다 고정된 색 (필터로 시장 수가 바뀌어도 색이 바뀌지 않게). 색각 이상 대비 검증된 조합.
CATEGORY_COLORS = dict(zip(CATEGORIES, ("#257de0", "#f47230", "#00b894"), strict=True))

TRADE_COLUMNS = ["시각", "시장", "종목", "구분", "수량", "가격", "금액", "주체", "사유"]
_FORCED_MARK = "강제매수"


def holding_key(holdings: Mapping[str, Any], symbol: str) -> str:
    """화면의 심볼을 지갑에 저장된 심볼로 바꾼다.

    Parameters:
        holdings: 해당 시장의 보유 종목 dict.
        symbol: 화면 심볼 (예: "005930.KS").

    Returns:
        이미 그 표기로 보유 중이면 그대로, 아니면 자동매매와 같은 표기("005930").

    Examples:
        >>> holding_key({}, "005930.KS")
        '005930'
        >>> holding_key({"005930.KS": {}}, "005930.KS")
        '005930.KS'
    """
    return symbol if symbol in holdings else symbol.removesuffix(".KS")


def trade_actor(row: Mapping[str, Any]) -> str:
    """거래 주체를 사람이 읽는 말로 바꾼다 (수동 / AI / 강제매수 / 손절 / 익절)."""
    if str(row.get("source", "")).upper() != "AUTO_AI":
        return "수동"
    reason = str(row.get("ai_reason") or "")
    if _FORCED_MARK in reason:
        return "강제매수"
    for kind in ("손절", "익절"):
        if reason.startswith(f"[{kind}]"):
            return kind
    return "AI"


def build_trade_frame(trades: Sequence[Mapping[str, Any]]) -> pd.DataFrame:
    """wallet_trades 행을 화면용 표로 만든다.

    Parameters:
        trades: 거래 목록.

    Returns:
        TRADE_COLUMNS 컬럼을 가진 DataFrame (거래가 없으면 빈 표).
    """
    rows = [
        {
            "시각": str(t.get("executed_at") or "")[:16].replace("T", " "),
            "시장": t.get("category"),
            "종목": f"{t.get('symbol')} ({t.get('name') or t.get('symbol')})",
            "구분": "매수" if t.get("trade_type") == "BUY" else "매도",
            "수량": float(t.get("qty") or 0),
            "가격": float(t.get("price") or 0),
            "금액": float(t.get("amount") or 0),
            "주체": trade_actor(t),
            "사유": t.get("ai_reason") or "",
        }
        for t in trades
    ]
    return pd.DataFrame(rows, columns=TRADE_COLUMNS)


def build_return_series(snapshots: Sequence[Mapping[str, Any]]) -> pd.DataFrame:
    """자산 기록을 시장별 누적 수익률(%) 표로 바꾼다.

    통화가 달라 금액을 한 축에 그릴 수 없으므로 첫 기록 대비 수익률로 맞춘다.

    Parameters:
        snapshots: equity_snapshots 행 목록.

    Returns:
        index=날짜, columns=시장, 값=첫 기록 대비 %.
    """
    if not snapshots:
        return pd.DataFrame()
    df = pd.DataFrame(snapshots)
    df["total"] = df["cash"].astype(float) + df["holdings_value"].astype(float)
    df["snapshot_date"] = pd.to_datetime(df["snapshot_date"])
    wide = df.pivot_table(index="snapshot_date", columns="category", values="total", aggfunc="last").sort_index()
    return (wide / wide.bfill().iloc[0] - 1) * 100


def build_equity_figure(returns: pd.DataFrame) -> go.Figure:
    """누적 수익률 선 그래프를 만든다 (시장별 선 1개, 끝에 값 표시)."""
    fig = go.Figure()
    for category in [c for c in CATEGORIES if c in returns.columns]:
        series = returns[category].dropna()
        fig.add_trace(go.Scatter(
            x=series.index, y=series, name=category, mode="lines+markers" if len(series) <= 14 else "lines",
            line={"width": 2, "color": CATEGORY_COLORS[category]}, marker={"size": 8},
            hovertemplate="%{y:+.2f}%",
        ))
    fig.add_hline(y=0, line_width=1, line_color="#9c9c9c")
    fig.update_layout(
        height=320, hovermode="x unified", margin={"l": 10, "r": 10, "t": 30, "b": 10},
        legend={"orientation": "h", "y": 1.12}, xaxis={"tickformat": "%m/%d", "showgrid": False},
        yaxis={"ticksuffix": "%", "gridcolor": "rgba(128,128,128,0.2)"},
    )
    return fig


@st.cache_data(ttl=300, show_spinner=False)
def _load_snapshots(since: str) -> list[dict[str, Any]]:
    """자산 기록을 읽는다 (5분 캐시, Supabase가 아니면 빈 목록)."""
    repo = get_repository()
    if not isinstance(repo, SupabasePortfolioRepository):
        return []
    return repo.client.get_equity_snapshots(repo.user_id, since)


@st.cache_data(ttl=60, show_spinner=False)
def _load_trades(since: str) -> list[dict[str, Any]]:
    """거래 기록을 읽는다 (1분 캐시, Supabase가 아니면 빈 목록)."""
    repo = get_repository()
    if not isinstance(repo, SupabasePortfolioRepository):
        return []
    return repo.client.get_recent_trades(repo.user_id, since, limit=1000)


def render_equity_section(key: str) -> None:
    """자산 곡선과 시장별 수익률·최대 낙폭을 그린다.

    Parameters:
        key: 같은 그래프를 여러 탭에 그릴 때 구분할 이름.
    """
    st.markdown("#### 📈 자산 곡선")
    snapshots = _load_snapshots((date.today() - timedelta(days=365)).isoformat())
    returns = build_return_series(snapshots)
    if returns.empty:
        st.caption("아직 기록이 없습니다. 자동매매가 하루 한 번 자산을 기록하면 여기에 그려집니다.")
        return
    st.caption("첫 기록한 날을 0%로 놓은 수익률입니다.")
    for column, category in zip(st.columns(len(CATEGORIES)), CATEGORIES, strict=True):
        totals = [
            float(s["cash"]) + float(s["holdings_value"]) for s in snapshots if s["category"] == category
        ]
        stats = compute_equity_stats(totals)
        column.metric(category, f"{stats.total_return:+.2%}")
        column.caption(f"최대 낙폭 -{stats.max_drawdown:.1%} · {stats.days}일 기록")
    st.plotly_chart(build_equity_figure(returns), key=key)
    with st.expander("표로 보기"):
        st.dataframe(returns.round(2))


def _trades_since(portfolio: Mapping[str, Any], days: int) -> list[dict[str, Any]]:
    """최근 days일 거래를 최신순으로 읽는다 (Supabase가 아니면 세션 거래 내역으로 대신)."""
    since = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%dT%H:00:00")
    trades = _load_trades(since)
    if not trades and not isinstance(get_repository(), SupabasePortfolioRepository):
        trades = [
            {**h, "category": category, "trade_type": h["type"], "executed_at": h["time"]}
            for category, book in portfolio.items() for h in reversed(book["history"])
        ]
    return trades


def render_recent_trades(portfolio: Mapping[str, Any], days: int = 30, limit: int = 8) -> None:
    """최근 거래 몇 건을 필터 없이 보여준다 (한눈에 보기 탭용).

    Parameters:
        portfolio: 세션 포트폴리오.
        days: 조회 기간.
        limit: 보여줄 최대 건수.
    """
    st.markdown("#### 🧾 최근 거래")
    frame = build_trade_frame(_trades_since(portfolio, days))
    if frame.empty:
        st.caption(f"최근 {days}일 동안 거래가 없습니다.")
        return
    st.dataframe(frame.head(limit), hide_index=True)
    if len(frame) > limit:
        st.caption(f"최근 {days}일 {len(frame)}건 중 {limit}건입니다. 전체는 포트폴리오 탭에 있습니다.")


def render_trade_log(portfolio: Mapping[str, Any]) -> None:
    """거래 기록을 기간·시장·주체로 걸러 보여준다.

    Parameters:
        portfolio: 세션 포트폴리오. Supabase 기록이 없을 때 세션 거래 내역으로 대신한다.
    """
    st.markdown("#### 🧾 거래 기록")
    c1, c2, c3 = st.columns(3)
    days = c1.selectbox("기간", [7, 30, 90, 365], index=1, format_func=lambda d: f"최근 {d}일")
    markets = c2.multiselect("시장", CATEGORIES, placeholder="전체")
    actors = c3.multiselect("주체", ["AI", "강제매수", "손절", "익절", "수동"], placeholder="전체")

    trades = _trades_since(portfolio, days)
    frame = build_trade_frame(trades)
    if markets:
        frame = frame[frame["시장"].isin(markets)]
    if actors:
        frame = frame[frame["주체"].isin(actors)]
    if frame.empty:
        st.caption("조건에 맞는 거래가 없습니다.")
        return
    st.caption(f"{len(frame)}건 · 표 머리글을 누르면 정렬됩니다.")
    st.dataframe(frame, hide_index=True)
