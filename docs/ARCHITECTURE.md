# Phase 5 아키텍처 설계 — 멀티마켓 자동매매 플랫폼

작성일: 2026-07-29
상태: 설계 확정, 구현 착수 전 (사용자 확인 완료: 클라우드 배포 / 미국주식→한국주식→코인 순 / 토스증권 오픈API / 페이퍼 트레이딩 자체 구현)

---

## 1. 요구사항 요약

### 목적
Binance 단일 마켓 신호 생성기(Phase 1~4)를, **미국주식 · 한국주식 · 업비트 · 바이낸스 4개 시장**에서
AI 신호를 생성하고 궁극적으로 **자동매매까지 수행하는 개인용 웹 플랫폼**으로 확장한다.

### 입력
- 시장별 실시간/과거 시세 (OHLCV, 호가, 잔고)
- 사용자 리스크 설정 (투자 성향, 손절/목표 비율, 종목당 최대 비중)

### 출력
- 시장별 BUY/SELL/HOLD 신호 + Confidence Score + Reason (기존 `AnalysisResult` 스키마 재사용)
- 페이퍼/실거래 주문 실행 결과, 포지션·잔고·수익률
- 웹 대시보드 화면 (Invest AI 디자인 시스템 기반)

### 예외사항
- 토스증권 오픈API는 공식 샌드박스가 없음 → 자체 페이퍼 트레이딩 엔진 필수 (증권사 API 붕괴/장애 시 페이퍼 모드로 자동 폴백)
- 시장별 거래시간 상이 (한국 09:00~15:30, 미국 정규장+애프터마켓, 코인은 24시간) → 스케줄러가 시장별로 독립 동작해야 함
- API Rate Limit 초과, 네트워크 장애 → 기존 `src/common/retry.py` 패턴을 모든 어댑터가 공유

### 확장성
- 새 시장/브로커 추가 시 기존 코드를 고치지 않고 어댑터 클래스 1개만 추가하면 되도록 설계 (OCP)
- 향후 Phase 7 Multi-AI(OpenAI/Gemini/Local LLM)도 기존 `BaseAnalyzer` 인터페이스로 이미 대비되어 있음 (변경 불필요)

---

## 2. 시장 롤아웃 순서 및 브로커 현황

| 순서 | 시장 | 브로커/거래소 | API 상태 | 비고 |
|---|---|---|---|---|
| 1 | 미국주식 | 토스증권 오픈API | 2026-05 출시, REST, 국내+해외 지원. **공식 모의투자 미지원** | 소액 실거래 테스트 권장이나, 우리는 자체 페이퍼 엔진으로 대체 |
| 2 | 한국주식 | 토스증권 오픈API (동일 계정) | 위와 동일 | 미국주식 어댑터와 API 계약 공유 가능성 높음 |
| 3 | 코인 (1차) | 업비트 | 계정 준비됨 | 국내 코인 거래, Open API 성숙 |
| 3 | 코인 (2차) | 바이낸스 | 계정 있음, 연동 미완 | 기존 `binance_fetcher.py` 있으므로 주문 기능만 추가하면 됨 |

> 미래에셋증권은 조사 결과 범용 알고리즘 매매 API가 아닌 적립식 자동매수 위주라 이번 스코프에서 제외.

---

## 3. 핵심 설계 원칙

1. **Broker Adapter Pattern (필수)** — 모든 시장의 "주문 실행"을 동일한 인터페이스로 추상화.
   같은 신호 파이프라인이 페이퍼/토스/업비트/바이낸스 중 무엇이든 동일하게 다룰 수 있어야 한다.
2. **자체 페이퍼 트레이딩 엔진** — 브로커가 모의투자를 지원하든 안 하든 상관없이, 실시간 시세만 받아
   가상 잔고·포지션·체결을 자체 계산. 1~2개월 검증 후 어댑터만 실거래로 교체.
3. **시장 무관 분석 엔진 재사용** — Phase 3에서 만든 `indicators.py` / `base_analyzer.py` / `claude_analyzer.py`는
   시장에 상관없이 OHLCV만 받으면 동작하도록 이미 설계되어 있음. 그대로 재사용, 수정 없음.
4. **리스크 관리 레이어 신설** — Position Size, Stop Loss, Take Profit, Daily Loss Limit, Max Drawdown을
   브로커/신호 로직과 분리된 독립 모듈로 설계 (실거래 전환의 최종 안전장치).
