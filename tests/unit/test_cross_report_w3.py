"""W3：跨報基準改吃已核准版本，並補上「上一報有、這一報抓不到」這道擋。

三件事分開測，因為它們壞掉的樣子不一樣：

1. **X1／X2 的基準**（`cross_report_checks`）——原本吃前端送來的 `previousDState`，
   而寫入端 `saveDStateSnapshot` 是死碼（`dashboard/pages/index.js:307` 定義後
   從未被呼叫），所以正式路徑上這兩道規則**從來沒有真的比對過**，永遠 skip。
   改成由伺服器端向帳本要「同事件第 N-1 報、已核准」的版本。

2. **NV-B001**（`numeric_validation`）——查無合格基準原本是 P2 failed 直接擋，
   造成「第一報沒核可 → 第二報永遠發不出去」的死結。改為**不阻擋但必須標示**。
   ⚠ 只斷言「不阻擋」會漏掉標示要求，所以每一條都同時驗 alerts。

3. **NV-X005／NV-X006**（業務單位 2026-09-16 裁示的新規則）——
   「上一報那格有真實資料、這一報抓不到（範本填 0）」要擋；
   「上一報有資料、這一報**確實抓到**而數字真的是 0」（例：已全部復電）要放行。
   這兩件事在報告上長得一模一樣，分野是 `status`，不是數值大小。
"""
from pathlib import Path

from backend.services import cross_report_checks, draft_manifest, report_store
from backend.services.numeric_validation import validate_numeric_report
from backend.services.report_store import approve_report


EVENT = "測試颱風"
KEY = "evacuation_rows:太麻里鄉/香蘭村:累計撤離"

SOURCE = {
    "source_system": "TTFD_BOARD_DB",
    "source_mode": "primary",
    "source_locator": "mysql://board/evacuation",
    "source_field": "evacuation.total",
    "source_record_id": "evacuation#42",
}


def _match(kind: str, *, key: str = KEY, field_class: str = "cumulative_strict") -> dict:
    return {
        "kind": kind,
        "canonical_key": key,
        "field_class": field_class,
        "table_id": "evacuation_rows",
        "row_key": "太麻里鄉/香蘭村",
        "row_label": "太麻里鄉",
        "column": "累計撤離",
        "row_index": 0,
        "column_index": 5,
        "docx_bookmark": "vp_test",
        "source": SOURCE if kind in {"sourced", "derived"} else None,
    }


def _sourced(value, *, key: str = KEY, field_class: str = "cumulative_strict") -> dict:
    """看板確實回了這個數字——包含「確實查到，而且真的是 0」。"""
    return {
        "provenance_id": "VP-0001", "rendered": str(value), "value": value,
        "status": "sourced", "chapter": "撤離及收容情形", "section": "撤離人數",
        "line_no": 12, "start": 20, "end": 23, "location_id": "L12:C21-23",
        "matches": [_match("sourced", key=key, field_class=field_class)],
    }


def _placeholder(*, key: str = KEY, field_class: str = "cumulative_strict") -> dict:
    """看板沒回資料，範本照格式填 0——長得跟真實的 0 一模一樣。"""
    return {
        "provenance_id": "VP-0001", "rendered": "0", "value": 0,
        "status": "no_data_placeholder", "chapter": "撤離及收容情形", "section": "撤離人數",
        "line_no": 12, "start": 20, "end": 23, "location_id": "L12:C21-23",
        "matches": [_match("no_data_placeholder", key=key, field_class=field_class)],
    }


def _body(value) -> str:
    return f"累計撤離 {value} 人"


def _validate(db_path: Path, run_id: str, seq: int, records: list, *, body: str = "x 1 y"):
    return validate_numeric_report(
        run_id=run_id, event=EVENT, report_seq=seq,
        provenance_records=records,
        value_summary={"total": len(records), "unsourced_count": 0},
        draft_body=body, db_path=db_path,
    )


def _approve(db_path: Path, run_id: str, body: str, seq: int) -> None:
    """走完整核准鏈：草稿進 manifest → 核可時綁定那份內容。

    不走完整鏈會建出「核可了 run_id、沒核可內容」的報，那是 W0 之後
    基準查詢本來就該拒絕的狀態，拿它當基準測到的不是跨報比對。
    """
    draft_manifest.record_draft(run_id, body, report_seq=seq, event=EVENT, db_path=db_path)
    approve_report(run_id, actor="tester", content=body, db_path=db_path)


def _rule_ids(result: dict) -> set:
    return {check["rule_id"] for check in result["checks"]}


def _check_by_id(result: dict, rule_id: str) -> dict:
    hits = [check for check in result["checks"] if check["rule_id"] == rule_id]
    assert hits, f"沒有 {rule_id}：實際有 {sorted(_rule_ids(result))}"
    return hits[0]


