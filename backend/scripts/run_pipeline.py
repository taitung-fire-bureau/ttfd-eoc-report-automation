"""
首頁「產生報告」走完整工作流的後端腳本（Phase 3 + Phase 4 串流）。

吃首頁已採集的 data（rainfall/wind/disasters），依序實跑：
    A3 異常稽核 → A4 情境管理(含真實向量嵌入) → Format Gate → A5 草擬 → Agent B 評分
回傳真實的 d_state / format_gate / draft / scorecard（不再 mock）。

由 dashboard/pages/api/run-pipeline.js 以 stdin 餵 JSON 啟動。
**串流契約**：stdout 為 NDJSON（一行一個 JSON 事件），每跑完一節點即時 flush：
    {"event":"stage","stage":"A4","status":"running"}
    {"event":"stage","stage":"A4","status":"done","evidenceChunkCount":5}
    ... Format Gate / A5 / Agent B ...
    {"event":"result","result":{...完整結果...}}   ← 最後一行
這讓首頁能邊收邊「依序點亮」各 agent 卡（Phase 4 目標 B：真實進度）。

執行環境：
- HF_HUB_OFFLINE=1：A4 用已快取的嵌入模型，避開公司網路 SSL 檢查（本檔預設帶上）。
- OLLAMA_MODEL=gemma4:12b：A5/AgentB 用；預設 llama3.2 在本機不存在，故本檔預設改它。
  （真實程序 env 已設 OLLAMA_MODEL 時以 env 為準；payload.ollamaModel 可再覆寫。）
"""
from __future__ import annotations

import json
import locale
import os
import sys
from pathlib import Path

# ── 環境預設：必須在 import 任何 backend 模組（會觸發 settings/load_dotenv）之前 ──
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("OLLAMA_MODEL", "gemma4:12b")

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.utils.public_errors import public_error, public_reason
from backend.utils.logging_config import configure_logging  # noqa: E402


def _read_json() -> dict:
    # 注意（Windows 開發備忘）：dashboard 以「管線」餵 stdin（async spawn + child.stdin），
    # 管線模式正常。若用「檔案重導向」（python run_pipeline.py < file）在本機 CLI 測試，
    # A5 的 Ollama httpx 呼叫會卡死——Windows 檔案重導向 stdin × torch × socket 的環境怪異，
    # 不影響 dashboard（管線）路徑。CLI 測試請改用 `cat file | python run_pipeline.py`。
    raw = sys.stdin.buffer.read()
    for encoding in ("utf-8", locale.getpreferredencoding(False), "cp950"):
        try:
            return json.loads(raw.decode(encoding))
        except (UnicodeDecodeError, LookupError):
            continue
    raise UnicodeDecodeError("utf-8", raw, 0, len(raw), "unable to decode stdin payload")


def _emit_line(event: dict) -> None:
    """把一個事件以 NDJSON 寫到 stdout 並立即 flush（串流給前端）。"""
    sys.stdout.buffer.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
    sys.stdout.flush()


def _chunk_digest(chunks: list) -> list:
    """只回傳 chunk 摘要（去掉 384 維向量，避免 stdout 過大）。"""
    return [
        {
            "evidence_id": c.get("evidence_id", ""),
            "source_type": c.get("source_type", ""),
            "content_summary": c.get("content_summary", ""),
        }
        for c in (chunks or [])
    ]


def _record_board_alarm_if_needed(run_id: str, board_meta: dict) -> None:
    """看板補齊有時效警告時落 run_alarms（EOC_RUN_LEDGER=on 才寫；失敗不擋產報）。

    旗標判斷比照 workflow_runtime._run_ledger_enabled；record_alarm 為獨立 INSERT，
    不依賴 reports 表既有列，故 run_pipeline 路徑可直接落帳。
    """
    warning = (board_meta or {}).get("warning")
    if not warning:
        return
    if (os.getenv("EOC_RUN_LEDGER") or "off").strip().lower() not in {"on", "1", "true", "yes"}:
        return
    try:
        from backend.services import report_store

        detail = (
            f"{warning}｜event={board_meta.get('event')}｜seq={board_meta.get('seq')}"
            f"｜sourceUsed={board_meta.get('sourceUsed')}"
        )
        report_store.record_alarm(
            run_id, "Board", "board_stale_merge", severity="P3", detail=detail,
        )
    except Exception as exc:  # 帳本失效不得擋產報
        print(f"[run_pipeline] board 警示落帳失敗（不擋產報）：{exc}", file=sys.stderr)


def _record_sources_if_enabled(run_id: str, state: dict) -> None:
    """EOC_RUN_LEDGER=on 時把來源摘要寫進 run_steps.payload；失敗不擋產報。"""
    if (os.getenv("EOC_RUN_LEDGER") or "off").strip().lower() not in {"on", "1", "true", "yes"}:
        return
    try:
        from backend.services import report_store

        summary = report_store.build_source_summary(state)
        if summary:
            report_store.record_step(
                run_id, "source_provenance", status="ok", payload=summary
            )
    except Exception as exc:  # 帳本失效不得擋產報
        print(f"[run_pipeline] 來源摘要落帳失敗（不擋產報）：{exc}", file=sys.stderr)


def _record_source_usage_if_enabled(run_id: str, state: dict) -> None:
    """把每筆實際採用／勾稽來源的完整 SourceDescriptor 寫入 run_steps.payload。"""
    if (os.getenv("EOC_RUN_LEDGER") or "off").strip().lower() not in {"on", "1", "true", "yes"}:
        return
    try:
        from backend.services import report_store

        for index, usage in enumerate(state.get("source_usage_records") or [], start=1):
            if not isinstance(usage, dict) or not isinstance(usage.get("source"), dict):
                continue
            report_store.record_step(
                run_id,
                f"source_usage:{usage.get('item') or 'unknown'}:{index}",
                status="ok",
                payload=usage,
            )
    except Exception as exc:  # 帳本失效不得擋產報
        print(f"[run_pipeline] 實際來源落帳失敗（不擋產報）：{exc}", file=sys.stderr)


