"""
커버리지 공백 메우기 — 그동안 테스트가 없던 모듈.

- src/database/supabase_client.py (실사용 중인 지갑/보유/거래 CRUD) — 가짜 PostgREST 체인 주입
- src/ui/symbol_catalog.py (자유 검색 심볼 정규화)
- src/common/env_loader.py
- src/execution/paper_broker.py
"""

from __future__ import annotations

from typing import Any

import pytest

from src.common import env_loader
from src.database.supabase_client import SupabaseClient, SupabaseError, _rows
from src.execution.base_broker import OrderRequest, OrderSide
from src.execution.paper_broker import PaperBroker
from src.portfolio import repository_factory
from src.ui.symbol_catalog import normalize_symbol, parse_symbol_list

KR, US, CRYPTO = "🇰🇷 한국 주식", "🇺🇸 미국 주식", "₿ 암호화폐"


# ── Supabase 가짜 클라이언트 ─────────────────────────────────────
class _Result:
    def __init__(self, data: Any) -> None:
        self.data = data


class _Query:
    """table().select().eq()...execute() 체인을 기록하는 가짜 쿼리."""

    def __init__(self, db: _FakeDB, table: str) -> None:
        self.db, self.table, self.ops = db, table, []

    def __getattr__(self, name: str):
        def _op(*args: Any, **kwargs: Any) -> _Query:
            self.ops.append((name, args, kwargs))
            return self
        return _op

    def execute(self) -> _Result:
        self.db.log.append((self.table, self.ops))
        if self.db.fail:
            raise RuntimeError("connection refused")
        return _Result(self.db.data.get(self.table, []))


class _FakeDB:
    def __init__(self, data: dict[str, Any] | None = None, fail: bool = False) -> None:
        self.data = data or {}
        self.fail = fail
        self.log: list[tuple[str, list]] = []

    def table(self, name: str) -> _Query:
        return _Query(self, name)


def _client(db: _FakeDB) -> SupabaseClient:
    c = SupabaseClient.__new__(SupabaseClient)
    c.url, c.key, c.client = "https://x.supabase.co", "k", db
    return c


def _ops(db: _FakeDB, i: int = -1) -> list[str]:
    return [name for name, *_ in db.log[i][1]]


class TestSupabaseWallets:
    def test_missing_credentials(self, monkeypatch):
        monkeypatch.delenv("SUPABASE_URL", raising=False)
        monkeypatch.delenv("SUPABASE_KEY", raising=False)
        with pytest.raises(SupabaseError):
            SupabaseClient()

    def test_rows_helper_filters_non_dicts(self):
        assert _rows(_Result([{"a": 1}, 2, "x"])) == [{"a": 1}]
        assert _rows(_Result(None)) == []
        assert _rows(object()) == []

    def test_get_wallet(self):
        db = _FakeDB({"wallets": [{"category": KR, "cash": 5.0}]})
        assert _client(db).get_wallet(1, KR) == {"category": KR, "cash": 5.0}
        assert _ops(db) == ["select", "eq", "eq", "limit"]
        assert _client(_FakeDB()).get_wallet(1, KR) is None

    def test_init_wallet_skips_existing_and_inserts_new(self):
        existing = _FakeDB({"wallets": [{"cash": 1.0}]})
        assert _client(existing).init_wallet(1, KR, 1_000_000) is True
        assert len(existing.log) == 1  # 조회만, insert 없음

        empty = _FakeDB()
        assert _client(empty).init_wallet(1, KR, 1_000_000) is True
        name, args, _ = empty.log[-1][1][0]
        assert name == "insert" and args[0]["initial_balance"] == 1_000_000

    def test_holdings_crud(self):
        db = _FakeDB({"wallet_holdings": [{"symbol": "005930", "qty": 3}]})
        c = _client(db)
        assert c.get_holdings(1, KR) == [{"symbol": "005930", "qty": 3}]
        assert c.upsert_holding(1, KR, "005930", "삼성전자", 3, 70000) is True
        name, _, kwargs = db.log[-1][1][0]
        assert name == "upsert" and kwargs["on_conflict"] == "user_id,category,symbol"
        assert c.delete_holding(1, KR, "005930") is True
        assert _ops(db) == ["delete", "eq", "eq", "eq"]
        assert c.update_wallet_cash(1, KR, 10.0) is True

    def test_trades(self):
        db = _FakeDB({"wallet_trades": [{"symbol": "BTC"}]})
        c = _client(db)
        assert c.add_wallet_trade(1, CRYPTO, "BTC", "Bitcoin", "BUY", 0.1, 100.0, 10.0,
                                  source="AUTO_AI", ai_signal="BUY", ai_confidence=0.8) is True
        payload = db.log[-1][1][0][1][0]
        assert payload["source"] == "AUTO_AI" and payload["ai_confidence"] == 0.8
        assert c.get_wallet_trades(1, CRYPTO, limit=5) == [{"symbol": "BTC"}]
        assert "order" in _ops(db) and "limit" in _ops(db)

    def test_every_method_degrades_gracefully_on_error(self):
        c = _client(_FakeDB(fail=True))
        assert c.get_wallet(1, KR) is None
        assert c.init_wallet(1, KR, 1.0) is False
        assert c.update_wallet_cash(1, KR, 1.0) is False
        assert c.get_holdings(1, KR) == []
        assert c.upsert_holding(1, KR, "A", "A", 1, 1) is False
        assert c.delete_holding(1, KR, "A") is False
        assert c.add_wallet_trade(1, KR, "A", "A", "BUY", 1, 1, 1) is False
        assert c.get_wallet_trades(1, KR) == []
        assert c.health_check() is False

    def test_health_check_ok(self):
        assert _client(_FakeDB()).health_check() is True


