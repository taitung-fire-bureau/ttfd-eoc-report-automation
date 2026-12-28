"""正式資料 pipeline 的看板結構表補齊（enrichment）。

為什麼存在：
    首頁「正式資料」產報（run_pipeline.py）只餵 CWA 氣象 + A2 爬蟲災情，
    compose_markdown 依賴的結構化鍵（河川水位/應變中心/撤離收容/傷亡/裝備…）
    只有看板 DB 路徑的 board_export.build_state() 會填 → 十幾個章節渲染成「無/0」骨架。
    本模組在 pipeline 起跑前，把「當前事件最新報次」的結構化鍵合併進 state 補齊章節。

設計原則：
    - 白名單合併：只搬 BOARD_MERGE_KEYS 列出的鍵；氣象（raw_evidence 內的 rain/wind）
      維持 CWA 即時資料，絕不被 DB 覆蓋。
    - 開設閘門＝只提醒、不阻擋（使用者 1150711 拍板）：應變中心判閉/報次過舊時
      **照常合併**，把判定放進 meta（eocOpen/latestReportAt/warning）供首頁提醒與
      run_alarms 落帳。原「判閉不合併」會誤擋正常節奏（二級開設每 6hr 一報，產下
      一報時上一報必然剛超過 6hr）與承辦漏填 citycenter 的事件（如巴威）。日後要
      恢復擋下，board_export 的閘門函式原樣保留可直接接回。
    - 絕不擋產報：任何失敗全吞、回 meta 說明原因，state 維持原樣。

環境旗標 EOC_PIPELINE_BOARD_ENRICH：
    on（預設，未設即 on）｜off（完全停用）｜force（保留 back-compat；閘門已不阻擋，
    行為與 on 等價）。

出動人車空資料因應（2026-07-20 使用者拍板方案B）：
    看板 rescue 表該事件 0 筆時（如巴威），柒章會全 0 且無提示。此後：
    ①一律加白話警告（併入 meta.warning → 首頁 Board 卡＋run_alarms 落帳）；
    ②集中式來源政策允許時嘗試 EMIC A3 縣級總量備援
      （state.equipment_dispatch_county_total，composer 只填合計列並標註來源）。
    EMIC 命中情境罕見（縣資料源頭就是承辦；中央未開設時 EMIC 不存在），
    警告引導承辦回看板補填才是根因解。
"""
from __future__ import annotations

import os
import sys
from datetime import datetime

from backend.utils.public_errors import public_reason
from backend.models.evidence import SourceDescriptor
from backend.services.board_export import (
    build_state,
    eoc_open_status_from_tables,
    latest_event_seq,
    load_tables,
    load_tables_with_fallback,
    make_source_conflict,
)
from backend.services.source_policy import (
    candidate_for,
    emic_dispatch_fallback_enabled,
    fallbacks_of,
    is_invalid,
    is_missing,
    is_stale,
    primary_of,
)
from backend.utils.time_utils import TZ_TAIPEI, now_taipei

# 合併白名單（顯式列名）。刻意排除：
#   raw_evidence          — 含 DB rain/wind 會混進 CWA 即時表；eventdetail 與 A2 爬蟲重複
#   case_control_summary  — 非空會讓 _section_2 把 A2 逐案表退化成單行「詳如附件」
#   d_state_vector        — A4 會算（board 版只有 timestamp，蓋掉會毀 A4 輸出）
#   run_id / report_seq   — 正式路徑自有
#   compiled_time         — live 報告彙整時間應為 now（composer 缺鍵時本就 fallback now）
#   work_school           — board 版恆空字串，干擾官話 fallback
BOARD_MERGE_KEYS: tuple[str, ...] = (
    "equipment_dispatch",
    "emergency_setup",
    "river_levels",
    "debris_flow",
    "evacuation_rows",
    "shelter_rows",
    "casualty_rows",
    "climbing_liaison",
    "fisher_relocation",
    "flooding",
    "water_facility",
    "electricity",
    "traffic_incidents",
    "traffic_summary",
    "power_ft",
    "power_unit",
    "summary_power",
    "summary_casualty",
    "summary_river",
    "summary_shelter",
    "warning_zone",
    "source_conflicts",
    # 數值格精確來源：key=report table/row/column，value=DB table/row id/field。
    "_value_source_registry",
)


