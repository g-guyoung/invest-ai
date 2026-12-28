# CHANGELOG

형식: [Keep a Changelog](https://keepachangelog.com/ko/1.1.0/). 날짜는 KST.

## [0.9.0] — 2026-12-28

### Added
- 매매 신호 분류 모델 `src/ml/` + `MLAnalyzer`(`AI_PROVIDERS=ml`) — 과거 시세로 학습, 크레딧 불필요 (ADR 0005).
- `train_model.yml` — 매주 재학습해 `models/`에 커밋, 모델 코드가 바뀐 PR에서는 성적만 출력.
- 오늘의 신호를 `system_heartbeats`의 `ml_signals`에 기록 (대시보드용).
- 종목당 보유 한도 — 같은 종목에 BUY가 반복돼도 시장 자산의 30%(암호화폐 20%)까지만 매수.
- 대시보드 첫 화면 **🏠 한눈에 보기** (`src/ui/overview_tab.py`) — 세 시장 평균 수익률, 시장별 자산, 자산 구성, 보유 종목 수익률, 자산 곡선, 최근 거래.
- **🔮 AI 신호** 탭 (`src/ui/signals_tab.py`) — 분류 모델의 오늘 신호(`system_heartbeats`의 `ml_signals`)와 검증 성적표(`models/metrics.json`).
- AI 신호 탭은 저장된 신호가 없거나 36시간이 지났으면 저장된 모델로 직접 계산한다. AI 분석 탭의 기본 모델은 비용이 없는 분류 모델(`ml`).

### Changed
- 자동매매 워크플로의 기본 분석기가 `claude`에서 `ml`로 바뀌었다. 비용이 없는 분석기는 후보 전체를 분석한다.
- **대시보드 기본값을 잠금으로 변경**: `DASHBOARD_PASSWORD`가 없으면 화면이 열리지 않는다. 로컬 전용은 `DASHBOARD_ALLOW_OPEN=true`.
- 통화가 다른 세 시장의 금액을 그대로 더하던 "전체 통산 자산"을 평균 수익률로 교체.
- 휴대폰에서는 사이드바를 접은 채로 시작. Streamlit 1.50 이상 필요.

### Fixed
- 분석기를 만들지 못하면(키·모델 없음) 손절·익절까지 멈추던 문제.

## [0.8.1] — 2026-12-28

### Added
- 원장 감사 `scripts/audit_ledger.py` — 지갑의 현금·수량을 거래 기록과 매일 대조 (Watchdog).

### Fixed
- NaN 가격 매매로 사라졌던 미국 주식 가상 현금 244,092.62 복구. 1회성 복구 SQL은 제거.
- 지갑을 쓰는 워크플로가 동시에 돌지 않도록 `concurrency` 설정.

## [0.8.0] — 2026-12-28

### Added
- 손절·익절 `src/trading/exit_rules.py` — AI와 무관하게 보유 종목 전체에 매일 적용 (ADR 0004).
- AI 크레딧 소진 시 일시 중지: 남은 호출 생략, 충전하면 자동 재개 (`AI_CREDIT_PAUSE`).
- 토큰 없이 동작하는 규칙 분석기 (`AI_PROVIDERS=rules`).
- 일별 자산 기록(`equity_snapshots`) — 자산 곡선, 최대 낙폭, 일일 손실 한도의 기준값.
- 대시보드 비밀번호(`DASHBOARD_PASSWORD`), 거래 기록 필터, 모니터링 탭 5분 자동 갱신.
- Watchdog·Go-Live Report 워크플로, `scripts/backup_db.py`, `docs/OPERATIONS_RUNBOOK.md`.
- 환경변수 Kill Switch(`KILL_SWITCH=true`) — GitHub Actions에서도 즉시 정지.

### Changed
- 대시보드 AI 분석은 버튼을 누를 때만 호출한다 (이전에는 화면을 조작할 때마다 호출돼 비용 발생).
- 대시보드가 모든 보유 종목을 현재가로 평가한다 (이전에는 검색한 종목 외에는 매수 단가로 표시).

### Fixed
- **실전 판정 리포트**: 손실 기준을 검사하지 않았고 강제매수 비중이 항상 0%로 통과하던 문제.
- **강제매수**: 30일 캠페인이 끝난 뒤에도 계속 켜져 있어, 매도로 현금이 생기면 전액 재매수될 수 있던 문제.
- **지갑 보호**: DB 조회 실패를 "지갑 없음"으로 보고 100만원으로 매매해 실제 잔액을 덮어쓸 수 있던 문제.
- 일일 손실 한도·하루 주문 횟수 한도가 자동매매에 연결되지 않았던 문제.
- 대시보드의 한국 종목 표기(`005930.KS`)가 자동매매 보유분(`005930`)과 달라 매도할 수 없던 문제.
- `init_db.sql` 샘플 데이터의 개인 이메일 제거.

## [0.7.0] — 2026-12-15

### Added
- Supabase RLS 적용 스크립트 `scripts/enable_rls.sql` — 전 테이블 기본 거부, 뷰 `security_invoker`, 함수 실행 권한 회수 (ADR 0003).
- `SUPABASE_SERVICE_ROLE_KEY` 지원 (`resolve_supabase_key()` — 있으면 우선 사용, 없으면 `SUPABASE_KEY`), 키 역할 판별 `supabase_key_role()`.
- 대시보드 **🩺 모니터링 탭** (`src/ui/monitoring_tab.py`) — 마지막 실행 상태, 실패 원인 분류(크레딧·키·한도·네트워크·시세)와 조치 안내, 최근 7일 자동매매 집계, DB 보안 상태.
- `src/monitoring/status_board.py` — 상태판 계산(순수 함수) + Supabase 원격 하트비트 기록.
- `system_heartbeats` 테이블 (`init_db.sql`, `enable_rls.sql`).

### Changed
- 자동매매 실행 보고가 하트비트를 Supabase에도 기록하고, `first_error`(최대 300자)를 남긴다.

## [0.6.0] — 2026-12-14

### Added
- 멀티 AI(Phase 7): `LLMAnalyzer` 템플릿, OpenAI 호환(GPT·Ollama·vLLM)·Gemini 분석기, `EnsembleAnalyzer` 신뢰도 가중 투표, `create_analyzer()`(`AI_PROVIDERS`).
- 공통 프롬프트 모듈 `src/engine/prompting.py` — 신뢰도 루브릭, 강세/약세 근거 개수, 분포 측정 `confidence_distribution()`.
- 백테스트: Calmar·Profit Factor·Expectancy, `src/backtest/monte_carlo.py`.
- 모니터링(Phase 8): `src/notification/notifier.py`(Slack·Discord·Telegram), `src/monitoring/heartbeat.py`(헬스체크 CLI).
- 배포(Phase 9): `Dockerfile`, `docker-compose.yml`, `.dockerignore`, CI Docker 빌드.
- `pyproject.toml`(ruff/mypy/pytest), `requirements-dev.txt`, CI 린트·타입 검사·커버리지.
- KIS 주식 브로커·주식 봇·전 종목 스크리너 (PR #1 병합분).

### Changed
- RiskGuard 낙폭 검사를 평가금액(Mark-to-Market) 기준으로 (`src/portfolio/valuation.py`).
- `ClaudeAnalyzer`가 `LLMAnalyzer` 위에서 동작 (`CLAUDE_MODEL` 환경변수 지원, 동작 동일).
- 자동매매 실행 후 하트비트 기록 + 결과 알림, 분석 리포트에 신뢰도 쏠림 경고.
- README 전면 재작성.

### Fixed
- 크레딧 소진 시 Actions가 초록불로 숨던 문제 — 전부 실패 시 종료코드 1 (PR #2 병합분).
- Supabase 응답 타입 안전성(`_rows`), 로그 신호 문자열 중복 제거.

## [0.5.x] — 2026-08 ~ 2026-11
Phase 5 Part 1~7: 멀티마켓 대시보드, Supabase 영구 저장, AI 자동매매, 1개월 소진 캠페인, RiskGuard, 업비트 BTC 봇, 운영 장애 복구. 상세는 `CLAUDE.md` 6장.
