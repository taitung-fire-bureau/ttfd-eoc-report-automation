"""SQLite store 後端基礎（R2 #2 — file store → sqlite）。

提供 store 共用的連線（WAL + busy_timeout）與「序列化寫入」交易，
讓 read-modify-write 改為單筆 row + BEGIN IMMEDIATE，根治多進程 lost-update。

backend 選擇由 `EOC_STORE_BACKEND`（json|sqlite，預設 json）控制 → 主線零變更。
目前涵蓋 tickets（試點）；其餘 store 待 JS driver 環境具備後一併遷移。
"""
from __future__ import annotations

import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from backend.utils.safe_path import env_path

ROOT = Path(__file__).resolve().parents[2]


def get_store_backend() -> str:
    """目前 store 後端：'json'（預設）或 'sqlite'。"""
    return (os.getenv("EOC_STORE_BACKEND") or "json").lower()


def get_db_path() -> Path:
    # EOC_SQLITE_PATH 可覆寫（測試隔離用）；值須通過 safe_path 的字元白名單。
    return env_path("EOC_SQLITE_PATH") or (ROOT / "data" / "eoc.sqlite")


def _enable_wal(conn: sqlite3.Connection, *, attempts: int = 50, delay: float = 0.05) -> None:
    """切換 journal mode 為 WAL；行為等價但對併發首開健壯。

    rollback→WAL 轉換需短暫 exclusive lock，且當另一條連線同時開著時，此 SQLITE_BUSY 不一定
    觸發 busy handler 重試 → 兩 thread 在全新 DB 同時首開時會有一條直接「database is locked」。
    故：先讀目前 mode（不需鎖），非 wal 才嘗試切換並有界重試。一旦任一連線成功切到 WAL，
    DB 檔頭持久化為 WAL，後續設定即 no-op、不需 exclusive lock → 重試必收斂。
    """
    row = conn.execute("PRAGMA journal_mode").fetchone()
    if row and str(row[0]).lower() == "wal":
        return
    for i in range(attempts):
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc).lower() and i < attempts - 1:
                time.sleep(delay)
                continue
            raise


