# 📊 INVEST AI — 진행 상황 (PROGRESS.md)

**최종 업데이트:** 2026-12-28 (분류 모델 신호, 손절·익절, 운영 보강)
**현재 위치:** Phase 1~9 코드 완료, Phase 10 운영 도구 완료 → 9장의 사용자 액션 후 운영 검증 단계

> 세부 이력은 `CLAUDE.md` 6장, 최초 계획은 `PROJECT_ROADMAP.md`, 아키텍처는 `docs/ARCHITECTURE.md` 참고.

---

## 1. 한눈에 보기

| 항목 | 상태 |
|---|---|
| 코드 | Phase 1~5 완료 (수집 → 지표 → Claude 분석 → 페이퍼 트레이딩 → 리스크 가드) |
| 테스트 | **597개 통과** (2026-12-28) |
| 품질 | ruff 0건 · mypy 0건 (`pyproject.toml`), CI에서 매 PR 검사 |
| 배포 | Streamlit Cloud (main push 시 자동 재배포) |
| 저장소 | Supabase (Seoul) — 지갑/보유/거래내역 영구 저장 |
| 스케줄러 | GitHub Actions 매일 09:30 KST — **10/28 정지 → 11/03 복구** |
| CI | push/PR마다 ruff → mypy → pytest+커버리지 → Docker 빌드 |
| 배포 | Streamlit Cloud + Docker 이미지(docker-compose) |

---

## 2. Phase별 완료 현황

| Phase | 내용 | 상태 |
|---|---|---|
| 1 | 스캐폴딩, 설정, Git 동기화 | ✅ |
| 2 | Binance OHLCV 수집기 | ✅ |
| 3 | 기술적 지표 15+ / Claude 분석 엔진 (signal·confidence·reason·risk_score) | ✅ |
| 4 | Streamlit 대시보드 MVP | ✅ (Phase 5에서 `src/ui/`로 대체) |
| 5-1 | 멀티마켓 (한국·미국 주식 + 암호화폐) | ✅ |
| 5-2 | Streamlit Cloud 배포, 자체 Plotly 차트, Supabase 연동 | ✅ |
| 5-3 | 포트폴리오 영구 저장(Repository Pattern) + AI 자동매매 엔진 + 시장별 프로필 | ✅ |
| 5-4 | 1개월 강제 소진 페이싱 캠페인 + 실행 로깅 | ✅ (캠페인 종료) |
| 5-5 | 실행 계층(Broker 추상화) + RiskGuard 3중 방어 + GO/NO-GO 리포트 | ✅ |
| **5-Fix** | **2026-11-03 운영 장애 복구** (아래 4장) | ✅ |
| 5-6 | 업비트 BTC 현물 실전 봇 (돌파 전략, dry-run 기본, 이중 잠금) | ✅ |
| **5-7** | **주식 매매 준비: 한국투자증권 KIS 브로커(한국+미국) + 주식 봇 + 장 시간 + 전 종목 스크리너** — `docs/STOCK_TRADING_RUNBOOK.md` | ✅ (2026-11-27, 사용자 모의투자 앱키 필요) |
| 6-1 | 업비트 시세 + 규칙 전략 3종 + 백테스트/walk-forward | ✅ |
| **6-2** | **RiskGuard 낙폭 평가금액(Mark-to-Market) 기준** — 손실 후 영구 차단 해소 | ✅ (2026-12-14) |
| **6-3** | **백테스트 지표 보강**: Calmar·Profit Factor·Expectancy + Monte Carlo | ✅ (2026-12-14) |
| **7** | **멀티 AI**: 공통 프롬프트(신뢰도 루브릭) + Claude/GPT/Gemini/로컬 LLM + 앙상블 투표 | ✅ (2026-12-14, 키 있으면 `AI_PROVIDERS`로 켬) |
| **8** | **모니터링**: Slack·Discord·Telegram 알림 + 하트비트 헬스체크 + **대시보드 🩺 모니터링 탭**(실패 원인 자동 분류) | ✅ (2026-12-15) |
| **9** | **Docker** 이미지 + compose + CI 빌드 검사 | ✅ (2026-12-14) |
| **10-1** | **Supabase RLS** 기본 거부 + service_role 키 (`scripts/enable_rls.sql`, ADR 0003) | ✅ 코드 (2026-12-15, 사용자가 키 등록 → SQL 실행) |
| **10-2** | **운영 보강**: 손절·익절, 자산 기록, Watchdog, 백업, 비밀번호, 실전 판정 수정 | ✅ (2026-12-28) |
| **ML** | **분류 모델 신호**: 시장별 학습·검증, 매주 재학습, 자동매매 기본 분석기 (10장) | ✅ (2026-12-28) |
| 10 | Production 운영 (실전 소액 검증) | ⏳ 사용자 결정·계좌 필요 |

