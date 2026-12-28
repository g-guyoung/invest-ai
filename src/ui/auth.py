"""
대시보드 비밀번호 잠금.

목적:
    Streamlit Cloud 앱은 주소만 알면 누구나 열 수 있고, 화면에서 가상 매매와 AI 호출(비용)이
    가능하다. RLS 적용 후 서버는 모든 권한을 가진 service_role 키로 DB에 접근하므로
    앱 자체의 출입문이 필요하다.

동작:
    DASHBOARD_PASSWORD가 없으면 기존처럼 열려 있고(모니터링 탭에 경고 표시),
    있으면 맞는 비밀번호를 넣을 때까지 화면을 그리지 않는다.

한계: 단일 사용자용이다. 다중 사용자 단계에서는 Supabase Auth로 바꾼다 (ADR 0003).
"""

from __future__ import annotations

import hmac
import os
import time

import streamlit as st

PASSWORD_ENV = "DASHBOARD_PASSWORD"
_FAILURE_DELAY_SECONDS = 1.0


def password_configured() -> bool:
    """대시보드 비밀번호가 설정돼 있는지 확인한다."""
    return bool(os.getenv(PASSWORD_ENV))


def verify_password(candidate: str) -> bool:
    """입력한 비밀번호가 맞는지 일정 시간 비교로 확인한다.

    Parameters:
        candidate: 사용자가 입력한 값.

    Returns:
        일치하면 True. 비밀번호가 설정되지 않았으면 항상 False.
    """
    expected = os.getenv(PASSWORD_ENV, "")
    return bool(expected) and hmac.compare_digest(candidate.encode(), expected.encode())


def require_login() -> None:
    """로그인하지 않았으면 비밀번호 화면만 보여주고 이후 렌더링을 멈춘다."""
    if not password_configured() or st.session_state.get("authenticated"):
        return
    st.title("🔒 투자 AI 대시보드")
    with st.form("login"):
        candidate = st.text_input("비밀번호", type="password")
        submitted = st.form_submit_button("들어가기")
    if submitted:
        if verify_password(candidate):
            st.session_state["authenticated"] = True
            st.rerun()
        time.sleep(_FAILURE_DELAY_SECONDS)  # 무차별 대입 속도 제한
        st.error("비밀번호가 맞지 않습니다.")
    st.stop()
