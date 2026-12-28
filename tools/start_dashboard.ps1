# 臺東消防 EOC 儀表板 — 一鍵啟動
# 由根目錄「一鍵啟動系統.bat」呼叫；也可手動執行
$ErrorActionPreference = 'Stop'
$dashboard = Join-Path $PSScriptRoot '..\dashboard'
$lanUrl = 'http://<內網IP>:3000/'

# 已經在跑了就不重複啟動，直接開網頁
$listening = Get-NetTCPConnection -LocalPort 3000 -State Listen -ErrorAction SilentlyContinue
if ($listening) {
    Write-Host ""
    Write-Host "✅ 系統已經在執行中，不需要重複啟動。"
    Write-Host "   同事連線網址：$lanUrl"
    Start-Process 'http://localhost:3000/'
    exit 0
}

# 每次啟動都建置目前原始碼，避免重啟後仍載入舊版 .next。
& {
    Write-Host "正在建置最新版網站（需要幾分鐘，請勿關閉視窗）..."
    Push-Location $dashboard
    npm run build
    if ($LASTEXITCODE -ne 0) {
        Pop-Location
        Write-Host "❌ 建置失敗，請把上面的錯誤訊息拍照或複製給工程師。"
        exit 1
    }
    Pop-Location
}

Write-Host ""
Write-Host "🚀 正在啟動系統..."
Write-Host "   自己這台電腦：http://localhost:3000/"
Write-Host "   同事連線網址：$lanUrl"
Write-Host ""
Write-Host "⚠️  這個視窗就是伺服器本體：關掉視窗＝關掉系統。"
Write-Host "    要收工時請改用「一鍵停止系統.bat」或直接關閉本視窗。"
Write-Host ""

# 背景等網站就緒後，自動打開瀏覽器
Start-Process powershell -WindowStyle Hidden -ArgumentList '-NoProfile', '-Command', @'
for ($i = 0; $i -lt 60; $i++) {
    $ok = Get-NetTCPConnection -LocalPort 3000 -State Listen -ErrorAction SilentlyContinue
    if ($ok) { Start-Process 'http://localhost:3000/'; break }
    Start-Sleep -Seconds 1
}
'@

Set-Location $dashboard
$env:LLM_PROVIDER = 'ollama'
npm run start