---

## 3. 페이퍼 트레이딩 캠페인 결과 (Actions 로그 기준, 2026-08-05 ~ 10-28)

85일 실행 · 765건 분석. Supabase 원장은 로컬에서 `python scripts/go_live_report.py`로 교차 확인 필요.

| 카테고리 | 매수 (강제) | 매도 | 9/3 소진율 | 최종 소진율 | 비고 |
|---|---|---|---|---|---|
| 🇰🇷 한국 주식 | 10 (6) | 3 | 73% | 91% | 정상 |
| 🇺🇸 미국 주식 | 8 (3) | 4 | 80% | 80% | **9/6부터 매수 전면 차단** (SOFI 사고) |
| ₿ 암호화폐 | 12 (7) | 4 | 72% | 100% | 정상 |

**관찰 (Phase 6 설계 입력값):**
1. **강제매수 비중 53%** (30건 중 16건) — 실제 AI 판단보다 페이싱 규칙이 더 많이 샀다.
   GO/NO-GO 판정 시 "AI 성과"와 "규칙 성과"를 분리해서 봐야 한다.
2. **신뢰도 0.55 쏠림** — 765건 중 542건(71%)이 정확히 0.55, 신호는 HOLD 85%.
   AI가 판단을 회피하고 기본값을 내는 상태 → 프롬프트/캘리브레이션 개선이 최우선 과제.
3. 30일 마감(9/3)까지 세 카테고리 모두 목표(100%)에 못 미침(72~80%) — 강제 모드 임계값(D-5, 70%)이 늦게 발동.

---

## 4. 2026-11-03 정비 내역

| # | 문제 | 원인 | 조치 |
|---|---|---|---|
| 1 | 자동매매가 10/28 이후 멈춤 | GitHub는 60일간 커밋이 없으면 스케줄 워크플로를 자동 비활성화 | 재활성화 + 매 실행마다 keepalive |
| 2 | 성과 분석 워크플로가 매번 "로그 없음" | 별도 러너라 매매 job의 로그 파일에 접근 불가 (8/29 도입 이후 한 번도 동작 안 함) | 매매 job 안으로 통합, 결과를 Actions Summary 탭에 출력 |
| 3 | 분석 스크립트 크래시 | 없는 `risk_score` 컬럼 참조, `lines.append()` 인자 누락, 빈 신뢰도 파싱 | 수정 + 회귀 테스트 4건 |
| 4 | **SOFI NaN 매도로 미국 주식 현금 ~23% 유실** | Yahoo 마지막 봉 종가 NaN → `price <= 0` 검사가 NaN을 못 거름 | fetcher·AutoTrader·portfolio 3중 방어 + 테스트 9건, 데이터 복구 SQL |
| 5 | 로그에 `Signal.SELL` 표기 | str+Enum f-string 포맷 | `.value` 사용 |
| 6 | Actions Node 20 지원 종료 경고 | checkout@v4 / setup-python@v5 | v5 / v6 |
| 7 | 루트 디렉터리 산만 | 과제 파일·설계 메모·죽은 코드 혼재 | `docs/`, `docs/reference/`로 이동, `tradingview_widget.py` 삭제, 실행 로그 추적 해제 |

---

## 5. (이력) 2026-12-14 당시 사용자 할 일 — 최신 목록은 9장

0. **Anthropic API 크레딧 충전** — 2026-11-25부터 잔액 부족으로 매일 분석이 전부 실패 중
   (이제는 실패 시 Actions가 빨간불 + 알림이 오도록 바뀜). console.anthropic.com → Billing.
0-1. (선택) 알림 받기 — 저장소 Settings → Secrets에 `NOTIFY_WEBHOOK_URL`(Slack/Discord) 또는
   `TELEGRAM_BOT_TOKEN`+`TELEGRAM_CHAT_ID` 등록.
