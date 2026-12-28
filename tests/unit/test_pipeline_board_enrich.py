"""正式資料 pipeline 看板補齊測試（全 monkeypatch，不碰網路/檔案）。

驗證重點：
- 白名單合併：只搬 BOARD_MERGE_KEYS；raw_evidence（CWA 氣象）/case_control_summary
  /d_state_vector/compiled_time 絕不被看板資料覆蓋
- meta 三態：db / tsv / none（含 reason；另帶 eocOpen/latestReportAt/warning）
- 開設閘門＝只提醒不阻擋（1150711 拍板）：判閉照樣合併＋meta.warning；
  force 與 on 等價；off 連 loader 都不呼叫
- 任何失敗不 raise、不擋產報
"""
from __future__ import annotations

from backend.services import pipeline_board_enrich as pbe
from backend.services.board_export import EocOpenStatus

# build_state 假回傳：白名單內外的鍵都給，驗證只有白名單被搬
_BOARD_STATE = {
    "run_id": "測試颱風",
    "report_seq": 3,
    "d_state_vector": {"timestamp": "board-ts"},
    "compiled_time": "board-time",
    "work_school": "",
    "raw_evidence": [{"source_type": "CWA_API", "content": {"station_name": "看板站"}}],
    "case_control_summary": "未結案件詳如附件",
    "river_levels": [{"name": "卑南溪", "station": "台東大橋"}],
    "emergency_setup": {"level1": ["臺東市"]},
    "casualty_rows": [{"country": "臺東市", "death": 1}],
    "source_conflicts": [],
    # 預設給出動人車資料，讓既有 happy-path 測試不觸發 EMIC 備援（fetch 會被 _patch_happy 上鎖）
    "equipment_dispatch": [{"鄉鎮市": "臺東市", "消防人": 17, "消防車": 8}],
}


def _live_state():
    return {
        "run_id": "RUN-LIVE",
        "raw_evidence": [{"source_type": "CWA_API", "content": {"station_name": "CWA站"}}],
    }


def _patch_happy(monkeypatch, *, source="db", is_open=True, latest_report_iso=None):
    monkeypatch.delenv("EOC_PIPELINE_BOARD_ENRICH", raising=False)
    monkeypatch.delenv("EOC_EMIC_DISPATCH_FALLBACK", raising=False)
    # 出動人車備援絕不許在測試中真的打 EMIC：預設鎖死，備援測試自行覆蓋
    import backend.services.emic_dispatch as emic_dispatch

    def _no_network(timeout=10):
        raise AssertionError("測試不應真的呼叫 EMIC fetch")

    monkeypatch.setattr(emic_dispatch, "fetch_a3_taitung_total", _no_network)
    monkeypatch.setattr(
        pbe, "load_tables_with_fallback",
        lambda: ({"eventheader": []}, {"source_used": source, "fallback_reason": None}),
    )
    monkeypatch.setattr(
        pbe, "eoc_open_status_from_tables",
        lambda tables, **k: EocOpenStatus(
            is_open=is_open, event_id=27, latest_report_iso=latest_report_iso,
        ),
    )
    monkeypatch.setattr(pbe, "latest_event_seq", lambda tables: ("測試颱風", 3, 27))
    monkeypatch.setattr(
        pbe, "build_state",
        lambda tables, title, seq, header_id=None, **kwargs: dict(_BOARD_STATE),
    )


def test_merges_whitelist_only_and_keeps_live_keys(monkeypatch):
    _patch_happy(monkeypatch)
    state = _live_state()
    original_evidence = state["raw_evidence"]

    meta = pbe.enrich_state_from_board(state)

    assert meta == {"sourceUsed": "db", "event": "測試颱風", "seq": 3, "reason": None,
                    "fallbackReason": None,
                    "eocOpen": True, "latestReportAt": None, "warning": None,
                    "equipmentDispatchEmpty": False, "equipmentDispatchSource": "board",
                    "sourceConflictCount": 0, "requiresHumanReview": False}
    # 白名單有搬
    assert state["river_levels"] == [{"name": "卑南溪", "station": "台東大橋"}]
    assert state["emergency_setup"] == {"level1": ["臺東市"]}
    assert state["casualty_rows"] == [{"country": "臺東市", "death": 1}]
    assert state["source_conflicts"] == []
    # 排除鍵未被動：氣象維持 CWA、案件管制不退化、識別鍵不被蓋
    assert state["raw_evidence"] is original_evidence
    assert "case_control_summary" not in state
    assert "d_state_vector" not in state
    assert "compiled_time" not in state
    assert "work_school" not in state
    assert state["run_id"] == "RUN-LIVE"


