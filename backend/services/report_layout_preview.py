"""Fast editable layout drafts; isolated from audit, AI and publication workflows."""
from __future__ import annotations

import hashlib
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from backend.services import board_export
from backend.services.report_composer import compose_markdown
from backend.services.taipower_outages import fetch_outages
from backend.services.layout_weather import select_weather
from backend.services import emic_cases, layout_river, wra_river_levels

NOTICE = "【版型草稿・未核可】本報未執行跨來源比對、跨報檢核、AI 評分及人工核可；僅供調整內容與版型，不得作為正式發布版本。"


def create_preview(tables, meta, event, seq, *, storage_root=None, outages=None, rivers=None, now=None,
                   a3a_import_id=None, a3a_storage_root=None, weather=None, cases=None):
    snapshot_id = "LAYOUT-" + uuid.uuid4().hex
    now = now or datetime.now(wra_river_levels.TAIPEI)
    now = (now.replace(tzinfo=wra_river_levels.TAIPEI) if now.tzinfo is None
           else now.astimezone(wra_river_levels.TAIPEI))
    generated_at = now.isoformat()
    # Explicit selection only: never silently replace it with another version/event.
    dispatch_import = None
    if a3a_import_id is not None:
        from backend.services.emic_a3a_imports import load_import
        dispatch_import = load_import(a3a_import_id, event, storage_root=a3a_storage_root, now=now)
    root = Path(storage_root) if storage_root else Path(__file__).resolve().parents[2] / "data" / "report_layout_previews"
    board_available = bool(event) and meta.get('source_used') != 'none'
    if board_available:
        if seq is None:
            cutoffs = board_export.report_cutoffs(tables, board_export.resolve_event(tables, event))
            if not cutoffs:
                raise ValueError("此事件沒有可用報次")
            seq = max(row[0] for row in cutoffs)
        state = board_export.build_state(
            tables, event, seq, compare_sources=False,
            source_system="TTFD_BOARD_DB" if meta.get("source_used") == "db" else "TTFD_BOARD_TSV",
            source_mode="primary" if meta.get("source_used") == "db" else "fallback",
            source_locator="electricity/eventdetail and board tables",
            workflow_run_id=snapshot_id,
            data_cutoff=now,
        )
    else:
        state = {"run_id": "版型預覽", "report_seq": seq or 1, "raw_evidence": []}
    with ThreadPoolExecutor(max_workers=4) as pool:
        power_request = pool.submit(fetch_outages) if outages is None else None
        river_request = pool.submit(layout_river.select_river, tables, state, event, meta, root, snapshot=rivers, now=now, refresh=True)
        weather_request = pool.submit(select_weather, state, snapshot_id, now=now, snapshot=weather)
        case_request = pool.submit(emic_cases.select_cases, event, root, snapshot=cases, now=now,
                                   event_id=board_export.resolve_event(tables, event) if board_available and tables.get('eventheader') else None,
                                   event_year=str(state.get('board_report_cutoff') or '')[:4])
        snapshot = power_request.result() if power_request else outages
        selection = river_request.result()
        state = weather_request.result()
        case_selection = case_request.result()
    state['layout_board_unavailable'] = bool(event) and not board_available
    river_snapshot = selection['selected'] or {}
    state['original_summary_river'] = state.get('summary_river')
    # Original board report time and each observation time stay separate from the data cutoff.
    state.update(layout_preview=True, layout_generated_at=generated_at, layout_event=event,
                 taipower_outages=snapshot, wra_river_levels=river_snapshot,
                 wra_river_attempt=selection['attempt'], layout_river_selection=selection,
                 summary_river=selection['summary'], layout_emic_cases=case_selection)
    if dispatch_import is not None:
        state['emic_a3a_import'] = dispatch_import
    markdown = compose_markdown(state)
    markdown = NOTICE + "\n\n" + markdown
    sources = [{"source_system": "TAIPOWER_PUBLIC", "snapshot_id": snapshot_id,
                "event_name": snapshot.get("event_name"), "source_time": snapshot.get("source_time"),
                "fetched_at": snapshot.get("fetched_at"), "usage": "layout_preview_only"}]
    if case_selection['selected']:
        adopted = case_selection['selected']
        sources.append({'source_system': 'EMIC_CASES_XML', 'snapshot_id': snapshot_id,
                        'source_locator': emic_cases.URL, 'source_event': adopted['source_event'],
                        'fetched_at': adopted['fetched_at'], 'checked_at': case_selection['checked_at'],
                        'source_mode': case_selection['mode'], 'payload_sha256': adopted['payload_sha256'],
                        'cache_snapshot_id': case_selection['cache_snapshot_id'], 'usage': 'layout_preview_only'})
    if dispatch_import is not None:
        sources.append({'source_system': 'EMIC_A3A_IMPORT', 'snapshot_id': snapshot_id,
                        'import_id': dispatch_import['import_id'], 'file_sha256': dispatch_import['file_sha256'],
                        'source_event': dispatch_import['metadata']['source_event'],
                        'source_report_no': dispatch_import['metadata']['report_no'],
                        'source_time': dispatch_import['metadata']['source_time'],
                        'source_time_label': dispatch_import['metadata'].get('source_time_label', '來源時間'),
                        'imported_at': dispatch_import['imported_at'],
                        'selection_mode': 'explicit_import', 'refresh_status': 'manual_import', 'usage': 'layout_preview_only'})
    if selection['selected'] is not None:
        sources.append({"source_system": "WRA_OPEN_DATA", "snapshot_id": snapshot_id,
                        "source_mode": 'fallback' if event or selection['cache_count'] else 'primary',
                        "fallback_reason": selection['reason'], "selected_mode": selection['mode'],
                        "fetched_at": river_snapshot.get("fetched_at"),
                        "observation_times": sorted({r['observation_time'] for r in river_snapshot.get('rows', [])
                                                      if r.get('observation_time') and r['provenance']['access'] != 'unavailable'}),
                        "cache_snapshot_ids": sorted({r['provenance']['snapshot_id'] for r in river_snapshot['rows']
                                                      if r['provenance']['access'] == 'snapshot'}),
                        "usage": "layout_preview_only"})
    if board_available:
        sources.append({"source_system": "TTFD_BOARD_DB" if meta.get("source_used") == "db" else "TTFD_BOARD_TSV",
                        "event": event, "report_seq": seq,
                        "source_time": state.get("board_report_cutoff", state.get("compiled_time")),
                        "source_time_kind": "selected_report_cutoff",
                        "data_cutoff": generated_at, "retrieved_at": meta.get('retrieved_at'),
                        "snapshot_id": snapshot_id, "usage": "layout_preview_only"})
    for item, weather_selection in state.get("layout_weather_selection", {}).items():
        if weather_selection["status"] in {"live_observations", "saved_observations"}:
            sources.append({"source_system": weather_selection['source_system'], "source_origin": "CWA_API",
                            "item": item, "source_time": weather_selection["observation_time"],
                            "snapshot_id": snapshot_id, "usage": "layout_preview_only",
                            "refresh_status": weather_selection['status']})
    refresh_status = [
        {'label': '災情看板', 'status': '已重讀資料庫' if board_available and meta.get('source_used') == 'db'
         else '沿用匯出備份，未取得即時資料' if board_available else '未取得資料',
         'detail': '採本次產報時間前的最新登錄；登錄時間不等於現場觀測時間。'},
        *[{'label': '中央氣象署雨量' if item == 'rainfall' else '中央氣象署風速',
           'status': {'live_observations': '已重新擷取', 'saved_observations': '保存觀測備援', 'unavailable': '未取得有效資料'}[s['status']],
           'source_time': s.get('observation_time'), 'detail': ' '.join(s['warnings'])}
          for item, s in state['layout_weather_selection'].items()],
        {'label': '台灣電力公司', 'status': '已重新查詢；有缺漏' if snapshot.get('warnings') else '已重新查詢',
         'source_time': snapshot.get('source_time'), 'detail': '官方更新時間可能早於本次查詢；鄉鎮、村里與修復時間各自保存來源。'},
        {'label': '水利署／看板水位', 'status': selection['reason_text'],
         'detail': '本次已查詢水利署；各站觀測時間與備援狀態詳見水位表。' if selection['attempt'] is not None else '水利署自動取數未啟用。'},
        {'label': 'EMIC A3a', 'status': '沿用人工選定匯入版本' if dispatch_import else '未選定匯入版本',
         'source_time': dispatch_import['metadata']['source_time'] if dispatch_import else None,
         'detail': '不會自動登入 EMIC。要更新鄉鎮人車資料，請匯入新報並選用。'},
        {'label': 'EMIC 案件資料', 'status': {'live': '已重新取得', 'snapshot': '本次更新失敗，沿用前次資料',
                                          'unavailable': '未取得有效資料', 'disabled': '自動取數已停用'}[case_selection['mode']],
         'source_time': (case_selection['selected'] or {}).get('fetched_at'),
         'detail': '時間為原始取得時間。' + case_selection['reason']},
    ]
    folder = root / snapshot_id
    folder.mkdir(parents=True, exist_ok=False)
    bundle = {"snapshot_id": snapshot_id, "mode": "layout_preview", "comparison_status": "not_run",
              "publication_allowed": False, "event": event or None, "seq": seq,
              "generated_at": generated_at, "refresh_status": refresh_status,
              "board_source": meta, "sources": sources, "state": state,
              "original_markdown_sha256": hashlib.sha256(markdown.encode()).hexdigest()}
    (folder / "source_snapshot.json").write_text(json.dumps(bundle, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    (folder / "original.md").write_text(markdown, encoding="utf-8")
    return {"ok": True, "md": markdown, "snapshot_id": snapshot_id, "sources": sources, "refresh_status": refresh_status,
            "event": event or "版型預覽", "seq": seq if board_available else None, "statistics_cutoff": generated_at,
            "source_used": meta.get("source_used", "template_only"),
            "fallback_reason": meta.get("fallback_reason"), "is_draft": True,
            "comparison_status": "not_run", "publication_allowed": False,
            "board_available": board_available,
            "case_selection": {'mode': case_selection['mode'], 'counts': emic_cases.counts(case_selection),
                               'fetched_at': (case_selection['selected'] or {}).get('fetched_at'),
                               'download_available': bool(case_selection['selected'])},
            "river_selection": {key: selection[key] for key in ('mode', 'reason_text', 'live_count', 'cache_count', 'unavailable_count', 'alert_count', 'scope_complete')},
            "dispatch_import": ({key: dispatch_import[key] for key in ('import_id', 'file_name', 'metadata', 'imported_at', 'coverage', 'warnings')}
                                if dispatch_import else None),
            "warnings": ([meta.get('fallback_reason') or '看板資料未取得，僅建立章節骨架。'] if state['layout_board_unavailable'] else [])
                        + snapshot.get("warnings", []) + selection['warnings']
                        + [warning for s in state['layout_weather_selection'].values() for warning in s['warnings']]
                        + (dispatch_import['warnings'] if dispatch_import else [])}