0-2. (선택) 멀티 AI — `OPENAI_API_KEY`/`GEMINI_API_KEY` Secrets + 저장소 Variables `AI_PROVIDERS=claude,gemini`.

1. ~~Supabase 데이터 복구~~ (2026-12-28 완료, 9장) — 복구 SQL을 SQL Editor에서 순서대로 실행
   (SOFI 2026-09-04 종가 1개만 입력하면 됨). 안 하면 미국 주식 매수 차단이 계속된다.
2. **로컬 PC에서 `git pull`** — 이번 정비 커밋 4개 반영.
3. **GO/NO-GO 리포트 실행** — 복구 후 `python scripts/go_live_report.py` (Supabase 원장 기준 최종 성과).
4. Anthropic API 크레딧 잔액 확인 (매일 9건 분석이 계속 소모 중).

---

## 6. (이력) 2026-11-03 당시 다음 단계 제안 — ★★★·★★ 항목은 2026-12-14에 구현 완료

| 우선순위 | 작업 | 이유 |
|---|---|---|
| ★★★ | AI 신뢰도 캘리브레이션 (프롬프트 개선 + 0.55 쏠림 탐지 테스트) | 지금은 AI가 사실상 판단을 안 하고 있음 |
| ★★★ | 낙폭 계산을 원가 → **평가금액 기준**으로 변경 | 원가 기준이라 손실이 한 번 생기면 시장이 회복해도 차단이 영원히 풀리지 않음 |
| ★★ | 백테스트 엔진 (`src/backtest/`) — AI 신호 vs 규칙 신호 vs Buy&Hold 비교 | 강제매수 53% 상태에선 AI 성과를 판별할 수 없음 |
| ★★ | 캠페인 종료 후 운용 정책 결정 (계속 운용 / 리셋 후 2차 캠페인 / 중단) | 소진 100% 이후엔 매도 신호 외에 할 일이 없어 API 비용만 발생 |
| ★ | 모니터링 대시보드 탭 (`docs/PHASE_6_DESIGN.md` Part 1) | 지금은 Actions 로그를 직접 열어야 상태를 알 수 있음 |
| ★ | 실전 브로커(업비트/KIS) — GO 판정 이후 | 계좌·API 키 발급은 본인만 가능 |

---

## 7. 2026-12-14 미완성 항목 전수 정리

| 미완성이던 것 | 조치 |
|---|---|
| 열려만 있던 PR #1(KIS 주식)·#2(무결성) | 이 작업 브랜치에 병합해 한 번에 반영 |
| 린트·타입 검사 기준 없음 (ruff 346건, mypy 26건) | `pyproject.toml` 도입, 0건으로 정리, CI 강제 |
| 낙폭이 원가 기준 → 손실 후 영구 차단 | `src/portfolio/valuation.py` 평가금액 기준 |
| AI 신뢰도 0.55 쏠림 (71%) | 프롬프트 루브릭 + 근거 개수 요구, 리포트에 쏠림 경고 |
| Phase 7 멀티 AI 없음 | GPT·Gemini·로컬 LLM 분석기 + 앙상블 |
| 백테스트 지표 부족 | Calmar·PF·Expectancy·Monte Carlo |
| Phase 8 알림·헬스체크 없음 | 웹훅·텔레그램 + 하트비트 |
| Phase 9 컨테이너 없음 | Dockerfile·compose·CI 빌드 |
| 테스트 없는 모듈 (Supabase 14%, 심볼 0%) | 22건 추가, 전체 76% → 83% |
| README가 폐기된 파일 기준 | 전면 재작성 |

남은 것(의도적으로 보류): 실전 주문 활성화(사용자 승인·계좌 필요),
Prometheus/Grafana(단일 사용자 규모에선 하트비트+알림으로 충분).

---

## 8. 2026-12-15 Supabase RLS + 모니터링 탭

| 미완성이던 것 | 조치 |
|---|---|
| 모든 테이블이 RLS 없이 공개 (anon 키만 있으면 읽기·쓰기 가능) | `scripts/enable_rls.sql` 기본 거부 + 서버는 `SUPABASE_SERVICE_ROLE_KEY` |
| 상태를 보려면 Actions 로그를 직접 열어야 함 | 대시보드 🩺 모니터링 탭 — 마지막 실행·실패 원인·조치·7일 집계·보안 상태 |
| 하트비트 파일이 Actions 러너 안에서 사라짐 | Supabase `system_heartbeats`에도 기록 |