def board_enrich_mode() -> str:
    """讀 EOC_PIPELINE_BOARD_ENRICH → 'on'（預設）| 'off' | 'force'。未知值視為 on。

    閘門改「只提醒、不阻擋」後 force 與 on 行為等價；保留接受此值以免既有環境設定報錯。
    """
    value = (os.getenv("EOC_PIPELINE_BOARD_ENRICH") or "on").strip().lower()
    if value in {"off", "force"}:
        return value
    return "on"


_DISPATCH_FIELDS = (
    "受困人數", "搶救人數", "送水次",
    "消防人", "消防車", "義消人", "義消車", "民間人", "民間車",
    "警察人", "警察車", "義警人", "義警車", "民防人", "民防車",
    "國軍人", "國軍車", "海巡人", "海巡車",
)
_BOARD_RESCUE_FIELDS = (
    "trapped", "rescues", "water_supplies",
    "fire1_p", "fire1_c", "fire2_p", "fire2_c", "rescue_p", "rescue_c",
    "police1_p", "police1_c", "police2_p", "police2_c", "folk_p", "folk_c",
    "army_p", "army_c", "other",
)


def _valid_equipment_county_total(value: object) -> bool:
    """EMIC 合計必須 19 欄齊全且皆為非負數，缺欄不得被補成有來源的 0。"""
    if not isinstance(value, dict):
        return False
    for field in _DISPATCH_FIELDS:
        if field not in value or isinstance(value.get(field), bool):
            return False
        try:
            if float(value.get(field)) < 0:
                return False
        except (TypeError, ValueError):
            return False
    return True


def _as_datetime(value, fallback: datetime) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return fallback
    else:
        return fallback
    return parsed.replace(tzinfo=TZ_TAIPEI) if parsed.tzinfo is None else parsed


def _append_source_usage(state: dict, item: str, source: SourceDescriptor, usage: str) -> dict:
    descriptor = source.to_dict()
    report_sources = state.setdefault("report_sources", [])
    if descriptor not in report_sources:
        report_sources.append(descriptor)
    state.setdefault("source_usage_records", []).append({
        "item": item,
        "usage": usage,
        "source": descriptor,
    })
    return descriptor


def _dispatch_total(rows: list[dict]) -> dict[str, int]:
    return {
        field: sum(int(float(row.get(field) or 0)) for row in rows)
        for field in _DISPATCH_FIELDS
    }


def _board_dispatch_source(
    state: dict,
    *,
    source_used: str,
    fallback_reason: str | None,
    observation_time,
    event: str | None,
    seq: int | None,
) -> SourceDescriptor:
    candidate = candidate_for("equipment_dispatch", runtime_id=source_used) or primary_of(
        "equipment_dispatch"
    )
    fetched_at = now_taipei()
    reason = fallback_reason
    if candidate.source_mode == "fallback" and not reason:
        reason = "trigger=source_down; primary=TTFD_BOARD_DB; fallback=TTFD_BOARD_TSV"
    return SourceDescriptor(
        source_system=candidate.source_system,
        source_mode=candidate.source_mode,
        source_locator=candidate.locator,
        source_field=",".join(_BOARD_RESCUE_FIELDS),
        source_record_id=f"rescue#{event or 'unknown'}#report-{seq or 0}",
        observation_time=_as_datetime(observation_time, fetched_at),
        fetched_at=fetched_at,
        fallback_reason=reason,
        workflow_run_id=str(state.get("run_id") or ""),
    )


