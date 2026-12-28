"""原子寫檔工具（P1-3）。

直接覆寫檔案（write_text / open(w)）若在寫到一半時當機，會留下被截斷的破檔，
之後讀取就會壞掉。本工具改用「寫到同目錄暫存檔 → fsync → os.replace 覆蓋」：
os.replace 在 POSIX 與 Windows 皆為**原子操作**，所以目標檔永遠是「舊的完整內容」
或「新的完整內容」，不會出現寫一半的中間狀態。

註：原子寫只解決「當機/中斷導致的損毀」；多進程同時寫的 lost-update 需另加鎖或
改用資料庫（見 docs/notes/md/2026-05-22_improvement_review.md P1-#3）。
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path


def atomic_write_text(path: str | os.PathLike, text: str, encoding: str = "utf-8") -> None:
    """以原子方式把 text 寫入 path（先寫同目錄暫存檔再 os.replace）。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    # 暫存檔放在「同一個目錄」→ rename/replace 才是同檔案系統的原子操作
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=f"{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding=encoding) as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)  # 原子替換
    except Exception:
        # 失敗時清掉暫存檔，不留垃圾
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