def test_meta_reports_tsv_source(monkeypatch):
    _patch_happy(monkeypatch, source="tsv")
    state = _live_state()
    meta = pbe.enrich_state_from_board(state)
    assert meta["sourceUsed"] == "tsv"
    source = next(
        item for item in state["report_sources"]
        if item["source_system"] == "TTFD_BOARD_TSV"
    )
    assert source["source_mode"] == "fallback"
    assert source["fallback_reason"]


def test_gate_closed_still_merges_with_warning(monkeypatch, capsys):
    """1150711 拍板：判閉不再擋合併，改為 meta.warning 提醒＋stderr 記一行。"""
    _patch_happy(monkeypatch, is_open=False,
                 latest_report_iso="2026-07-10T22:28:32+08:00")
    state = _live_state()
    meta = pbe.enrich_state_from_board(state)
    assert meta["sourceUsed"] == "db"
    assert meta["eocOpen"] is False
    assert meta["latestReportAt"] == "2026-07-10T22:28:32+08:00"
    assert "應變中心開設狀態未確認" in meta["warning"]
    assert "2026-07-10T22:28:32+08:00" in meta["warning"]
    assert state["river_levels"] == _BOARD_STATE["river_levels"]  # 照常合併
    assert "應變中心開設狀態未確認" in capsys.readouterr().err  # 異常記 log


def test_gate_closed_without_report_time_still_merges(monkeypatch):
    """判閉且看板連報次時間都解析不到：warning 改註明無報次時間，仍照常合併。"""
    _patch_happy(monkeypatch, is_open=False)
    state = _live_state()
    meta = pbe.enrich_state_from_board(state)
    assert meta["sourceUsed"] == "db"
    assert meta["latestReportAt"] is None
    assert "看板無可解析的報次時間" in meta["warning"]
    assert state["river_levels"] == _BOARD_STATE["river_levels"]


def test_force_mode_equals_on(monkeypatch):
    """閘門已不阻擋，force 保留 back-compat、行為與 on 等價。"""
    _patch_happy(monkeypatch, is_open=False)
    monkeypatch.setenv("EOC_PIPELINE_BOARD_ENRICH", "force")
    state = _live_state()
    meta = pbe.enrich_state_from_board(state)
    assert meta["sourceUsed"] == "db"
    assert meta["eocOpen"] is False  # 判定照樣回報，只是不擋
    assert state["river_levels"] == _BOARD_STATE["river_levels"]


def test_off_mode_never_touches_loader(monkeypatch):
    monkeypatch.setenv("EOC_PIPELINE_BOARD_ENRICH", "off")

    def _boom():
        raise AssertionError("off 模式不應呼叫 loader")

    monkeypatch.setattr(pbe, "load_tables_with_fallback", _boom)
    state = _live_state()
    meta = pbe.enrich_state_from_board(state)
    assert meta == {"sourceUsed": "none", "event": None, "seq": None, "reason": "disabled",
                    "fallbackReason": None,
                    "eocOpen": None, "latestReportAt": None, "warning": None,
                    "equipmentDispatchEmpty": None, "equipmentDispatchSource": None,
                    "sourceConflictCount": 0, "requiresHumanReview": False}
    assert "river_levels" not in state


def test_loader_failure_returns_none_without_raise(monkeypatch):
    monkeypatch.delenv("EOC_PIPELINE_BOARD_ENRICH", raising=False)

    def _db_down():
        raise RuntimeError("db down")

    monkeypatch.setattr(pbe, "load_tables_with_fallback", _db_down)
    # DB 失效也會嘗試 EMIC 備援；此案例固定為所有來源不可用。
    monkeypatch.setattr("backend.services.emic_dispatch.fetch_a3_taitung_total", lambda: None)
    meta = pbe.enrich_state_from_board(_live_state())
    assert meta["sourceUsed"] == "none"
    assert meta["reason"] == "board_data_unavailable"


def test_missing_url_falls_back_to_pure_tsv(monkeypatch):
    _patch_happy(monkeypatch)

    def _no_url():
        raise ValueError("未設定 EOC_BOARD_DB_URL")

    monkeypatch.setattr(pbe, "load_tables_with_fallback", _no_url)
    monkeypatch.setattr(pbe, "load_tables", lambda: {"eventheader": []})
    meta = pbe.enrich_state_from_board(_live_state())
    assert meta["sourceUsed"] == "tsv"
    assert meta["event"] == "測試颱風"


