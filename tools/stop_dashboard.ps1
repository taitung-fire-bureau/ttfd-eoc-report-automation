# Stop this checkout's website and Python QA (including venv launcher).
[CmdletBinding(SupportsShouldProcess = $true)]
param()
$ErrorActionPreference = 'Stop'
$repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..')).TrimEnd('\')
$ports = 3000, 8100
$blocked = $false
foreach ($port in $ports) {
    $connections = @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)
    foreach ($ownerId in @($connections.OwningProcess | Sort-Object -Unique)) {
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$ownerId"
        if (-not $proc) { continue }
        $command = [string]$proc.CommandLine
        $isWebsite = $port -eq 3000 -and $proc.Name -eq 'node.exe' -and $command -match 'next.+(?:start|dev)'
        $isQa = $port -eq 8100 -and $proc.Name -match '^python(?:w)?\.exe$' -and $command -match 'uvicorn\s+backend\.services\.qa\.server:app'
        $belongsHere = $false
        $targetId = $ownerId
        $ancestor = $proc
        for ($i = 0; $i -lt 8 -and $ancestor; $i++) {
            $exe = [string]$ancestor.ExecutablePath
            $cmd = [string]$ancestor.CommandLine
            if ($exe.StartsWith($repoRoot + '\', [StringComparison]::OrdinalIgnoreCase) -or
                $cmd.IndexOf($repoRoot + '\', [StringComparison]::OrdinalIgnoreCase) -ge 0) {
                $belongsHere = $true
                if ($isQa -and $ancestor.Name -match '^python(?:w)?\.exe$' -and $cmd -match 'backend\.services\.qa\.server:app') {
                    $targetId = $ancestor.ProcessId
                }
                break
            }
            $ancestor = Get-CimInstance Win32_Process -Filter "ProcessId=$($ancestor.ParentProcessId)"
        }
        # A relative-path Next launch may outlive its parent. Verify the served
        # build against this checkout instead of trusting just the port number.
        if ($isWebsite -and -not $belongsHere) {
            $buildFile = Join-Path $repoRoot 'dashboard\.next\BUILD_ID'
            if (Test-Path -LiteralPath $buildFile) {
                try {
                    $buildId = (Get-Content -LiteralPath $buildFile -Raw).Trim()
                    $html = (Invoke-WebRequest 'http://localhost:3000/' -UseBasicParsing -TimeoutSec 5).Content
                    $belongsHere = $buildId -and $html.Contains('"buildId":"' + $buildId + '"')
                } catch { $belongsHere = $false }
            }
        }
        if (-not $belongsHere -or -not ($isWebsite -or $isQa)) {
            Write-Warning "Port $port (PID $ownerId) is not verified as this project's service; left running."
            $blocked = $true
            continue
        }
        if ($PSCmdlet.ShouldProcess("port $port, PID $targetId", 'Stop EOC service tree')) {
            & taskkill.exe /PID $targetId /T /F
            if ($LASTEXITCODE -ne 0) { $blocked = $true }
        }
    }
}
if ($WhatIfPreference) { return }
for ($i = 0; $i -lt 20; $i++) {
    $remaining = @(Get-NetTCPConnection -LocalPort $ports -State Listen -ErrorAction SilentlyContinue)
    if (-not $remaining) { break }
    Start-Sleep -Milliseconds 250
}
if ($remaining -or $blocked) {
    Write-Warning 'Some services could not be stopped. Do not assume the restart is complete.'
    exit 1
}
Write-Host 'EOC website and QA stopped. Ports 3000 and 8100 are clear.'
