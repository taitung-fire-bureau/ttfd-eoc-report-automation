"""測試全域安全網：任何測試都不得碰到開發機的正式資料庫。

## 為什麼需要這一層

開發機的 `data/` 底下是**真實資料**——`eoc.sqlite` 有上百筆真實報告、
`audit-ledger.json` 有 1490 筆真實稽核事件。專案慣例是「碰帳本的測試一律導 tmp DB」，
但那是靠每個測試檔自己記得設 `EOC_SQLITE_PATH` / `AUDIT_LEDGER_STORE_PATH`。

慣例會破。實際踩到的案例（階段 7）：一個測試在中途呼叫了 `monkeypatch.undo()`
想還原某個 patch，結果**連 env 隔離一起還原**，接下來的 `read_ledger()` 就打到
正式帳本，並且順手把它遷移＋改名。資料沒掉（遷移是無損的），但這種事不該靠運氣。

慣例靠人記得，護欄靠程式擋。所有 store 都走 `backend.services.db.connect()`，
所以在那一個點檢查就夠：**解析出來的路徑落在 repo 的 `data/` 底下就當場炸**，
錯誤訊息直接告訴你要設哪個環境變數。

真的需要碰正式資料的測試（目前沒有）可以標 `@pytest.mark.allow_real_data_dir` 豁免。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.services import db

ROOT = Path(__file__).resolve().parents[1]
REAL_DATA_DIR = (ROOT / "data").resolve()

_ENV_HINT = (
    "請在測試裡把 store 導到 tmp_path，例如：\n"
    '    monkeypatch.setenv("EOC_SQLITE_PATH", str(tmp_path / "eoc.sqlite"))\n'
    '    monkeypatch.setenv("AUDIT_LEDGER_STORE_PATH", str(tmp_path / "audit-ledger.json"))\n'
    "（若你剛呼叫過 monkeypatch.undo()，注意它會把 env 一起還原。）"
)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "allow_real_data_dir: 允許此測試存取開發機正式 data/ 目錄（預設一律禁止）",
    )


@pytest.fixture(autouse=True)
def _isolate_store_paths_by_default(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
):
    """預設就把 store 路徑指到 tmp，**包含子行程會繼承的 env**。

    ## 為什麼 `_forbid_real_data_dir` 不夠

    那道護欄攔的是 `db.connect`，只在**同一個行程內**有效。但有些整合測試是
    `subprocess.run([sys.executable, script], env=os.environ.copy())` 去跑 CLI 腳本的
    ——子行程沒有 pytest、沒有 conftest、什麼都攔不到，`os.environ.copy()` 又把開發機
    真正的（未設定＝預設）路徑一起帶了過去。

    實際踩到（階段 8）：`test_workflow_runtime_scripts.py` 只隔離了
    `WORKFLOW_RUNTIME_STORE_PATH`，於是它跑出來的 `RUN-SCRIPT-001` / `RUN-DUP-001`
    直接寫進開發機正式的 `data/eoc.sqlite`。稽核帳本更早就在漏——
    `_record_resume_to_ledger` 從來就不看旗標。

    這裡把預設值一次補上：測試沒有明說要用哪個 store，就用這次測試專屬的 tmp。
    測試自己 `monkeypatch.setenv` 的值仍然優先（fixture 先跑、測試本體後跑）。
    """
    if request.node.get_closest_marker("allow_real_data_dir"):
        return
    sandbox = tmp_path_factory.mktemp("store-sandbox")
    defaults = {
        "EOC_SQLITE_PATH": sandbox / "eoc.sqlite",
        "AUDIT_LEDGER_STORE_PATH": sandbox / "audit-ledger.json",
        "WORKFLOW_RUNTIME_STORE_PATH": sandbox / "workflow-runs.json",
        # 2026-09-16（需求 2）：工單 store 是同一族的第四個漏洞。Python 端原本
        # **沒有任何可設定的路徑**（寫死 `dashboard/data/tickets.json`），於是每個
        # 碰到 A6 自動建單的測試都寫進開發機真正的工單檔——實查 296 筆裡幾乎全是
        # 測試 run_id（`RUN-DASHBOARD-REJECTED` 一個就 109 筆）。
        # `ticket_store._configured_store_path()` 現在會讀這個變數（只認絕對路徑）。
        "TICKET_STORE_PATH": sandbox / "tickets.json",
    }
    for name, path in defaults.items():
        monkeypatch.setenv(name, str(path))

    # 2026-09-20（階段 5）：QA cross-encoder 預設在測試中關閉。
    # 它是 2.2GB 的 XLM-R-large，本機無 CUDA、單次載入 23 秒、每題再吃 3 秒，
    # 掛在整套 unit test 上等於把測試時間乘好幾倍，而多數測試根本不是在測它。
    # 要測 reranker 的測試自己 `monkeypatch.setenv("QA_RERANK", "on")` 並
    # 呼叫 `rerank.reset_cache()`（開關是每次讀 env 的，不是 import 時定案的常數）。
    monkeypatch.setenv("QA_RERANK", "off")

    # 2026-09-20：出動人車的 Google Sheet 來源預設在測試中關閉。
    # `dispatch_sheet.fetch_dispatch()` 會 `urllib.request.urlopen` 打真的
    # docs.google.com，於是**整套測試靜靜地依賴一份線上試算表**：網路不通就紅、
    # 別人改了那張表也會紅，而且連「所有來源都失效」的失敗注入情境都會拿到
    # `equipmentDispatchSource='google_sheet'`（實測 9 個紅燈有 6 個是這樣來的）。
    # 要測 Sheet 那條路徑的測試自己 `monkeypatch.setenv("EOC_DISPATCH_SHEET", "on")`
    # 並 patch `fetch_dispatch`／`urlopen`，不要讓 CI 依賴外部服務。
    monkeypatch.setenv("EOC_DISPATCH_SHEET", "off")
    # Quick-report case tests explicitly inject snapshots or mock the public feed.
    monkeypatch.setenv("EOC_LAYOUT_EMIC_CASES", "off")


@pytest.fixture(autouse=True)
def _forbid_real_data_dir(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    """攔在所有 sqlite store 的共同入口，擋掉指向正式 data/ 的連線。"""
    if request.node.get_closest_marker("allow_real_data_dir"):
        return

    real_connect = db.connect

    def guarded_connect(db_path, **kwargs):
        # **kwargs 原樣轉交：`db.connect` 後來多了 `busy_timeout_ms`，護欄若把簽章寫死，
        # 任何用新參數的呼叫端都會在測試裡炸成 TypeError——護欄不該改變被守護者的介面。
        resolved = Path(db_path).resolve()
        # ⚠ 判整棵樹，不是只判直屬檔。原本寫 `resolved.parent == REAL_DATA_DIR`，
        # 擋得住 `data/eoc.sqlite` 卻擋不住 `data/emic_opendata/x.sqlite`——
        # 子目錄的 parent 不等於 root（階段 7 第三輪 review M-07）。
        if resolved == REAL_DATA_DIR or REAL_DATA_DIR in resolved.parents:
            raise RuntimeError(
                f"測試試圖開啟開發機正式資料庫：{resolved}\n{_ENV_HINT}"
            )
        return real_connect(db_path, **kwargs)

    monkeypatch.setattr(db, "connect", guarded_connect)
