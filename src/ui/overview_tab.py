"""
"🏠 한눈에 보기" 탭 — 로그인하면 처음 보이는 읽기 전용 요약 화면.

화면 구성 (저해상도 와이어프레임):
    ┌───────────────────────────────────────────────┐
    │ 세 시장 평균 수익률 (크게) · 마지막 자동매매  │
    ├───────────────┬───────────────┬───────────────┤
    │ 한국 주식     │ 미국 주식     │ 암호화폐      │
    ├───────────────┴───────┬───────┴───────────────┤
    │ 자산 구성 (현금/주식) │ 보유 종목 수익률      │
    ├───────────────────────┴───────────────────────┤
    │ 자산 곡선                                     │
    ├───────────────────────────────────────────────┤
    │ 최근 거래                                     │
    └───────────────────────────────────────────────┘

계산(순수 함수)과 그리기(render_*)를 분리해 계산은 Streamlit 없이 테스트한다.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from html import escape
from typing import Any

import plotly.graph_objects as go
import streamlit as st

from src.portfolio.constants import CATEGORIES, CURRENCY_SYMBOL, INITIAL_BALANCE
from src.portfolio.valuation import PriceLookup, value_book
from src.ui.monitoring_tab import format_kst, load_board
from src.ui.portfolio_view import render_equity_section, render_recent_trades
from src.ui.theme import BRAND, DOWN, NEUTRAL, UP, change_text

#: 수익률 막대에 보여줄 최대 종목 수. 나머지는 포트폴리오 탭의 표에서 본다.
MAX_HOLDING_BARS = 12


@dataclass(frozen=True)
class HoldingView:
    """보유 종목 한 줄.

    Attributes:
        category: 시장.
        name: 표시 이름.
        value: 평가금액 (해당 시장 통화).
        pnl_pct: 매수 단가 대비 수익률(%). 시세를 못 가져왔으면 None.
    """

    category: str
    name: str
    value: float
    pnl_pct: float | None


@dataclass(frozen=True)
class MarketView:
    """시장 하나의 요약.

    Attributes:
        category: 시장.
        cash: 현금.
        holdings_value: 보유 종목 평가금액.
        holdings: 종목별 내역.
    """

    category: str
    cash: float
    holdings_value: float
    holdings: tuple[HoldingView, ...] = field(default_factory=tuple)

    @property
    def total(self) -> float:
        """총자산."""
        return self.cash + self.holdings_value

    @property
    def return_pct(self) -> float:
        """초기자금 대비 수익률(%)."""
        return (self.total / INITIAL_BALANCE - 1) * 100

    @property
    def unpriced(self) -> tuple[str, ...]:
        """시세가 없어 매수 단가로 계산한 종목 이름."""
        return tuple(h.name for h in self.holdings if h.pnl_pct is None)


def build_market_view(category: str, book: Mapping[str, Any], price_lookup: PriceLookup) -> MarketView:
    """지갑 하나를 현재 시세로 평가해 요약한다.

    Parameters:
        category: 시장.
        book: {"cash", "holdings": {심볼: {"name", "qty", "avg_price"}}}.
        price_lookup: (시장, 심볼) → 현재가.

    Returns:
        MarketView. 시세가 없는 종목은 매수 단가로 평가하고 pnl_pct를 None으로 둔다.
    """
    views: list[HoldingView] = []
    for symbol, holding in book["holdings"].items():
        # 종목 하나짜리 장부로 평가해, 비정상 시세를 걸러내는 규칙을 value_book 한 곳에만 둔다.
        valued = value_book({"cash": 0.0, "holdings": {symbol: holding}}, category, price_lookup)
        cost = float(holding["qty"]) * float(holding["avg_price"])
        known = not valued.cost_fallback_symbols and cost > 0
        views.append(HoldingView(
            category=category,
            name=str(holding.get("name") or symbol),
            value=valued.holdings_value,
            pnl_pct=(valued.holdings_value / cost - 1) * 100 if known else None,
        ))
    return MarketView(category, float(book["cash"]), sum(v.value for v in views), tuple(views))


def average_return(markets: list[MarketView]) -> float:
    """시장별 수익률의 단순 평균(%).

    통화가 달라 금액은 더할 수 없지만 시장마다 같은 초기자금으로 시작하므로 수익률은 평균낼 수 있다.
    """
    return sum(m.return_pct for m in markets) / len(markets) if markets else 0.0


def build_allocation_figure(markets: list[MarketView]) -> go.Figure:
    """시장별 현금/투자 비중 막대를 만든다 (각 시장 합계 100%)."""
    fig = go.Figure()
    names = [m.category for m in markets]
    invested = [m.holdings_value / m.total * 100 if m.total > 0 else 0.0 for m in markets]
    for label, shares, color, ink in (
        ("투자 중", invested, BRAND, "#ffffff"),
        ("현금", [100 - s if m.total > 0 else 0.0 for s, m in zip(invested, markets, strict=True)], NEUTRAL, "#1f2937"),
    ):
        fig.add_trace(go.Bar(
            y=names, x=shares, name=label, orientation="h", width=0.45,
            marker={"color": color, "line": {"width": 2, "color": "rgba(255,255,255,1)"}},
            text=[f"{s:.0f}%" if s >= 8 else "" for s in shares], textposition="inside",
            insidetextanchor="start", textfont={"color": ink},
            hovertemplate="%{y} " + label + " %{x:.1f}%<extra></extra>",
        ))
    fig.update_layout(
        barmode="stack", height=300, margin={"l": 10, "r": 10, "t": 30, "b": 10},
        legend={"orientation": "h", "y": 1.15, "traceorder": "normal"},
        xaxis={"visible": False, "range": [0, 100]}, yaxis={"autorange": "reversed"},
    )
    return fig


def build_holdings_figure(markets: list[MarketView]) -> go.Figure | None:
    """보유 종목 수익률 막대를 만든다 (많이 움직인 순, 최대 MAX_HOLDING_BARS개).

    Returns:
        그래프. 수익률을 아는 보유 종목이 없으면 None.
    """
    known = [(h.name, h.pnl_pct, h.category) for m in markets for h in m.holdings if h.pnl_pct is not None]
    if not known:
        return None
    top = sorted(sorted(known, key=lambda r: abs(r[1]), reverse=True)[:MAX_HOLDING_BARS], key=lambda r: r[1])
    values = [r[1] for r in top]
    # 같은 이름의 종목이 한 막대로 겹치지 않도록 위치는 번호로 두고 이름은 눈금 글자로 단다.
    rows = list(range(len(top)))
    fig = go.Figure(go.Bar(
        x=values, y=rows, orientation="h", width=0.6, customdata=[[r[0], r[2]] for r in top],
        marker={"color": [UP if v >= 0 else DOWN for v in values]},
        text=[f"{v:+.1f}%" for v in values], textposition="outside", cliponaxis=False,
        hovertemplate="%{customdata[0]} (%{customdata[1]}) %{x:+.2f}%<extra></extra>",
    ))
    low, high = min(0.0, *values), max(0.0, *values)
    pad = max(high - low, 1.0) * 0.18  # 막대 끝 글자가 잘리지 않을 여백
    fig.update_layout(
        height=max(300, 30 * len(top) + 50), showlegend=False, margin={"l": 10, "r": 10, "t": 30, "b": 10},
        xaxis={"visible": False, "range": [low - pad, high + pad]},
        yaxis={"tickmode": "array", "tickvals": rows, "ticktext": [r[0] for r in top]},
    )
    fig.add_vline(x=0, line_width=1, line_color="#9c9c9c")
    return fig


def _market_card(market: MarketView) -> str:
    """시장 카드 HTML."""
    currency = CURRENCY_SYMBOL[market.category]
    color = UP if market.return_pct > 0 else DOWN if market.return_pct < 0 else NEUTRAL
    note = f"현금 {currency}{market.cash:,.0f} · 보유 {len(market.holdings)}종목"
    return (
        f'<div class="ia-card"><div class="label">{escape(market.category)}</div>'
        f'<div class="value">{currency}{market.total:,.0f}</div>'
        f'<div class="delta"><span class="ia-dot" style="background:{color}"></span>'
        f"{change_text(market.return_pct)}</div>"
        f'<div class="note">{note}</div></div>'
    )


def render_overview_tab(portfolio: Mapping[str, Any], price_lookup: PriceLookup) -> None:
    """한눈에 보기 탭을 그린다.

    Parameters:
        portfolio: {시장: 지갑}.
        price_lookup: (시장, 심볼) → 현재가 (캐시된 함수 권장).
    """
    with st.spinner("현재 시세로 계산하는 중..."):
        markets = [build_market_view(c, portfolio[c], price_lookup) for c in CATEGORIES]
    board = load_board()
    if not board.data_available:
        run_note = "저장된 데이터에 연결되지 않아 연습용 지갑을 보여 줍니다"
    elif board.last_run:
        run_note = f"마지막 자동매매 {format_kst(board.last_run.get('timestamp'))} · {board.health.reason}"
    else:
        run_note = "자동매매 실행 기록이 아직 없습니다"
    st.markdown(
        f'<div class="ia-hero"><div class="label">세 시장 평균 수익률 (가상 투자)</div>'
        f'<div class="value">{change_text(average_return(markets))}</div>'
        f'<div class="note">{escape(run_note)}</div></div>'
        f'<div class="ia-cards">{"".join(_market_card(m) for m in markets)}</div>',
        unsafe_allow_html=True,
    )
    unpriced = [name for m in markets for name in m.unpriced]
    if unpriced:
        st.caption(f"⚠️ 시세를 가져오지 못해 매수 단가로 계산한 종목: {', '.join(unpriced)}")

    left, right = st.columns(2)
    with left:
        st.markdown("#### 🧩 자산 구성")
        st.plotly_chart(build_allocation_figure(markets), key="overview_allocation")
    with right:
        st.markdown("#### 📊 보유 종목 수익률")
        figure = build_holdings_figure(markets)
        if figure is None:
            st.caption("수익률을 계산할 보유 종목이 없습니다.")
        else:
            st.plotly_chart(figure, key="overview_holdings")
            hidden = sum(len(m.holdings) for m in markets) - len(unpriced) - MAX_HOLDING_BARS
            if hidden > 0:
                st.caption(f"많이 움직인 {MAX_HOLDING_BARS}종목입니다. 나머지 {hidden}종목은 포트폴리오 탭에 있습니다.")

    render_equity_section(key="overview_equity")
    render_recent_trades(portfolio)