def test_build_state_failure_swallowed(monkeypatch, capsys):
    _patch_happy(monkeypatch)

    def _boom(tables, title, seq, header_id=None, **kwargs):
        raise KeyError("rescue")

    monkeypatch.setattr(pbe, "build_state", _boom)
    state = _live_state()
    meta = pbe.enrich_state_from_board(state)
    assert meta["sourceUsed"] == "none"
    assert meta["reason"].startswith("[INTERNAL_ERROR]")
    assert "KeyError" not in meta["reason"]
    assert "river_levels" not in state
    assert "看板補齊失敗" in capsys.readouterr().err


# ── 出動人車空資料：警告＋EMIC A3 縣級備援（2026-07-20 方案B）─────────

def _patch_empty_dispatch(monkeypatch, **kwargs):
    """happy path 但看板無出動人車列（如巴威 rescue=0 筆）。"""
    _patch_happy(monkeypatch, **kwargs)
    board_state = {k: v for k, v in _BOARD_STATE.items() if k != "equipment_dispatch"}
    monkeypatch.setattr(
        pbe, "build_state",
        lambda tables, title, seq, header_id=None, **kwargs: dict(board_state),
    )


_EMIC_TOTAL = {
    "鄉鎮市": "臺東縣（EMIC）",
    **{field: 0 for field in pbe._DISPATCH_FIELDS},
    "搶救人數": 2, "消防人": 500, "消防車": 215,
    "rpt_time": "2026-07-10T06:12:10",
}


def test_dispatch_empty_emic_hit_fills_county_total(monkeypatch, capsys):
    _patch_empty_dispatch(monkeypatch)
    import backend.services.emic_dispatch as emic_dispatch
    monkeypatch.setattr(
        emic_dispatch, "fetch_a3_taitung_total", lambda timeout=10: dict(_EMIC_TOTAL)
    )
    state = _live_state()
    meta = pbe.enrich_state_from_board(state)
    assert meta["equipmentDispatchEmpty"] is True
    assert meta["equipmentDispatchSource"] == "emic"
    assert "EMIC A3 縣級總量" in meta["warning"]
    assert "補填" in meta["warning"]
    assert state["equipment_dispatch_county_total"]["消防人"] == 500
    assert state["equipment_dispatch_county_total"]["_source"]["source_system"] == "EMIC_A3"
    assert state["equipment_dispatch_county_total"]["_source"]["source_record_id"].startswith(
        "ERA2_A3#臺東縣#"
    )
    assert "equipment_dispatch" not in state
    assert "EMIC A3" in capsys.readouterr().err  # stderr 也記一行
    usage = state["source_usage_records"][0]
    source = usage["source"]
    assert usage["item"] == "equipment_dispatch" and usage["usage"] == "report"
    assert source["source_system"] == "EMIC_A3"
    assert source["source_mode"] == "fallback"
    assert source["source_locator"].endswith("ERA2_A3.json")
    assert "fire_staff" in source["source_field"]
    assert source["source_record_id"].startswith("ERA2_A3#臺東縣#")
    assert source["observation_time"].startswith(_EMIC_TOTAL["rpt_time"])
    assert source["fetched_at"]
    assert "trigger=missing" in source["fallback_reason"]
    assert source["workflow_run_id"] == "RUN-LIVE"


def test_dispatch_empty_emic_miss_warns_all_zero(monkeypatch):
    _patch_empty_dispatch(monkeypatch)
    import backend.services.emic_dispatch as emic_dispatch
    monkeypatch.setattr(emic_dispatch, "fetch_a3_taitung_total", lambda timeout=10: None)
    state = _live_state()
    meta = pbe.enrich_state_from_board(state)
    assert meta["equipmentDispatchEmpty"] is True
    assert meta["equipmentDispatchSource"] == "none"
    assert "柒章將全 0" in meta["warning"]
    assert "equipment_dispatch_county_total" not in state
    assert state["source_degradations"][0]["status"] == "no_source_available"


def test_dispatch_fallback_flag_off_skips_fetch(monkeypatch):
    """EOC_EMIC_DISPATCH_FALLBACK=off：只警告不打 EMIC（_patch_happy 的鎖沒被解開）。"""
    _patch_empty_dispatch(monkeypatch)
    monkeypatch.setenv("EOC_EMIC_DISPATCH_FALLBACK", "off")
    state = _live_state()
    meta = pbe.enrich_state_from_board(state)  # fetch 被鎖，呼叫到會 AssertionError
    assert meta["equipmentDispatchSource"] == "none"
    assert "柒章將全 0" in meta["warning"]