def _seed_weather_degradations(state: dict, data: dict) -> list:
    """把首頁的氣象備援狀態還原成 `source_degradations`（DEVLOG-059 補強）。

    氣象備援在本路徑由 Node 端（`/api/data`）判定，降級事件原本止於畫面 badge，
    帳本一筆都沒有——差距表 C32「備援切換可稽核」在本路徑對氣象並不成立。
    還原後 `_record_source_alarms_if_enabled` 會與 LangGraph 路徑一樣落 E012／E011。

    ⚠ 一律合併既有內容再寫：稍後 `pipeline_board_enrich` 也會 append EMIC 的降級記錄，
    直接指派會把它洗掉（同 A1 那個坑）。
    """
    from backend.services.dashboard_payload import weather_degradations_from_data_status

    records = weather_degradations_from_data_status(data)
    if records:
        state["source_degradations"] = (
            list(state.get("source_degradations") or []) + records
        )
        _seed_weather_active_errors(state, records)
    return records


# 需要人工確認的降級狀態。`fallback_used`（備援命中且在新鮮度門檻內）刻意不列入——
# 路徑甲對它是 E012／P3「記錄不阻擋」，列進來會讓每次自動備援都攔人。
_DEGRADATION_STATUS_REQUIRING_HUMAN = frozenset({"fallback_stale", "no_source_available"})


def _seed_weather_active_errors(state: dict, records: list) -> list:
    """把需人工確認的氣象降級轉成 P2 `active_errors`（E011），與路徑甲同碼同嚴重度。

    ⚠ 這是階段 7 失敗注入 S05 實測出來的缺口：
    降級原本只寫進 `source_degradations`（→ run_alarms），而
    `_human_confirmation_reasons()` 只讀 `active_errors`，結果「畫面看得到過期備援的
    紅標與警語，流程卻不攔人」；路徑甲（`a1_cwa_agent`）則會發 E011 轉人工——
    同一情境兩條路徑後果不一致。

    ⚠ 一律合併既有內容再寫（同 `source_degradations` 那個坑）。
    """
    from backend.isa.primitives import create_error

    errors = [
        create_error(
            "E011", "P2",
            r.get("warning") or f"{r.get('item')} 氣象來源降級，請人工確認",
        )
        for r in records
        if isinstance(r, dict) and r.get("status") in _DEGRADATION_STATUS_REQUIRING_HUMAN
    ]
    if errors:
        state["active_errors"] = list(state.get("active_errors") or []) + errors
    return errors


def _apply_node_output(state: dict, out: dict) -> dict:
    """把節點輸出併回 state；`active_errors` 一律用**加法**而非覆寫。

    ⚠ 這是路徑乙獨有的坑。LangGraph 的 state schema 把 `active_errors` 宣告成
    `Annotated[list, operator.add]`，所以 A3／A5／Agent B 一律**只回傳本次新增**的錯誤，
    上游錯誤由 reducer 自動保留。路徑乙的 state 是純 dict、沒有 reducer，
    直接 `state.update(out)` 會把上游整個洗掉——氣象過期備援的 E011 就是這樣消失的
    （階段 7 失敗注入 S05）。

    同檔「數值來源檢核」與「驗證錯誤」兩處本來就是明寫加法；這個 helper 把
    `state.update()` 那幾處也統一成同樣語意，避免下次再有人新增節點時重犯。
    """
    if not isinstance(out, dict):
        return state
    existing = list(state.get("active_errors") or [])
    new_errors = out.get("active_errors")
    state.update(out)
    if new_errors is not None:
        state["active_errors"] = existing + list(new_errors)
    return state


def _record_check_alarms_if_enabled(run_id: str, step_name: str, state: dict) -> None:
    """把固定規則與 AI 品質的警示落 run_alarms（DEVLOG-060）。

    ⚠ 這條路徑原本**只**落 source_conflicts / source_degradations——
    A3 的 active_errors（含 E009／E010 跨報異常）、Format Gate 失敗、
    Agent B 判決全都產生了卻一筆都沒進帳本，事後在 `report_history.py` 查不到。
    業務單位裁示「照樣跑，但警告要大聲且留紀錄」，這裡補的就是「留紀錄」那半。
    """
    if (os.getenv("EOC_RUN_LEDGER") or "off").strip().lower() not in {"on", "1", "true", "yes"}:
        return
    try:
        from backend.services import report_store

        report_store.record_state_alarms(
            run_id,
            step_name,
            {
                "active_errors": state.get("active_errors") or [],
                "format_gate_verdict": state.get("format_gate_verdict"),
                "format_gate_passed": state.get("format_gate_passed"),
                "format_gate_failures": state.get("format_gate_failures") or [],
                "cross_report_skips": state.get("cross_report_skips") or [],
                "logic_check_results": state.get("logic_check_results") or [],
                "scorecard": state.get("scorecard"),
                "value_provenance_summary": state.get("value_provenance_summary"),
            },
        )
    except Exception as exc:  # 帳本失效不得擋產報
        print(f"[run_pipeline] 檢查警示落帳失敗（不擋產報）：{exc}", file=sys.stderr)


# W4 移除 `_record_values_if_enabled`：它把 `state["value_provenance"]` 寫進
# `report_values`，而下一行呼叫的 `validate_numeric_report()` 收到的正是同一份清單
# （`provenance_records=state.get("value_provenance")`），並且**無條件**寫同一張表、
# 同一個 run_id。兩處寫同一份資料，只有一處掛在旗標後面——留著它只會讓人以為
# 「旗標關著就沒有數值帳本」，而那是錯的。正式寫入端在 `numeric_validation.py`。