def _emic_dispatch_source(state: dict, county_total: dict, fallback_reason: str) -> SourceDescriptor:
    from backend.services.emic_dispatch import A3_SOURCE_FIELDS, EMIC_A3_URL

    candidate = candidate_for("equipment_dispatch", runtime_id="emic") or fallbacks_of(
        "equipment_dispatch"
    )[-1]
    fetched_at = now_taipei()
    rpt_time = county_total.get("rpt_time")
    return SourceDescriptor(
        source_system=candidate.source_system,
        source_mode=candidate.source_mode,
        source_locator=EMIC_A3_URL,
        source_field=",".join(A3_SOURCE_FIELDS),
        source_record_id=f"ERA2_A3#臺東縣#{rpt_time or fetched_at.isoformat()}",
        observation_time=_as_datetime(rpt_time, fetched_at),
        fetched_at=fetched_at,
        fallback_reason=fallback_reason,
        workflow_run_id=str(state.get("run_id") or ""),
    )


_TRIGGER_LABELS = {
    "missing": "缺漏",
    "invalid": "無效",
    "stale": "逾時",
    "source_down": "來源失效",
}


def _fallback_reason(trigger: str) -> str:
    return (
        f"trigger={trigger}; item=equipment_dispatch; primary=TTFD_BOARD_DB; "
        f"reason=主來源{_TRIGGER_LABELS.get(trigger, trigger)}"
    )


def _apply_equipment_dispatch_fallback(
    state: dict,
    *,
    source_used: str = "db",
    board_fallback_reason: str | None = None,
    observation_time=None,
    event: str | None = None,
    seq: int | None = None,
    source_down: bool = False,
) -> tuple[bool, str | None, str | None]:
    """看板出動人車為空時的警告＋EMIC A3 縣級備援。

    回傳 (empty, source, warning)：
    - 看板有料 → (False, "board", None)。
    - 空＋EMIC 拿到臺東列 → county_total 入 state、(True, "emic", 警告)。
    - 空＋EMIC 沒料/旗標關 → (True, "none", 警告)。
    """
    board_rows = state.get("equipment_dispatch")
    trigger = "source_down" if source_down else None
    if trigger is None and is_missing(board_rows):
        trigger = "missing"
    elif trigger is None and is_invalid(board_rows, "equipment_dispatch"):
        trigger = "invalid"
    elif trigger is None and is_stale(observation_time, "equipment_dispatch"):
        trigger = "stale"

    # 看板正常時絕不打 EMIC；若上游已提供 EMIC 值，只做雙源勾稽並保留看板正文。
    if trigger is None:
        board_source = _board_dispatch_source(
            state,
            source_used=source_used,
            fallback_reason=board_fallback_reason,
            observation_time=observation_time,
            event=event,
            seq=seq,
        )
        board_descriptor = _append_source_usage(
            state, "equipment_dispatch", board_source, "report"
        )
        comparison = state.get("emic_equipment_dispatch_county_total")
        if _valid_equipment_county_total(comparison):
            emic_source = _emic_dispatch_source(
                state,
                comparison,
                "trigger=conflict_check; item=equipment_dispatch; primary=TTFD_BOARD_DB",
            )
            emic_descriptor = _append_source_usage(
                state, "equipment_dispatch", emic_source, "comparison"
            )
            board_total = _dispatch_total(board_rows)
            emic_total = {field: int(float(comparison.get(field) or 0)) for field in _DISPATCH_FIELDS}
            state["equipment_dispatch_emic_comparison"] = comparison
            if board_total != emic_total:
                state.setdefault("source_conflicts", []).append(make_source_conflict(
                    "equipment_dispatch",
                    "出動人車裝備縣級合計",
                    board_total,
                    emic_total,
                    primary_source=board_descriptor,
                    secondary_source=emic_descriptor,
                ))
        return False, "board", None

    state["equipment_dispatch_fallback_trigger"] = trigger
    if not is_missing(board_rows):
        state["equipment_dispatch_primary_rejected"] = board_rows
    state.pop("equipment_dispatch", None)

    county_total = state.get("emic_equipment_dispatch_county_total")
    if emic_dispatch_fallback_enabled():
        if not _valid_equipment_county_total(county_total):
            from backend.services.emic_dispatch import fetch_a3_taitung_total

            county_total = fetch_a3_taitung_total()
    if _valid_equipment_county_total(county_total):
        reason = _fallback_reason(trigger)
        source = _emic_dispatch_source(state, county_total, reason)
        descriptor = _append_source_usage(state, "equipment_dispatch", source, "report")
        # 合計列本身也要攜帶來源；只記在 report_sources 會讓精確欄位契約
        # 找不到這 8 個數值對應的 EMIC record/field。
        state["equipment_dispatch_county_total"] = {
            **county_total,
            "_source": descriptor,
        }
        warning = (
            f"看板人車出動資料{_TRIGGER_LABELS[trigger]}，"
            "柒章合計已改用 EMIC A3 縣級總量"
            "（僅合計列，鄉鎮明細為 0）；若實際有出動請至看板「人車出動」補填"
        )
        return True, "emic", warning
    warning = (
        f"看板人車出動資料{_TRIGGER_LABELS[trigger]}"
        "（EMIC 亦無有效臺東資料），柒章將全 0；"
        "若實際有出動請至看板「人車出動」補填"
    )
    state.setdefault("source_degradations", []).append({
        "item": "equipment_dispatch",
        "trigger": trigger,
        "status": "no_source_available",
        "warning": warning,
    })
    return True, "none", warning