**사용자 액션 (순서 중요)**
1. Supabase → Project Settings → API Keys에서 service_role(secret) 키 복사
2. Streamlit Cloud Secrets와 GitHub 저장소 Secrets에 `SUPABASE_SERVICE_ROLE_KEY`로 등록
3. 대시보드 모니터링 탭에서 "DB 키: service_role ✅" 확인
4. Supabase SQL Editor에서 `scripts/enable_rls.sql` 실행 (system_heartbeats 테이블도 함께 생성)

AI 분석은 사용자 결정(2026-12-15)으로 크레딧 충전 전까지 멈춰둔다. 모니터링 탭에 "AI API 크레딧 소진"으로 표시된다.

---

## 9. 2026-12-28 운영 보강과 남은 일

상세 변경은 `CHANGELOG.md` 0.8.0, 운영 방법은 `docs/OPERATIONS_RUNBOOK.md`.

**실제 실행 결과 (2026-12-28, main)**
- 복구 후 실전 판정: 🔴 NO-GO. 평균 손익률 -16.4% (🇰🇷 한국 주식 -11.1%, 🇺🇸 미국 주식 -1.9%, ₿ 암호화폐 -36.2%), 강제매수 16/31건(52%).
- 사라졌던 미국 주식 가상 현금 복구 완료: 736,884.63 → 980,977.25.
  SOFI NaN 매도 199,171.57(10,931.48주 × 18.22)과, 새로 찾은 8/29~31 NaN 매수 44,921.05를 되돌렸다.
  세 시장 모두 현금·수량이 거래 기록과 일치하며, `scripts/audit_ledger.py`가 매일 확인한다.
- 손절 6건, 익절 1건 체결. 이후 AI 분석은 크레딧 소진으로 일시 중지, 워크플로 정상 종료.

**사용자 액션 (순서 중요)**
1. ~~PR 머지~~ (2026-12-28 완료, PR #1~#5)
2. Supabase service_role 키를 Streamlit Secrets와 GitHub Secrets에 `SUPABASE_SERVICE_ROLE_KEY`로 등록
3. Streamlit Secrets에 `DASHBOARD_PASSWORD` 등록 — **등록 전에는 대시보드가 잠겨 열리지 않음**
4. Supabase SQL Editor에서 `scripts/enable_rls.sql` 실행 (자산 기록 테이블도 이때 생성)
5. (원할 때) Anthropic 크레딧 충전 → AI 분석 자동 재개

**의도적으로 보류**
- 실전 주문 활성화: 판정 리포트 GO + 사용자 승인 + 브로커 키가 모두 필요
- AWS Lambda 이관, Redis, Prometheus/Grafana: 하루 1회·단일 사용자 규모에서는 비용과 복잡도만 늘어남
- 포트폴리오 최적화(Markowitz): 자산 기록이 최소 몇 달 쌓인 뒤에 의미가 있음

---

## 10. 2026-12-28 분류 모델

과거 10년 일봉으로 학습한 모델이 5거래일 뒤를 BUY/SELL/HOLD로 분류하고, 매일 모의매매가 이 신호를 쓴다.
설계는 `docs/adr/0005-ml-signal-classifier.md`, 최신 성적은 `models/metrics.json`.

첫 학습 성적 (학습에 쓰지 않은 2025-01 ~ 2026-12):

| 시장 | 정확도 (기준) | BUY 5일 수익, 비용 차감 | 아무 때나 샀을 때 |
|---|---|---|---|
| 한국 주식 | 44.6% (44.4%) | +1.59% (264건) | +0.41% |
| 미국 주식 | 41.3% (40.9%) | +0.05% (1,187건) | +0.66% |
| 암호화폐 | 43.6% (45.5%) | +0.19% (963건) | -0.58% |

**세 시장 모두 우위가 통계적으로 확인되지 않았다.** 모의매매로 앞으로의 성적을 모으는 단계이며, 이 결과로 실전 매매를 켜면 안 된다.

다음 후보: 시장 지수·환율·VIX 특징 추가 (선택은 walk-forward 점수로만 하고, 이미 본 최근 20%로 고르지 않는다).