def _record_stopped_report_if_enabled(
    run_id: str, payload: dict, state: dict, stopped_at: str, reasons: list | None = None,
) -> None:
    """流程沒跑到草稿就停了——**這一列還是要寫**（W1）。

    路徑乙（本檔）從來不寫 `reports` 那一列：成功時是 `numeric_validation`
    順手寫的（`status='awaiting_review'`），而它在 A5 之後才跑。所以
    Format Gate 擋下或 A5 產不出草稿時，帳本上完全沒有這一報的痕跡——
    `run_metrics` 記得到耗時，`reports` 卻查無此報，兩本帳對不起來。

    失敗的產報也是一次產報（業務單位裁示 2）。這裡補上那一列，
    `status='stopped'` 並把停在哪裡寫進 payload。

    沿用既有慣例：受 `EOC_RUN_LEDGER` 控制、寫入失敗只記 stderr 不擋產報。
    """
    if (os.getenv("EOC_RUN_LEDGER") or "off").strip().lower() not in {"on", "1", "true", "yes"}:
        return
    try:
        from backend.services import report_store

        event = payload.get("eventName") or state.get("event_name")
        report_store.upsert_report(
            run_id,
            event=event,
            event_key=event,
            report_seq=payload.get("reportSeq"),
            status="stopped",
            payload={
                "stoppedAt": stopped_at,
                "formatGateFailures": (state.get("format_gate_failures") or [])[:20],
                "humanConfirmationReasons": (reasons or [])[:20],
            },
        )
        report_store.record_step(run_id, f"stopped:{stopped_at}", status="stopped")
    except Exception as exc:  # 帳本失效不得擋產報
        print(f"[run_pipeline] 失敗產報落帳失敗（不擋產報）：{exc}", file=sys.stderr)


def _record_draft_manifest(run_id: str, state: dict, draft: dict, report_seq) -> dict | None:
    """把 A5 剛產出的草稿存成伺服器端不可變紀錄（階段 7 P0-A）。

    **無條件寫入**，不看 `EOC_RUN_LEDGER`——這不是營運觀測資料，是核可的前提：
    沒有它，核可就無從判斷「要蓋章的這份內容是不是本系統產出的」。
    比照 `validate_numeric_report` 的既有慣例（正式數值帳本也是無條件寫）。

    寫入失敗**不擋產報**（草稿照樣給承辦人看），但後續核可會因為查無草稿清單
    而被 fail-closed 擋下——這正是我們要的方向：寧可多走一次產報，
    也不要蓋一份來歷不明的章。
    """
    body = (draft or {}).get("body")
    if not isinstance(body, str) or not body.strip():
        return None
    try:
        from backend.services import draft_manifest

        manifest = draft_manifest.record_draft(
            run_id,
            body,
            report_seq=report_seq,
            event=state.get("event_name"),
            sources=state.get("report_sources"),
            value_summary=state.get("value_provenance_summary"),
            freshness_warnings=([v for v in state.get("format_gate_violations", [])
                                 if v.get("requires_confirmation")]
                                + [e for e in state.get("active_errors", [])
                                   if str(e.get("code", "")).startswith("SHEET-DISPATCH-")
                                   and not e.get("resolved")]),
        )
        from backend.services.revision_validation import save_context
        save_context(run_id, state, body)
        return manifest
    except Exception as exc:  # 產報不因帳本問題中斷
        print(f"[run_pipeline] 草稿清單落帳失敗（不擋產報，但之後不得核可）：{exc}",
              file=sys.stderr)
        return None


def _register_validation_version(
    payload: dict, run_id: str, state: dict, draft: dict,
    *, started_at: str, completed_at: str, report_seq=None,
) -> dict | None:
    """把這次正式產報的草稿登錄成平行驗證的「AI 版」（階段 9 要求 3、4）。

    只有呼叫端明確帶 `validationRunId` 時才動作——平行驗證是刻意發起的活動，
    不是每次產報的副作用。帶了就一定要記，而且**開始／完成時間用的是這次產報
    真正的時間**（`collectionStartedAt` → 草稿完成），不是事後補的估計值。

    這是本階段「必須接入正式 workflow」的接點：路徑乙是承辦人實際在用的那條，
    平行驗證的 AI 那一邊如果只能靠另一支腳本另外產一份，比的就不是正式產報的產物。

    **事件與報次一律宣告出去**（階段 9 外部程式審查 H-03）：`register_version` 會
    拿它們跟這次驗證鎖定的值核對，對不上就拒絕登錄。少了這一步，可以把 B 事件
    第二報的產報掛進 A 事件第一報的驗證，而報告照樣宣稱兩端用同一份鎖定資料。

    **登錄失敗時要留下痕跡**（階段 9 外部程式審查 H-05）：先前只寫 stderr 就回
    `None`，於是那次驗證會「沒有 AI 版、沒有比對」，摘要卻仍列出它——文件所稱的
    「會落成不可比」根本沒有實作。現在改成失敗後補登一筆 `presence='absent'`
    的版本並附上失敗原因，讓缺席是**帳上的事實**而不是一個空白。
    兩次都失敗時回傳 `status='registration_failed'`，呼叫端與前端看得到。
    產報一律不中斷。
    """
    validation_run_id = payload.get("validationRunId")
    if not validation_run_id:
        return None
    body = (draft or {}).get("body")
    if not isinstance(body, str) or not body.strip():
        return None

    from backend.services import parallel_validation

    variant = payload.get("validationVariant") or "pipeline"
    binding = {
        "event_key": payload.get("eventName") or state.get("event_name"),
        "report_seq": report_seq,
    }
    try:
        version_id = parallel_validation.register_version(
            validation_run_id,
            side=parallel_validation.SIDE_AI,
            variant=variant,
            label="正式產報流程（run_pipeline）產出的草稿",
            author_kind=parallel_validation.AUTHOR_SYSTEM,
            content=body,
            started_at=started_at,
            completed_at=completed_at,
            run_id=run_id,
            source_ref=f"run_pipeline:{run_id}",
            **binding,
        )
        return {
            "validationRunId": validation_run_id,
            "versionId": version_id,
            "status": "registered",
        }
    except Exception as exc:  # noqa: BLE001 — 驗證登錄失敗不得讓產報中斷
        print(
            f"[run_pipeline] 平行驗證版本登錄失敗（不擋產報）：{exc}",
            file=sys.stderr,
        )
        try:
            parallel_validation.register_version(
                validation_run_id,
                side=parallel_validation.SIDE_AI,
                variant=f"{variant}-failed",
                presence=parallel_validation.PRESENCE_ABSENT,
                # 業務說明與報次編號留在證據帳上；例外原文只寫上方的 stderr 日誌。
                absent_reason=(
                    f"正式產報 {run_id} 的草稿登錄失敗，AI 版未入帳：{public_reason(exc)}"
                ),
                author_kind=parallel_validation.AUTHOR_SYSTEM,
                run_id=run_id,
                source_ref=f"run_pipeline:{run_id}",
                **binding,
            )
        except Exception as inner:  # noqa: BLE001
            print(
                f"[run_pipeline] 連缺席版本都登錄不進去（該次驗證帳上將完全沒有"
                f"這次產報的痕跡）：{inner}",
                file=sys.stderr,
            )
            return {
                "validationRunId": validation_run_id,
                "versionId": None,
                "status": "registration_failed",
                "reason": public_reason(exc),
            }
        return {
            "validationRunId": validation_run_id,
            "versionId": None,
            "status": "registered_absent",
            "reason": public_reason(exc),
        }


