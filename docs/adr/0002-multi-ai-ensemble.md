# ADR 0002 — 멀티 AI: 공통 프롬프트 + 템플릿 분석기 + 신뢰도 가중 투표

- 상태: 채택 (2026-12-14)

## 맥락
분석기가 Claude 하나뿐이었고, 프롬프트·파서가 `claude_analyzer.py` 안에 있어 다른 모델을 붙이면 중복이 생겼다.
캠페인 765건 중 71%가 신뢰도 0.55로 쏠려 "판단 회피" 상태였다.

## 결정
1. `src/engine/prompting.py`에 프롬프트·파서를 단일화하고 신뢰도 루브릭과 근거 개수(bullish/bearish)를 요구한다.
2. `LLMAnalyzer`(Template Method)가 검증→프롬프트→재시도→파싱을 맡고, 하위 클래스는 `_complete()`만 구현한다.
3. GPT·로컬 LLM은 OpenAI 호환 REST 하나로, Gemini는 REST로 붙인다(SDK 추가 없음).
4. `EnsembleAnalyzer`: 신뢰도 가중 투표, 동점→HOLD, 위험도는 최댓값, 최종 신뢰도 = 승자 득표/성공 모델 수.
5. `AI_PROVIDERS` 환경변수로 선택하며 기본값은 `claude` — 기존 동작이 바뀌지 않는다.

## 결과
- 모델 추가 비용이 클래스 하나(`_complete`)로 줄었다.
- 앙상블은 API 비용이 모델 수만큼 늘어난다 → 기본은 단일 모델, 필요할 때만 켠다.
- 루브릭 효과는 실제 응답 분포로만 확인 가능 → `analyze_auto_trading.py`가 매 실행 쏠림을 경고한다.
