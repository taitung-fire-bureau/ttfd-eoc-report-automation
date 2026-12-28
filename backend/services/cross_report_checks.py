"""跨報一致性檢查（X1 累計倒退 / X2 時間倒流）— DEVLOG-056。

把離線全量回測腳本 `docs/golden_sample/_cross_report_checks.py`（211 份／16 事件校準）
的 X1／X2 兩條規則移植進正式 workflow：A3 呼叫本模組比對「本報 vs 上一報」，
命中即產 E009／E010（P2）→ 觸發 Hard Gate 轉人工。

資料通道：
- 上一報：`previous_d_state["cumulative"]` 與 `previous_d_state["report_observation_time"]`
  （A4 於 extract_d_state 後補寫，dashboard report-state snapshot 原樣轉存）。
- 本報：`extract_cumulative_snapshot()` 由 A3（比對）與 A4（存給下一報）共用，
  保證「存的」與「比的」永遠是同一套欄位對映。

所有檢查函式遵守 `_check_sliding_window_slope` 的防禦模式：
previous 為 None／缺鍵／格式壞掉 → logger.warning 後 skip，絕不 raise、絕不誤報。
"""
from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from backend.utils.public_errors import public_reason
from backend.isa.primitives import create_error

logger = logging.getLogger(__name__)

# X1-A：語意上明確是「累計」的欄位，倒退＝確定矛盾（P2 轉人工）
CUMULATIVE_STRICT: Dict[str, str] = {
    "evacuated_cumulative": "累計撤離人數",
}

# X1-B：理論上不該減少（傷亡是既成事實），但上一報可能誤填，
#       故命中時 description 標注「待複核」，仍以 P2 轉人工裁定。
CUMULATIVE_REVIEW: Dict[str, str] = {
    "deaths": "死亡人數",
    "injuries": "受傷人數",
    "missing": "失蹤人數",
    "casualty_total": "傷亡合計",  # evidence fallback 路徑（無傷亡結構表時的弱檢查）
}

# X1-C：**快照型**欄位——本報當下的狀態值，合法下降（結案、返家、解除），
#       絕不可套用累計檢查。原本 `case_count` 只是「沒被寫進上面兩個 dict」而被動排除，
#       階段 4（DEVLOG-060）改成主動登錄，讓「為什麼不檢查它」變成程式碼裡查得到的事實。
#
# ⚠ 離線全量回測實測：45 筆 X1 命中裡有 27 筆來自 case_count，全是假陽性——
#   「案件數」是本報當下的案件表列數，結案後就會減少，**本來就不是累計欄位**。
#   這段註解是為了避免有人日後「順手加回去」。
SNAPSHOT_FIELDS: Dict[str, str] = {
    "case_count": "案件數",
    "shelter_current": "目前收容人數",
    "road_blocked_current": "目前中斷路段數",
}

FIELD_CLASS_CUMULATIVE_STRICT = "cumulative_strict"
FIELD_CLASS_CUMULATIVE_REVIEW = "cumulative_review"
FIELD_CLASS_SNAPSHOT = "snapshot"
FIELD_CLASS_UNKNOWN = "unknown"


def classify_field(key: str) -> str:
    """回報某欄位的跨報語意分類。

    只有 `cumulative_strict` / `cumulative_review` 會參與 X1 倒退檢查；
    `snapshot` 明確不參與（合法下降），`unknown` 也不參與（保守：不認識就不擋）。
    """
    if key in CUMULATIVE_STRICT:
        return FIELD_CLASS_CUMULATIVE_STRICT
    if key in CUMULATIVE_REVIEW:
        return FIELD_CLASS_CUMULATIVE_REVIEW
    if key in SNAPSHOT_FIELDS:
        return FIELD_CLASS_SNAPSHOT
    return FIELD_CLASS_UNKNOWN


# ── skip 記錄（階段 4）──────────────────────────────────────────
#
# 原本所有防禦性 skip 都只 logger.warning 就 return，「因缺鍵而沒跑」對稽核完全不可見
# （差距表 C14 已記載）。改成回傳結構化記錄，由 A3 寫進 state["cross_report_skips"]，
# 再由 report_store 落 run_alarms。

