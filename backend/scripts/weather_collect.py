"""常態性氣象觀測入庫 CLI。

排程範例：
schtasks /Create /SC MINUTE /MO 10 /TN EOC_WeatherCollect /TR "...python -m backend.scripts.weather_collect --once"
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.agents.a1_cwa_agent import _call_cwa_api, _filter_taitung  # noqa: E402
from backend.config import settings  # noqa: E402
from backend.isa.primitives import fetch_with_retry, now_taipei  # noqa: E402
from backend.services.board_export import is_eoc_open  # noqa: E402
from backend.services.weather_store import (  # noqa: E402
    insert_observations,
    latest_observations,
    rows_from_stations,
)


def _baseline_due(
    baseline_minutes: int,
    *,
    now: datetime,
    db_path: str | None = None,
) -> bool:
    if baseline_minutes <= 0:
        return False
    latest = latest_observations(1, db_path=db_path)
    if not latest or not latest[0].get('collected_at'):
        return True
    try:
        collected_at = datetime.fromisoformat(latest[0]['collected_at'])
        if collected_at.tzinfo is None and now.tzinfo is not None:
            collected_at = collected_at.replace(tzinfo=now.tzinfo)
        return now - collected_at >= timedelta(minutes=baseline_minutes)
    except (TypeError, ValueError):
        return True


def _collect_once(
    db_path: str | None = None,
    *,
    gate: str | None = None,
) -> int:
    collection_time = now_taipei()
    selected_gate = (gate or settings.EOC_WEATHER_GATE or 'board').strip().lower()
    if selected_gate not in {'board', 'always'}:
        print('[weather_collect] 未知 gate，安全套用 board 閘門', file=sys.stderr)
        selected_gate = 'board'

    if selected_gate == 'board':
        status = is_eoc_open()
        if status.is_open:
            event_label = status.event_title or status.event_id or '未知事件'
            level_label = status.top_level or '層級未明'
            print(
                f'[weather_collect] 應變中心開設中：'
                f'{event_label}／{level_label}',
                file=sys.stderr,
            )
        elif _baseline_due(
            settings.EOC_WEATHER_BASELINE_MIN,
            now=collection_time,
            db_path=db_path,
        ):
            print('[weather_collect] 應變中心未開設，執行平時基線採集', file=sys.stderr)
        else:
            print('[weather_collect] 應變中心未開設，略過採集', file=sys.stderr)
            return 0

    raw_rainfall = fetch_with_retry(
        lambda: _call_cwa_api(settings.CWA_RAINFALL_RESOURCE),
        max_retries=settings.FETCH_MAX_RETRIES,
        wait_seconds=settings.FETCH_WAIT_SECONDS,
    )
    if raw_rainfall is None:
        print("[weather_collect] 警告：CWA 雨量 API 擷取失敗", file=sys.stderr)
    rain_stations = _filter_taitung(raw_rainfall) if raw_rainfall is not None else []

    raw_weather = fetch_with_retry(
        lambda: _call_cwa_api(settings.CWA_WEATHER_RESOURCE),
        max_retries=settings.FETCH_MAX_RETRIES,
        wait_seconds=settings.FETCH_WAIT_SECONDS,
    )
    if raw_weather is None:
        print("[weather_collect] 警告：CWA 風速 API 擷取失敗", file=sys.stderr)
    wind_stations = _filter_taitung(raw_weather) if raw_weather is not None else []

    # 直接從 API 測站 dict 映射入庫（to_evidence_metadata 不帶 content 原始欄位，
    # 走 evidence 會拿不到數值——見 weather_store.rows_from_stations docstring）。
    rows = rows_from_stations(rain_stations, wind_stations, collection_time.isoformat())
    inserted = insert_observations(rows, db_path=db_path)
    total = len(rows)
    print(
        f"[weather_collect] 本輪擷取 {total} 筆，入庫 {inserted} 筆（去重跳過 {total - inserted}）",
        file=sys.stderr,
    )
    return 1 if raw_rainfall is None and raw_weather is None else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="常態性氣象觀測入庫")
    parser.add_argument("--once", action="store_true", help="執行單輪擷取後結束")
    parser.add_argument("--db-path", help="指定 SQLite DB 路徑")
    parser.add_argument('--gate', choices=('board', 'always'), help='覆寫 EOC_WEATHER_GATE')
    args = parser.parse_args(argv)

    if not args.once:
        parser.error("目前僅支援 --once")
    return _collect_once(db_path=args.db_path, gate=args.gate)


if __name__ == "__main__":
    raise SystemExit(main())
