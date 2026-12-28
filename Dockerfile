# INVEST AI — 컨테이너 이미지 (Phase 9: Cloud Deployment)
#
# 하나의 이미지로 대시보드 / 자동매매 / 헬스체크를 모두 실행한다 (명령만 다름).
#   대시보드:   docker compose up dashboard          → http://localhost:8501
#   자동매매 1회: docker compose run --rm auto-trader
#   헬스체크:   docker compose run --rm healthcheck
#
# 비밀값(.env)은 이미지에 굽지 않는다 — 실행 시 env_file로만 주입 (.dockerignore에서 제외).
# 실전 매매(LIVE_TRADING)는 기본 비활성이며, 이 이미지는 실전 잠금 설정을 바꾸지 않는다.

FROM python:3.11-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=Asia/Seoul

WORKDIR /app

# 의존성 레이어를 먼저 복사해 코드 변경 시 재설치를 피한다 (빌드 캐시).
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY config ./config
COPY src ./src
COPY scripts ./scripts
COPY models ./models
COPY .streamlit ./.streamlit

# root가 아닌 사용자로 실행 (최소 권한). data/는 볼륨으로 마운트한다.
RUN useradd --create-home --uid 10001 app \
    && mkdir -p /app/data \
    && chown -R app:app /app
USER app

EXPOSE 8501

HEALTHCHECK --interval=60s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://localhost:8501/_stcore/health', timeout=4); sys.exit(0)" || exit 1

CMD ["streamlit", "run", "src/ui/streamlit_app.py", "--server.address=0.0.0.0", "--server.port=8501", "--server.headless=true"]