SKIP_FIRST_REPORT = "first_report"
SKIP_NO_PREVIOUS = "no_previous_snapshot"
SKIP_EVENT_SWITCHED = "event_switched"
SKIP_ZERO_RESET_STANDDOWN = "zero_reset_standdown"
SKIP_BAD_PREVIOUS = "bad_previous_data"
SKIP_NO_CURRENT_TIME = "no_current_observation_time"
SKIP_NO_CURRENT_SNAPSHOT = "no_current_snapshot"
SKIP_CHECK_FAILED = "check_failed"
# W3：基準來源由「前端送來的 previousDState」換成「帳本裡已核准的第 N-1 報」。
# 刻意與 SKIP_NO_PREVIOUS 分開——兩者都是「沒比」，但要查的地方完全不同：
# 前者去看承辦人有沒有把上一報核可完，後者去看前端有沒有送快照。
SKIP_NO_APPROVED_BASELINE = "no_approved_baseline"
# 外部程式審查 H-02：認不出本報屬於哪個事件時，**不查基準**。
# 舊版 `normalize_event_key(None)` 曾回共用的 `"unknown-event"`，兩個不同事件只要
# 都漏填事件名，第二報就會拿第一報當基準並報出 E009——把「無法確認是不是
# 同一個事件」當成「累計倒退」。認不出事件要說認不出，不要借一個共用身分。
SKIP_NO_EVENT_KEY = "no_event_key"


def make_skip(reason: str, detail: str, check: str, field: Optional[str] = None) -> dict:
    """建立一筆可稽核的 skip 記錄。"""
    return {
        "check": check,          # "X1" | "X2"
        "reason": reason,        # SKIP_* 常數
        "field": field,
        "detail": detail,
    }

CROSS_REPORT_SEVERITY = "P2"  # P2＝Hard Gate 暫停、人工確認後解鎖（見 anomaly_taxonomy 表4）

# 民國（105/09/26 17:00）與西元（2016-09-26）日期，時分可有可無
_DATE_PATTERN = re.compile(
    r"(\d{2,4})[/\-年](\d{1,2})[/\-月](\d{1,2})[日]?(?:\s+(\d{1,2}):(\d{2}))?"
)


def parse_report_time(value: Any) -> Optional[datetime]:
    """解析報次觀測時間：ISO 8601 優先，其次民國/西元日期（移植離線 parse_roc_date）。

    解析失敗回 None → 該報不參與 X2 比對（與離線腳本一致的保守策略）。
    """
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        pass
    m = _DATE_PATTERN.search(value)
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if y < 1911:  # 民國年
        y += 1911
    hh = int(m.group(4)) if m.group(4) else 0
    mi = int(m.group(5)) if m.group(5) else 0
    try:
        return datetime(y, mo, d, hh, mi)
    except ValueError:
        return None


