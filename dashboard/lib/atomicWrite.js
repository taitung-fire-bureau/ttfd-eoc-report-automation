// 原子寫檔工具（P1-3）。
// 直接 fs.writeFileSync 若寫到一半當機會留下截斷的破檔。改用「寫同目錄暫存檔 → renameSync 覆蓋」：
// rename 在 OS 層是原子操作（Node 在 Windows 用 MoveFileEx 覆蓋語意），目標檔不會出現寫一半的狀態。
// 註：只解決當機損毀；多請求同時寫的 lost-update 需另加鎖或改 DB
// （見 docs/notes/md/2026-05-22_improvement_review.md P1-#3）。
import fs from 'fs';
import path from 'path';

export function atomicWriteFileSync(targetPath, data) {
    const dir = path.dirname(targetPath);
    fs.mkdirSync(dir, { recursive: true });
    const tmp = path.join(dir, `.${path.basename(targetPath)}.${process.pid}.${Date.now()}.tmp`);
    try {
        fs.writeFileSync(tmp, data);
        fs.renameSync(tmp, targetPath); // 原子覆蓋
    } catch (err) {
        try { fs.unlinkSync(tmp); } catch { /* 暫存檔不存在則略過 */ }
        throw err;
    }
}
