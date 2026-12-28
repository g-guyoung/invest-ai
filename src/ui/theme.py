"""
화면 공통 디자인 (브랜드 색, 등락 색, 카드 스타일).

색 규칙:
    - 브랜드: 기획서(docs/reference/프로젝트.pdf)의 블루 #0092F3.
    - 등락: 국내 증권 화면 관례대로 상승·매수=빨강, 하락·매도=파랑 (price_chart.py와 같은 색).
    색만으로 뜻을 전하지 않도록 항상 부호나 글자를 함께 쓴다.
"""

from __future__ import annotations

import math

import streamlit as st

BRAND = "#0092F3"
UP = "#e74c3c"
DOWN = "#3498db"
NEUTRAL = "#c3c9d1"
MUTED = "#6b7280"

#: 신호 → (한글 이름, 색). 화면마다 같은 이름과 색을 쓴다.
SIGNAL_STYLE: dict[str, tuple[str, str]] = {
    "BUY": ("매수", UP),
    "HOLD": ("관망", NEUTRAL),
    "SELL": ("매도", DOWN),
}

_CSS = """
<style>
.ia-hero{background:#0092F3;color:#fff;border-radius:14px;padding:22px 26px;margin-bottom:14px}
.ia-hero .label{font-size:15px}
.ia-hero .value{font-size:44px;font-weight:700;line-height:1.15;letter-spacing:-.02em}
.ia-hero .note{font-size:14px;margin-top:6px}
.ia-cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:12px;margin-bottom:8px}
.ia-card{border:1px solid rgba(128,128,128,.28);border-radius:12px;padding:16px 18px;min-width:0}
.ia-card .label{font-size:14px;opacity:.75}
.ia-card .value{font-size:26px;font-weight:700;line-height:1.3;overflow-wrap:anywhere}
.ia-card .delta{font-size:15px;font-weight:600}
.ia-card .note{font-size:13px;opacity:.75;margin-top:4px}
.ia-dot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:6px}
</style>
"""


def inject_css() -> None:
    """카드 스타일을 페이지에 한 번 넣는다."""
    st.markdown(_CSS, unsafe_allow_html=True)


def change_text(pct: float) -> str:
    """등락률을 화살표와 부호가 있는 글자로 바꾼다.

    Parameters:
        pct: 등락률(%).

    Returns:
        예: "▲ +1.20%". 반올림해 0이면 "0.00%", 값이 없으면(NaN) "-".

    Examples:
        >>> change_text(1.2)
        '▲ +1.20%'
        >>> change_text(-0.5)
        '▼ -0.50%'
        >>> change_text(-0.001)
        '0.00%'
    """
    if not math.isfinite(pct):
        return "-"
    rounded = round(pct, 2)
    if rounded == 0:
        return "0.00%"
    return f"{'▲' if rounded > 0 else '▼'} {rounded:+.2f}%"
