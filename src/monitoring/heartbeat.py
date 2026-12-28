"""
하트비트(Heartbeat) / 헬스체크 모듈.  (Phase 8: 실시간 모니터링)

목적:
    "자동매매가 정말 매일 돌고 있는가?"를 파일 하나로 확인한다.
    - 매 실행 끝에 `data/heartbeat.json`에 실행 시각·결과를 기록한다 (write_heartbeat).
    - `python -m src.monitoring.heartbeat --check --max-age-hours 26`은 마지막 실행이
      오래됐거나 실패였으면 종료코드 1 → 로컬 작업 스케줄러·cron·외부 모니터가 감지.

설계 노트
---------
- 순수 계산(evaluate_heartbeat)과 파일 입출력을 분리해 테스트 가능하게 했다.
- 시각은 항상 UTC ISO-8601로 저장한다 (기기 시간대가 달라도 일관).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_HEARTBEAT_FILE = Path(__file__).resolve().parents[2] / "data" / "heartbeat.json"
DEFAULT_MAX_AGE_HOURS = 26.0  # 하루 1회 실행 + 여유 2시간


@dataclass(frozen=True)
class Heartbeat:
    """한 번의 실행 기록.

    Attributes:
        component: 실행 주체 (예: "auto_trader").
        timestamp: 실행 종료 시각 (UTC ISO-8601).
        status: "ok" | "degraded"(일부 실패) | "failed"(전부 실패).
        details: 부가 수치 (분석 수, 체결 수 등).
    """

    component: str
    timestamp: str
    status: str
    details: dict[str, Any]


@dataclass(frozen=True)
class HealthReport:
    """헬스체크 판정."""

    healthy: bool
    reason: str
    age_hours: float | None = None


def write_heartbeat(
    component: str,
    status: str,
    details: dict[str, Any] | None = None,
    *,
    path: Path = DEFAULT_HEARTBEAT_FILE,
    now: datetime | None = None,
) -> Heartbeat:
    """실행 결과를 하트비트 파일에 기록한다 (컴포넌트별로 덮어씀).

    Parameters:
        component: 실행 주체 이름.
        status: "ok" / "degraded" / "failed".
        details: 부가 정보 (JSON 직렬화 가능해야 함).
        path: 하트비트 파일 경로.
        now: 기준 시각 (테스트용, 생략 시 현재 UTC).

    Returns:
        기록한 Heartbeat.

    Raises:
        ValueError: status가 허용값이 아닐 때.
    """
    if status not in {"ok", "degraded", "failed"}:
        raise ValueError(f"알 수 없는 status: {status}")
    beat = Heartbeat(
        component=component,
        timestamp=(now or datetime.now(UTC)).astimezone(UTC).isoformat(),
        status=status,
        details=details or {},
    )
    data = _read_all(path)
    data[component] = asdict(beat)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return beat


def _read_all(path: Path) -> dict[str, Any]:
    """하트비트 파일 전체를 읽는다 (없거나 깨졌으면 빈 dict)."""
    if not path.exists():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning(f"하트비트 파일을 읽을 수 없습니다: {exc}")
        return {}
    return loaded if isinstance(loaded, dict) else {}


def evaluate_heartbeat(
    record: dict[str, Any] | None,
    *,
    max_age_hours: float = DEFAULT_MAX_AGE_HOURS,
    now: datetime | None = None,
) -> HealthReport:
    """하트비트 기록 하나가 건강한지 판정한다 (순수 함수).

    Parameters:
        record: Heartbeat를 dict로 만든 것 (없으면 None).
        max_age_hours: 이보다 오래된 기록은 비정상.
        now: 기준 시각.

    Returns:
        HealthReport.

    Examples:
        >>> evaluate_heartbeat(None).healthy
        False
    """
    if not record:
        return HealthReport(False, "실행 기록이 없습니다.")
    try:
        ts = datetime.fromisoformat(str(record["timestamp"]))
    except (KeyError, ValueError):
        return HealthReport(False, "실행 기록의 시각 형식이 잘못됐습니다.")
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    age = (now or datetime.now(UTC)) - ts
    age_hours = age / timedelta(hours=1)
    if age_hours > max_age_hours:
        return HealthReport(False, f"마지막 실행이 {age_hours:.1f}시간 전입니다 (한도 {max_age_hours}h).", age_hours)
    if record.get("status") == "failed":
        return HealthReport(False, "마지막 실행이 전부 실패했습니다.", age_hours)
    details = record.get("details")
    if isinstance(details, dict) and details.get("ai_paused"):
        note = " (AI 분석 일시 중지 중, 손절·익절만 동작)"
    else:
        note = " (일부 실패)" if record.get("status") == "degraded" else ""
    return HealthReport(True, f"정상 — {age_hours:.1f}시간 전 실행{note}", age_hours)


def check(component: str, *, path: Path = DEFAULT_HEARTBEAT_FILE, max_age_hours: float = DEFAULT_MAX_AGE_HOURS,
          now: datetime | None = None) -> HealthReport:
    """파일에서 컴포넌트 기록을 읽어 판정한다."""
    return evaluate_heartbeat(_read_all(path).get(component), max_age_hours=max_age_hours, now=now)


def main(argv: list[str] | None = None) -> int:
    """CLI: `--check`면 헬스체크 결과를 출력하고 비정상이면 1을 돌려준다."""
    parser = argparse.ArgumentParser(description="INVEST AI 하트비트 헬스체크")
    parser.add_argument("--component", default="auto_trader")
    parser.add_argument("--max-age-hours", type=float, default=DEFAULT_MAX_AGE_HOURS)
    parser.add_argument("--file", type=Path, default=DEFAULT_HEARTBEAT_FILE)
    parser.add_argument("--check", action="store_true", help="헬스체크 실행 (기본 동작)")
    args = parser.parse_args(argv)

    report = check(args.component, path=args.file, max_age_hours=args.max_age_hours)
    print(("✅ " if report.healthy else "❌ ") + f"{args.component}: {report.reason}")
    return 0 if report.healthy else 1


if __name__ == "__main__":
    sys.exit(main())