def _as_number(value: Any) -> Optional[float]:
    """數值欄防禦轉型：int/float 收、bool/字串/None 一律回 None（不猜）。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _to_int(value: Any) -> int:
    """看板結構表字串欄 → int；空/NULL/非數字回 0（與 board_export 合計口徑一致）。"""
    try:
        return int(float(value))
    except (ValueError, TypeError):
        return 0


def _first_evidence_number(raw_evidence: list, field: str) -> Optional[float]:
    """從 raw_evidence content 取第一個非空數值（口徑同 aggregate_evidence_fields）。"""
    for ev in raw_evidence or []:
        content = ev.get("content") or {}
        num = _as_number(content.get(field))
        if num is not None:
            return num
    return None


def event_key_of(state: dict) -> Optional[str]:
    """本報所屬事件的識別字串（用於跨報比對的事件邊界）。

    來源優先序：state["event_name"]（正式路徑由看板 DB 帶入）→ d_state_vector.event_name。
    取不到回 None。**W3＋外部程式審查 H-02 起政策反轉**：認不出事件時
    `run_cross_report_checks` 整段 skip（`SKIP_NO_EVENT_KEY`），不再保守比對。
    舊政策成立的前提是基準由呼叫端連同本次流程送進來；改成用事件鍵查共用帳本後，
    舊版 `normalize_event_key(None)` 的 `"unknown-event"` 會變成共用水桶，
    兩個不同事件只要都漏填事件名就會互相當基準。
    """
    if not isinstance(state, dict):
        return None
    for candidate in (
        state.get("event_name"),
        (state.get("d_state_vector") or {}).get("event_name")
        if isinstance(state.get("d_state_vector"), dict) else None,
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return None


def extract_cumulative_snapshot(state: dict, raw_evidence: list) -> Dict[str, Any]:
    """抽出本報的累計欄位快照（A3 比對用、A4 存給下一報用——兩邊共用同一函式）。

    來源優先序：
    ① 看板結構表（run_pipeline 路徑 enrich_state_from_board 塞進 state 的
       evacuation_rows／casualty_rows）→ source="board"
    ② evidence content 的 evacuation_count／casualty_count（LangGraph 圖路徑、
       backtest fixture 同名欄位）→ source="evidence"（傷亡僅能做合計弱檢查）
    兩邊都沒有 → 對應鍵為 None（下一報比對時自動 skip）。
    """
    snapshot: Dict[str, Any] = {
        "evacuated_cumulative": None,
        "deaths": None,
        "injuries": None,
        "missing": None,
        "casualty_total": None,
        "source": None,
        # 階段 4（DEVLOG-060）：訊息五要素需要「報次」與「來源」，事件切換判定需要 event_key。
        # 兩者都寫進 snapshot，A4 存給下一報時自然一起帶走（維持「存的＝比的」）。
        "report_seq": None,
        "event_key": None,
    }
    try:
        if isinstance(state, dict):
            snapshot["report_seq"] = state.get("report_seq")
            snapshot["event_key"] = event_key_of(state)
        evac_rows = state.get("evacuation_rows") if isinstance(state, dict) else None
        if isinstance(evac_rows, list) and evac_rows:
            snapshot["evacuated_cumulative"] = float(
                sum(_to_int(r.get("累計撤離")) for r in evac_rows if isinstance(r, dict))
            )
            snapshot["source"] = "board"

        cas_rows = state.get("casualty_rows") if isinstance(state, dict) else None
        if isinstance(cas_rows, list) and cas_rows:
            snapshot["deaths"] = float(
                sum(_to_int(r.get("死亡")) for r in cas_rows if isinstance(r, dict)))
            snapshot["missing"] = float(
                sum(_to_int(r.get("失蹤")) for r in cas_rows if isinstance(r, dict)))
            snapshot["injuries"] = float(
                sum(_to_int(r.get("受傷")) for r in cas_rows if isinstance(r, dict)))
            snapshot["source"] = "board"

        # evidence fallback（只補 board 沒給的鍵）
        if snapshot["evacuated_cumulative"] is None:
            num = _first_evidence_number(raw_evidence, "evacuation_count")
            if num is not None:
                snapshot["evacuated_cumulative"] = num
                snapshot["source"] = snapshot["source"] or "evidence"
        if snapshot["deaths"] is None and snapshot["casualty_total"] is None:
            num = _first_evidence_number(raw_evidence, "casualty_count")
            if num is not None:
                snapshot["casualty_total"] = num
                snapshot["source"] = snapshot["source"] or "evidence"
    except Exception as exc:  # 防禦：快照抽取失敗不得影響產報
        logger.warning(f"[cross_report] 累計快照抽取失敗（skip）：{exc}")
    return snapshot


def compute_report_observation_time(raw_evidence: list) -> Optional[str]:
    """本報觀測時間 = raw_evidence 中可解析 observation_time 的最大值（ISO 字串）。"""
    try:
        times = [
            parsed
            for ev in (raw_evidence or [])
            if isinstance(ev, dict)
            for parsed in [parse_report_time(ev.get("observation_time"))]
            if parsed is not None
        ]
        if not times:
            return None
        return max(times).isoformat()
    except Exception as exc:
        logger.warning(f"[cross_report] 觀測時間彙整失敗（skip）：{exc}")
        return None


def _seq_label(snapshot: Any, fallback: str) -> str:
    """把報次轉成「第 N 報」；取不到就用 fallback（「上一報」/「本報」）。"""
    if isinstance(snapshot, dict):
        seq = snapshot.get("report_seq")
        if isinstance(seq, int) and seq > 0:
            return f"第 {seq} 報"
    return fallback


def _source_label(current: Any, previous: Any) -> str:
    """本報累計值的取得來源（board＝看板結構表／evidence＝證據欄位）。"""
    for snap in (current, previous):
        if isinstance(snap, dict) and snap.get("source"):
            return str(snap["source"])
    return "未標示"


def find_override(overrides: Optional[list], field: str) -> Optional[dict]:
    """找出針對某欄位的資料訂正註記（承辦人已確認本期為訂正值）。"""
    for item in (overrides or []):
        if isinstance(item, dict) and item.get("field") == field:
            return item
    return None


def check_cumulative_regression(
    current_snapshot: Dict[str, Any],
    previous_d_state: Optional[dict],
    overrides: Optional[list] = None,
    skips: Optional[List[dict]] = None,
    standdown: bool = False,
) -> List[dict]:
    """X1：累計欄位倒退 → E009（P2）。

    只比「上一報與本報都有數值」的鍵；嚴格 `<`（相等不算倒退）。
    previous 缺 cumulative 鍵（第一報／舊版 snapshot）→ skip。

    階段 4（DEVLOG-060）新增：
    - 訊息含五要素：欄位、前值、本值、**報次**、**來源**。
    - `overrides`：命中欄位有承辦人的資料訂正註記 → 嚴重度由 P2 降為 **P3**（不觸發 Hard Gate），
      描述引用訂正理由。
    - `skips`：傳入 list 時，所有「因故沒比」都會 append 一筆可稽核記錄。
    - **只檢查語意上屬於累計的欄位**（`classify_field` 回 cumulative_*）；
      快照型欄位合法下降絕不誤擋。
    - `standdown`：本報已撤除／解除應變時，**合法歸零**（本期 0、上一報 > 0）視為正常，
      skip 該欄位而非報 E009。非歸零的一般下降仍照常檢查。
    """
    def _skip(reason: str, detail: str, field: Optional[str] = None) -> None:
        if skips is not None:
            skips.append(make_skip(reason, detail, "X1", field))

    if not previous_d_state or not isinstance(previous_d_state, dict):
        _skip(SKIP_NO_PREVIOUS, "無上一報 d_state，X1 不比對（第一報或快照未存）")
        return []
    prev_cumulative = previous_d_state.get("cumulative")
    if not isinstance(prev_cumulative, dict):
        if prev_cumulative is not None:
            logger.warning(
                f"[cross_report] previous cumulative 非 dict（{type(prev_cumulative).__name__}），skip X1"
            )
            _skip(SKIP_BAD_PREVIOUS,
                  f"上一報 cumulative 非 dict（{type(prev_cumulative).__name__}）")
        else:
            _skip(SKIP_NO_PREVIOUS, "上一報 d_state 缺 cumulative 鍵（舊版 snapshot）")
        return []

    errors: List[dict] = []
    try:
        fields = {**CUMULATIVE_STRICT, **CUMULATIVE_REVIEW}

        # 本報一個累計欄位都抽不到（多半是看板結構表缺料）。不落紀錄的話，事後查帳本
        # 分不出「比過但無異常」與「根本沒比」——與 LC001/002/005「缺基準資料一律 skip
        # 並記理由，不假裝有檢查過」的既有原則不一致（DEVLOG-060）。
        # 階段 7 失敗注入 S07 實測缺口。
        #
        # 範圍：只處理「整份抽不到」。部分欄位缺漏**不**逐欄落 skip——累計欄位約十欄、
        # 典型報告多數欄位本就不存在，逐欄落帳會把帳本灌滿雜訊；只要有任一欄比到，
        # 帳本就已證明「這一報比對過」。
        if not any(
            _as_number((current_snapshot or {}).get(key)) is not None for key in fields
        ):
            _skip(
                SKIP_NO_CURRENT_SNAPSHOT,
                "本報無任何可比對的累計欄位（extract_cumulative_snapshot 抽不到值），X1 不比對",
            )
            return []

        prev_label = _seq_label(prev_cumulative, "上一報")
        cur_label = _seq_label(current_snapshot, "本報")
        source_label = _source_label(current_snapshot, prev_cumulative)

        for key, label in fields.items():
            # 防禦：語意分類必須是累計類才比（快照型欄位永遠不進這個迴圈）
            if classify_field(key) not in (
                FIELD_CLASS_CUMULATIVE_STRICT, FIELD_CLASS_CUMULATIVE_REVIEW
            ):
                continue
            prev_v = _as_number(prev_cumulative.get(key))
            cur_v = _as_number((current_snapshot or {}).get(key))
            if prev_v is None or cur_v is None:
                raw_prev = prev_cumulative.get(key)
                if raw_prev is not None and _as_number(raw_prev) is None:
                    logger.warning(
                        f"[cross_report] previous cumulative.{key} 非數值（{raw_prev!r}），skip"
                    )
                    _skip(SKIP_BAD_PREVIOUS,
                          f"上一報 {label} 非數值（{raw_prev!r}），該欄位不比對", key)
                continue
            if cur_v >= prev_v:
                continue

            # 合法歸零：應變中心已撤除／解除，累計欄位重置為 0 是正常收尾，不是矛盾
            if standdown and cur_v == 0 and prev_v > 0:
                _skip(SKIP_ZERO_RESET_STANDDOWN,
                      f"{label} 由 {prev_v:g} 歸零，但本報已撤除／解除應變，視為合法歸零", key)
                continue

            override = find_override(overrides, key)
            severity = "P3" if override else CROSS_REPORT_SEVERITY
            review_note = (
                ""
                if key in CUMULATIVE_STRICT
                else "；此欄位屬待複核類，請人工確認是否為上一報誤填"
            )
            # 合法歸零：本期歸零與一般下降在稽核上意義不同，訊息要講清楚是哪一種
            zero_note = "（本報歸零）" if cur_v == 0 else ""
            override_note = (
                f"；已標註為資料訂正（理由：{override.get('reason') or '未填'}"
                f"／註記人：{override.get('actor') or '未填'}），降為 P3 標記不阻擋"
                if override else ""
            )
            errors.append(create_error(
                "E009", severity,
                f"跨報累計倒退：{label}（{key}）由{prev_label} {prev_v:g} "
                f"降為{cur_label} {cur_v:g}{zero_note}"
                f"（來源：{source_label}）（累計值理應只增不減）"
                f"{review_note}{override_note}"
            ))
    except Exception as exc:  # 防禦：比對失敗不得中斷 A3
        logger.warning(f"[cross_report] X1 比對失敗（skip）：{exc}")
        _skip(SKIP_CHECK_FAILED, public_reason(exc))
    return errors


def check_report_time_regression(
    raw_evidence: list,
    previous_d_state: Optional[dict],
    skips: Optional[List[dict]] = None,
) -> List[dict]:
    """X2：報次觀測時間倒流 → E010（P2）。

    本報 max(observation_time) 早於上一報 report_observation_time 即命中。
    任一邊解析失敗 → skip（不誤報）；`skips` 傳入 list 時每次 skip 都留下可稽核記錄。
    """
    def _skip(reason: str, detail: str) -> None:
        if skips is not None:
            skips.append(make_skip(reason, detail, "X2"))

    if not previous_d_state or not isinstance(previous_d_state, dict):
        _skip(SKIP_NO_PREVIOUS, "無上一報 d_state，X2 不比對（第一報或快照未存）")
        return []
    prev_raw = previous_d_state.get("report_observation_time")
    if not prev_raw:
        _skip(SKIP_NO_PREVIOUS, "上一報 d_state 缺 report_observation_time（舊版 snapshot）")
        return []

    try:
        prev_time = parse_report_time(prev_raw)
        if prev_time is None:
            logger.warning(
                f"[cross_report] previous report_observation_time 無法解析（{prev_raw!r}），skip X2"
            )
            _skip(SKIP_BAD_PREVIOUS, f"上一報觀測時間無法解析（{prev_raw!r}）")
            return []
        cur_raw = compute_report_observation_time(raw_evidence)
        if cur_raw is None:
            _skip(SKIP_NO_CURRENT_TIME, "本報 evidence 無任何可解析的 observation_time")
            return []
        cur_time = parse_report_time(cur_raw)
        if cur_time is None:
            _skip(SKIP_NO_CURRENT_TIME, f"本報觀測時間無法解析（{cur_raw!r}）")
            return []
        if cur_time < prev_time:
            return [create_error(
                "E010", CROSS_REPORT_SEVERITY,
                f"跨報時間倒流：本報觀測時間（{cur_raw}）早於上一報（{prev_raw}）"
                "——報次遞增、統計時間卻變早，疑似沿用舊資料"
            )]
    except Exception as exc:  # 防禦：比對失敗不得中斷 A3
        logger.warning(f"[cross_report] X2 比對失敗（skip）：{exc}")
        _skip(SKIP_CHECK_FAILED, public_reason(exc))
    return []


# ── 對外主入口（階段 4 / DEVLOG-060）────────────────────────────────
#
# A3 改呼叫本函式；既有的 check_cumulative_regression / check_report_time_regression
# 保留為公開 API（內部由本函式呼叫，既有測試與離線回測腳本續用）。

_STANDDOWN_MARKERS = ("撤除", "解除", "結束", "關閉")


def is_standdown(state: dict) -> bool:
    """本報是否已撤除／解除應變（決定累計欄位歸零是否合法）。"""
    if not isinstance(state, dict):
        return False
    level = state.get("emergency_response_level")
    text = str(level or "")
    return any(marker in text for marker in _STANDDOWN_MARKERS)


def _raw_event_key(state: dict) -> Optional[str]:
    """本報事件名的原字串；無效身分用共用正規化判定，避免來源模式流入基準查詢。"""
    raw = event_key_of(state)
    return raw if _normalize_event(raw) else None


def _normalize_event(value) -> str:
    """事件識別的**唯一**一把尺：查詢基準與事件切換判定都用它。

    分成兩把尺正是外部程式審查 H-01 的病因——查詢時正規化、比對時比原字串，
    於是同一個事件會「查得到基準、卻被判成換了事件」。
    """
    from backend.services.numeric_validation import normalize_event_key

    return normalize_event_key(value)


def _load_approved_baseline(state: dict, db_path=None) -> Optional[dict]:
    """向帳本要「同事件第 N-1 報、已核准」的跨報基準（W3）。

    帳本失效時**不假裝有基準**：回 None，由呼叫端落成明確 skip。
    這裡吞例外是刻意的——A3 是產報主線，查基準查不到不該讓整份報產不出來，
    但「沒比過」必須留下可稽核的理由，所以絕不回一個空 dict 混充比對成功。
    """
    from backend.services import report_store

    # 帳本的 reports.event_key 是 `normalize_event_key()` 正規化過的
    # （`numeric_validation.validate_numeric_report` 寫入時就做了），
    # 而 `event_key_of()` 回的是 state 裡的原字串。不正規化的話，
    # 事件名只要帶空格或英文字母，兩邊就對不上、永遠查不到基準——
    # 而且失敗的樣子是「安靜地 skip」，看起來跟「真的沒核可」一模一樣。
    report_seq = state.get("report_seq") if isinstance(state, dict) else None
    raw_event = _raw_event_key(state)
    if not isinstance(report_seq, int) or not raw_event:
        return None
    try:
        return report_store.get_approved_cross_report_baseline(
            _normalize_event(raw_event), report_seq, db_path=db_path)
    except Exception as exc:  # 帳本查詢失敗不得擋產報，但要看得見
        logger.warning(f"[cross_report] 查詢已核准基準失敗，X1/X2 不比對：{exc}")
        return None


def run_cross_report_checks(
    state: dict,
    raw_evidence: list,
    previous_d_state: Optional[dict] = None,
    *,
    db_path=None,
) -> Dict[str, Any]:
    """跑完整套跨報比對，回傳 {errors, skips, snapshot}。

    合法情境的明確處理（本階段需求 C）：

    | 情境       | 處理                                                        |
    |------------|-------------------------------------------------------------|
    | 第一報     | 整段 skip（`first_report`）——沒有上一報可比，不是異常        |
    | 無合格基準 | 整段 skip（`no_approved_baseline`，W3）——第 N-1 報沒核可完 |
    | 事件切換   | 整段 skip（`event_switched`）——上一報屬於別的事件，數字本就不連續 |
    | 合法歸零   | 已撤除／解除時本期歸零 → 該欄位 skip（`zero_reset_standdown`） |
    | 資料訂正   | `state["cross_report_overrides"]` 命中欄位 → E009 降為 P3 標記   |
    | 快照型欄位 | 由 `classify_field` 擋在檢查之外，合法下降永不誤報             |

    所有 skip 都帶理由回傳，由 A3 寫進 `state["cross_report_skips"]` 供稽核。
    """
    skips: List[dict] = []
    snapshot = extract_cumulative_snapshot(state, raw_evidence)
    overrides = state.get("cross_report_overrides") if isinstance(state, dict) else None

    # ① 第一報：沒有上一報可比，明確 skip 而不是靜靜不跑
    report_seq = state.get("report_seq") if isinstance(state, dict) else None
    if isinstance(report_seq, int) and report_seq <= 1:
        detail = f"本報為第 {report_seq} 報，無上一報可比對"
        skips.append(make_skip(SKIP_FIRST_REPORT, detail, "X1"))
        skips.append(make_skip(SKIP_FIRST_REPORT, detail, "X2"))
        return {"errors": [], "skips": skips, "snapshot": snapshot}

    # ② 基準來源（W3）：改向帳本要「已核准的第 N-1 報」，不再採信前端送來的
    #    previousDState。前者由伺服器自己寫、核可過才算數；後者的寫入端是死碼，
    #    而且呼叫端可以送任意內容——拿它當基準，倒退永遠抓不到。
    #    `previous_d_state` 參數保留：A4 差異日誌、降級沿用、logic_checks 仍在用它，
    #    只是 X1／X2 不再以它為基準。
    # 外部程式審查 H-02：先確認認得出事件，再去查基準。
    if not _raw_event_key(state):
        detail = ("本報沒有事件名稱，無法確認與上一報是否同一事件，X1／X2 不比對"
                  "（不以共用的 unknown-event 當事件身分）")
        skips.append(make_skip(SKIP_NO_EVENT_KEY, detail, "X1"))
        skips.append(make_skip(SKIP_NO_EVENT_KEY, detail, "X2"))
        return {"errors": [], "skips": skips, "snapshot": snapshot}

    baseline = _load_approved_baseline(state, db_path)
    if not baseline:
        # report_seq 非整數時上面的第一報分支不會攔（它只認 int），這裡不能直接減 1，
        # 否則 CLI 傳進奇怪的報次會在「說明為什麼沒比」的時候炸掉。
        prev_seq = f"第 {report_seq - 1} 報" if isinstance(report_seq, int) else "上一報"
        detail = (f"查無同事件{prev_seq}的已核准版本（或該報產製時尚未保存"
                  f"跨報基準），X1／X2 不比對")
        skips.append(make_skip(SKIP_NO_APPROVED_BASELINE, detail, "X1"))
        skips.append(make_skip(SKIP_NO_APPROVED_BASELINE, detail, "X2"))
        return {"errors": [], "skips": skips, "snapshot": snapshot}

    # ③ 事件切換：基準已依 event_key 選報，這裡是第二道防線——快照自己帶的
    #    event_key 若對不上，寧可不比也不要比錯。
    #    ⚠ 外部程式審查 H-01：這裡必須用**和查詢同一把尺**。原本是
    #    `str(a).strip() != str(b).strip()`，於是「Typhoon  A」與「typhoon a」
    #    查得到基準、卻馬上被判成跨事件整段 skip——E009 漏掉而且外觀完全正常。
    prev_cumulative = baseline.get("cumulative")
    prev_event = prev_cumulative.get("event_key") if isinstance(prev_cumulative, dict) else None
    cur_event = snapshot.get("event_key")
    if (prev_event and cur_event
            and _normalize_event(prev_event) != _normalize_event(cur_event)):
        detail = f"上一報事件為「{prev_event}」，本報為「{cur_event}」，跨事件不比對累計值"
        skips.append(make_skip(SKIP_EVENT_SWITCHED, detail, "X1"))
        skips.append(make_skip(SKIP_EVENT_SWITCHED, detail, "X2"))
        return {"errors": [], "skips": skips, "snapshot": snapshot}

    errors = check_cumulative_regression(
        snapshot, baseline,
        overrides=overrides, skips=skips, standdown=is_standdown(state),
    )
    errors += check_report_time_regression(raw_evidence, baseline, skips=skips)
    return {"errors": errors, "skips": skips, "snapshot": snapshot}
