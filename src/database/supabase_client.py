"""
Supabase PostgreSQL 클라이언트.

목적: Streamlit 대시보드에서 Supabase와 통신.
      가격 데이터, AI 분석 결과, 포트폴리오 정보 저장/조회.

설정:
    .env(또는 Streamlit Secrets / GitHub Secrets)에 다음 필요:
    - SUPABASE_URL: Supabase 프로젝트 URL
    - SUPABASE_SERVICE_ROLE_KEY: 서버 전용 키 (권장, RLS를 우회하는 관리자 키)
    - SUPABASE_KEY: Public/Anonymous 키 (SERVICE_ROLE_KEY가 없을 때만 사용, 하위 호환)

보안 모델 (Phase 6, ADR 0003):
    모든 테이블에 RLS를 켜고 anon 역할에는 정책을 하나도 주지 않는다(전부 거부).
    이 앱은 브라우저가 아니라 서버(Streamlit 서버·GitHub Actions)에서만 DB에 접근하므로
    서버에 service_role 키를 두면 RLS 적용 후에도 그대로 동작하고, 공개된 anon 키로는
    아무것도 읽거나 쓸 수 없게 된다. 적용 절차는 scripts/enable_rls.sql 참고.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
from datetime import datetime
from typing import Any

import pandas as pd

logger = logging.getLogger(__name__)


def _rows(result: Any) -> list[dict[str, Any]]:
    """Supabase(PostgREST) 응답에서 행 목록을 꺼낸다.

    Purpose:
        `APIResponse.data`는 타입상 임의의 JSON이라 그대로 인덱싱하면 타입 안전하지 않다.
        행(dict)만 걸러 일관된 `list[dict]`로 돌려준다.

    Parameters:
        result: `query.execute()`의 반환값 (`.data` 속성 보유).

    Returns:
        dict 행 목록. 데이터가 없거나 형식이 다르면 빈 리스트.

    Examples:
        >>> class R: data = [{"id": 1}, "x"]
        >>> _rows(R())
        [{'id': 1}]
    """
    data = getattr(result, "data", None)
    if not isinstance(data, list):
        return []
    return [row for row in data if isinstance(row, dict)]


class SupabaseError(Exception):
    """Supabase 연동 에러."""


SERVICE_ROLE_ENV = "SUPABASE_SERVICE_ROLE_KEY"
ANON_KEY_ENV = "SUPABASE_KEY"


def resolve_supabase_key() -> str | None:
    """서버에서 쓸 Supabase 키를 고른다 (service_role 우선, 없으면 anon).

    Purpose:
        RLS 적용 후에는 anon 키로 테이블에 접근할 수 없다. 서버 전용 키가 있으면
        그것을 쓰고, 아직 등록 전이면 기존 SUPABASE_KEY로 동작해 하위 호환을 지킨다.

    Returns:
        사용할 키 문자열, 둘 다 없으면 None.

    Examples:
        >>> import os
        >>> os.environ.pop("SUPABASE_SERVICE_ROLE_KEY", None) is None or True
        True
    """
    return os.getenv(SERVICE_ROLE_ENV) or os.getenv(ANON_KEY_ENV) or None


def supabase_key_role(key: str | None) -> str:
    """Supabase 키의 역할을 판별한다 (키 값 자체는 절대 로그에 남기지 않는다).

    Purpose:
        모니터링 화면에서 "RLS 적용 후에도 동작할 키인가?"를 보여주기 위함.

    Parameters:
        key: Supabase API 키. 레거시 JWT(eyJ...) 또는 신규 형식(sb_secret_/sb_publishable_).

    Returns:
        "service_role" | "anon" | "missing" | "unknown".

    Examples:
        >>> supabase_key_role(None)
        'missing'
        >>> supabase_key_role("sb_secret_abc")
        'service_role'
        >>> supabase_key_role("sb_publishable_abc")
        'anon'
    """
    if not key:
        return "missing"
    if key.startswith("sb_secret_"):
        return "service_role"
    if key.startswith("sb_publishable_"):
        return "anon"
    parts = key.split(".")
    if len(parts) != 3:
        return "unknown"
    try:
        payload_b64 = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64))
    except (binascii.Error, ValueError):
        return "unknown"
    role = payload.get("role") if isinstance(payload, dict) else None
    return role if role in {"service_role", "anon"} else "unknown"


class SupabaseClient:
    """Supabase PostgreSQL 클라이언트."""

    def __init__(self, url: str | None = None, key: str | None = None) -> None:
        """
        Supabase 클라이언트 초기화.

        Parameters:
            url: Supabase 프로젝트 URL (기본: .env의 SUPABASE_URL)
            key: Supabase 키 (기본: SUPABASE_SERVICE_ROLE_KEY, 없으면 SUPABASE_KEY)

        Raises:
            SupabaseError: URL 또는 KEY가 없는 경우
        """
        self.url = url or os.getenv("SUPABASE_URL")
        self.key = key or resolve_supabase_key()

        if not self.url or not self.key:
            raise SupabaseError(
                "SUPABASE_URL과 SUPABASE_SERVICE_ROLE_KEY(또는 SUPABASE_KEY)를 .env에 설정해주세요."
            )

        try:
            from supabase import create_client
            self.client = create_client(self.url, self.key)
        except ImportError as e:
            raise SupabaseError(
                "supabase-py가 설치되지 않았습니다. "
                "실행: pip install supabase"
            ) from e

    # ========================================================================
    # Symbols (종목) 관련
    # ========================================================================

    def get_symbols(self, market: str | None = None) -> list[dict[str, Any]]:
        """
        모든 종목 조회.

        Parameters:
            market: 필터링할 시장 (binance, yahoo 등)

        Returns:
            종목 정보 딕셔너리 리스트
        """
        try:
            query = self.client.table("symbols").select("*")
            if market:
                query = query.eq("market", market)
            return _rows(query.execute())
        except Exception as e:
            logger.error(f"종목 조회 실패: {e}")
            return []

    def add_symbol(self, symbol: str, name: str, market: str, **kwargs) -> bool:
        """
        새 종목 추가.

        Parameters:
            symbol: 심볼 (BTC, AAPL, 005930.KS)
            name: 종목명
            market: 시장 (binance, yahoo)
            **kwargs: 추가 필드 (market_type, currency 등)

        Returns:
            성공 여부
        """
        try:
            data = {
                "symbol": symbol,
                "name": name,
                "market": market,
                **kwargs
            }
            self.client.table("symbols").insert(data).execute()
            logger.info(f"종목 추가: {symbol}")
            return True
        except Exception as e:
            logger.error(f"종목 추가 실패: {e}")
            return False

    # ========================================================================
    # Prices (가격 데이터) 관련
    # ========================================================================

    def save_prices(self, symbol: str, df: pd.DataFrame) -> bool:
        """
        가격 데이터 저장 (배치).

        Parameters:
            symbol: 심볼
            df: OHLCV DataFrame (open_time, open, high, low, close, volume)

        Returns:
            성공 여부
        """
        try:
            # 심볼 ID 조회
            symbol_result = self.client.table("symbols").select("id").eq(
                "symbol", symbol
            ).execute()
            if not symbol_result.data:
                logger.warning(f"심볼 {symbol}을 찾을 수 없습니다.")
                return False

            symbol_id = _rows(symbol_result)[0]["id"]

            # 데이터 준비
            records = []
            for _, row in df.iterrows():
                records.append({
                    "symbol_id": symbol_id,
                    "open_time": row["open_time"].isoformat() if hasattr(row["open_time"], "isoformat") else row["open_time"],
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                    "close": float(row["close"]),
                    "volume": float(row["volume"]),
                    "interval": "1d",  # 기본값
                })

            # 배치 삽입 (중복 무시)
            self.client.table("prices").upsert(records).execute()
            logger.info(f"{symbol}: {len(records)}개 가격 데이터 저장")
            return True

        except Exception as e:
            logger.error(f"가격 데이터 저장 실패: {e}")
            return False

    def get_latest_prices(self, symbol: str, limit: int = 100) -> pd.DataFrame:
        """
        최신 가격 데이터 조회.

        Parameters:
            symbol: 심볼
            limit: 조회 개수

        Returns:
            OHLCV DataFrame
        """
        try:
            result = self.client.table("prices").select(
                "open_time, open, high, low, close, volume, symbols!inner(symbol)"
            ).eq("symbols.symbol", symbol).order(
                "open_time", desc=True
            ).limit(limit).execute()

            if not result.data:
                logger.warning(f"심볼 {symbol}의 가격 데이터가 없습니다.")
                return pd.DataFrame()

            # symbols!inner 조인용 임베드 컬럼은 결과에서 제거한다
            df = pd.DataFrame(result.data).drop(columns=["symbols"], errors="ignore")
            df["open_time"] = pd.to_datetime(df["open_time"])
            return df.sort_values("open_time").reset_index(drop=True)

        except Exception as e:
            logger.error(f"가격 데이터 조회 실패: {e}")
            return pd.DataFrame()

    # ========================================================================
    # Analysis (AI 분석) 관련
    # ========================================================================

    def save_analysis(
        self,
        symbol: str,
        signal: str,
        confidence: float,
        risk_score: float,
        reason: str,
        **indicators
    ) -> bool:
        """
        AI 분석 결과 저장.

        Parameters:
            symbol: 심볼
            signal: 신호 (BUY, SELL, HOLD)
            confidence: 신뢰도 (0.0~1.0)
            risk_score: 위험도 (0~10)
            reason: 분석 이유
            **indicators: 기술적 지표 (rsi, macd 등)

        Returns:
            성공 여부
        """
        try:
            # 심볼 ID 조회
            symbol_result = self.client.table("symbols").select("id").eq(
                "symbol", symbol
            ).execute()
            if not symbol_result.data:
                logger.warning(f"심볼 {symbol}을 찾을 수 없습니다.")
                return False

            symbol_id = _rows(symbol_result)[0]["id"]

            data = {
                "symbol_id": symbol_id,
                "signal": signal,
                "confidence": confidence,
                "risk_score": risk_score,
                "reason": reason,
                "analyzed_at": datetime.utcnow().isoformat(),
                **indicators,
            }

            self.client.table("analysis").insert(data).execute()
            logger.info(f"분석 결과 저장: {symbol} - {signal}")
            return True

        except Exception as e:
            logger.error(f"분석 결과 저장 실패: {e}")
            return False

    def get_latest_analysis(self, symbol: str) -> dict[str, Any] | None:
        """
        최신 분석 결과 조회.

        Parameters:
            symbol: 심볼

        Returns:
            분석 결과 딕셔너리 또는 None
        """
        try:
            result = self.client.table("analysis").select(
                "*, symbols!inner(symbol)"
            ).eq("symbols.symbol", symbol).order(
                "analyzed_at", desc=True
            ).limit(1).execute()

            rows = _rows(result)
            if rows:
                return rows[0]
            return None

        except Exception as e:
            logger.error(f"분석 결과 조회 실패: {e}")
            return None

    # ========================================================================
    # Portfolio (포트폴리오) 관련
    # ========================================================================

    def get_portfolio(self, user_id: int = 1) -> pd.DataFrame:
        """
        사용자 포트폴리오 조회.

        Parameters:
            user_id: 사용자 ID (기본: 1)

        Returns:
            포트폴리오 DataFrame
        """
        try:
            result = self.client.table("portfolio").select(
                "*, symbols(symbol, name)"
            ).eq("user_id", user_id).execute()

            if not result.data:
                return pd.DataFrame()

            df = pd.DataFrame(result.data)
            return df

        except Exception as e:
            logger.error(f"포트폴리오 조회 실패: {e}")
            return pd.DataFrame()

    def update_portfolio(
        self, user_id: int, symbol: str, quantity: float, average_price: float
    ) -> bool:
        """
        포트폴리오 업데이트.

        Parameters:
            user_id: 사용자 ID
            symbol: 심볼
            quantity: 보유 수량
            average_price: 평균 매수가

        Returns:
            성공 여부
        """
        try:
            # 심볼 ID 조회
            symbol_result = self.client.table("symbols").select("id").eq(
                "symbol", symbol
            ).execute()
            if not symbol_result.data:
                return False

            symbol_id = _rows(symbol_result)[0]["id"]

            data = {
                "user_id": user_id,
                "symbol_id": symbol_id,
                "quantity": quantity,
                "average_price": average_price,
            }

            self.client.table("portfolio").upsert(data).execute()
            logger.info(f"포트폴리오 업데이트: {symbol} - {quantity}개")
            return True

        except Exception as e:
            logger.error(f"포트폴리오 업데이트 실패: {e}")
            return False

    # ========================================================================
    # Orders (거래 기록) 관련
    # ========================================================================

    def add_order(
        self,
        user_id: int,
        symbol: str,
        order_type: str,
        quantity: float,
        price: float
    ) -> bool:
        """
        거래 기록 추가 (페이퍼 트레이딩).

        Parameters:
            user_id: 사용자 ID
            symbol: 심볼
            order_type: 주문 유형 (BUY, SELL)
            quantity: 수량
            price: 가격

        Returns:
            성공 여부
        """
        try:
            # 심볼 ID 조회
            symbol_result = self.client.table("symbols").select("id").eq(
                "symbol", symbol
            ).execute()
            if not symbol_result.data:
                return False

            symbol_id = _rows(symbol_result)[0]["id"]

            data = {
                "user_id": user_id,
                "symbol_id": symbol_id,
                "order_type": order_type,
                "quantity": quantity,
                "price": price,
                "total_amount": quantity * price,
                "status": "filled",
            }

            self.client.table("orders").insert(data).execute()
            logger.info(f"거래 기록: {symbol} {order_type} {quantity}개 @ {price}")
            return True

        except Exception as e:
            logger.error(f"거래 기록 추가 실패: {e}")
            return False

    def get_orders(
        self, user_id: int = 1, status: str | None = None
    ) -> pd.DataFrame:
        """
        거래 기록 조회.

        Parameters:
            user_id: 사용자 ID
            status: 필터링 상태 (pending, filled, cancelled)

        Returns:
            거래 기록 DataFrame
        """
        try:
            query = self.client.table("orders").select("*").eq("user_id", user_id)
            if status:
                query = query.eq("status", status)
            result = query.order("order_date", desc=True).execute()

            if not result.data:
                return pd.DataFrame()

            df = pd.DataFrame(result.data)
            df["order_date"] = pd.to_datetime(df["order_date"])
            return df

        except Exception as e:
            logger.error(f"거래 기록 조회 실패: {e}")
            return pd.DataFrame()

    # ========================================================================
    # Wallets / Holdings / Trades (페이퍼 트레이딩 v2, Phase 5 Part 3)
    # ========================================================================
    # 목적: 자유 검색 심볼(symbols 테이블에 사전 등록되지 않은 종목 포함)을
    #       지원하는 시장별(한국/미국/암호화폐) 가상 현금/보유종목/거래내역을
    #       영구 저장한다. 기존 portfolio/orders 테이블은 symbols FK가
    #       필요해 자유 검색과 맞지 않아 별도 테이블(wallet_*)로 분리했다.
    #       스키마: scripts/init_db.sql 참고.

    def get_wallet(self, user_id: int, category: str, *, strict: bool = False) -> dict[str, Any] | None:
        """
        시장 카테고리별 지갑(현금 잔액) 조회.

        Parameters:
            user_id: 사용자 ID
            category: 시장 카테고리 (예: "🇰🇷 한국 주식")
            strict: True면 조회 실패를 "지갑 없음"으로 숨기지 않고 예외로 알린다

        Returns:
            지갑 정보 딕셔너리, 없으면 None

        Raises:
            SupabaseError: strict=True이고 조회에 실패한 경우
        """
        try:
            result = (
                self.client.table("wallets").select("*")
                .eq("user_id", user_id).eq("category", category)
                .limit(1).execute()
            )
            rows = _rows(result)
            return rows[0] if rows else None
        except Exception as e:
            logger.error(f"지갑 조회 실패({category}): {e}")
            if strict:
                raise SupabaseError(f"지갑 조회 실패({category}): {e}") from e
            return None

    def init_wallet(self, user_id: int, category: str, initial_balance: float) -> bool:
        """
        지갑이 없으면 초기 자금으로 새로 만든다 (이미 있으면 그대로 둔다).

        Parameters:
            user_id: 사용자 ID
            category: 시장 카테고리
            initial_balance: 초기 가상자금

        Returns:
            성공 여부 (이미 존재해도 True)
        """
        try:
            if self.get_wallet(user_id, category):
                return True
            self.client.table("wallets").insert({
                "user_id": user_id,
                "category": category,
                "cash": initial_balance,
                "initial_balance": initial_balance,
            }).execute()
            logger.info(f"지갑 초기화: {category} (초기자금 {initial_balance:,.0f})")
            return True
        except Exception as e:
            logger.error(f"지갑 초기화 실패({category}): {e}")
            return False

    def update_wallet_cash(self, user_id: int, category: str, cash: float) -> bool:
        """
        지갑 현금 잔액을 갱신한다 (매수/매도 체결 후 호출).

        Parameters:
            user_id: 사용자 ID
            category: 시장 카테고리
            cash: 갱신할 현금 잔액

        Returns:
            성공 여부
        """
        try:
            self.client.table("wallets").update({"cash": cash}).eq(
                "user_id", user_id
            ).eq("category", category).execute()
            return True
        except Exception as e:
            logger.error(f"지갑 현금 갱신 실패({category}): {e}")
            return False

    def get_holdings(self, user_id: int, category: str, *, strict: bool = False) -> list[dict[str, Any]]:
        """
        시장 카테고리별 보유 종목 전체 조회.

        Parameters:
            user_id: 사용자 ID
            category: 시장 카테고리
            strict: True면 조회 실패를 "보유 없음"으로 숨기지 않고 예외로 알린다

        Returns:
            보유 종목 딕셔너리 리스트 (symbol, name, qty, avg_price)

        Raises:
            SupabaseError: strict=True이고 조회에 실패한 경우
        """
        try:
            result = (
                self.client.table("wallet_holdings").select("*")
                .eq("user_id", user_id).eq("category", category).execute()
            )
            return _rows(result)
        except Exception as e:
            logger.error(f"보유종목 조회 실패({category}): {e}")
            if strict:
                raise SupabaseError(f"보유종목 조회 실패({category}): {e}") from e
            return []

    def upsert_holding(
        self, user_id: int, category: str, symbol: str, name: str,
        qty: float, avg_price: float,
    ) -> bool:
        """
        보유 종목을 추가하거나 갱신한다 (수량/평균단가 upsert).

        Parameters:
            user_id: 사용자 ID
            category: 시장 카테고리
            symbol: 종목 심볼
            name: 종목 표시 이름
            qty: 보유 수량
            avg_price: 평균 매수가

        Returns:
            성공 여부
        """
        try:
            self.client.table("wallet_holdings").upsert(
                {
                    "user_id": user_id, "category": category, "symbol": symbol,
                    "name": name, "qty": qty, "avg_price": avg_price,
                },
                on_conflict="user_id,category,symbol",
            ).execute()
            return True
        except Exception as e:
            logger.error(f"보유종목 갱신 실패({symbol}): {e}")
            return False

    def delete_holding(self, user_id: int, category: str, symbol: str) -> bool:
        """
        보유 종목을 삭제한다 (전량 매도 시 호출).

        Parameters:
            user_id: 사용자 ID
            category: 시장 카테고리
            symbol: 종목 심볼

        Returns:
            성공 여부
        """
        try:
            self.client.table("wallet_holdings").delete().eq(
                "user_id", user_id
            ).eq("category", category).eq("symbol", symbol).execute()
            return True
        except Exception as e:
            logger.error(f"보유종목 삭제 실패({symbol}): {e}")
            return False

    def add_wallet_trade(
        self,
        user_id: int,
        category: str,
        symbol: str,
        name: str,
        trade_type: str,
        qty: float,
        price: float,
        amount: float,
        source: str = "MANUAL",
        ai_signal: str | None = None,
        ai_confidence: float | None = None,
        ai_reason: str | None = None,
    ) -> bool:
        """
        거래 체결 기록을 추가한다 (수동 거래 + 자동매매 모두 사용).

        Parameters:
            user_id: 사용자 ID
            category: 시장 카테고리
            symbol: 종목 심볼
            name: 종목 표시 이름
            trade_type: "BUY" 또는 "SELL"
            qty: 체결 수량
            price: 체결 가격
            amount: 체결 금액
            source: "MANUAL" 또는 "AUTO_AI"
            ai_signal: 자동매매인 경우 AI 신호 (감사 추적용)
            ai_confidence: 자동매매인 경우 AI 신뢰도
            ai_reason: 자동매매인 경우 AI 판단 근거

        Returns:
            성공 여부
        """
        try:
            self.client.table("wallet_trades").insert({
                "user_id": user_id,
                "category": category,
                "symbol": symbol,
                "name": name,
                "trade_type": trade_type,
                "qty": qty,
                "price": price,
                "amount": amount,
                "source": source,
                "ai_signal": ai_signal,
                "ai_confidence": ai_confidence,
                "ai_reason": ai_reason,
            }).execute()
            logger.info(f"거래 기록({source}): {category} {symbol} {trade_type} {qty}개 @ {price}")
            return True
        except Exception as e:
            logger.error(f"거래 기록 실패({symbol}): {e}")
            return False

    def get_wallet_trades(
        self, user_id: int, category: str, limit: int = 20
    ) -> list[dict[str, Any]]:
        """
        시장 카테고리별 최근 거래 내역을 조회한다.

        Parameters:
            user_id: 사용자 ID
            category: 시장 카테고리
            limit: 조회 개수

        Returns:
            거래 내역 딕셔너리 리스트 (최신순)
        """
        try:
            result = (
                self.client.table("wallet_trades").select("*")
                .eq("user_id", user_id).eq("category", category)
                .order("executed_at", desc=True).limit(limit).execute()
            )
            return _rows(result)
        except Exception as e:
            logger.error(f"거래 내역 조회 실패({category}): {e}")
            return []

    # ========================================================================
    # System Heartbeats (Phase 8: 모니터링 — 대시보드에서 실행 상태 확인)
    # ========================================================================

    def upsert_heartbeat(
        self, component: str, status: str, details: dict[str, Any], recorded_at: str
    ) -> bool:
        """
        컴포넌트의 마지막 실행 기록을 저장한다 (컴포넌트당 1행, 덮어씀).

        Parameters:
            component: 실행 주체 (예: "auto_trader")
            status: "ok" / "degraded" / "failed"
            details: 부가 수치 (JSON 직렬화 가능)
            recorded_at: 실행 시각 (UTC ISO-8601)

        Returns:
            성공 여부
        """
        try:
            self.client.table("system_heartbeats").upsert(
                {
                    "component": component,
                    "status": status,
                    "details": details,
                    "recorded_at": recorded_at,
                },
                on_conflict="component",
            ).execute()
            return True
        except Exception as e:
            logger.error(f"하트비트 저장 실패({component}): {e}")
            return False

    def get_heartbeat(self, component: str) -> dict[str, Any] | None:
        """
        컴포넌트의 마지막 실행 기록을 조회한다.

        Parameters:
            component: 실행 주체

        Returns:
            {"component", "timestamp", "status", "details"} 형태 (heartbeat.py와 동일 키), 없으면 None
        """
        try:
            rows = _rows(
                self.client.table("system_heartbeats").select("*")
                .eq("component", component).limit(1).execute()
            )
        except Exception as e:
            logger.error(f"하트비트 조회 실패({component}): {e}")
            return None
        if not rows:
            return None
        row = rows[0]
        return {
            "component": row.get("component", component),
            "timestamp": row.get("recorded_at"),
            "status": row.get("status"),
            "details": row.get("details") or {},
        }

    def get_recent_trades(self, user_id: int, since_iso: str, limit: int = 500) -> list[dict[str, Any]]:
        """
        전 카테고리의 최근 거래를 조회한다 (모니터링 집계용).

        Parameters:
            user_id: 사용자 ID
            since_iso: 이 시각(ISO-8601) 이후 거래만
            limit: 최대 개수

        Returns:
            거래 딕셔너리 리스트 (최신순), 실패 시 빈 리스트
        """
        try:
            result = (
                self.client.table("wallet_trades").select("*")
                .eq("user_id", user_id).gte("executed_at", since_iso)
                .order("executed_at", desc=True).limit(limit).execute()
            )
            return _rows(result)
        except Exception as e:
            logger.error(f"최근 거래 조회 실패: {e}")
            return []

    # ========================================================================
    # Equity Snapshots (일별 자산 기록 — 자산 곡선·일일 손실 한도·MDD)
    # ========================================================================

    def upsert_equity_snapshot(
        self, user_id: int, category: str, snapshot_date: str, cash: float, holdings_value: float
    ) -> bool:
        """
        하루치 평가금액을 저장한다 (같은 날 다시 실행하면 덮어씀).

        Parameters:
            user_id: 사용자 ID
            category: 시장 카테고리
            snapshot_date: 기록 날짜 (YYYY-MM-DD)
            cash: 현금
            holdings_value: 보유 종목 평가금액

        Returns:
            성공 여부 (테이블이 아직 없으면 False)
        """
        try:
            self.client.table("equity_snapshots").upsert(
                {
                    "user_id": user_id, "category": category, "snapshot_date": snapshot_date,
                    "cash": cash, "holdings_value": holdings_value,
                },
                on_conflict="user_id,category,snapshot_date",
            ).execute()
            return True
        except Exception as e:
            logger.error(f"자산 기록 저장 실패({category}): {e}")
            return False

    def get_equity_snapshots(self, user_id: int, since: str) -> list[dict[str, Any]]:
        """
        기준일 이후의 자산 기록을 조회한다.

        Parameters:
            user_id: 사용자 ID
            since: 시작 날짜 (YYYY-MM-DD, 포함)

        Returns:
            날짜 오름차순 기록 리스트, 실패 시 빈 리스트
        """
        try:
            # 최신순으로 받아 뒤집는다 — 응답 행 수 제한(기본 1000)에 걸려도 최근 기록이 남도록.
            result = (
                self.client.table("equity_snapshots").select("*")
                .eq("user_id", user_id).gte("snapshot_date", since)
                .order("snapshot_date", desc=True).limit(1000).execute()
            )
            return list(reversed(_rows(result)))
        except Exception as e:
            logger.error(f"자산 기록 조회 실패: {e}")
            return []

    def export_table(self, table: str, order_by: str, page_size: int = 1000) -> list[dict[str, Any]]:
        """
        테이블 전체를 페이지 단위로 읽는다 (백업용).

        Parameters:
            table: 테이블 이름
            order_by: 페이지가 겹치거나 빠지지 않게 할 정렬 기준 (유일한 컬럼)
            page_size: 한 번에 읽을 행 수

        Returns:
            모든 행

        Raises:
            SupabaseError: 조회 실패. 불완전한 백업을 성공으로 숨기지 않는다.
        """
        rows: list[dict[str, Any]] = []
        while True:
            try:
                page = _rows(
                    self.client.table(table).select("*").order(order_by)
                    .range(len(rows), len(rows) + page_size - 1).execute()
                )
            except Exception as e:
                raise SupabaseError(f"{table} 내보내기 실패: {e}") from e
            if not page:
                return rows
            rows.extend(page)

    # ========================================================================
    # Health Check
    # ========================================================================

    def health_check(self) -> bool:
        """
        Supabase 연결 상태 확인.

        Returns:
            연결 성공 여부
        """
        try:
            self.client.table("symbols").select("id").limit(1).execute()
            logger.info("✅ Supabase 연결 성공")
            return True
        except Exception as e:
            logger.error(f"❌ Supabase 연결 실패: {e}")
            return False
