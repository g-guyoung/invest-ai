# CHANGELOG

형식: [Keep a Changelog](https://keepachangelog.com/ko/1.1.0/). 날짜는 KST.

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