@contextmanager
def connect(
    db_path: str | os.PathLike, *, busy_timeout_ms: int = 5000
) -> Iterator[sqlite3.Connection]:
    """開連線（WAL 併發讀 + busy_timeout 寫鎖等待）。isolation_level=None → 交易自行 BEGIN。

    `busy_timeout_ms`：拿不到寫鎖時要等多久。預設 5 秒適合**必須寫成功**的資料
    （帳本、核可、數值檢核）——那些寧可慢也不能掉。

    但**盡力而為的觀測資料不該用這個預設**：鎖競爭時每次寫入白等 5 秒，一次產報數次
    寫入就是十幾秒，量測反而拖慢了它在量的東西（階段 8 code review M-04 實測 5.54 秒）。
    那類呼叫端應該傳一個短的值，等不到就放棄並記 error。
    """
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=busy_timeout_ms / 1000.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")  # 先設等待，再做 WAL 轉換
    _enable_wal(conn)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def write_txn(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """序列化寫入交易：BEGIN IMMEDIATE 立即取得寫鎖，使並行的 read-modify-write
    被序列化（後者讀到已提交狀態再改），不會互相覆蓋（lost-update）。"""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def init_tickets_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tickets (
            id          TEXT PRIMARY KEY,
            status      TEXT,
            severity    TEXT,
            class_      TEXT,
            source      TEXT,
            run_id      TEXT,
            created_at  TEXT,
            updated_at  TEXT,
            payload     TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets(status)")


def _add_column_if_missing(
    conn: sqlite3.Connection, table: str, name: str, sql_type: str
) -> None:
    """併發安全的 SQLite 欄位升級。

    兩個程序可能同時在 PRAGMA 看見缺欄；其中一個完成 ALTER 後，另一個會收到
    duplicate column。該情形代表目標已達成，其他 DDL 錯誤仍照常拋出。
    """
    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    if name in columns:
        return
    try:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}")
    except sqlite3.OperationalError as exc:
        if "duplicate column name" not in str(exc).lower():
            raise


def init_report_ledger_schema(conn: sqlite3.Connection) -> None:
    """報告帳本三表（每一報 / 每一步驟 / 操作 log）。

    與 `init_tickets_schema` 同風格（`IF NOT EXISTS`，可重複呼叫）。
    schema 刻意與 PostgreSQL 相容（純 TEXT/INTEGER/REAL + payload JSON 欄），
    未來量大可無痛升級（見 docs/technical/postgres_*.md）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS reports (
            run_id         TEXT PRIMARY KEY,
            event          TEXT,
            report_seq     INTEGER,
            report_time    TEXT,
            status         TEXT,
            overall_score  REAL,
            verdict        TEXT,
            human_decision TEXT,
            created_at     TEXT,
            completed_at   TEXT,
            payload        TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_reports_event ON reports(event)")
    # 數值檢核與發布狀態（既有 DB 逐欄冪等升級）。
    for name, sql_type in (
        ("event_key", "TEXT"), ("source_snapshot_id", "TEXT"),
        ("baseline_run_id", "TEXT"), ("validation_status", "TEXT"),
        ("publication_blocked", "INTEGER"), ("approved_at", "TEXT"),
        # 階段 6 後修 H-01：核可**內容**的綁定。只有 run_id 過閘等於「核可了某一報」，
        # 卻不等於「核可了這份內容」——這兩欄把核可鎖到一份具體的 bytes 上。
        ("approved_content_sha256", "TEXT"), ("approved_version", "INTEGER"),
        # 需求 2（2026-09-16）：**業務處置狀態**，與 `human_decision` 分開存。
        # `human_decision` 記的是「承辦人按了哪一顆按鈕」，`status=completed` 記的是
        # 「這次 runtime 跑完了」——兩個都回答不了「這個案子現在該怎麼辦」。
        # 退回修正之後案子並沒有結束，它在等「回源頭訂正、重新產一報」；
        # 少了這一欄，報表上它與「不採用、本報作廢」長得一模一樣。
        ("disposition", "TEXT"),
    ):
        _add_column_if_missing(conn, "reports", name, sql_type)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_reports_baseline "
        "ON reports(event_key, report_seq, human_decision, validation_status)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS run_steps (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id      TEXT,
            seq_no      INTEGER,
            step_name   TEXT,
            status      TEXT,
            started_at  TEXT,
            ended_at    TEXT,
            duration_ms INTEGER,
            error_code  TEXT,
            payload     TEXT
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_run_steps_run ON run_steps(run_id)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS action_log (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp  TEXT,
            username   TEXT,
            action     TEXT,
            run_id     TEXT,
            payload    TEXT NOT NULL,
            dedup_key  TEXT
        )
        """
    )
    # 既有資料庫升級：補 dedup_key 欄（冪等；ALTER 對已存在欄會報錯故先探查）。
    _add_column_if_missing(conn, "action_log", "dedup_key", "TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_action_log_run ON action_log(run_id)")
    # dedup_key 唯一約束：遷移列填雜湊受唯一保證；runtime append 留 NULL（多個 NULL 視為相異，不受限）。
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_action_log_dedup ON action_log(dedup_key)"
    )
    # run_alarms：把「哪報 / 哪 agent / 觸發什麼警示」變一等公民（A3 active_errors、
    # Hard Gate、Format Gate 失敗、Agent B verdict=FAIL）。原本 alarm 只隱含在
    # run_steps.error_code 單一欄位，無法直接查詢。schema 維持 PG 相容（純 TEXT/INTEGER）。
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS run_alarms (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id       TEXT,
            step_name    TEXT,
            alarm_type   TEXT,
            code         TEXT,
            severity     TEXT,
            detail       TEXT,
            triggered_at TEXT
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_run_alarms_run ON run_alarms(run_id)")

    # 需求 2（2026-09-16）：四表都要能用**同一個操作 ID** 串起來。
    # 少了它，一次退回修正在帳本裡是四張表各自獨立的列——查得到「有一筆退回」，
    # 但回答不了「reports 那一列的狀態、run_steps 那一步、action_log 那筆理由、
    # run_alarms 那個提醒，是不是同一次人工決策」。時間戳相近不是關聯，是猜測。
    for table in ("run_steps", "action_log", "run_alarms"):
        _add_column_if_missing(conn, table, "operation_id", "TEXT")
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{table}_operation "
            f"ON {table}(operation_id)"
        )
    _add_column_if_missing(conn, "reports", "review_operation_id", "TEXT")

    # 需求 2：人工審核操作的 **outbox**。
    #
    # 為什麼需要它：一次退回修正要寫兩個不同的 SQLite 檔（報告帳本、防竄改稽核帳本），
    # 沒有跨檔交易可用。中途失敗時，若沒有任何地方記著「這個操作打算做什麼」，
    # 就分不出「承辦人沒按」與「按了但沒記完」——而 checkpoint 早就前進了，
    # 那個決策在工作流裡已經生效，只是帳本上看不見。
    #
    # 所以這一列在 **resume 之前**就寫下（state='intent'），之後逐階段推進：
    #   intent → ledger_written（報告帳本四表完成）→ complete（稽核事件也寫進去了）
    # 沒走到 complete 的列就是待補的證據，由
    # `backend/scripts/reconcile_review_decisions.py` 續做**後面的帳本步驟**，
    # 絕不重跑 resume（那會把同一個決策在工作流裡套用兩次）。
    #
    # `operation_digest` 是決策內容的指紋。補寫時只比對 idempotency key 不夠——
    # 撞到同一個 key 只代表「有人用這個 operation_id 寫過」，不代表寫進去的是
    # 同一個決策；指紋不同就必須當場失敗，不能默默視為已完成。
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS review_operations (
            operation_id      TEXT PRIMARY KEY,
            run_id            TEXT NOT NULL,
            thread_id         TEXT,
            session_id        TEXT,
            decision          TEXT NOT NULL,
            disposition       TEXT,
            reason            TEXT,
            actor             TEXT,
            actor_role        TEXT,
            runtime_before    TEXT,
            runtime_after     TEXT,
            state             TEXT NOT NULL,
            operation_digest  TEXT NOT NULL,
            created_at        TEXT,
            updated_at        TEXT,
            ledger_written_at TEXT,
            completed_at      TEXT,
            audit_seq         INTEGER,
            audit_entry_hash  TEXT,
            last_error        TEXT
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_review_operations_run "
        "ON review_operations(run_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_review_operations_state "
        "ON review_operations(state)"
    )

    # DEVLOG-061（階段 5）：逐一數值的來源。獨立成表而非塞進 run_steps.payload——
    # 一份報告上千個數字，塞 payload 會直接撞上 report_store 的 8KB 守門，
    # 且「用 provenance_id 反查某個數字從哪來」需要能索引的欄位。schema 維持 PG 相容。
    # 階段 6 後修 H-01：**核可產物**（immutable）。
    #
    # 為什麼要獨立一張表而不是塞 reports.payload：
    #   1. 這是「發布時要被 render 的那份 bytes」本身，不是流程 metadata；
    #      reports.payload 有 8KB 守邊界，處置報告正文遠超過。
    #   2. append-only：核可一次寫一列，永不 UPDATE／DELETE。要重新核可就是新 version。
    #      發布閘查的是 (run_id, version, sha256)，任何人改了內容，sha 就對不上。
    #   3. renderer 只從這裡取內容——client 送來的 Markdown 一律只能拿來「宣告」，
    #      不能拿來「決定輸出什麼」。這是 H-01 的核心。
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS approved_artifacts (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id         TEXT NOT NULL,
            version        INTEGER NOT NULL,
            content_sha256 TEXT NOT NULL,
            content        TEXT NOT NULL,
            byte_size      INTEGER NOT NULL,
            approved_by    TEXT,
            created_at     TEXT NOT NULL,
            UNIQUE(run_id, version)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_approved_artifacts_run "
        "ON approved_artifacts(run_id, version DESC)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS report_values (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id         TEXT,
            provenance_id  TEXT,
            rendered       TEXT,
            value          REAL,
            status         TEXT,
            admin_category TEXT,
            chapter        TEXT,
            line_no        INTEGER,
            table_id       TEXT,
            column_name    TEXT,
            row_label      TEXT,
            field          TEXT,
            derivation     TEXT,
            source_system  TEXT,
            source_mode    TEXT,
            source_ref     TEXT,
            actor          TEXT,
            reason         TEXT,
            recorded_at    TEXT
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_report_values_run ON report_values(run_id)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_report_values_pid ON report_values(provenance_id)")
    for name, sql_type in (
        ("section_name", "TEXT"), ("start_offset", "INTEGER"), ("end_offset", "INTEGER"),
        ("location_id", "TEXT"), ("block_type", "TEXT"), ("row_index", "INTEGER"),
        ("column_index", "INTEGER"), ("docx_bookmark", "TEXT"),
        ("canonical_key", "TEXT"), ("field_class", "TEXT"),
        ("source_locator", "TEXT"), ("source_field", "TEXT"),
        ("source_record_id", "TEXT"), ("source_json", "TEXT"),
    ):
        _add_column_if_missing(conn, "report_values", name, sql_type)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_report_values_canonical "
        "ON report_values(run_id, canonical_key)"
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS source_snapshots (
            snapshot_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            event_key TEXT,
            report_seq INTEGER,
            source_digest TEXT NOT NULL,
            created_at TEXT NOT NULL,
            payload TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS report_value_checks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL,
            check_scope TEXT NOT NULL,
            rule_id TEXT NOT NULL,
            severity TEXT,
            status TEXT NOT NULL,
            canonical_key TEXT,
            baseline_run_id TEXT,
            message TEXT,
            detail TEXT,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_value_checks_run ON report_value_checks(run_id)"
    )
    conn.execute("""CREATE TABLE IF NOT EXISTS draft_freshness_reviews (
        run_id TEXT NOT NULL, content_sha256 TEXT NOT NULL, warnings TEXT NOT NULL,
        PRIMARY KEY (run_id, content_sha256))""")
    for operation in ("UPDATE", "DELETE"):
        conn.execute(f"""CREATE TRIGGER IF NOT EXISTS freshness_no_{operation.lower()}
            BEFORE {operation} ON draft_freshness_reviews
            BEGIN SELECT RAISE(ABORT, 'freshness reviews are append-only'); END""")
    # 草稿清單（階段 7 P0-A）：pipeline 產出草稿的當下就存下來，
    # 核可時用它回答「這份內容是不是本系統產出的」。append-only 同 approved_artifacts。
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS draft_manifests (
            run_id          TEXT NOT NULL,
            version         INTEGER NOT NULL,
            content_sha256  TEXT NOT NULL,
            content         TEXT NOT NULL,
            byte_size       INTEGER NOT NULL,
            report_seq      INTEGER,
            event           TEXT,
            sources_digest  TEXT,
            value_digest    TEXT,
            created_at      TEXT NOT NULL,
            UNIQUE(run_id, version)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_draft_manifests_sha "
        "ON draft_manifests(run_id, content_sha256)"
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS draft_manifests_no_update
        BEFORE UPDATE ON draft_manifests
        BEGIN SELECT RAISE(ABORT, 'draft_manifests is append-only'); END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS draft_manifests_no_delete
        BEFORE DELETE ON draft_manifests
        BEGIN SELECT RAISE(ABORT, 'draft_manifests is append-only'); END
        """
    )
    # P1-H：approved_artifacts 過去只是「程式碼慣例 append-only」，DB 沒有強制。
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS approved_artifacts_no_update
        BEFORE UPDATE ON approved_artifacts
        BEGIN SELECT RAISE(ABORT, 'approved_artifacts is append-only'); END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS approved_artifacts_no_delete
        BEFORE DELETE ON approved_artifacts
        BEGIN SELECT RAISE(ABORT, 'approved_artifacts is append-only'); END
        """
    )


def init_run_metrics_schema(conn: sqlite3.Connection) -> None:
    """成效量測表（階段 8）——一次產報一列。

    ## 為什麼要獨立一張表，而不是塞進 `run_steps` 或 `reports`

    `run_steps` 是 **LangGraph 節點的軌跡**，鎖在 `EOC_RUN_LEDGER`（預設 off）後面，
    而且承辦人實際在用的路徑乙（`run_pipeline.py`）根本不會產生節點事件。
    `reports` 是**這一報的業務狀態**（分數、決策、發布），不是它跑了多久。
    階段 8 要回答的是第三個問題——「這套系統的表現如何」——它跨越兩條產報路徑、
    要能無條件記錄，而且統計口徑（retry 不算新產報、三種 run_kind 分開）必須是
    schema 層面的事實，不能靠事後從別的表推。

    所以是**一報一列的彙總**，不是第二套 trace：`run_steps` 照舊，
    `agent_durations` 以 JSON 存在本表（7 個 agent × 幾個欄位，遠小於任何守門上限）。

    ## 主鍵與重試

    `run_id` 是主鍵。同一個 run_id 再跑一次 → `attempt_no += 1`，**不新增列**，
    所以「重試」在 schema 上就不可能被數成第二次產報。呼叫端明確宣告的重試
    （換了 run_id 但語意上是重跑同一份）另記 `retry_of_run_id`。

    schema 維持 PostgreSQL 相容（純 TEXT/INTEGER/REAL + JSON 存 TEXT）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS run_metrics (
            run_id                  TEXT PRIMARY KEY,
            run_kind                TEXT NOT NULL,
            trigger_type            TEXT,
            event                   TEXT,
            report_seq              INTEGER,
            attempt_no              INTEGER NOT NULL DEFAULT 1,
            retry_of_run_id         TEXT,
            collection_started_at   TEXT,
            draft_completed_at      TEXT,
            draft_duration_ms       INTEGER,
            agent_durations         TEXT,
            stopped_at              TEXT,
            run_ended_at            TEXT,
            attempt_status          TEXT,
            fallback_triggered      INTEGER NOT NULL DEFAULT 0,
            fallback_stale          INTEGER NOT NULL DEFAULT 0,
            fallback_unavailable    INTEGER NOT NULL DEFAULT 0,
            fallback_sources        TEXT,
            rule_block_count        INTEGER NOT NULL DEFAULT 0,
            rule_blocks             TEXT,
            ai_hint_count           INTEGER NOT NULL DEFAULT 0,
            ai_hints                TEXT,
            review_started_at       TEXT,
            review_ended_at         TEXT,
            review_duration_ms      INTEGER,
            human_rejection_count   INTEGER NOT NULL DEFAULT 0,
            modified_field_count    INTEGER,
            modified_field_method   TEXT,
            final_decision          TEXT,
            created_at              TEXT NOT NULL,
            updated_at              TEXT NOT NULL
        )
        """
    )
    # 既有 DB 冪等升級（階段 8 code review H-01：草稿完成時間不得在沒有草稿時被填）。
    for name, sql_type in (("run_ended_at", "TEXT"), ("attempt_status", "TEXT")):
        _add_column_if_missing(conn, "run_metrics", name, sql_type)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_run_metrics_kind ON run_metrics(run_kind)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_run_metrics_created ON run_metrics(created_at)"
    )