def _audit_rule_block(run_id: str, stage: str, errors, *, blocked: bool, sink=None) -> None:
    """階段 6：把這一關的攔截結果寫進防竄改稽核帳本（無條件，不看 EOC_RUN_LEDGER）。

    與 `_record_check_alarms_if_enabled`（run_alarms 表）**刻意並存、不合併**：
    - `run_alarms` 是可查詢的營運視圖，預設關閉（旗標），可被 UPDATE。
    - 稽核帳本是 append-only hash chain，任何一筆被改動當場驗得出來，所以要求 8
      指名的五類事件必須進這裡。兩者資料重疊是刻意的冗餘，不是重複實作。

    帳本寫入失敗不擋產報（`audit_events` 內部已 `logger.error`，不靜默）。

    `sink`（階段 8）：同一次呼叫順手把「這一關跑了、有沒有攔到」收進成效量測的清單。
    刻意共用這個既有的呼叫點而不另外插四行——四關各補一行，遲早會漏掉一關，
    而漏掉的那一關在報表上會長得跟「這關從來沒攔過」一模一樣。
    """
    from backend.services import audit_events

    audit_events.record_rule_check(run_id, stage, errors or [], blocked=blocked)
    if sink is not None:
        sink.append({"stage": stage, "blocked": bool(blocked), "errors": list(errors or [])})


def _human_confirmation_reasons(state: dict) -> list:
    """匯出「需要人工確認」的理由清單（P1／P2 未解除的異常）。

    業務單位裁示：路徑乙照樣跑完、照樣產草稿，但警告要大聲。這是「大聲」那半——
    回傳結果帶上明確理由，前端據此出警示橫幅。
    """
    reasons = []
    for err in (state.get("active_errors") or []):
        if not isinstance(err, dict):
            continue
        if (err.get("severity") in ("P1", "P2") or err.get("requires_human_review")) and not err.get("resolved"):
            reasons.append({
                "code": err.get("code"),
                "severity": err.get("severity"),
                "description": err.get("description"),
            })
    reasons.extend({"code": v["rule_id"], "severity": "P3", "description": v["message"]}
                   for v in state.get("format_gate_violations", [])
                   if v.get("requires_confirmation"))
    return reasons


def _record_source_alarms_if_enabled(run_id: str, state: dict) -> None:
    """沿用 report_store 萃取器把來源衝突（E008）與來源降級（E011）落 run_alarms。"""
    if (os.getenv("EOC_RUN_LEDGER") or "off").strip().lower() not in {"on", "1", "true", "yes"}:
        return
    try:
        from backend.services import report_store

        report_store.record_state_alarms(
            run_id,
            "Board source policy",
            {
                "source_conflicts": state.get("source_conflicts") or [],
                "source_degradations": state.get("source_degradations") or [],
            },
        )
    except Exception as exc:  # 帳本失效不得擋產報
        print(f"[run_pipeline] 來源警示落帳失敗（不擋產報）：{exc}", file=sys.stderr)


def _record_crash_metrics(ctx: dict) -> None:
    """產報中途拋例外時，把量測收束成 `attempt_status="error"`（階段 8 code review H-05）。

    少了這一段，當機的那一報會停在「有蒐集開始時間、沒有結束時間」——在報表上與
    「還在跑」長得一模一樣，於是**當機永遠不會出現在失敗統計裡**，失敗率恆為 0。
    這正是本階段一直在防的那種安靜的假數字。

    `StageTimer.as_list()` 會把還開著的階段以 `incomplete` 吐出來，所以炸在哪一關
    也查得到。收束本身失敗不得蓋掉原始例外——`run_metrics` 內部已全數吞掉並記 error。
    """
    run_id = ctx.get("run_id")
    if not run_id:
        return
    from backend.services import run_metrics

    timer = ctx.get("stage_timer")
    state = ctx.get("state") or {}
    run_metrics.finish_draft(
        run_id,
        draft_available=False,
        collection_started_at=ctx.get("collection_started_at"),
        stopped_at="error",
        attempt_status=run_metrics.ATTEMPT_ERROR,
        degradations=state.get("source_degradations") or [],
        rule_blocks=run_metrics.collect_rule_blocks(ctx.get("rule_blocks") or []),
        agents=timer.as_list() if timer is not None else [],
    )