5. **기계학습(ML) 모델 병행** — 기존 학교 과제 프로토타입(`20221169 인공지능 최종 과제.py`, RandomForest + TensorFlow)의
   피처 엔지니어링을 계승해, 지표 데이터를 학습된 ML 모델에도 통과시킨다. Claude(LLM 기반 정성 분석)와
   ML 모델(정량 예측)을 병렬로 돌려 `AnalysisResult`에 함께 반영한다. **페이퍼 트레이딩 체결 결과를 다시
   학습 데이터로 피드백**해서 1~2개월 검증 기간 동안 모델을 지속 재학습(retrain)한다 — "가상거래로 확실히
   학습시키고 실거래 전환"이라는 목표를 이 피드백 루프로 구현.

---

## 4. 시스템 구조 (텍스트 다이어그램)

```
                         ┌─────────────────────────┐
                         │        Scheduler         │  (시장별 거래시간 인지)
                         └─────────────┬─────────────┘
                                       │
        ┌───────────────┬─────────────┼─────────────┬───────────────┐
        ▼               ▼             ▼             ▼               ▼
   [US Fetcher]    [KR Fetcher]  [Upbit Fetcher] [Binance Fetcher]  ...
        │               │             │             │
        └───────────────┴─────────────┴─────────────┘
                                       │  OHLCV (공통 스키마)
                                       ▼
                         ┌─────────────────────────┐
                         │  engine/indicators.py     │  기술적 지표 계산
                         └─────────────┬─────────────┘
                              ┌────────┴────────┐
                              ▼                 ▼
                  ┌───────────────────┐ ┌───────────────────┐
                  │  ml/ (신규)        │ │ claude_analyzer.py │
                  │  ML 모델 (정량 예측)│ │ Claude LLM (정성)   │
                  │  RandomForest/TF   │ │                     │
                  └─────────┬─────────┘ └─────────┬───────────┘
                            └───────────┬──────────┘
                                        ▼
                         ┌─────────────────────────┐
                         │      AnalysisResult       │
                         │ (signal/confidence/reason)│
                         └─────────────┬─────────────┘
                                       ▼
                         ┌─────────────────────────┐
                         │      risk/ (신규)         │
                         │ position size / stop-loss │
                         │ / daily loss limit 검증   │
                         └─────────────┬─────────────┘
                                       ▼
                         ┌─────────────────────────┐
                         │  BrokerAdapter (신규, 추상)│
                         └─────────────┬─────────────┘
              ┌────────────┬───────────┼───────────┬────────────┐
              ▼            ▼           ▼           ▼            ▼
        [PaperBroker] [TossBroker] [UpbitBroker] [BinanceBroker] ...
        (자체 시뮬레이터, 항상 우선 사용)      (검증 후 활성화)
                                       │
                                       ▼
                         ┌─────────────────────────┐
                         │   DB (PostgreSQL, 클라우드)│
                         │ 신호/주문/잔고/포지션 이력  │
                         └─────────────┬─────────────┘
                                       ▼
                         ┌─────────────────────────┐
                         │   Web App (신규 UI)       │
                         │ Invest AI 디자인 시스템    │
                         └─────────────────────────┘

  ※ DB → ml/ 로 점선 피드백 루프 존재: 페이퍼 트레이딩 체결 결과가 쌓일수록 ML 모델을 주기적으로 재학습.
```

---

## 5. 클래스 구조 (핵심만)

```python
# src/broker/base_broker.py
class BrokerAdapter(ABC):
    """모든 브로커/거래소 어댑터가 구현해야 하는 공통 인터페이스."""

    @abstractmethod
    def get_balance(self) -> Balance: ...

    @abstractmethod
    def get_positions(self) -> list[Position]: ...

    @abstractmethod
    def place_order(self, order: OrderRequest) -> OrderResult: ...

    @abstractmethod
    def cancel_order(self, order_id: str) -> bool: ...


# src/broker/paper_broker.py
class PaperBroker(BrokerAdapter):
    """실거래 대신 가상 잔고로 체결을 시뮬레이션. 실시간 시세(MarketDataProvider)만 참조."""
    def __init__(self, initial_cash: float, price_feed: MarketDataProvider): ...


# src/broker/toss_broker.py      → 미국주식 + 한국주식 (동일 API)
# src/broker/upbit_broker.py     → 업비트
# src/broker/binance_broker.py   → 바이낸스 (기존 fetcher 확장)


# src/ml/model.py
class MLModel:
    """지표 데이터를 입력받아 정량적 매수/매도 확률을 예측하는 학습 모델.
    Claude(정성 분석)와 병렬로 실행되어 AnalysisResult 생성에 함께 반영된다."""
    def predict(self, features: pd.DataFrame) -> MLPrediction: ...


# src/ml/train.py
class ModelTrainer:
    """PaperBroker 체결 결과(DB)를 학습 데이터로 사용해 MLModel을 주기적으로 재학습."""
    def retrain(self, trade_history: list[TradeRecord]) -> MLModel: ...


# src/ml/features.py  → indicators.py 출력을 학습용 피처로 변환 (기존 프로토타입 피처 엔지니어링 계승)
```

