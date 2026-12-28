$nextDir = Join-Path $PSScriptRoot "..\\.next"
$resolvedNextDir = [System.IO.Path]::GetFullPath($nextDir)

if (-not (Test-Path -LiteralPath $resolvedNextDir)) {
    Write-Host ".next does not exist. Nothing to clean."
    exit 0
}

$maxAttempts = 3

for ($attempt = 1; $attempt -le $maxAttempts; $attempt++) {
    try {
        Remove-Item -LiteralPath $resolvedNextDir -Recurse -Force -ErrorAction Stop
        Write-Host "Removed .next successfully."
        exit 0
    } catch {
        if ($attempt -eq $maxAttempts) {
            Write-Warning "Could not remove .next after $maxAttempts attempts. A running Next.js process may still be locking the directory."
            exit 1
        }
        Start-Sleep -Milliseconds 500
    }
}
