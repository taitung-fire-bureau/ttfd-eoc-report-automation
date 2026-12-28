"""結構化 logging（R2）。

正式環境用 JSON 行格式便於日誌聚合 / 搜尋；開發維持人類可讀 plain。
- **opt-in**：`EOC_LOG_FORMAT=json|plain`（預設 `plain` → 零行為變更）、`EOC_LOG_LEVEL`（預設 INFO）。
- **僅 stdlib**：自寫 JSON formatter，不加新依賴。
- **輸出到 stderr**：避免污染 workflow 腳本的 stdout（dashboard 解析 stdout JSON 的契約）。

用法：在 entry point（workflow_resume/start/status 等）開頭呼叫 `configure_logging()`。
"""
from __future__ import annotations

import json
import logging
import os
import sys
from datetime import datetime, timezone

# logging.LogRecord 的標準屬性 —— JSON 輸出時略過，只額外帶 logger.xxx(..., extra={}) 的自訂欄位
_STD_ATTRS = {
    "name", "msg", "args", "levelname", "levelno", "pathname", "filename",
    "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName",
    "created", "msecs", "relativeCreated", "thread", "threadName",
    "processName", "process", "taskName", "message", "asctime",
}


class JsonFormatter(logging.Formatter):
    """把 log record 輸出為單行 JSON。"""

    def format(self, record: logging.LogRecord) -> str:
        data = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            data["exc_info"] = self.formatException(record.exc_info)
        # 額外結構化欄位（logger.info("...", extra={"run_id": ...})）
        for key, value in record.__dict__.items():
            if key not in _STD_ATTRS and not key.startswith("_"):
                data[key] = value
        return json.dumps(data, ensure_ascii=False, default=str)


def configure_logging(level: str | None = None, fmt: str | None = None) -> logging.Logger:
    """設定 root logger（idempotent）。

    Args:
        level: 覆寫 EOC_LOG_LEVEL（預設 INFO）
        fmt: 覆寫 EOC_LOG_FORMAT，"json" 或 "plain"（預設 plain）
    """
    level = (level or os.getenv("EOC_LOG_LEVEL") or "INFO").upper()
    fmt = (fmt or os.getenv("EOC_LOG_FORMAT") or "plain").lower()

    root = logging.getLogger()
    root.setLevel(level)
    for handler in list(root.handlers):  # 清掉既有 handler，避免重複輸出
        root.removeHandler(handler)

    handler = logging.StreamHandler(sys.stderr)
    if fmt == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
    root.addHandler(handler)
    return root