`engine/base_analyzer.py`의 `BaseAnalyzer` / `AnalysisResult`는 변경 없이 그대로 사용 (시장 정보는
`AnalysisResult.symbol` / `market` 필드로만 구분).

---

## 6. 데이터 흐름

1. Scheduler가 시장 거래시간에 맞춰 해당 시장 Fetcher 실행
2. Fetcher → 공통 OHLCV 스키마로 변환 → DB 저장 (기존 Phase 2 방식과 동일)
3. engine/이 분석 → AnalysisResult 생성
4. risk/가 포지션 사이즈·손절 조건 검증 → 통과 시에만 주문 요청 생성
5. BrokerAdapter(현재는 항상 PaperBroker)가 주문 실행 → 체결 결과 DB 기록
6. 웹앱이 DB를 조회해 대시보드에 표시

---

## 7. 프로젝트 구조 업데이트

```
src/
 ├─ fetcher/        # 시장별 데이터 수집 (기존 binance_fetcher.py + 신규 toss_fetcher.py, upbit_fetcher.py)
 ├─ broker/         # [신규] base_broker.py, paper_broker.py, toss_broker.py, upbit_broker.py, binance_broker.py
 ├─ engine/         # 기존 유지 (indicators.py, base_analyzer.py, claude_analyzer.py) — 수정 없음
 ├─ ml/             # [신규] model.py(예측), train.py(재학습), features.py(피처 엔지니어링)
 ├─ risk/           # [신규] position_sizing.py, stop_loss.py, daily_loss_limit.py
 ├─ common/         # 기존 유지 (retry.py)
 ├─ web/            # [신규] Flask 웹앱 (Phase 4 Streamlit 프로토타입 대체), Invest AI 디자인 시스템 적용
 └─ scheduler/      # [신규] 시장별 거래시간 인지 스케줄러 (APScheduler)
tests/
config/
data/
docs/
 └─ ARCHITECTURE.md # 본 문서
README.md
requirements.txt
CLAUDE.md
```

---

## 8. 디자인 시스템 (docs/reference/프로젝트.pdf 계승)

- 앱명/컨셉: **Invest AI** — "AI가 실시간으로 매수·매도를 도와주는 스마트 투자 파트너"
- 컬러: `#0092F3`(블루) / `#03D8C6`(민트) / `#FFFFFF`(화이트)
- IA: 메인 → 내 투자 / 종목 분석 / AI 추천 / 포트폴리오 / 투자 비교 (하단 탭)
- 기존 학교 과제 프로토타입 화면(인트로/메인/내투자/종목분석/AI추천/포트폴리오/투자비교)을 실제 동작하는 웹앱 화면으로 그대로 구현
- 다음 단계에서 이 IA와 화면들을 와이어프레임 → Figma/FigJam으로 재도식화 (CLAUDE.md 9번 항목 참고)

---

## 9. 배포 구조 (클라우드, 상시구동)

- 후보: Oracle Cloud 무료 티어 또는 저가 VPS (본인 PC 상시 구동 불필요)
- DB: PostgreSQL (관리형 서비스 또는 서버 내 설치)
- 스케줄링: 앱 내장 APScheduler (OS cron 의존 제거)
- 접속: 개인용이므로 외부 노출 최소화 — Tailscale 등 사설 네트워크 우선 고려, 불가피하게 공개 시 로그인 인증 필수
- 인증: `.env` 기반 비밀번호 또는 세션 로그인 (Phase 5 Part1 범위 밖이면 Part6에서 처리)

---

## 10. 리스크 관리 / 보안 체크리스트