def _load_tables_best_effort() -> tuple[dict | None, str, str | None]:
    """依 registry 執行 DB→TSV；缺 URL保留既有純 TSV 路徑。"""
    primary = primary_of("board_tables")
    tsv = fallbacks_of("board_tables")[0]
    try:
        tables, meta = load_tables_with_fallback()
        return (
            tables,
            meta.get("source_used") or primary.runtime_id,
            meta.get("fallback_reason"),
        )
    except ValueError:
        # 未設 EOC_BOARD_DB_URL（設定缺席不是 failover）→ 退純 TSV 快照
        try:
            return (
                load_tables(),
                tsv.runtime_id,
                "設定缺少 EOC_BOARD_DB_URL；正式 pipeline 沿用既有純 TSV 快照路徑",
            )
        except Exception:
            return None, "none", "看板 DB 設定缺漏且 TSV 快照不可用"
    except Exception:
        return None, "none", "看板 DB 與 TSV 來源皆失效"


def enrich_state_from_board(state: dict) -> dict:
    """把看板最新事件最新報次的結構化鍵合併進 pipeline state（就地修改）。

    回傳 meta：{"sourceUsed": "db"|"tsv"|"none", "event", "seq", "reason",
               "eocOpen", "latestReportAt", "warning",
               "equipmentDispatchEmpty", "equipmentDispatchSource"}。
    - eocOpen：開設閘門判定（bool；未判定到為 None）。
    - latestReportAt：看板最新報次時間（ISO 8601；無法解析為 None）。
    - warning：白話提醒字串（時效與出動人車空資料共用，「；」串接；
      僅供首頁提醒與 run_alarms 落帳，照常合併不擋產報）。
    - equipmentDispatchEmpty：看板出動人車是否為空（未合併到為 None）。
    - equipmentDispatchSource："board"｜"emic"（縣級備援）｜"none"（兩邊皆無）。
    - fallbackReason：DB→TSV 或全來源失效的實際原因。
    - sourceConflictCount / requiresHumanReview：EMIC 勾稽衝突摘要。
    任何失敗都吞掉 → sourceUsed="none"，絕不 raise、不擋產報。
    """
    none_meta = {
        "sourceUsed": "none", "event": None, "seq": None, "reason": None,
        "fallbackReason": None,
        "eocOpen": None, "latestReportAt": None, "warning": None,
        "equipmentDispatchEmpty": None, "equipmentDispatchSource": None,
        "sourceConflictCount": 0, "requiresHumanReview": False,
    }
    try:
        mode = board_enrich_mode()
        if mode == "off":
            return {**none_meta, "reason": "disabled"}

        tables, source, fallback_reason = _load_tables_best_effort()
        if tables is None:
            dispatch_empty, dispatch_source, warning = _apply_equipment_dispatch_fallback(
                state,
                source_used="none",
                board_fallback_reason=fallback_reason,
                source_down=True,
            )
            if warning:
                print(f"[pipeline_board_enrich] {warning}", file=sys.stderr)
            return {
                **none_meta,
                "reason": "board_data_unavailable",
                "fallbackReason": fallback_reason,
                "warning": warning,
                "equipmentDispatchEmpty": dispatch_empty,
                "equipmentDispatchSource": dispatch_source,
            }

        # 開設閘門：只提醒、不阻擋（使用者 1150711 拍板；緣由見模組 docstring）。
        status = eoc_open_status_from_tables(tables)
        eoc_open = bool(status.is_open)
        latest_report_at = status.latest_report_iso
        warning = None
        if not eoc_open:
            warning = (
                "應變中心開設狀態未確認"
                + (f"（看板最新報次：{latest_report_at}）" if latest_report_at
                   else "（看板無可解析的報次時間）")
                + "；已照常合併看板資料，請確認資料時效"
            )
            print(f"[pipeline_board_enrich] {warning}", file=sys.stderr)

        latest = latest_event_seq(tables)
        if latest is None:
            return {**none_meta, "reason": "no_event_or_report"}
        title, seq, header_id = latest

        board_state = build_state(
            tables, title, seq, header_id=header_id,
            source_system="TTFD_BOARD_DB" if source == "db" else "TTFD_BOARD_TSV",
            source_mode="primary" if source == "db" else "fallback",
            # 不把含帳密的 EOC_BOARD_DB_URL 寫進 sidecar/ledger。
            source_locator="TTFD disaster dashboard DB" if source == "db"
            else "board_export/*.txt",
            workflow_run_id=str(state.get("run_id") or ""),
        )
        for key in BOARD_MERGE_KEYS:
            if key in board_state:
                state[key] = board_state[key]

        # 出動人車空資料：警告＋（旗標開時）EMIC A3 縣級備援
        dispatch_empty, dispatch_source, dispatch_warning = (
            _apply_equipment_dispatch_fallback(
                state,
                source_used=source,
                board_fallback_reason=fallback_reason,
                observation_time=board_state.get("compiled_time"),
                event=title,
                seq=seq,
            )
        )
        if dispatch_warning:
            print(f"[pipeline_board_enrich] {dispatch_warning}", file=sys.stderr)
            warning = f"{warning}；{dispatch_warning}" if warning else dispatch_warning

        conflicts = state.get("source_conflicts") or []
        requires_review = any(
            isinstance(conflict, dict) and conflict.get("requires_human_review")
            for conflict in conflicts
        )
        return {
            "sourceUsed": source, "event": title, "seq": seq, "reason": None,
            "fallbackReason": fallback_reason,
            "eocOpen": eoc_open, "latestReportAt": latest_report_at, "warning": warning,
            "equipmentDispatchEmpty": dispatch_empty,
            "equipmentDispatchSource": dispatch_source,
            "sourceConflictCount": len(conflicts),
            "requiresHumanReview": requires_review,
        }
    except Exception as exc:  # 補齊失敗不得擋產報：如實回報原因後放行
        print(
            f"[pipeline_board_enrich] 看板補齊失敗，維持原 state 續跑"
            f"（{type(exc).__name__}: {exc}）",
            file=sys.stderr,
        )
        return {**none_meta, "reason": public_reason(exc)}