# ── ① NV-B001：查無合格基準 → 不阻擋，但一定要標示 ────────────────────

def test_missing_baseline_does_not_block_but_is_marked(tmp_path):
    """第 2 報找不到已核准的第 1 報：可以發布，但必須看得到這件事。

    修復前：NV-B001 是 P2 failed → publicationAllowed=False（死結）。
    """
    result = _validate(tmp_path / "ledger.sqlite", "RUN-2", 2, [_sourced(100)])

    assert result["publicationAllowed"] is True, "查無基準不應阻擋發布"
    check = _check_by_id(result, "NV-B001")
    assert check["severity"] == "P3"
    assert check["status"] != "failed"
    # 標示要求：不能只是「不擋」，承辦人要看得到本報沒做跨報比對
    assert any(item.get("rule_id") == "NV-B001" for item in result["alerts"]), \
        "NV-B001 必須進 alerts，否則承辦人不會知道這一報沒比過"
    assert result["status"] == "warning"
    assert result["baseline"]["status"] == "missing"


def test_first_report_still_not_applicable(tmp_path):
    """第 1 報維持 NV-B000 不適用，不可因為 B001 改了就跟著變 warning。"""
    result = _validate(tmp_path / "ledger.sqlite", "RUN-1", 1, [_sourced(100)])
    assert result["publicationAllowed"] is True
    assert result["baseline"]["status"] == "not_applicable"
    assert "NV-B001" not in _rule_ids(result)


# ── ② 新規則：上一報有資料、這一報抓不到 → 擋 ─────────────────────────

def test_previous_sourced_current_placeholder_is_blocked(tmp_path):
    """上一報 100 人（有來源）→ 這一報看板沒回、範本填 0：必須擋。

    修復前：placeholder 被 `_current_values` 濾掉，這個 key 只會落成
    NV-X004「上一報存在、這一報未出現」P3，**不阻擋**——未知悄悄變成零。
    """
    db_path = tmp_path / "ledger.sqlite"
    assert _validate(db_path, "RUN-1", 1, [_sourced(100)], body=_body(100))["publicationAllowed"]
    _approve(db_path, "RUN-1", _body(100), 1)

    result = _validate(db_path, "RUN-2", 2, [_placeholder()], body=_body(0))

    assert result["publicationAllowed"] is False, "上一報有資料、這一報抓不到，必須擋下來"
    check = _check_by_id(result, "NV-X005")
    assert check["severity"] == "P2"
    assert check["status"] == "failed"
    assert check["canonical_key"] == KEY
    assert check["previous"] == 100
    # 訊息要講得出是哪一格、上一報多少、為什麼擋
    assert "100" in check["message"]


def test_previous_sourced_current_real_zero_is_allowed(tmp_path):
    """上一報 100 人 → 這一報**確實查到** 0（例如已全部撤回）：要放行。

    這是業務單位明確要求不能擋的情境。它與上一個測試在報告上都印 0，
    分野只在 status。
    """
    db_path = tmp_path / "ledger.sqlite"
    assert _validate(db_path, "RUN-1", 1, [_sourced(100)], body=_body(100))["publicationAllowed"]
    _approve(db_path, "RUN-1", _body(100), 1)

    result = _validate(db_path, "RUN-2", 2, [_sourced(0)], body=_body(0))

    assert "NV-X005" not in _rule_ids(result), "確實查到的 0 不是抓不到，不可擋"
    # 累計型欄位下降仍照原規則落 NV-X001（P2）——這一題只保證不是被新規則擋的
    assert _check_by_id(result, "NV-X001")["previous"] == 100


def test_snapshot_field_real_zero_still_publishable(tmp_path):
    """快照型欄位確實查到 0（已全部復電）→ 完全不阻擋，只記 NV-X002。"""
    db_path = tmp_path / "ledger.sqlite"
    key = "lifeline_rows:電力:影響數目"
    prev = [_sourced(1200, key=key, field_class="snapshot")]
    assert _validate(db_path, "RUN-1", 1, prev, body=_body(1200))["publicationAllowed"]
    _approve(db_path, "RUN-1", _body(1200), 1)

    result = _validate(db_path, "RUN-2", 2,
                       [_sourced(0, key=key, field_class="snapshot")], body=_body(0))

    assert result["publicationAllowed"] is True, "已復電歸零是合法的，不能擋"
    assert "NV-X005" not in _rule_ids(result)
    assert _check_by_id(result, "NV-X002")["current"] == 0


def test_first_report_placeholder_not_hit_by_cross_report_rule(tmp_path):
    """第 1 報整片 placeholder：跨報規則不適用，不得誤報 NV-X005。"""
    result = _validate(tmp_path / "ledger.sqlite", "RUN-1", 1, [_placeholder()])
    assert "NV-X005" not in _rule_ids(result)
    assert result["baseline"]["status"] == "not_applicable"