- [ ] 모든 브로커 API 키는 `.env`에만 존재, 코드/로그에 노출 금지
- [ ] `risk/` 모듈이 주문 전 최종 검증 없이는 어떤 BrokerAdapter도 주문을 낼 수 없도록 강제
- [ ] 페이퍼 → 실거래 전환은 설정 파일의 명시적 플래그로만 가능 (실수 방지)
- [ ] 일일 손실 한도 초과 시 자동 매매 중단 (Circuit Breaker)

---

## 11. 다음 단계 (Phase 5 로드맵)

**Part 1**: `BrokerAdapter` 추상 인터페이스 + `PaperBroker` 구현 + pytest 테스트
**Part 2**: `ml/` — 기존 학교 과제 프로토타입 피처 엔지니어링 계승한 `MLModel` 초기 학습 + `ModelTrainer` 재학습 루프
**Part 3**: 웹 UI 리뉴얼 (Invest AI 디자인 시스템)
**Part 4**: 토스 미국주식 연동
**Part 5**: 토스 한국주식 연동
**Part 6**: 업비트/바이낸스 연동
**Part 7**: 클라우드 배포 + 실거래 전환 (1~2달 페이퍼 검증 후)

Part 1부터 시작하는 것을 제안.

---

## 12. FigJam 다이어그램

Phase 5 설계를 아래 FigJam 보드에 시각화해 두었다 (시스템 아키텍처, IA/화면 플로우, ML 추가 버전).
새 방향을 정할 때마다 이 보드를 계속 갱신한다 (CLAUDE.md 9번 항목 참고).

- https://www.figma.com/board/1jZsBJwmNW6I6i4orviKNZ


---

## 2026-12-14 추가 구성요소

```
                 ┌──────────────── src/engine ────────────────┐
OHLCV+지표 ─▶ prompting.build_analysis_prompt (신뢰도 루브릭)   │
                 │   LLMAnalyzer (검증→재시도→파싱, Template)     │
                 │    ├─ ClaudeAnalyzer        (anthropic SDK)   │
                 │    ├─ OpenAICompatibleAnalyzer (GPT/Ollama)    │
                 │    └─ GeminiAnalyzer        (REST)             │
                 │   EnsembleAnalyzer (가중 투표) ◀─ create_analyzer(AI_PROVIDERS)
                 └──────────────────────┬─────────────────────┘
                                        ▼
AutoTrader ─▶ valuation.value_book (평가금액) ─▶ RiskGuard ─▶ session_portfolio/Supabase
     │
     └─▶ monitoring.heartbeat.write_heartbeat ─▶ data/heartbeat.json ─▶ `--check` (종료코드)
     └─▶ notification.build_notifier_from_env ─▶ Slack / Discord / Telegram

backtest.engine ─▶ BacktestResult(+Calmar·PF·Expectancy·trade_returns) ─▶ monte_carlo_trades
Dockerfile / docker-compose: dashboard · auto-trader(jobs) · healthcheck(jobs)
```

설계 결정 기록: `docs/adr/0001-mark-to-market-drawdown.md`, `docs/adr/0002-multi-ai-ensemble.md`.

## 2026-12-28 추가 구성요소 — 자동매매 1회 실행 흐름

```
지갑 로드 ──실패──▶ 매매 없이 중단 + 알림
   │
직전 자산 기록 로드 (일일 손실 기준)
   │
run_exits: 보유 종목 전체 ─ exit_rules ─▶ 손절/익절 매도
   │
run_once × 감시 종목: AI 분석 ─▶ RiskGuard ─▶ 매수/매도
   │        └─ 크레딧 소진 ─▶ 남은 종목 건너뜀 (일시 중지)
equity_snapshots 기록 ─▶ 하트비트 ─▶ 알림

Watchdog(별도 일정) ─▶ 위 흐름이 36시간 안에 성공했는지 확인
```

## 2026-12-28 추가 구성요소 — 분류 모델

```
[매주] Yahoo 10년 일봉 ─▶ ml.dataset ─▶ ml.features (특징 25개 + 라벨)
                                             │
              ml.training: 시간순 검증 → 모델 선택 → 보정 → 최근 20% 성적 → 전체 재학습
                                             │
                                   models/ (모델 + metrics.json) ─▶ main 커밋
                                             │
[매일] 시세 100봉 ─▶ MLAnalyzer (같은 ml.features) ─▶ AutoTrader ─▶ 모의 체결
                                             └─▶ system_heartbeats "ml_signals" ─▶ 대시보드
```

설계 결정: `docs/adr/0005-ml-signal-classifier.md`.