def init_weather_schema(conn: sqlite3.Connection) -> None:
    """常態性氣象觀測表（每次擷取的即時氣象資料皆入正式 DB）。

    與 `init_tickets_schema` 同風格（`IF NOT EXISTS`，可重複呼叫）；schema 維持
    PostgreSQL 相容（純 TEXT/REAL/INTEGER）。七個必要欄位：時間戳記（obs_time）、
    行政區（township）、雨量、風速、警戒層級（alert_level，接警特報 API 前為
    NULL 佔位——縣級警特報與測站觀測粒度不同，後續另立表 join）、資料來源
    （source）、擷取時間（collected_at）。

    以「測站 × 觀測時間 × 類型 × 來源」為唯一鍵：CWA 觀測約 10 分鐘一筆，
    排程重疊或重跑時 `INSERT ... ON CONFLICT DO NOTHING` 天然冪等。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS weather_observations (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            obs_time       TEXT,
            station_id     TEXT,
            station_name   TEXT,
            township       TEXT,
            obs_type       TEXT,
            rainfall_10min REAL,
            rainfall_1hr   REAL,
            rainfall_24hr  REAL,
            wind_speed     REAL,
            gust_speed     REAL,
            wind_direction TEXT,
            alert_level    TEXT,
            source         TEXT,
            collected_at   TEXT
        )
        """
    )
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_weather_obs_dedup "
        "ON weather_observations(station_id, obs_time, obs_type, source)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_weather_obs_time ON weather_observations(obs_time)"
    )