def test_placeholder_baseline_is_not_comparable(tmp_path):
    """基準那一格本身是未知：不可拿未知當 0 去比，落成不可比且不阻擋。

    目前 placeholder 報核不了，所以這條撞不到；一旦需求 6 開放例外核可，
    `_baseline_values` 不過濾狀態就會變成真的比較漏洞（外部審查計畫 6.5）。
    """
    db_path = tmp_path / "ledger.sqlite"
    _validate(db_path, "RUN-1", 1, [_placeholder()], body=_body(0))
    # 直接放行核准，模擬「需求 6 開啟後的例外核可報」
    report_store.upsert_report("RUN-1", validation_status="passed",
                               publication_blocked=False, db_path=db_path)
    _approve(db_path, "RUN-1", _body(0), 1)

    result = _validate(db_path, "RUN-2", 2, [_sourced(5)], body=_body(5))

    check = _check_by_id(result, "NV-X006")
    assert check["severity"] == "P3"
    assert check["status"] == "not_comparable"
    assert result["publicationAllowed"] is True
    assert "NV-X002" not in _rule_ids(result), "未知→已知不可當成『快照變更』"


# ── ③ X1／X2 的基準改由伺服器端取得 ──────────────────────────────────

def _state(seq: int, *, evacuated: int, event: str = EVENT) -> dict:
    return {
        "report_seq": seq,
        "event_name": event,
        "evacuation_rows": [{"鄉鎮市": "太麻里鄉", "累計撤離": evacuated}],
    }


def test_x1_skips_with_explicit_reason_when_no_approved_baseline(tmp_path):
    """查無已核准的 N-1：X1／X2 明確 skip，理由要講得出是「沒有已核准基準」。

    修復前這裡回的是 `no_previous_snapshot`（前端沒存快照），
    把「基準來源換了」說成「前端沒存」，查起來會找錯地方。
    """
    result = cross_report_checks.run_cross_report_checks(
        _state(2, evacuated=50), [], None, db_path=tmp_path / "ledger.sqlite")

    assert result["errors"] == []
    reasons = {skip["reason"] for skip in result["skips"]}
    assert cross_report_checks.SKIP_NO_APPROVED_BASELINE in reasons
    assert {skip["check"] for skip in result["skips"]} == {"X1", "X2"}


def test_x1_uses_approved_baseline_not_frontend_previous_d_state(tmp_path):
    """前端送來的 previousDState 不再是基準：帳本說 100，就以 100 為準。

    修復前：前端可以送任意 `previousDState`；這裡送一個「上一報 0」的假基準，
    於是 100 → 50 的倒退完全不會被發現。
    """
    db_path = tmp_path / "ledger.sqlite"
    body = _body(100)
    _validate(db_path, "RUN-1", 1, [_sourced(100)], body=body)
    report_store.record_cross_report_baseline(
        "RUN-1",
        {"cumulative": {"evacuated_cumulative": 100.0, "event_key": EVENT, "report_seq": 1},
         "report_observation_time": "2026-09-16T08:00:00+08:00"},
        db_path=db_path)
    _approve(db_path, "RUN-1", body, 1)

    forged = {"cumulative": {"evacuated_cumulative": 0.0, "event_key": EVENT, "report_seq": 1}}
    result = cross_report_checks.run_cross_report_checks(
        _state(2, evacuated=50), [], forged, db_path=db_path)

    codes = {error["code"] for error in result["errors"]}
    assert "E009" in codes, f"應以帳本的 100 為基準抓到倒退，實際：{result}"


def test_cross_report_baseline_is_persisted_by_report_store(tmp_path):
    """基準快照要真的寫得進帳本 payload，而且不會蓋掉數值檢核摘要。

    W4 的教訓：`payload` 不 merge 就會整份蓋掉前一次寫的內容
    （commit 06c2dc6）——這裡直接驗兩者並存。
    """
    db_path = tmp_path / "ledger.sqlite"
    _validate(db_path, "RUN-1", 1, [_sourced(100)], body=_body(100))
    report_store.record_cross_report_baseline(
        "RUN-1",
        {"cumulative": {"evacuated_cumulative": 100.0, "event_key": EVENT, "report_seq": 1},
         "report_observation_time": "2026-09-16T08:00:00+08:00"},
        db_path=db_path)

    report = report_store.get_report("RUN-1", db_path=db_path)
    payload = report["payload"]
    assert payload["cross_report_baseline"]["cumulative"]["evacuated_cumulative"] == 100.0
    assert "numeric_validation" in payload, "不得蓋掉數值檢核摘要"


# ── ④ 外部程式審查後修：事件識別的兩個洞 ─────────────────────────────

