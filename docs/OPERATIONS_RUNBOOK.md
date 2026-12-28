# 운영 런북 (페이퍼 트레이딩 + 대시보드)

실전 매매 절차는 `LIVE_TRADING_RUNBOOK.md`(BTC), `STOCK_TRADING_RUNBOOK.md`(주식)를 따른다.

## 1. 매일 무엇이 도는가

| 작업 | 예약 시각(한국) | 하는 일 |
|---|---|---|
| AI Auto Trading | 09:30 (GitHub 지연으로 실제로는 오후에 시작하는 날이 많음) | 손절·익절 → AI 매매 → 자산 기록 → 알림 |
| Watchdog | 23:47 | 매매 스케줄이 꺼졌으면 다시 켜고, 36시간 동안 성공이 없거나 지갑이 거래 기록과 어긋나면 실패 처리(GitHub 메일) |
| Train Signal Model | 일요일 07:00 | 분류 모델을 최신 시세로 다시 학습해 `models/`에 커밋 |

## 2. 자동매매 규칙

1. **손절·익절** (`src/trading/exit_rules.py`) — AI와 무관하게 보유 종목 전체를 먼저 검사한다.
   - 손절가: `평균단가 - 3×ATR`과 `평균단가 -10%`(암호화폐 -15%) 중 **높은 가격**
   - 익절가: `평균단가 + 6×ATR`
   - 시세를 못 가져온 종목은 팔지 않는다. 청산한 종목은 같은 실행에서 되사지 않는다.
2. **신호 매매** — 기본은 분류 모델(`ml`)이다. 후보 32종목 전체를 분류해 BUY면 사고, 보유 종목이 SELL이면 판다.
   - 위험도 0.7(암호화폐 0.6)을 넘으면 사지 않는다. 한 종목은 시장 자산의 30%(암호화폐 20%)까지만 산다.
   - LLM을 쓰면 시장별 3종목을 무작위로 뽑고 신뢰도 0.6 이상에서만 매수한다.
3. **RiskGuard** — 매수 직전에 Kill Switch, 낙폭 15%, 일일 손실 3%, 1회 주문 비중 50%, 하루 10건을 검사한다.
   일일 손실은 직전 자산 기록(최대 4일 전)과 비교하며, 기록이 없으면 이 검사만 생략된다.
4. **1개월 소진 캠페인** — 2026-08-04부터 30일간만 적용됐고 끝났다. 이후에는 강제매수가 없다.
   새 캠페인은 `deployment_pacing.CAMPAIGN_START_DATE`를 바꿔 시작한다.

## 3. 스위치 (GitHub → Settings → Secrets and variables → Actions → Variables)

| 이름 | 값 | 효과 |
|---|---|---|
| `KILL_SWITCH` | `true` | 신규 매수 전부 차단. 손절·매도는 계속 동작 |
| `AI_PROVIDERS` | `ml`(기본), `claude`, `gemini`, `openai`, `rules`, 쉼표 조합 | 판단 주체 선택. `rules`는 AI 없이 지표 규칙만 사용(비용 0) |
| `AI_CREDIT_PAUSE` | `true`(워크플로 기본) / `false` | 크레딧 소진을 일시 중지로 볼지, 실패로 알릴지 |

## 4. 증상별 대응

| 증상 | 확인 | 조치 |
|---|---|---|
| "AI 분석 일시 중지 중" | 모니터링 탭 원인 | console.anthropic.com에서 충전. 다음 실행부터 자동 재개 |
| Watchdog 실패 메일 | Actions → AI Auto Trading 최근 실행 | 첫 오류 확인 후 Run workflow로 재실행 |
| "포트폴리오를 불러오지 못했습니다" | DB 키, Supabase 상태 | `SUPABASE_SERVICE_ROLE_KEY` 등록 확인. 잔액 보호를 위해 일부러 멈춘 것이며 데이터는 그대로다 |
| Watchdog `ledger` 실패 | 로그의 어긋난 시장과 종목 | `KILL_SWITCH=true`로 멈춘 뒤 거래 기록과 대조해 원인 확인 |
| 매수가 계속 차단됨 | 메시지의 RiskGuard 사유 | 낙폭이면 자산 곡선 확인, Kill Switch면 변수 확인 |
| "학습된 모델이 없습니다" 또는 버전 오류 | `models/`, `requirements.txt` | Actions → Train Signal Model → Run workflow. 그동안 손절·익절은 계속 동작 |
| 이상한 거래 발생 | 대시보드 거래 기록(주체·사유) | `KILL_SWITCH=true`로 멈춘 뒤 원인 확인 |

## 5. 백업과 복구

- 백업: 로컬 PC에서 `python scripts/backup_db.py` → `data/backup/<시각>/`. SQL을 실행하기 전에는 항상 먼저 돌린다.
- 저장소가 **공개**이므로 백업 파일을 커밋하거나 Actions 결과물로 올리지 않는다.
- 복구: Supabase Table Editor에서 해당 JSON의 행을 되돌린다. `wallets.cash`와 `wallet_holdings`를 함께 맞춰야 한다.

## 6. 키 관리

| 키 | 두는 곳 | 교체 |
|---|---|---|
| `ANTHROPIC_API_KEY` | GitHub Secrets, Streamlit Secrets, `.env` | 6개월마다 또는 노출 즉시 |
| `SUPABASE_SERVICE_ROLE_KEY` | GitHub Secrets, Streamlit Secrets, `.env` | 6개월마다 또는 노출 즉시. DB 전체 권한이므로 가장 중요 |
| `DASHBOARD_PASSWORD` | Streamlit Secrets | 공유했거나 의심되면 즉시 |
| `GITHUB_TOKEN`(개인 토큰) | `.env` | 만료일을 90일 이내로 |

교체 순서: 새 키 발급 → 세 곳 모두 갱신 → 모니터링 탭 정상 확인 → 옛 키 폐기.

## 7. 실전 투입 판정

GitHub → Actions → **Go-Live Report** → Run workflow. 결과는 Summary 탭에 나온다.
모든 항목이 ✅여야 GO 후보이며, 리포트가 GO여도 실전 잠금은 자동으로 풀리지 않는다.