# ── 심볼 카탈로그 ───────────────────────────────────────────────
class TestSymbolCatalog:
    @pytest.mark.parametrize(
        "raw,category,expected",
        [
            ("005930", KR, ("005930.KS", "005930.KS", "삼성전자")),
            (" 005930.ks ", KR, ("005930.KS", "005930.KS", "삼성전자")),
            ("123456", KR, ("123456.KS", "123456.KS", "123456")),
            ("aapl", US, ("AAPL", "AAPL", "Apple")),
            ("ZZZZ", US, ("ZZZZ", "ZZZZ", "ZZZZ")),
            ("btc", CRYPTO, ("BTC", "BTC-USD", "Bitcoin")),
            ("ETHUSDT", CRYPTO, ("ETH", "ETH-USD", "Ethereum")),
            ("SOL-USD", CRYPTO, ("SOL", "SOL-USD", "Solana")),
        ],
    )
    def test_normalize(self, raw, category, expected):
        info = normalize_symbol(raw, category)
        assert info is not None
        assert (info["symbol"], info["yahoo_symbol"], info["name"]) == expected

    def test_empty_or_unknown_category(self):
        assert normalize_symbol("   ", KR) is None
        assert normalize_symbol("AAPL", "🇯🇵 일본 주식") is None

    def test_parse_list_dedupes(self):
        result = parse_symbol_list("AAPL, aapl, TSLA,, ", US)
        assert [r["symbol"] for r in result] == ["AAPL", "TSLA"]
        assert parse_symbol_list("", US) == []


# ── env_loader ─────────────────────────────────────────────────
class TestEnvLoader:
    def test_check_required_keys(self, monkeypatch):
        monkeypatch.setenv("A_KEY", "x")
        monkeypatch.delenv("B_KEY", raising=False)
        assert env_loader.check_required_keys("A_KEY", "B_KEY") == {"A_KEY": True, "B_KEY": False}

    def test_load_environment_is_idempotent(self, monkeypatch):
        calls: list[int] = []
        monkeypatch.setattr(env_loader, "_LOADED", False)
        monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: calls.append(1))
        env_loader.load_environment()
        env_loader.load_environment()
        assert calls == [1]


# ── PaperBroker ────────────────────────────────────────────────
@pytest.fixture
def _session_repo(monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    repository_factory.reset_cache()
    yield
    repository_factory.reset_cache()


@pytest.mark.usefixtures("_session_repo")
class TestPaperBroker:
    def test_buy_then_sell_roundtrip(self):
        broker = PaperBroker({})
        assert broker.IS_LIVE is False
        buy = broker.place_order(OrderRequest(US, "AAPL", "Apple", OrderSide.BUY, price=100.0, amount=1_000.0))
        assert buy.success and buy.is_live is False
        assert broker.get_holding_qty(US, "AAPL") == pytest.approx(10.0)
        assert broker.get_cash(US) == pytest.approx(999_000.0)

        sell = broker.place_order(OrderRequest(US, "AAPL", "Apple", OrderSide.SELL, price=110.0))
        assert sell.success
        assert broker.get_holding_qty(US, "AAPL") == 0.0
        assert broker.get_cash(US) == pytest.approx(1_000_100.0)

    def test_rejects_invalid_price_and_overdraft(self):
        broker = PaperBroker({})
        assert not broker.place_order(OrderRequest(US, "X", "X", OrderSide.BUY, price=float("nan"), amount=10)).success
        assert not broker.place_order(OrderRequest(US, "X", "X", OrderSide.BUY, price=1.0, amount=10**9)).success
        assert not broker.place_order(OrderRequest(US, "X", "X", OrderSide.SELL, price=1.0)).success
