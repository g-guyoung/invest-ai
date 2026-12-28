"""
Phase 7 Multi AI 테스트 — 공통 프롬프트/캘리브레이션, HTTP 분석기(OpenAI 호환·Gemini),
앙상블 투표, 분석기 팩토리. 실제 네트워크는 호출하지 않는다 (가짜 세션 주입).
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
import pytest

from src.engine.base_analyzer import AnalysisResult, AnalyzerError, BaseAnalyzer, Signal
from src.engine.ensemble_analyzer import EnsembleAnalyzer, combine_votes, create_analyzer
from src.engine.http_analyzers import GeminiAnalyzer, OpenAICompatibleAnalyzer, local_llm_analyzer
from src.engine.llm_analyzer import is_non_retryable_api_error
from src.engine.prompting import (
    CONFIDENCE_RUBRIC,
    build_analysis_prompt,
    confidence_distribution,
    parse_analysis_response,
)

GOOD_JSON = (
    '{"bullish_factors": 4, "bearish_factors": 1, "signal": "BUY", '
    '"confidence": 0.82, "reason": "강세 4 vs 약세 1", "risk_score": 0.3}'
)


def _df(n: int = 30) -> pd.DataFrame:
    close = np.linspace(100, 130, n)
    return pd.DataFrame({"close": close, "rsi": np.full(n, 61.0), "macd": np.full(n, 1.2)})


# ── 가짜 HTTP ────────────────────────────────────────────────
class _Resp:
    def __init__(self, payload: Any, status: int = 200) -> None:
        self._payload = payload
        self.status_code = status

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            err = RuntimeError(f"HTTP {self.status_code}")
            err.response = self  # type: ignore[attr-defined]
            raise err

    def json(self) -> Any:
        return self._payload


class _Session:
    def __init__(self, *responses: _Resp) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> _Resp:
        self.calls.append({"url": url, **kwargs})
        return self.responses.pop(0)


def _openai_payload(text: str) -> dict:
    return {"choices": [{"message": {"content": text}}]}


def _gemini_payload(text: str) -> dict:
    return {"candidates": [{"content": {"parts": [{"text": text}]}}]}


# ── 프롬프트 / 캘리브레이션 ─────────────────────────────────────
class TestPrompting:
    def test_prompt_contains_rubric_and_evidence_fields(self):
        prompt = build_analysis_prompt(_df(), "AAPL", market_context="미국 정규장")
        assert CONFIDENCE_RUBRIC in prompt
        assert "bullish_factors" in prompt and "bearish_factors" in prompt
        assert "0.5나 0.55 같은 기본값을 쓰지 마세요" in prompt
        assert "시장 맥락: 미국 정규장" in prompt
        assert "rsi: 61.0000" in prompt

    def test_prompt_without_indicators(self):
        prompt = build_analysis_prompt(pd.DataFrame({"close": [1.0]}), "X")
        assert "지표 데이터 부족" in prompt

    def test_parse_ignores_extra_fields(self):
        result = parse_analysis_response(f"설명 텍스트\n{GOOD_JSON}\n끝")
        assert result.signal == Signal.BUY and result.confidence == 0.82

    @pytest.mark.parametrize("bad", ["JSON 없음", '{"signal": "MAYBE", "confidence": 0.5, "reason": "r", "risk_score": 0.1}'])
    def test_parse_rejects_invalid(self, bad):
        with pytest.raises(Exception):  # noqa: B017 - ValueError 또는 ValidationError
            parse_analysis_response(bad)

    def test_confidence_distribution_detects_collapse(self):
        collapsed = confidence_distribution([0.55] * 71 + [0.7] * 29)
        assert collapsed["mode"] == 0.55 and collapsed["mode_share"] == 0.71
        spread = confidence_distribution([0.3, 0.45, 0.62, 0.71, 0.85])
        assert spread["mode_share"] == 0.2 and spread["unique"] == 5

    def test_confidence_distribution_empty(self):
        assert confidence_distribution([])["count"] == 0


# ── OpenAI 호환 / 로컬 LLM ─────────────────────────────────────
class TestOpenAICompatible:
    def test_success_and_request_shape(self):
        session = _Session(_Resp(_openai_payload(GOOD_JSON)))
        analyzer = OpenAICompatibleAnalyzer(api_key="k", model="m", base_url="https://x/v1/", session=session)
        result = analyzer.analyze(_df(), "AAPL")
        assert result.signal == Signal.BUY
        call = session.calls[0]
        assert call["url"] == "https://x/v1/chat/completions"
        assert call["headers"]["Authorization"] == "Bearer k"
        assert call["json"]["model"] == "m"

    def test_missing_key_raises(self, monkeypatch):
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        with pytest.raises(AnalyzerError, match="OPENAI_API_KEY"):
            OpenAICompatibleAnalyzer(session=_Session())

    def test_retries_on_bad_format_then_succeeds(self):
        session = _Session(_Resp({"unexpected": True}), _Resp(_openai_payload(GOOD_JSON)))
        analyzer = OpenAICompatibleAnalyzer(api_key="k", session=session, backoff_seconds=0)
        assert analyzer.analyze(_df(), "AAPL").signal == Signal.BUY
        assert len(session.calls) == 2

    def test_auth_error_gives_up_immediately(self):
        session = _Session(_Resp({}, status=401), _Resp(_openai_payload(GOOD_JSON)))
        analyzer = OpenAICompatibleAnalyzer(api_key="bad", session=session, backoff_seconds=0)
        with pytest.raises(AnalyzerError, match="OpenAI 분석이"):
            analyzer.analyze(_df(), "AAPL")
        assert len(session.calls) == 1

    def test_local_llm_needs_no_key(self, monkeypatch):
        monkeypatch.setenv("LOCAL_LLM_MODEL", "llama3.1")
        monkeypatch.delenv("LOCAL_LLM_BASE_URL", raising=False)
        session = _Session(_Resp(_openai_payload(GOOD_JSON)))
        analyzer = local_llm_analyzer(session=session)
        assert analyzer.provider_name == "Local(llama3.1)"
        analyzer.analyze(_df(), "BTC-USD")
        assert session.calls[0]["url"].startswith("http://localhost:11434/v1")
        assert "Authorization" not in session.calls[0]["headers"]


# ── Gemini ────────────────────────────────────────────────────
class TestGemini:
    def test_success_key_in_header_not_url(self):
        session = _Session(_Resp(_gemini_payload(GOOD_JSON)))
        analyzer = GeminiAnalyzer(api_key="secret", model="g", session=session)
        assert analyzer.analyze(_df(), "005930.KS").confidence == 0.82
        call = session.calls[0]
        assert "secret" not in call["url"]
        assert call["headers"]["x-goog-api-key"] == "secret"
        assert call["url"].endswith("/models/g:generateContent")

    def test_empty_candidates_fails(self):
        session = _Session(*[_Resp({"candidates": []}) for _ in range(3)])
        analyzer = GeminiAnalyzer(api_key="k", session=session, backoff_seconds=0)
        with pytest.raises(AnalyzerError, match="Gemini"):
            analyzer.analyze(_df(), "X")

    def test_missing_key_raises(self, monkeypatch):
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        with pytest.raises(AnalyzerError, match="GEMINI_API_KEY"):
            GeminiAnalyzer(session=_Session())


def test_non_retryable_reads_requests_style_response():
    class E(Exception):
        response = type("R", (), {"status_code": 403})()

    assert is_non_retryable_api_error(E()) is True


# ── 앙상블 ────────────────────────────────────────────────────
def _r(signal: Signal, conf: float, risk: float = 0.2) -> AnalysisResult:
    return AnalysisResult(signal=signal, confidence=conf, reason=f"{signal.value} 근거", risk_score=risk)


class _Fixed(BaseAnalyzer):
    def __init__(self, name: str, result: AnalysisResult | None = None, error: bool = False) -> None:
        self.provider_name = name
        self.result = result
        self.error = error

    def analyze(self, df, symbol, market_context=None):
        if self.error:
            raise AnalyzerError(f"{self.provider_name} down")
        assert self.result is not None
        return self.result


class TestEnsemble:
    def test_unanimous_keeps_average_confidence(self):
        out = combine_votes([("A", _r(Signal.BUY, 0.8)), ("B", _r(Signal.BUY, 0.6))])
        assert out.signal == Signal.BUY and out.confidence == 0.7

    def test_disagreement_lowers_confidence_and_max_risk(self):
        out = combine_votes([
            ("A", _r(Signal.BUY, 0.9, risk=0.2)),
            ("B", _r(Signal.BUY, 0.7, risk=0.6)),
            ("C", _r(Signal.SELL, 0.8, risk=0.3)),
        ])
        assert out.signal == Signal.BUY
        assert out.confidence == pytest.approx(1.6 / 3, abs=1e-4)
        assert out.risk_score == 0.6
        assert "[C] SELL" in out.reason

    def test_tie_becomes_hold(self):
        out = combine_votes([("A", _r(Signal.BUY, 0.7)), ("B", _r(Signal.SELL, 0.7))])
        assert out.signal == Signal.HOLD and "동점" in out.reason

    def test_partial_failure_tolerated(self):
        ens = EnsembleAnalyzer([_Fixed("A", _r(Signal.SELL, 0.75)), _Fixed("B", error=True)])
        assert ens.analyze(_df(), "X").signal == Signal.SELL
        assert isinstance(ens.last_votes["B"], str)

    def test_min_success_enforced(self):
        ens = EnsembleAnalyzer([_Fixed("A", _r(Signal.BUY, 0.8)), _Fixed("B", error=True)], min_success=2)
        with pytest.raises(AnalyzerError, match="성공 1/2"):
            ens.analyze(_df(), "X")

    def test_invalid_construction(self):
        with pytest.raises(ValueError):
            EnsembleAnalyzer([])
        with pytest.raises(ValueError):
            EnsembleAnalyzer([_Fixed("A", _r(Signal.BUY, 0.8))], min_success=2)


# ── 팩토리 ────────────────────────────────────────────────────
class TestFactory:
    def _patch(self, monkeypatch, **builders):
        from src.engine import ensemble_analyzer as ea

        patched = dict(ea.ANALYZER_BUILDERS)
        patched.update(builders)
        monkeypatch.setattr(ea, "ANALYZER_BUILDERS", patched)

    def test_default_is_single_claude(self, monkeypatch):
        monkeypatch.delenv("AI_PROVIDERS", raising=False)
        self._patch(monkeypatch, claude=lambda: _Fixed("Claude", _r(Signal.HOLD, 0.5)))
        analyzer = create_analyzer()
        assert not isinstance(analyzer, EnsembleAnalyzer)

    def test_multiple_providers_make_ensemble(self, monkeypatch):
        monkeypatch.setenv("AI_PROVIDERS", "claude, gemini, claude")
        self._patch(
            monkeypatch,
            claude=lambda: _Fixed("Claude", _r(Signal.BUY, 0.8)),
            gemini=lambda: _Fixed("Gemini", _r(Signal.BUY, 0.7)),
        )
        analyzer = create_analyzer()
        assert isinstance(analyzer, EnsembleAnalyzer)
        assert len(analyzer.analyzers) == 2

    def test_unavailable_provider_skipped(self, monkeypatch):
        def no_key():
            raise AnalyzerError("키 없음")

        self._patch(monkeypatch, claude=lambda: _Fixed("Claude", _r(Signal.BUY, 0.8)), openai=no_key)
        analyzer = create_analyzer("claude,openai")
        assert not isinstance(analyzer, EnsembleAnalyzer)

    def test_single_unavailable_provider_raises(self, monkeypatch):
        def no_key():
            raise AnalyzerError("키 없음")

        self._patch(monkeypatch, openai=no_key)
        with pytest.raises(AnalyzerError, match="키 없음"):
            create_analyzer("openai")

    def test_unknown_provider_raises(self):
        with pytest.raises(AnalyzerError, match="알 수 없는"):
            create_analyzer("chatbot9000")
