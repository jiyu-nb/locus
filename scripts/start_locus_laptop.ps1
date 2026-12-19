param(
    [ValidateSet('auto', 'vulkan', 'cpu')]
    [string]$Backend = 'auto',
    [string]$LlamaBinDir = '',
    [string]$ModelPath = '',
    [string]$RunDir = '',
    [int]$LlmPort = 8818,
    [int]$WebPort = 8808,
    [int]$ContextSize = 4096
)

$ErrorActionPreference = 'Stop'
$RepoDir = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if (-not $RunDir) { $RunDir = Join-Path $RepoDir 'outputs\laptop-run' }
New-Item -ItemType Directory -Force -Path $RunDir | Out-Null

# Locate Python (prefer repo .venv, fallback to python on PATH)
$PyExe = Join-Path $RepoDir '.venv\Scripts\python.exe'
if (-not (Test-Path $PyExe)) {
    $ParentVenv = Join-Path (Split-Path $RepoDir -Parent) '.venv\Scripts\python.exe'
    if (Test-Path $ParentVenv) { $PyExe = $ParentVenv } else { $PyExe = 'python' }
}

# Resolve llama-server.exe (Vulkan iGPU vs CPU)
function Find-LlamaExe([string]$SubDir) {
    $candidates = @()
    if ($LlamaBinDir) { $candidates += (Join-Path $LlamaBinDir 'llama-server.exe') }
    $candidates += (Join-Path $RepoDir "bin\$SubDir\llama-server.exe")
    $candidates += (Join-Path (Split-Path $RepoDir -Parent) "bin\$SubDir\llama-server.exe")
    foreach ($c in $candidates) {
        if ($c -and (Test-Path $c)) { return $c }
    }
    $onPath = Get-Command llama-server.exe -ErrorAction SilentlyContinue
    if ($onPath) { return $onPath.Source }
    return ''
}

$VkExe = Find-LlamaExe 'vulkan'
$CpuExe = Find-LlamaExe 'cpu'

$UseVulkan = $false
if ($Backend -eq 'vulkan') {
    $UseVulkan = $true
} elseif ($Backend -eq 'auto' -and $VkExe) {
    $devs = (& $VkExe --list-devices 2>&1) -join "`n"
    if ($devs -match 'Vulkan0:') { $UseVulkan = $true }
}

if ($UseVulkan) {
    $Exe = if ($VkExe) { $VkExe } else { throw 'Vulkan llama-server.exe not found. Pass -LlamaBinDir.' }
    $DefaultModelName = 'locus-minicpm5-2b-q4_0.gguf'
} else {
    $Exe = if ($CpuExe) { $CpuExe } else { throw 'CPU llama-server.exe not found. Pass -LlamaBinDir.' }
    $DefaultModelName = 'locus-minicpm5-2b-q4_k_m.gguf'
}

if (-not $ModelPath) {
    foreach ($m in @(
        (Join-Path $RepoDir "models\$DefaultModelName"),
        (Join-Path (Split-Path $RepoDir -Parent) "models\$DefaultModelName")
    )) {
        if (Test-Path $m) { $ModelPath = $m; break }
    }
}
if (-not $ModelPath -or -not (Test-Path $ModelPath)) {
    throw "GGUF model not found ($DefaultModelName). Pass -ModelPath <path-to-gguf>."
}

if ($UseVulkan) {
    # Empirically optimal on Intel Iris Xe (i7-12700H): Q4_0 + fa=off + f16 KV + t=6 + cache-ram capped at 512 MiB
    $LlmArgs = @(
        '-m', $ModelPath, '-ngl', '99', '-t', '6', '-fa', 'off',
        '-b', '1024', '-ub', '512', '-c', "$ContextSize", '-np', '1',
        '-ctk', 'f16', '-ctv', 'f16', '--cache-ram', '512', '--reasoning', 'off',
        '--host', '127.0.0.1', '--port', "$LlmPort", '--alias', 'minicpm5', '--no-webui'
    )
    $ProfileLabel = 'Vulkan iGPU (Q4_0 recommended, fa=off, f16 KV, t=6)'
} else {
    $Logical = (Get-CimInstance Win32_Processor).NumberOfLogicalProcessors
    $Phys = (Get-CimInstance Win32_Processor).NumberOfCores
    # Avoid hybrid P+E / hyperthread barrier contention (12T optimal on 14C/20T Alder Lake)
    $Threads = if ($Logical -gt $Phys -and $Phys -ge 8) { [Math]::Max(6, $Phys - 2) } else { [Math]::Max(4, $Phys) }
    $LlmArgs = @(
        '-m', $ModelPath, '-t', "$Threads", '-fa', 'on',
        '-b', '1024', '-ub', '512', '-c', "$ContextSize", '-np', '1',
        '--cache-ram', '512', '--reasoning', 'off',
        '--host', '127.0.0.1', '--port', "$LlmPort", '--alias', 'minicpm5', '--no-webui'
    )
    $ProfileLabel = "CPU AVX2 (Q4_K_M recommended, fa=on, t=$Threads)"
}

& (Join-Path $PSScriptRoot 'stop_locus_laptop.ps1') -RunDir $RunDir -Silent

Write-Output "[locus] Starting local LLM backend: $ProfileLabel"
$LlmLog = Join-Path $RunDir 'llama-server.log'
$LlmErr = Join-Path $RunDir 'llama-server.err.log'
$LlmProc = Start-Process -FilePath $Exe -ArgumentList $LlmArgs -PassThru -WindowStyle Hidden -RedirectStandardOutput $LlmLog -RedirectStandardError $LlmErr
Set-Content -Path (Join-Path $RunDir 'llama.pid') -Value $LlmProc.Id

$Ready = $false
for ($i = 0; $i -lt 60; $i++) {
    try {
        $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$LlmPort/health" -UseBasicParsing -TimeoutSec 2
        if ($resp.StatusCode -eq 200) { $Ready = $true; break }
    } catch {}
    Start-Sleep -Milliseconds 500
}
if (-not $Ready) { throw "llama-server failed to start. Check $LlmErr" }

$env:BONSAI_CHAT_API = "http://127.0.0.1:$LlmPort/v1"
$env:BONSAI_CHAT_MODEL = 'minicpm5'
$env:BONSAI_CACHE_PROMPT = '1'
$env:BONSAI_DISABLE_THINKING = '1'
$env:BONSAI_ROOT = $RepoDir
$env:BONSAI_ASSETS_ROOT = $RepoDir
$env:PYTHONPATH = "$RepoDir\src"

$WebHome = Join-Path $RunDir 'agent-home'
$WebLog = Join-Path $RunDir 'locus-web.log'
$WebErr = Join-Path $RunDir 'locus-web.err.log'
$WebArgs = @('-m', 'bonsai_office.agent', '--host', '127.0.0.1', '--port', "$WebPort", '--home', $WebHome)
$WebProc = Start-Process -FilePath $PyExe -ArgumentList $WebArgs -WorkingDirectory $RepoDir -PassThru -WindowStyle Hidden -RedirectStandardOutput $WebLog -RedirectStandardError $WebErr
Set-Content -Path (Join-Path $RunDir 'web.pid') -Value $WebProc.Id

Start-Sleep -Seconds 2
Write-Output '[locus] Ready (100% offline local mode)!'
Write-Output "  Workbench UI : http://127.0.0.1:$WebPort/"
Write-Output "  Local LLM API: http://127.0.0.1:$LlmPort/v1 ($ProfileLabel)"
Write-Output "  PIDs         : llama=$($LlmProc.Id), web=$($WebProc.Id)"
