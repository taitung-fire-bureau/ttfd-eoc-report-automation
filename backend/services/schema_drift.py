"""
Schema Drift detection service.

對應 TODO-B2（資料欄位監控）。

當 CWA / TTFD API 上游悄悄改了 JSON 結構（欄位改名、巢狀層級變動、必填欄位消失），
本服務在 A1 / A2 解析之前先比對「期望 schema vs 實際 payload」，產出 DriftEvent 清單。

設計原則：
- **不阻斷** pipeline — drift 預設為 P3 警示（同異常分級 P3 = 標記繼續）
- **CRITICAL_PATH 缺漏才升 P2** — 例如 CWA 的 `records.Station` 整個消失，這時下游
  也跑不下去，需 Hard Gate 介入
- **不限制 extra 欄位** — 上游加新欄位（additive）不視為 drift，避免噪音
- **純函式 + dataclass** — 不嵌入 LangGraph node，由 A1/A2 在 fetch 之後呼叫

E007 = SCHEMA_DRIFT；4 大類屬於 A=來源（與 E001/E002 同類）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

# ── DriftKind ───────────────────────────────────────────────


class DriftKind(str, Enum):
    """drift 事件分類。"""
    MISSING_REQUIRED = "missing_required"   # 期望的 required path 不存在
    TYPE_MISMATCH = "type_mismatch"         # path 存在但類型不對（如 list 變成 dict）
    EMPTY_REQUIRED = "empty_required"       # path 存在但值為空（如 stations 是空 list）


@dataclass
class PathExpectation:
    """單一 path 的期望。

    path 支援巢狀（用 '.' 分隔），列表項目用 '[]' 標示 — 例：
        "records.Station[].StationId"
    表示 records.Station 是 list、每個元素應有 StationId。

    Args:
        path: 「.」分隔的 dotted path，可含 `[]` 列表通配
        expected_type: 期望類型；str / dict / list / int / float / "any"
        critical: True 時缺漏會升級為 P2（其他預設 P3）
        min_length: list / str 類型時的最小長度（None 表不檢查）
    """
    path: str
    expected_type: str
    critical: bool = False
    min_length: Optional[int] = None


@dataclass
class SchemaExpectation:
    """單一資料來源的整體 schema 期望集合。"""
    source_name: str           # e.g. "CWA_Rainfall_O-A0002-001"
    required_paths: list[PathExpectation] = field(default_factory=list)


@dataclass
class DriftEvent:
    """偵測到的 drift 事件。"""
    kind: DriftKind
    path: str
    expected_type: str
    actual_repr: str
    critical: bool = False

    def severity(self) -> str:
        """critical paths 缺漏 → P2；其他 → P3（警示但不阻斷）。"""
        return "P2" if self.critical else "P3"


# ── 已知資料來源的 schema 期望 ────────────────────────────────


CWA_RAINFALL_SCHEMA = SchemaExpectation(
    source_name="CWA_Rainfall_O-A0002-001",
    required_paths=[
        PathExpectation("records", "dict", critical=True),
        PathExpectation("records.Station", "list", critical=True, min_length=1),
        PathExpectation("records.Station[].StationId", "str", critical=True),
        PathExpectation("records.Station[].StationName", "str"),
        PathExpectation("records.Station[].GeoInfo", "dict"),
        PathExpectation("records.Station[].GeoInfo.TownName", "str"),
        PathExpectation("records.Station[].ObsTime", "dict", critical=True),
        PathExpectation("records.Station[].ObsTime.DateTime", "str", critical=True),
        PathExpectation("records.Station[].RainfallElement", "dict", critical=True),
        PathExpectation(
            "records.Station[].RainfallElement.Past10Min.Precipitation",
            "any",
            critical=True,
        ),
    ],
)


CWA_WEATHER_SCHEMA = SchemaExpectation(
    source_name="CWA_Weather_O-A0001-001",
    required_paths=[
        PathExpectation("records", "dict", critical=True),
        PathExpectation("records.Station", "list", critical=True, min_length=1),
        PathExpectation("records.Station[].StationId", "str", critical=True),
        PathExpectation("records.Station[].StationName", "str"),
        PathExpectation("records.Station[].ObsTime.DateTime", "str", critical=True),
        PathExpectation("records.Station[].WeatherElement", "dict", critical=True),
        PathExpectation("records.Station[].WeatherElement.WindSpeed", "any"),
        PathExpectation(
            "records.Station[].WeatherElement.GustInfo.PeakGustSpeed",
            "any",
        ),
    ],
)


TTFD_BOARD_SCHEMA = SchemaExpectation(
    source_name="TTFD_Fire_Board",
    required_paths=[
        PathExpectation("disasters", "list", critical=True),
        PathExpectation("disasters[].category", "str", critical=True),
        PathExpectation("disasters[].content", "str"),
        PathExpectation("disasters[].department", "str"),
        PathExpectation("disasters[].timestamp", "str", critical=True),
    ],
)


SCHEMA_REGISTRY: dict[str, SchemaExpectation] = {
    CWA_RAINFALL_SCHEMA.source_name: CWA_RAINFALL_SCHEMA,
    CWA_WEATHER_SCHEMA.source_name: CWA_WEATHER_SCHEMA,
    TTFD_BOARD_SCHEMA.source_name: TTFD_BOARD_SCHEMA,
}


# ── 路徑解析與比對 ───────────────────────────────────────────


_TYPE_CHECKERS: dict[str, Any] = {
    "dict": dict,
    "list": list,
    "str": str,
    "int": int,
    "float": (int, float),
    "any": object,
}


def check_type(value: Any, expected_type: str) -> bool:
    """檢查 value 是否符合 expected_type。`any` 接受任何非 None。

    階段 4（DEVLOG-060）由 `_check_type` 提升為 public：Format Gate 的 FMT-TYPE
    直接重用本函式，避免全系統出現第二套型別檢查表。`_check_type` 保留為別名。
    """
    if expected_type == "any":
        return value is not None
    checker = _TYPE_CHECKERS.get(expected_type)
    if checker is None:
        return True  # 未知期望類型 → 不檢查（守備性）
    return isinstance(value, checker)


_check_type = check_type  # back-compat 別名（既有測試/呼叫端）


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, (list, str, dict)) and len(value) == 0:
        return True
    return False


def _walk_path(payload: Any, path: str) -> list[tuple[str, Any, bool]]:
    """走訪 dotted path，回傳 [(absolute_path, value, found)]。

    `[]` 用於列表通配 — 對該段所有元素逐一展開。

    語意：
    - found=True：成功解析到 value
    - found=False：中途有 segment 缺漏 / 類型錯誤；回傳值為 None，**只記錄一筆**
      在失敗的深度（不繼續往下展開子路徑，避免「父缺漏」噴出多筆「子缺漏」噪音）
    - 通配符遇空 list：vacuously satisfied，回傳空 list（呼叫端不會收到任何事件）
    """
    if not path:
        return [("", payload, True)]

    parts = path.split(".")
    results: list[tuple[str, Any, bool]] = [("", payload, True)]

    for seg in parts:
        next_results: list[tuple[str, Any, bool]] = []
        is_list_wildcard = seg.endswith("[]")
        key = seg[:-2] if is_list_wildcard else seg

        for abs_path, current, found in results:
            # found=False 的分支已在前一個 segment 結算（短路），不再展開
            if not found:
                next_results.append((abs_path, current, False))
                continue

            if not isinstance(current, dict) or key not in current:
                # 失敗只記在「失敗的深度」— 用 abs_path + seg 標記，並 short-circuit
                next_abs = f"{abs_path}.{seg}" if abs_path else seg
                next_results.append((next_abs, None, False))
                continue

            value = current[key]
            next_abs = f"{abs_path}.{key}" if abs_path else key

            if is_list_wildcard:
                if not isinstance(value, list):
                    next_results.append((f"{next_abs}[]", value, False))
                    continue
                if not value:
                    # 空 list — vacuously satisfied，不展開、不發事件
                    continue
                for idx, item in enumerate(value):
                    next_results.append((f"{next_abs}[{idx}]", item, True))
            else:
                next_results.append((next_abs, value, True))

        results = next_results

    return results


# ── 主 API ───────────────────────────────────────────────────


def detect_schema_drift(
    payload: Any,
    expectation: SchemaExpectation,
) -> list[DriftEvent]:
    """比對 payload 與 expectation，回傳所有 drift 事件清單。

    無 drift 時回傳空 list。
    """
    events: list[DriftEvent] = []

    if payload is None:
        # 整包 None — 直接報所有 critical paths 為 MISSING
        for exp in expectation.required_paths:
            if exp.critical:
                events.append(DriftEvent(
                    kind=DriftKind.MISSING_REQUIRED,
                    path=exp.path,
                    expected_type=exp.expected_type,
                    actual_repr="<payload is None>",
                    critical=True,
                ))
        return events

    for exp in expectation.required_paths:
        walked = _walk_path(payload, exp.path)

        for abs_path, value, found in walked:
            if not found:
                events.append(DriftEvent(
                    kind=DriftKind.MISSING_REQUIRED,
                    path=abs_path,
                    expected_type=exp.expected_type,
                    actual_repr="<missing>",
                    critical=exp.critical,
                ))
                continue

            if value is None:
                events.append(DriftEvent(
                    kind=DriftKind.EMPTY_REQUIRED,
                    path=abs_path,
                    expected_type=exp.expected_type,
                    actual_repr="None",
                    critical=exp.critical,
                ))
                continue

            if not _check_type(value, exp.expected_type):
                events.append(DriftEvent(
                    kind=DriftKind.TYPE_MISMATCH,
                    path=abs_path,
                    expected_type=exp.expected_type,
                    actual_repr=type(value).__name__,
                    critical=exp.critical,
                ))
                continue

            # min_length 檢查（list / str）
            if exp.min_length is not None:
                if isinstance(value, (list, str)) and len(value) < exp.min_length:
                    events.append(DriftEvent(
                        kind=DriftKind.EMPTY_REQUIRED,
                        path=abs_path,
                        expected_type=exp.expected_type,
                        actual_repr=f"len={len(value)}",
                        critical=exp.critical,
                    ))
                    continue

    return events


def summarize_drift(events: list[DriftEvent], source_name: str) -> Optional[str]:
    """把 drift 事件清單轉成單行人類可讀摘要，方便寫進 ActiveError.description。

    回傳 None 表示無 drift。
    """
    if not events:
        return None
    critical_count = sum(1 for e in events if e.critical)
    warn_count = len(events) - critical_count
    head_examples = ", ".join(
        f"{e.kind.value}@{e.path}({e.actual_repr})" for e in events[:3]
    )
    return (
        f"{source_name} schema drift: {critical_count} critical / {warn_count} warn — "
        f"{head_examples}" + ("..." if len(events) > 3 else "")
    )
