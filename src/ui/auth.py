"""
대시보드 비밀번호 잠금.

목적:
    Streamlit Cloud 앱은 주소만 알면 누구나 열 수 있고, 화면에서 가상 매매와 AI 호출(비용)이
    가능하다. RLS 적용 후 서버는 모든 권한을 가진 service_role 키로 DB에 접근하므로
    앱 자체의 출입문이 필요하다.

동작:
    맞는 비밀번호를 넣을 때까지 화면을 그리지 않는다. DASHBOARD_PASSWORD가 아예 없으면
    아무도 들어올 수 없고 설정 방법만 보여준다(설정을 빠뜨려도 공개되지 않도록 기본값을 잠금으로 둔다).
    내 컴퓨터에서만 쓸 때는 DASHBOARD_ALLOW_OPEN=true로 비밀번호 없이 열 수 있다.

한계: 단일 사용자용이다. 다중 사용자 단계에서는 Supabase Auth로 바꾼다 (ADR 0003).
"""

from __future__ import annotations

import hmac
import os
import time

import streamlit as st

from src.common.env_loader import env_flag

PASSWORD_ENV = "DASHBOARD_PASSWORD"
ALLOW_OPEN_ENV = "DASHBOARD_ALLOW_OPEN"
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
    if st.session_state.get("authenticated"):
        return
    if not password_configured():
        if env_flag(ALLOW_OPEN_ENV):
            return
        st.title("🔒 투자 AI 대시보드")
        st.info(
            f"주인만 볼 수 있도록 잠겨 있습니다. 비밀번호를 정하면 열립니다.\n\n"
            f"1. share.streamlit.io에서 이 앱의 ⋮ → Settings → Secrets를 엽니다.\n"
            f'2. 맨 윗줄에 `{PASSWORD_ENV} = "원하는 비밀번호"`를 넣고 저장합니다.\n'
            f"3. 1분쯤 뒤 이 페이지를 새로고침합니다."
        )
        st.stop()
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
