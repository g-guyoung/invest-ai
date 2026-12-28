# 💰 INVEST AI (invest-ai)

한국 주식 · 미국 주식 · 암호화폐 데이터를 수집하고, AI(Claude · GPT · Gemini · 로컬 LLM)가 분석해
**BUY / SELL / HOLD + 신뢰도 + 근거 + 위험도**를 만들고, 매일 페이퍼 트레이딩을 자동 실행하는 투자 플랫폼입니다.
실전 매매(업비트 BTC, 한국투자증권 KIS 주식)는 준비돼 있지만 **기본값은 모의/드라이런이며 이중 잠금 없이는 실주문이 나가지 않습니다.**

> 최신 현황은 [`PROGRESS.md`](PROGRESS.md), 변경 이력은 [`CHANGELOG.md`](CHANGELOG.md), 구조는 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## 무엇이 동작하나

| 영역 | 내용 | 위치 |
|---|---|---|
| 데이터 수집 | Yahoo(한국 .KS·미국·암호화폐 -USD), Binance, 업비트 시세, KIS 종목 마스터 | `src/fetcher/`, `src/exchange/` |
| 지표 | RSI·MACD·볼린저·이동평균·ATR·스토캐스틱 등 15+ | `src/engine/indicators.py` |
| AI 분석 | 공통 프롬프트(신뢰도 루브릭) + Claude / OpenAI 호환(GPT·Ollama) / Gemini, **앙상블 투표** | `src/engine/` |
| **분류 모델** | 과거 시세로 학습해 5거래일 뒤를 BUY/SELL/HOLD로 분류, 매주 자동 재학습, 성적표 `models/metrics.json` | `src/ml/`, `src/engine/ml_analyzer.py` |
| 자동매매(페이퍼) | 매일 09:30 KST GitHub Actions, 시장별 후보 풀, **손절·익절**, RiskGuard(낙폭·일일 손실) | `src/trading/auto_trader.py` |
| 실전 준비 | 업비트 BTC 봇, KIS 주식 봇(전 종목 스크리너), Kill Switch, 이중 잠금 | `src/execution/`, `src/trading/live_*` |
| 백테스트 | 벡터화 엔진, Walk-forward, Sharpe·Sortino·Calmar·PF·Expectancy, **Monte Carlo** | `src/backtest/` |
| 모니터링 | 대시보드 🩺 탭(실행 상태·실패 원인), Slack·Discord·Telegram 알림, 하트비트, **Watchdog** | `src/ui/monitoring_tab.py`, `src/notification/`, `src/monitoring/` |
| 보안 | Supabase RLS 기본 거부 + 서버 전용 service_role 키, 대시보드 비밀번호 | `scripts/enable_rls.sql`, `src/ui/auth.py` |
| 대시보드 | Streamlit (차트·AI 분석·포트폴리오·자산 곡선·거래 기록), Streamlit Cloud 배포 | `src/ui/` |
| 저장소 | Supabase(PostgreSQL) — 지갑·보유·거래 내역, 미설정 시 세션 폴백 | `src/portfolio/`, `src/database/` |
| 배포 | Docker 이미지 + docker-compose(대시보드/자동매매/헬스체크) | `Dockerfile`, `docker-compose.yml` |

## 빠른 시작

```bash
git pull
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env                                 # 키 입력 (ANTHROPIC_API_KEY 등)

streamlit run src/ui/streamlit_app.py                # 대시보드
python -m src.trading.auto_trader                    # 자동매매 1회 (페이퍼)
python -m src.monitoring.heartbeat --check           # 마지막 실행 정상 여부
python scripts/go_live_report.py                     # 실전 투입 GO/NO-GO 판정
python scripts/train_model.py --dry-run              # 분류 모델 학습·성적 확인
python scripts/backup_db.py                          # Supabase 데이터 로컬 백업
python scripts/backtest_btc.py                       # BTC 전략 백테스트 + Monte Carlo
```

Docker:

```bash
docker compose up -d dashboard                       # http://localhost:8501
docker compose run --rm auto-trader                  # 자동매매 1회
docker compose run --rm healthcheck                  # 26시간 내 정상 실행 여부 (종료코드)
```

## 설정 (환경변수, `.env` / Streamlit Secrets / GitHub Secrets)

| 이름 | 용도 |
|---|---|
| `ANTHROPIC_API_KEY` (`CLAUDE_MODEL` 선택) | Claude 분석 |
| `AI_PROVIDERS` | `ml`(분류 모델, 자동매매 기본) / `claude`(코드 기본) / `openai` / `gemini` / `local` / `rules`(AI 미사용) 쉼표 조합 — 2개 이상이면 앙상블 |
| `OPENAI_API_KEY`, `GEMINI_API_KEY`, `LOCAL_LLM_BASE_URL` | 추가 AI (없으면 자동 제외) |
| `SUPABASE_URL`, `SUPABASE_KEY` | 포트폴리오 영구 저장 |
| `SUPABASE_SERVICE_ROLE_KEY` | 서버 전용 DB 키 (RLS 적용 후 필수) |
| `DASHBOARD_PASSWORD` | 대시보드 비밀번호 (없으면 화면이 잠김. 로컬 전용은 `DASHBOARD_ALLOW_OPEN=true`) |
| `KILL_SWITCH`, `AI_CREDIT_PAUSE` | 비상 정지 / 크레딧 소진 시 일시 중지 |
| `NOTIFY_WEBHOOK_URL` 또는 `TELEGRAM_BOT_TOKEN`+`TELEGRAM_CHAT_ID` | 실행 결과·장애 알림 |
| `UPBIT_*`, `KIS_*`, `LIVE_TRADING*` | 실전 매매 (기본 비활성, 런북 참고) |

전체 목록과 설명은 [`.env.example`](.env.example).

## 품질 기준

```bash
ruff check .        # 린트
mypy                # 타입 검사
pytest --cov=src    # 테스트 (외부 API는 전부 mock)
```

CI(`.github/workflows/tests.yml`)가 push·PR마다 위 세 가지와 Docker 빌드를 검사합니다.

## 안전 원칙

- API 키·토큰은 코드에 쓰지 않고 환경변수로만 읽습니다 (`.env`는 Git 제외).
- 실전 주문은 `LIVE_TRADING=true` **와** `LIVE_TRADING_CONFIRM=I_UNDERSTAND_THE_RISKS`가 모두 있어야만 나갑니다.
- `data/KILL_SWITCH` 파일을 만들거나 `KILL_SWITCH=true`로 두면 모든 신규 매수가 즉시 중단됩니다.
- 일상 운영·장애 대응: [`docs/OPERATIONS_RUNBOOK.md`](docs/OPERATIONS_RUNBOOK.md).
- 실전 절차: [`docs/LIVE_TRADING_RUNBOOK.md`](docs/LIVE_TRADING_RUNBOOK.md)(BTC), [`docs/STOCK_TRADING_RUNBOOK.md`](docs/STOCK_TRADING_RUNBOOK.md)(주식).

## 라이선스

MIT License — 개발: 규영 (g-guyoung)
