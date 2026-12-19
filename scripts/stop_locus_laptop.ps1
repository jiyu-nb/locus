param(
    [string]$RunDir = '',
    [switch]$Silent
)

$RepoDir = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if (-not $RunDir) { $RunDir = Join-Path $RepoDir 'outputs\laptop-run' }

foreach ($pf in @('web.pid', 'llama.pid')) {
    $path = Join-Path $RunDir $pf
    if (Test-Path $path) {
        $pidVal = (Get-Content $path -ErrorAction SilentlyContinue | Select-Object -First 1).Trim()
        if ($pidVal -match '^\d+$') {
            Stop-Process -Id ([int]$pidVal) -Force -ErrorAction SilentlyContinue
            if (-not $Silent) { Write-Output "Stopped $pf (PID $pidVal)" }
        }
        Remove-Item $path -Force -ErrorAction SilentlyContinue
    }
}