def init_parallel_validation_schema(conn: sqlite3.Connection) -> None:
    """人工×AI 平行驗證四表（階段 9）。

    ## 為什麼不塞進 `run_metrics` 或 `reports`

    `run_metrics` 量的是「系統自己跑得如何」，`reports` 記的是「這一報的業務狀態」。
    本階段要回答的是第三個問題——**「同一份輸入，人工做出來的與 AI 做出來的差在哪」**
    ——它的主體不是一次產報，而是**一次驗證**：一個 `validation_run_id` 底下掛著
    兩份（或更多）版本、一組逐欄判定、一串人工介入紀錄、一個最終核可結果。
    硬塞進以 `run_id` 為主鍵的表會立刻撞牆：人工那一份根本沒有 `run_id`。

    ## 四張表各自回答什麼

    - `validation_runs`：這次驗證是什麼模式、鎖定哪個資料截止時間、最後核可結果。
      `mode` 是必填且只有三個合法值——**歷史回溯／模擬演練／真實事件平行驗證是三種
      不同的證據**，混為一談就是對外造假，所以分類寫在 schema 裡而不是報告文字裡。
    - `validation_versions`：人工版與 AI 版各自的原文、雜湊、開始與完成時間。
      **append-only**：版本是證據，改了就不是同一份。要換內容就登錄新的 variant。
      `presence='absent'` 是一等公民——「人工版沒有保存」必須記得下來，
      不能用一份空字串假裝有。
    - `validation_comparisons` / `validation_findings`：逐章逐欄的判定。
      彙總與逐筆分開存，是因為報告要引用彙總、複驗要看逐筆。

    schema 維持 PostgreSQL 相容（純 TEXT/INTEGER + JSON 存 TEXT）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS validation_runs (
            validation_run_id TEXT PRIMARY KEY,
            mode              TEXT NOT NULL,
            event_key         TEXT,
            report_seq        INTEGER,
            data_cutoff       TEXT,
            cutoff_locked_at  TEXT,
            cutoff_source     TEXT,
            snapshot_digest   TEXT,
            snapshot_ref      TEXT,
            status            TEXT NOT NULL,
            final_decision    TEXT,
            decided_by        TEXT,
            decided_at        TEXT,
            decision_reason   TEXT,
            notes             TEXT,
            created_at        TEXT NOT NULL,
            updated_at        TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_validation_runs_mode ON validation_runs(mode)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_validation_runs_event "
        "ON validation_runs(event_key, report_seq)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS validation_versions (
            version_id        TEXT PRIMARY KEY,
            validation_run_id TEXT NOT NULL,
            side              TEXT NOT NULL,
            variant           TEXT NOT NULL,
            label             TEXT,
            author_kind       TEXT,
            author            TEXT,
            presence          TEXT NOT NULL,
            absent_reason     TEXT,
            content           TEXT,
            content_sha256    TEXT,
            byte_size         INTEGER,
            started_at        TEXT,
            completed_at      TEXT,
            duration_ms       INTEGER,
            run_id            TEXT,
            source_ref        TEXT,
            recorded_at       TEXT NOT NULL,
            registration_kind TEXT,
            record_sha256     TEXT,
            UNIQUE(validation_run_id, side, variant)
        )
        """
    )
    # 階段 10：`registration_kind` 記「這份版本是從哪一條路登錄進來的」。
    # 沒有它，通用的 `register` 指令就是「不可代填」的完整旁路——呼叫端自己在參數裡
    # 寫上 author_kind=human 與起訖時間，帳本看起來與真的人工交卷一模一樣。
    # `record_sha256` 是人工紀錄表原文的雜湊，讓「這個時間是從哪張表來的」查得回去。
    for name, sql_type in (("registration_kind", "TEXT"), ("record_sha256", "TEXT")):
        _add_column_if_missing(conn, "validation_versions", name, sql_type)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_validation_versions_run "
        "ON validation_versions(validation_run_id, side)"
    )
    # 版本是證據，不是工作區。就地改內容會讓「當初比的是哪一份」永遠說不清楚。
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS validation_versions_no_update
        BEFORE UPDATE ON validation_versions
        BEGIN SELECT RAISE(ABORT, 'validation_versions is append-only'); END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS validation_versions_no_delete
        BEFORE DELETE ON validation_versions
        BEGIN SELECT RAISE(ABORT, 'validation_versions is append-only'); END
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS validation_comparisons (
            comparison_id         TEXT PRIMARY KEY,
            validation_run_id     TEXT NOT NULL,
            baseline_version_id   TEXT,
            candidate_version_id  TEXT,
            pair_kind             TEXT NOT NULL,
            comparable            INTEGER NOT NULL,
            not_comparable_reason TEXT,
            same_count            INTEGER NOT NULL DEFAULT 0,
            different_count       INTEGER NOT NULL DEFAULT 0,
            missing_count         INTEGER NOT NULL DEFAULT 0,
            extra_count           INTEGER NOT NULL DEFAULT 0,
            not_comparable_count  INTEGER NOT NULL DEFAULT 0,
            baseline_field_count  INTEGER,
            candidate_field_count INTEGER,
            chapter_summary       TEXT,
            structure_summary     TEXT,
            created_at            TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_validation_comparisons_run "
        "ON validation_comparisons(validation_run_id)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS validation_findings (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            comparison_id     TEXT NOT NULL,
            validation_run_id TEXT NOT NULL,
            chapter_key       TEXT,
            chapter_title     TEXT,
            section_title     TEXT,
            field_key         TEXT,
            label             TEXT,
            locator           TEXT,
            kind              TEXT,
            verdict           TEXT NOT NULL,
            baseline_value    TEXT,
            candidate_value   TEXT,
            positional        INTEGER NOT NULL DEFAULT 0,
            created_at        TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_validation_findings_cmp "
        "ON validation_findings(comparison_id, verdict)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS validation_interventions (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            validation_run_id TEXT NOT NULL,
            occurred_at       TEXT NOT NULL,
            actor             TEXT,
            intervention_type TEXT NOT NULL,
            target            TEXT,
            reason            TEXT NOT NULL,
            detail            TEXT,
            recorded_at       TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_validation_interventions_run "
        "ON validation_interventions(validation_run_id, occurred_at)"
    )


