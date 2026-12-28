#!/usr/bin/env python
"""
Supabase 페이퍼 트레이딩 데이터를 로컬 JSON으로 백업한다.

실행 (로컬 PC):
    python scripts/backup_db.py
결과:
    data/backup/<UTC 시각>/<테이블>.json  (git 제외)

GitHub Actions에서 돌리지 않는 이유: 저장소가 공개라 실행 결과물을 누구나 내려받을 수 있다.
SQL을 실행하기 전(복구·RLS 적용)에 한 번씩 돌려 두는 것을 권장한다.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from src.common.env_loader import load_environment
from src.database.supabase_client import SupabaseClient, SupabaseError

#: 테이블 → 정렬 기준(유일 컬럼).
CORE_TABLES = {"wallets": "id", "wallet_holdings": "id", "wallet_trades": "id"}
#: enable_rls.sql 실행 전에는 없을 수 있는 테이블.
OPTIONAL_TABLES = {"equity_snapshots": "id", "system_heartbeats": "component"}


def backup(client: SupabaseClient, target: Path) -> dict[str, int]:
    """테이블을 target 폴더에 JSON으로 저장한다.

    Parameters:
        client: Supabase 클라이언트.
        target: 저장할 폴더 (없으면 만든다).

    Returns:
        {테이블: 저장한 행 수}. 선택 테이블이 없으면 결과에서 빠진다.

    Raises:
        SupabaseError: 핵심 테이블을 읽지 못했거나, 지갑이 비어 있어 권한이 막힌 것으로 보일 때.
    """
    data = {name: client.export_table(name, order) for name, order in CORE_TABLES.items()}
    if not data["wallets"]:
        # RLS가 켜진 상태에서 공개 키로 읽으면 오류 없이 0행이 온다 → 빈 백업을 성공으로 착각하지 않게 한다.
        raise SupabaseError("wallets가 비어 있습니다. SUPABASE_SERVICE_ROLE_KEY로 실행했는지 확인하세요.")
    for name, order in OPTIONAL_TABLES.items():
        try:
            data[name] = client.export_table(name, order)
        except SupabaseError as exc:
            print(f"⚠️ {name} 생략: {exc}")

    target.mkdir(parents=True, exist_ok=True)
    for name, rows in data.items():
        (target / f"{name}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    return {name: len(rows) for name, rows in data.items()}


def main() -> int:
    """CLI 진입점. 성공하면 0, 실패하면 1."""
    load_environment()
    target = _PROJECT_ROOT / "data" / "backup" / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    try:
        counts = backup(SupabaseClient(), target)
    except SupabaseError as exc:
        print(f"❌ 백업 실패: {exc}")
        return 1
    print(f"✅ 백업 완료: {target}")
    for name, count in counts.items():
        print(f"   {name}: {count}행")
    return 0


if __name__ == "__main__":
    sys.exit(main())
