"""
Streamlit "🩺 모니터링" 탭.  (Phase 8: 실시간 모니터링 — 표시 계층)

목적:
    자동매매가 매일 돌고 있는지, 멈췄다면 원인이 무엇이고 무엇을 하면 되는지를
    대시보드 한 화면에서 보여준다. 데이터 계산은 src/monitoring/status_board.py가 맡고,
    이 모듈은 그리기만 한다(UI와 로직 분리).

화면 구성 (저해상도 와이어프레임):
    ┌───────────────────────────────────────────────────────┐
    │ [상태 배너] ✅ 정상 / ❌ 비정상 — 사유               │
    │ [원인·조치] (실패 시) AI 크레딧 소진 → 충전 안내      │
    ├─────────────┬─────────────┬─────────────┬─────────────┤
    │ 마지막 실행 │ 분석 종목   │ 체결        │ 오류        │
    ├─────────────┴─────────────┴─────────────┴─────────────┤
    │ 최근 7일 자동매매: 체결 N · 매수/매도 · 강제매수 · 시장별 │
    ├───────────────────────────────────────────────────────┤
    │ 보안: DB 키 service_role ✅ / anon ⚠️ (RLS 적용 안내) │
    └───────────────────────────────────────────────────────┘
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta, timezone

import streamlit as st

from src.database.supabase_client import SupabaseClient, resolve_supabase_key, supabase_key_role
from src.monitoring.status_board import StatusBoard, load_status_board
from src.ui.auth import password_configured

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))

_KEY_ROLE_TEXT: dict[str, tuple[str, str]] = {
    "service_role": ("success", "DB 키: service_role ✅ — RLS 적용 후에도 정상 동작합니다."),
    "anon": ("warning", "DB 키: anon(공개 키) ⚠️ — RLS 적용 전 상태입니다. "
                        "SUPABASE_SERVICE_ROLE_KEY를 등록한 뒤 scripts/enable_rls.sql을 실행하세요."),
    "missing": ("info", "Supabase 키가 없습니다 — 세션 저장소로 동작 중이라 실행 기록을 볼 수 없습니다."),
    "unknown": ("info", "DB 키 종류를 판별할 수 없습니다 (Supabase 콘솔에서 키 종류를 확인하세요)."),
}


def format_kst(iso_text: str | None) -> str:
    """UTC ISO 문자열을 한국시간 'MM/DD HH:MM'으로 바꾼다 (실패 시 원문 그대로).

    Parameters:
        iso_text: ISO-8601 시각 문자열.

    Returns:
        표시용 문자열. 값이 없으면 "-".

    Examples:
        >>> format_kst("2026-12-14T14:44:00+00:00")
        '12/14 23:44 KST'
        >>> format_kst(None)
        '-'
    """
    if not iso_text:
        return "-"
    try:
        ts = datetime.fromisoformat(str(iso_text))
    except ValueError:
        return str(iso_text)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return ts.astimezone(KST).strftime("%m/%d %H:%M KST")


@st.cache_data(ttl=300, show_spinner=False)
def _load_board_cached() -> StatusBoard:
    """상태판을 5분 캐시로 읽는다 (탭을 열 때마다 DB를 두드리지 않도록)."""
    key_role = supabase_key_role(resolve_supabase_key())
    try:
        source = SupabaseClient() if key_role != "missing" else None
    except Exception as exc:
        logger.warning(f"모니터링용 Supabase 연결 실패: {exc}")
        source = None
    return load_status_board(source, key_role=key_role)


@st.fragment(run_every="5m")
def render_monitoring_tab() -> None:
    """모니터링 탭 전체를 그린다 (5분마다 이 탭만 자동 갱신)."""
    st.subheader("🩺 자동매매 모니터링")
    if st.button("🔄 새로고침", key="monitoring_refresh"):
        _load_board_cached.clear()
    board = _load_board_cached()
    details = (board.last_run or {}).get("details") or {}

    # 1) 상태 배너
    if not board.data_available:
        st.info("실행 기록을 읽을 수 없습니다 (Supabase 미연결). 아래 보안 상태를 확인하세요.")
    elif board.health.healthy and details.get("ai_paused"):
        st.warning(f"⏸️ {board.health.reason}")
    elif board.health.healthy:
        st.success(f"✅ {board.health.reason}")
    else:
        st.error(f"❌ {board.health.reason}")

    # 2) 원인·조치
    if board.diagnosis:
        st.warning(f"**추정 원인:** {board.diagnosis.hint}")

    # 3) 마지막 실행 지표
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("마지막 실행", format_kst((board.last_run or {}).get("timestamp")))
    c2.metric("분석 종목", details.get("analyzed", "-"))
    c3.metric("체결", details.get("executed", "-"))
    c4.metric("오류", details.get("errors", "-"))
    if details.get("first_error"):
        with st.expander("첫 오류 메시지"):
            st.code(str(details["first_error"]))

    # 4) 최근 N일 자동매매 집계
    t = board.trades
    st.markdown(f"#### 최근 {t.days}일 자동매매")
    d1, d2, d3, d4 = st.columns(4)
    d1.metric("자동 체결", t.auto_trades)
    d2.metric("매수 / 매도", f"{t.buys} / {t.sells}")
    d3.metric("강제매수", t.forced_trades)
    d4.metric("마지막 체결", format_kst(t.last_trade_at))
    if t.by_category:
        st.caption(" · ".join(f"{cat} {n}건" for cat, n in sorted(t.by_category.items())))

    # 5) 보안 상태
    st.markdown("#### 보안")
    if password_configured():
        st.success("대시보드 비밀번호: 설정됨 ✅")
    else:
        st.warning("대시보드 비밀번호가 없습니다 ⚠️ — 주소를 아는 누구나 볼 수 있고 가상 매매도 할 수 있습니다. "
                   "Streamlit Secrets에 DASHBOARD_PASSWORD를 등록하세요.")
    level, text = _KEY_ROLE_TEXT.get(board.key_role, _KEY_ROLE_TEXT["unknown"])
    getattr(st, level)(text)