def init_audit_ledger_schema(conn: sqlite3.Connection) -> None:
    """防竄改稽核帳本表（階段 6 code review H-04／階段 7 P0-D）。

    為什麼從 JSON 搬進來：舊實作是「全量讀 → append → 原子寫回 JSON」。原子寫只保證
    不會留下寫一半的破檔，**不保證兩個行程不互相覆蓋**——實測 8 個並行 writer 最後
    只剩 1 筆，而 `verify_ledger()` 仍回 OK（鏈本身是完整的，只是中間幾筆從來沒被寫進去）。
    「稽核紀錄安靜消失、驗章卻說一切正常」在人工核可鏈上是驗收條件本身。

    改成單筆 INSERT + `BEGIN IMMEDIATE`：seq 與 prev_hash 在同一個寫鎖內決定，
    並行寫被序列化，不可能有兩筆搶到同一個 seq（`seq` 是 PRIMARY KEY，搶到也會被擋）。

    `idempotency_key` 讓「同一個業務動作重試」不會寫成兩筆（P0-C 的重試需要它）。

    兩個 trigger 讓 UPDATE／DELETE 在 DB 層就被拒——這不是防駭客（有 DB 權限的人
    可以 DROP TRIGGER），是防「程式後來被改成會就地更新」與「手滑」。真正的竄改
    偵測仍然是 hash chain，兩者是深度防禦的兩層，不是重複。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS audit_ledger (
            seq             INTEGER PRIMARY KEY,
            recorded_at     TEXT NOT NULL,
            event           TEXT NOT NULL,
            prev_hash       TEXT NOT NULL,
            entry_hash      TEXT NOT NULL UNIQUE,
            idempotency_key TEXT UNIQUE
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_audit_ledger_recorded ON audit_ledger(recorded_at)"
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS audit_ledger_no_update
        BEFORE UPDATE ON audit_ledger
        BEGIN SELECT RAISE(ABORT, 'audit_ledger is append-only'); END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS audit_ledger_no_delete
        BEFORE DELETE ON audit_ledger
        BEGIN SELECT RAISE(ABORT, 'audit_ledger is append-only'); END
        """
    )