def test_dispatch_warning_appends_to_gate_warning(monkeypatch):
    """時效警告與空資料警告並存時用「；」串接，兩者都要進 meta.warning。"""
    _patch_empty_dispatch(monkeypatch, is_open=False)
    import backend.services.emic_dispatch as emic_dispatch
    monkeypatch.setattr(emic_dispatch, "fetch_a3_taitung_total", lambda timeout=10: None)
    meta = pbe.enrich_state_from_board(_live_state())
    assert "應變中心開設狀態未確認" in meta["warning"]
    assert "；" in meta["warning"]
    assert "人車出動" in meta["warning"]


def test_dispatch_present_never_fetches_emic(monkeypatch):
    """看板有出動人車 → 不觸發備援（_patch_happy 的 fetch 鎖驗證沒被呼叫）。"""
    _patch_happy(monkeypatch)
    state = _live_state()
    meta = pbe.enrich_state_from_board(state)
    assert meta["equipmentDispatchSource"] == "board"
    assert meta["equipmentDispatchEmpty"] is False
    assert "equipment_dispatch_county_total" not in state


def test_dispatch_invalid_uses_same_emic_path_with_distinct_reason(monkeypatch):
    _patch_happy(monkeypatch)
    invalid = dict(_BOARD_STATE)
    invalid["equipment_dispatch"] = [{"鄉鎮市": "臺東市", "消防人": -1}]
    monkeypatch.setattr(
        pbe, "build_state", lambda tables, title, seq, header_id=None, **kwargs: dict(invalid)
    )
    import backend.services.emic_dispatch as emic_dispatch
    monkeypatch.setattr(
        emic_dispatch, "fetch_a3_taitung_total", lambda timeout=10: dict(_EMIC_TOTAL)
    )

    state = _live_state()
    meta = pbe.enrich_state_from_board(state)

    assert meta["equipmentDispatchSource"] == "emic"
    assert state["equipment_dispatch_fallback_trigger"] == "invalid"
    assert state["equipment_dispatch_primary_rejected"][0]["消防人"] == -1
    assert "trigger=invalid" in state["report_sources"][0]["fallback_reason"]


def test_dispatch_stale_uses_emic_with_stale_reason(monkeypatch):
    _patch_happy(monkeypatch)
    stale = dict(_BOARD_STATE)
    stale["compiled_time"] = "2020-01-01T00:00:00+08:00"
    monkeypatch.setattr(
        pbe, "build_state", lambda tables, title, seq, header_id=None, **kwargs: dict(stale)
    )
    import backend.services.emic_dispatch as emic_dispatch
    monkeypatch.setattr(
        emic_dispatch, "fetch_a3_taitung_total", lambda timeout=10: dict(_EMIC_TOTAL)
    )

    state = _live_state()
    meta = pbe.enrich_state_from_board(state)

    assert meta["equipmentDispatchSource"] == "emic"
    assert state["equipment_dispatch_fallback_trigger"] == "stale"
    assert "trigger=stale" in state["report_sources"][0]["fallback_reason"]


def test_existing_emic_candidate_conflict_keeps_board_and_requires_review(monkeypatch):
    _patch_happy(monkeypatch)
    state = _live_state()
    state["emic_equipment_dispatch_county_total"] = dict(_EMIC_TOTAL)

    meta = pbe.enrich_state_from_board(state)

    assert state["equipment_dispatch"] == _BOARD_STATE["equipment_dispatch"]
    assert "equipment_dispatch_county_total" not in state
    assert meta["sourceConflictCount"] == 1
    assert meta["requiresHumanReview"] is True
    conflict = state["source_conflicts"][0]
    assert conflict["topic"] == "equipment_dispatch"
    assert conflict["primary_source"]["source_system"] == "TTFD_BOARD_DB"
    assert conflict["secondary_source"]["source_system"] == "EMIC_A3"
    assert conflict["requires_human_review"] is True


def test_board_and_emic_both_down_degrades_explicitly(monkeypatch):
    monkeypatch.delenv("EOC_PIPELINE_BOARD_ENRICH", raising=False)
    monkeypatch.setattr(
        pbe,
        "_load_tables_best_effort",
        lambda: (None, "none", "OperationalError: board down; TSV missing"),
    )
    import backend.services.emic_dispatch as emic_dispatch
    monkeypatch.setattr(emic_dispatch, "fetch_a3_taitung_total", lambda timeout=10: None)

    state = _live_state()
    meta = pbe.enrich_state_from_board(state)

    assert meta["reason"] == "board_data_unavailable"
    assert meta["equipmentDispatchSource"] == "none"
    assert "柒章將全 0" in meta["warning"]
    assert state["source_degradations"][0]["trigger"] == "source_down"