def run_pipeline(payload: dict, emit=None) -> dict:
    """依序跑 A3→A4→FormatGate→A5→AgentB，回傳各階段真實結果。

    emit(event: dict)：每階段 running/done/error 即時回呼（供串流「依序點亮」）；
    None 時不回呼（純函式用法，供測試/CLI）。

    薄外殼：只負責「炸了也要留下量測」。真正的流程在 `_run_pipeline`。
    """
    ctx: dict = {}
    try:
        return _run_pipeline(payload, emit, ctx)
    except BaseException:
        _record_crash_metrics(ctx)
        raise


def _run_pipeline(payload: dict, emit, ctx: dict) -> dict:
    """`run_pipeline` 的實作。`ctx` 讓外層在例外時仍取得已知的量測脈絡。"""
    from backend.services import run_metrics

    # 階段 8：計時掛進**既有的唯一進度播報點**。與其在七個 agent 呼叫前後各補一行
    # 計時（七個地方、每個都可能漏），不如綁在 `_stage` 上——漏掉一個階段等於前端
    # 也不會亮，不可能只漏量測而畫面正常。
    stage_timer = run_metrics.StageTimer()
    rule_block_records: list = []

    def _stage(stage: str, status: str, **extra) -> None:
        stage_timer.observe(stage, status)
        if emit:
            emit({"event": "stage", "stage": stage, "status": status, **extra})

    # payload.ollamaModel 優先覆寫（settings 已 import，直接改模組屬性，agent 在 call 時讀取）
    model = payload.get("ollamaModel")
    if model:
        import backend.config.settings as _settings
        _settings.OLLAMA_MODEL = model

    from backend.services.report_model import apply_report_model
    apply_report_model(payload.get("localReportModel"))

    from backend.agents.a3_anomaly_auditor import a3_anomaly_auditor
    from backend.agents.a4_context_manager import a4_context_manager
    from backend.agents.a5_drafting_specialist import a5_drafting_specialist
    from backend.agents.value_source_gate import value_source_gate
    from backend.agents.agent_b_scorer import agent_b_scorer
    from backend.agents.format_validation_gate import format_validation_gate
    from backend.graph.workflow import make_initial_state
    from backend.isa.primitives import generate_run_id
    from backend.services.dashboard_payload import dashboard_data_to_raw_evidence

    data = payload.get("data") or {}
    run_id = payload.get("runId") or generate_run_id()
    report_seq = payload.get("reportSeq")
    previous_d_state = payload.get("previousDState")

    # ── 階段 8 成效量測：資料蒐集開始 ───────────────────────────
    # `source` 是首頁一直都在送的來源標籤（`index.js` 的 `source: activeSource`），
    # 過去 Python 端完全沒用它。拿它分「正式實戰／模擬演練」不需要動前端。
    # 蒐集開始時間**優先採用呼叫端給的**。A1／A2 的取數發生在 Node 端
    # （`/api/data`），比這裡早好幾秒到數十秒；只用進入點的時間會系統性低估
    # 「資料蒐集開始 → 草稿完成」的實際歷時（階段 8 code review H-01）。
    # 呼叫端沒給時退回進入點時間，並在 agent 清單裡把這段標成 `data_collection`
    # 的 `unmeasured`，讓「沒量到」看得出來，而不是被當成 0 秒。
    #
    # ⚠ 呼叫端給的時間**必須驗**：解析不了、或晚於進入點（時鐘不同步、前端傳錯），
    # 直接採用會得到負的耗時，然後靜靜地把平均值往下拉。寧可退回進入點並標
    # `unmeasured`，也不要一個看起來很快的假數字。
    pipeline_entered_at = run_metrics.iso_now()
    caller_started_at = payload.get("collectionStartedAt")
    caller_span_ms = run_metrics.duration_ms(caller_started_at, pipeline_entered_at)
    if caller_span_ms is None or caller_span_ms < 0:
        if caller_started_at:
            print(
                f"[run_pipeline] 忽略不合理的 collectionStartedAt={caller_started_at!r}"
                f"（晚於進入點或無法解析），改用進入點時間並標為未量測",
                file=sys.stderr,
            )
        caller_started_at = None
    collection_started_at = caller_started_at or pipeline_entered_at
    stage_timer.records.append({
        "agent": "data_collection",
        "started_at": collection_started_at,
        "ended_at": pipeline_entered_at,
        "duration_ms": run_metrics.duration_ms(collection_started_at, pipeline_entered_at),
        "status": "done" if caller_started_at else "unmeasured",
    })
    run_kind = run_metrics.classify_run_kind(
        run_kind=payload.get("runKind"), source=payload.get("source"),
    )
    ctx.update(
        run_id=run_id,
        collection_started_at=collection_started_at,
        stage_timer=stage_timer,
        rule_blocks=rule_block_records,
    )
    run_metrics.start_run(
        run_id,
        run_kind=run_kind,
        trigger_type=payload.get("triggerType", "manual"),
        event=payload.get("eventName") or data.get("eventName"),
        report_seq=report_seq,
        retry_of_run_id=payload.get("retryOfRunId"),
        collection_started_at=collection_started_at,
    )

    def _finish_metrics(
        state_: dict, stopped_at: str, scorecard_: dict | None = None,
        *, draft_available: bool = False,
    ) -> None:
        """收束本次量測。**三個 return 點都要呼叫**，否則跑到一半就停的產報
        會在報表上完全消失，看起來像從來沒發生過。

        `draft_available` 決定要不要寫「草稿完成時間」——沒有草稿的那一次不能寫，
        否則它會混進「產報要多久」的母體（階段 8 code review H-01）。
        """
        run_metrics.finish_draft(
            run_id,
            draft_available=draft_available,
            collection_started_at=collection_started_at,
            stopped_at=stopped_at,
            attempt_status=(
                run_metrics.ATTEMPT_COMPLETE if draft_available
                else run_metrics.ATTEMPT_STOPPED
            ),
            degradations=state_.get("source_degradations") or [],
            rule_blocks=run_metrics.collect_rule_blocks(rule_block_records),
            ai_hints=[scorecard_] if isinstance(scorecard_, dict) else [],
            agents=stage_timer.as_list(),
        )

    raw_evidence = dashboard_data_to_raw_evidence(data, workflow_run_id=run_id)

    state = make_initial_state(
        run_id=run_id,
        trigger_type=payload.get("triggerType", "manual"),
        previous_d_state=previous_d_state,
        report_seq=report_seq,
        # DEVLOG-060：事件名供跨報比對判事件切換；overrides 是承辦人標註的資料訂正
        event_name=payload.get("eventName") or data.get("eventName"),
        cross_report_overrides=payload.get("crossReportOverrides"),
        # DEVLOG-061：人工補入數值（需 field/value/source/reason/actor/recorded_at 六欄）
        manual_value_entries=payload.get("manualValueEntries"),
        emergency_response_level=payload.get("emergencyResponseLevel"),
    )
    state["raw_evidence"] = raw_evidence
    ctx["state"] = state
    _seed_weather_degradations(state, data)

    emic_candidate = (
        payload.get("emicEquipmentDispatchCountyTotal")
        or data.get("emicEquipmentDispatchCountyTotal")
    )
    if isinstance(emic_candidate, dict):
        state["emic_equipment_dispatch_county_total"] = emic_candidate

    result: dict = {
        "ok": True,
        "runId": run_id,
        "evidenceCount": len(raw_evidence),
    }

    # ── 看板結構表補齊（正式資料路徑先天只有 CWA+A2；DB/TSV 可用時把河川/應變
    #    中心/撤離收容/傷亡/裝備等結構化鍵合併進 state，讓空白章節有料）────
    _stage("Board", "running")
    from backend.services.pipeline_board_enrich import enrich_state_from_board
    board_meta = enrich_state_from_board(state)  # 內部全吞例外，不擋產報
    from backend.services.dispatch_sheet import enrich_dispatch
    enrich_dispatch(state, board_meta)
    result["boardEnrichment"] = board_meta
    _record_board_alarm_if_needed(run_id, board_meta)
    _record_source_usage_if_enabled(run_id, state)
    _record_source_alarms_if_enabled(run_id, state)
    result["sourceConflicts"] = state.get("source_conflicts") or []
    result["sourceDegradations"] = state.get("source_degradations") or []
    # 階段 6 要求 8 第一類：資料來源切換進稽核帳本。
    from backend.services import audit_events as _audit_events
    _audit_events.record_source_switch(run_id, state.get("source_degradations") or [])
    _stage(
        "Board", "done", sourceUsed=board_meta.get("sourceUsed"),
        **({"warning": board_meta["warning"]} if board_meta.get("warning") else {}),
    )

    # ── A3 異常稽核（首頁 A3 卡由 logic-check 驅動，這裡不點亮 A3）──
    # 不點亮不代表不量：直接用計時器，不經 `_stage`，UI 行為完全不變
    # （階段 8 code review H-04：A3 原本是唯一沒有耗時的節點）。
    stage_timer.begin("A3")
    a3_out = a3_anomaly_auditor(state)
    stage_timer.end("A3", "done")
    _apply_node_output(state, a3_out)
    result["activeErrors"] = state.get("active_errors", [])
    result["hardGateTriggered"] = bool(state.get("hard_gate_triggered"))
    # DEVLOG-060：第二／第三道固定規則的完整結果（含每條 skip 理由）帶給前端與帳本
    result["logicCheckResults"] = state.get("logic_check_results") or []
    result["crossReportSkips"] = state.get("cross_report_skips") or []
    _record_check_alarms_if_enabled(run_id, "A3 fixed rules", state)
    # 階段 6 要求 8 第二類（其一）：A3／Hard Gate 攔截。務必在下面把旗標歸零**之前**
    # 讀，否則帳本會永遠記成「沒擋過」。
    _audit_rule_block(
        run_id, "A3 異常稽核", state.get("active_errors") or [],
        blocked=bool(state.get("hard_gate_triggered")), sink=rule_block_records,
    )

    # Hard Gate 觸發：實際流程需人工解鎖；此端點如實回報並續跑 A4，
    # 讓承辦人員仍能看到後續階段（UI 依 hardGateTriggered 加警示）。
    state["hard_gate_triggered"] = False

    # ── A4 情境管理（含真實向量嵌入）─────────────────────────
    _stage("A4", "running")
    a4_out = a4_context_manager(state)
    _apply_node_output(state, a4_out)
    _record_check_alarms_if_enabled(run_id, "A4", state)
    result["dStateVector"] = state.get("d_state_vector")
    result["diffLog"] = state.get("diff_log", [])
    result["degradationReport"] = state.get("degradation_report")
    chunks = state.get("evidence_chunks") or []
    result["evidenceChunkCount"] = len(chunks)
    result["evidenceChunks"] = _chunk_digest(chunks)
    # 嵌入降級偵測：有 chunk 但其中有筆缺 vector（多半是所用 Python 未裝
    # sentence_transformers）。報告仍會照常產生，僅向量缺席——誠實揭露給前端。
    embedding_degraded = bool(chunks) and any("vector" not in c for c in chunks)
    result["embeddingDegraded"] = embedding_degraded
    _stage("A4", "done", evidenceChunkCount=len(chunks), embeddingDegraded=embedding_degraded)

    # ── Format Gate ───────────────────────────────────────────
    _stage("Format Gate", "running")
    gate_out = format_validation_gate(state)
    _apply_node_output(state, gate_out)
    gate_passed = bool(state.get("format_gate_passed"))
    result["formatGate"] = {
        "passed": gate_passed,
        "failures": state.get("format_gate_failures", []),
        "verdict": state.get("format_gate_verdict"),
        # DEVLOG-060：非阻擋警告（單位／範本用語）與結構化違規明細（帶 rule_id）
        "warnings": state.get("format_gate_warnings", []),
        "violations": state.get("format_gate_violations", []),
    }
    _record_check_alarms_if_enabled(run_id, "Format Gate", state)
    _audit_rule_block(
        run_id, "Format Gate",
        state.get("format_gate_violations") or state.get("format_gate_failures") or [],
        blocked=not gate_passed, sink=rule_block_records,
    )
    freshness_pending = any(v.get("requires_confirmation") for v in state.get("format_gate_violations") or [])
    _stage("Format Gate", ("warning" if freshness_pending else "done") if gate_passed else "error",
           verdict=state.get("format_gate_verdict"))

    if not gate_passed:
        # Gate 未過：不進 A5，如實回報停在此處。
        result["stoppedAt"] = "format_gate"
        result["draftReport"] = None
        result["scorecard"] = None
        result["requiresHumanConfirmation"] = True
        result["humanConfirmationReasons"] = _human_confirmation_reasons(state)
        _finish_metrics(state, "format_gate")
        _record_stopped_report_if_enabled(
            run_id, payload, state, "format_gate", result["humanConfirmationReasons"])
        return result

    # ── A5 草擬（真實 Ollama）─────────────────────────────────
    _stage("A5", "running")
    a5_out = a5_drafting_specialist({**state, "organize_actions": True})
    _apply_node_output(state, a5_out)
    draft = state.get("draft_report")
    result["draftReport"] = draft
    result["reportSources"] = state.get("report_sources", [])
    _record_sources_if_enabled(run_id, state)
    # DEVLOG-051: 開場白來源（"fallback"＝LLM 掛/額度用盡退官話 → 前端顯示降級提示）
    opening_source = (draft or {}).get("opening_source")
    result["openingSource"] = opening_source
    _stage("A5", "done" if draft else "error",
           **({"openingSource": opening_source} if opening_source else {}))

    if not draft:
        # Ollama 無回應：回報停在 A5。
        result["stoppedAt"] = "a5"
        result["scorecard"] = None
        result["requiresHumanConfirmation"] = True
        result["humanConfirmationReasons"] = _human_confirmation_reasons(state)
        _finish_metrics(state, "a5")
        _record_stopped_report_if_enabled(
            run_id, payload, state, "a5", result["humanConfirmationReasons"])
        return result

    # ── 數值來源檢核（第五道固定規則，不依賴 AI）─────────────
    # 位置就是要求裡寫的「草稿完成、進入人工審核前」。放在 Agent B 之前的理由：
    # 這是寫死的規則，不該排在會因為 AI 掛掉而變慢/失敗的節點後面。
    _stage("數值來源檢核", "running")
    vsg_out = value_source_gate(state)
    state["active_errors"] = list(state.get("active_errors") or []) + list(
        vsg_out.get("active_errors") or [])
    state["value_provenance"] = vsg_out.get("value_provenance") or []
    state["value_provenance_summary"] = vsg_out.get("value_provenance_summary") or {}
    value_summary = state["value_provenance_summary"]
    # Append a nonnumeric notice after provenance extraction; existing text coordinates stay valid.
    if any(v.get("requires_confirmation") for v in state.get("format_gate_violations", [])):
        draft["body"] += "\n\n> 資料時效提醒：部分災情為先前通報，現況待人工確認。請依審核警示逐項查證後核准；未確認前不得視為目前狀況。\n"
    result["valueProvenance"] = value_summary
    _record_check_alarms_if_enabled(run_id, "數值來源檢核", state)
    _audit_rule_block(
        run_id, "數值來源檢核", vsg_out.get("active_errors") or [],
        blocked=bool(value_summary.get("unsourced_count")), sink=rule_block_records,
    )
    _stage("數值來源檢核",
           "error" if value_summary.get("unsourced_count") else "done",
           unsourcedCount=value_summary.get("unsourced_count", 0),
           checked=value_summary.get("total", 0))

    # ── 全欄位 N-1 與表內公式檢核（伺服器端找基準，不接受前端任意 previousDState）──
    _stage("跨報數值檢核", "running")
    from backend.services.numeric_validation import validate_numeric_report

    validation = validate_numeric_report(
        run_id=run_id,
        event=(payload.get("eventName") or data.get("eventName")
               or board_meta.get("event") or state.get("event_name") or "unknown-event"),
        report_seq=int(report_seq or 1),
        provenance_records=state.get("value_provenance") or [],
        value_summary=value_summary,
        draft_body=(draft or {}).get("body") or "",
    )
    state["numeric_validation"] = validation
    result["numericValidation"] = validation
    result["publicationAllowed"] = bool(validation.get("publicationAllowed"))
    validation_errors = [
        {
            "code": item.get("rule_id"),
            "severity": item.get("severity"),
            "class_": "B",
            "description": item.get("message"),
            "resolved": False,
        }
        for item in validation.get("checks") or []
        if item.get("status") == "failed" and item.get("severity") in {"P1", "P2"}
    ]
    if validation_errors:
        state["active_errors"] = list(state.get("active_errors") or []) + validation_errors
    _audit_rule_block(
        run_id, "跨報數值檢核",
        [check for check in (validation.get("checks") or []) if check.get("status") == "failed"],
        blocked=not validation.get("publicationAllowed"), sink=rule_block_records,
    )
    # W3：把本報的累計快照與觀測時間存進帳本，供**下一報**的 X1／X2 當基準。
    # 放在數值檢核之後，是因為 `validate_numeric_report` 會用不 merge 的 payload
    # 寫 `numeric_validation` 摘要；先寫會被它整份蓋掉（W4 commit 06c2dc6 的同款坑）。
    # 寫入失敗不擋產報，但下一報會因此落成明確 skip，而不是安靜地沒比。
    try:
        from backend.services import report_store as _report_store

        _report_store.record_cross_report_baseline(run_id, state.get("d_state_vector"))
    except Exception as exc:
        print(f"[run_pipeline] 跨報基準保存失敗（不擋產報，下一報將 skip X1/X2）：{exc}",
              file=sys.stderr)
    _stage(
        "跨報數值檢核", "done" if validation.get("publicationAllowed") else "error",
        validationStatus=validation.get("status"),
        baselineStatus=(validation.get("baseline") or {}).get("status"),
        failed=(validation.get("summary") or {}).get("failed", 0),
    )

    # ── Agent B 評分（真實 LLM-judge）─────────────────────────
    _stage("Agent B", "running")
    b_out = agent_b_scorer(state)
    _apply_node_output(state, b_out)
    # Keep the first draft provisional until bounded text improvement finishes.
    # Candidate drafts never enter the approval manifest or cross-report baseline.
    from backend.services.bounded_rewrite import run_bounded_rewrite, save_history
    state = run_bounded_rewrite(state, scorer=agent_b_scorer, stage=_stage)
    ctx["state"] = state
    draft = state.get("draft_report")
    result["draftReport"] = draft
    value_summary = state.get("value_provenance_summary") or {}
    result["valueProvenance"] = value_summary
    history = (state.get("scorecard") or {}).get("rewrite_history") or {}
    history["evidence_id"] = save_history(run_id, history)
    if history.get("accepted_count"):
        # Exact provenance coordinates were remapped and checked for each accepted
        # candidate; rerun formulas/baseline on the final body before publication.
        validation = validate_numeric_report(
            run_id=run_id,
            event=(payload.get("eventName") or data.get("eventName")
                   or board_meta.get("event") or state.get("event_name") or "unknown-event"),
            report_seq=int(report_seq or 1),
            provenance_records=state.get("value_provenance") or [],
            value_summary=value_summary, draft_body=draft.get("body") or "",
        )
        state["numeric_validation"] = validation
        result["numericValidation"] = validation
        result["publicationAllowed"] = bool(validation.get("publicationAllowed"))
    scorecard = state.get("scorecard")
    if isinstance(scorecard, dict):
        from backend.services.chapter_review import review_chapters
        _stage("Agent B", "running", message="全文章節審查中：逐章檢視文字與結構，草稿已完成。")
        scorecard["chapter_review"] = review_chapters((draft or {}).get("body") or "")
    # 階段 7 P0-A：草稿與其數值摘要都齊了，這裡把 canonical 原文存成伺服器端紀錄，
    # 讓之後的核可能夠回答「要蓋章的是不是這一份系統產出」。
    result["draftManifest"] = _record_draft_manifest(run_id, state, draft, report_seq)
    # 階段 9：草稿是這次產報的最終產物，登錄成平行驗證的 AI 版就掛在同一個點上。
    result["parallelValidation"] = _register_validation_version(
        payload, run_id, state, draft,
        started_at=collection_started_at, completed_at=run_metrics.iso_now(),
        report_seq=report_seq,
    )

    source_review = any(
        isinstance(conflict, dict) and conflict.get("requires_human_review")
        for conflict in (state.get("source_conflicts") or [])
    )
    human_review = bool(state.get("human_review_required")) or source_review
    state["human_review_required"] = human_review
    result["scorecard"] = scorecard
    result["humanReviewRequired"] = human_review
    result["retryCount"] = state.get("retry_count", 0)
    result["stoppedAt"] = "complete"
    # DEVLOG-060：AI 品質提示狀態獨立回傳，前端據此顯示「AI 未評分」而非「AI 判不合格」
    result["aiQualityStatus"] = (scorecard or {}).get("ai_quality_status")
    result["activeErrors"] = state.get("active_errors", [])
    reasons = _human_confirmation_reasons(state)
    result["humanConfirmationReasons"] = reasons
    result["requiresHumanConfirmation"] = bool(reasons) or human_review
    _record_check_alarms_if_enabled(run_id, "Agent B", state)
    # 階段 6 要求 8 第三類：AI 提示。連「AI 沒評成」也要記——帳本必須能分辨
    # 「AI 判不合格」與「AI 停擺」，這正是 DEVLOG-060 要消除的混淆。
    _audit_events.record_ai_hint(run_id, scorecard)
    verdict = (scorecard or {}).get("verdict")
    _stage("Agent B", "error" if verdict == "FAIL" else "warning" if human_review else "done",
           verdict=verdict)
    # 階段 8：草稿完成，收束本次量測（耗時、fallback、規則攔截、AI 提示）。
    _finish_metrics(state, "complete", scorecard, draft_available=True)
    return result


def main() -> int:
    configure_logging()  # 日誌→stderr（不污染 stdout 的 NDJSON 串流契約）
    try:
        payload = _read_json()
        result = run_pipeline(payload, emit=_emit_line)
        _emit_line({"event": "result", "result": result})
        return 0
    except Exception as exc:  # pragma: no cover - script boundary
        sys.stderr.write(str(exc))
        _emit_line({"event": "error", **public_error(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