def _state_with_event(seq: int, event: str, evacuated: int) -> dict:
    return {
        "report_seq": seq,
        "event_name": event,
        "evacuation_rows": [{"鄉鎮市": "太麻里鄉", "累計撤離": evacuated}],
    }


def _baseline_of(event: str, evacuated: float) -> dict:
    """照正式 A4 的形狀：`extract_cumulative_snapshot` 會把**原字串**寫進
    `cumulative.event_key`（`cross_report_checks.py` 的 `event_key_of`）。"""
    return {
        "cumulative": {"evacuated_cumulative": evacuated,
                       "event_key": event, "report_seq": 1},
        "report_observation_time": "2026-09-16T08:00:00+08:00",
    }


def _seed_and_approve(db_path: Path, event: str, evacuated: float) -> None:
    report_store.upsert_report(
        "BASE-1", event=event,
        event_key=__import__("backend.services.numeric_validation", fromlist=["x"])
        .normalize_event_key(event),
        report_seq=1, validation_status="passed", publication_blocked=False,
        db_path=db_path)
    report_store.record_cross_report_baseline(
        "BASE-1", _baseline_of(event, evacuated), db_path=db_path)
    draft_manifest.record_draft("BASE-1", "基準", report_seq=1, event=event, db_path=db_path)
    approve_report("BASE-1", actor="tester", content="基準", db_path=db_path)


def test_same_event_with_different_case_still_compares(tmp_path):
    """外部審查 H-01：大小寫／空白不同的**同一個事件**不得被判成事件切換。

    我原本只在「查詢基準」時正規化，第二道防線（事件切換判定）還是拿原字串比。
    結果是查得到基準、卻馬上整段 skip——E009 漏掉，而且外觀完全正常。
    """
    db_path = tmp_path / "ledger.sqlite"
    _seed_and_approve(db_path, "Typhoon  A", 100.0)

    result = cross_report_checks.run_cross_report_checks(
        _state_with_event(2, "typhoon a", 50), [], None, db_path=db_path)

    reasons = {skip["reason"] for skip in result["skips"]}
    assert cross_report_checks.SKIP_EVENT_SWITCHED not in reasons, \
        f"同一事件不同大小寫被誤判成事件切換：{result['skips']}"
    assert "E009" in {error["code"] for error in result["errors"]}


def test_genuinely_different_event_still_skips(tmp_path):
    """正向配對：真的不同事件仍要 skip，不能為了修 H-01 把這道拆掉。"""
    db_path = tmp_path / "ledger.sqlite"
    _seed_and_approve(db_path, "山陀兒", 100.0)

    # 帳本依 event_key 選報，這裡直接餵一份別的事件的基準模擬快照被寫錯
    forged = _baseline_of("凱米", 100.0)
    import backend.services.cross_report_checks as crc
    original = crc._load_approved_baseline
    crc._load_approved_baseline = lambda state, db_path=None: forged
    try:
        result = crc.run_cross_report_checks(
            _state_with_event(2, "山陀兒", 50), [], None, db_path=db_path)
    finally:
        crc._load_approved_baseline = original

    assert cross_report_checks.SKIP_EVENT_SWITCHED in {s["reason"] for s in result["skips"]}
    assert result["errors"] == []


def test_missing_event_name_does_not_borrow_another_events_baseline(tmp_path):
    """外部審查 H-02：沒有事件名時不得用共用的 `unknown-event` 當事件身分。

    舊版 `normalize_event_key(None)` 會回共用的 `"unknown-event"`（現已改回空字串）。兩個**不同事件**都漏填
    事件名時，第 2 報會拿第 1 報當基準並產出 E009——把無法確認是否同一事件的
    資料當成倒退。這是 W3 把 X1/X2 接上帳本查詢才新開的風險。
    """
    db_path = tmp_path / "ledger.sqlite"
    report_store.upsert_report(
        "BASE-1", event=None, event_key="unknown-event", report_seq=1,
        validation_status="passed", publication_blocked=False, db_path=db_path)
    report_store.record_cross_report_baseline(
        "BASE-1", {"cumulative": {"evacuated_cumulative": 100.0, "event_key": None,
                                  "report_seq": 1}}, db_path=db_path)
    draft_manifest.record_draft("BASE-1", "基準", report_seq=1, event="x", db_path=db_path)
    approve_report("BASE-1", actor="tester", content="基準", db_path=db_path)

    state = {"report_seq": 2, "evacuation_rows": [{"鄉鎮市": "太麻里鄉", "累計撤離": 50}]}
    result = cross_report_checks.run_cross_report_checks(state, [], None, db_path=db_path)

    assert result["errors"] == [], "認不出事件時不得比對，更不得報 E009"
    assert cross_report_checks.SKIP_NO_EVENT_KEY in {s["reason"] for s in result["skips"]}
    assert {skip["check"] for skip in result["skips"]} == {"X1", "X2"}
