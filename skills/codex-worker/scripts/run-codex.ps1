[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$SpecFile,

    [Parameter(Mandatory = $true)]
    [string]$SummaryFile,

    [string]$EventsFile = "",

    [string]$WorkDir = (Get-Location).Path,

    [ValidateSet("read-only", "workspace-write", "danger-full-access")]
    [string]$Sandbox = "workspace-write",

    [string]$Model = $(if ($env:CODEX_WORKER_MODEL) { $env:CODEX_WORKER_MODEL } else { "" }),

    [ValidateSet("", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")]
    [string]$ReasoningEffort = $(if ($env:CODEX_WORKER_EFFORT) { $env:CODEX_WORKER_EFFORT } else { "" }),

    [ValidateSet("", "auto", "concise", "detailed", "none")]
    [string]$ReasoningSummary = $(if ($env:CODEX_WORKER_SUMMARY) { $env:CODEX_WORKER_SUMMARY } else { "concise" }),

    [string]$ServiceTier = $(if ($env:CODEX_WORKER_TIER) { $env:CODEX_WORKER_TIER } else { "" }),

    [string]$Lang = $(if ($env:CODEX_WORKER_LANG) { $env:CODEX_WORKER_LANG } else { "" }),

    [switch]$ResumeLast,

    [Alias("Resume")]
    [string]$ResumeSession = "",

    [switch]$SkipGitCheck,

    [switch]$RawOutput,

    [string[]]$Image = @()
)

$ErrorActionPreference = "Stop"

if ($ResumeLast -and $ResumeSession) {
    Write-Error "[CODEX-WORKER] Cannot combine -ResumeLast and -ResumeSession <thread-id>."
    exit 2
}

# Ensure clean UTF-8 (no BOM) for both stdin piping to native binaries and console output
$utf8NoBom = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = $utf8NoBom
[Console]::InputEncoding  = $utf8NoBom
[Console]::OutputEncoding = $utf8NoBom

$scriptDir      = Split-Path -Parent $MyInvocation.MyCommand.Path
$formatter      = Join-Path $scriptDir "format-codex-stream.py"
$pluginRoot     = [System.IO.Path]::GetFullPath((Join-Path $scriptDir "..\..\.."))
$registryHelper = Join-Path $pluginRoot "bin\run-registry.py"
$registryPath   = if ($env:CODEX_WORKER_REGISTRY) {
    $env:CODEX_WORKER_REGISTRY
} else {
    Join-Path $HOME ".gemini\antigravity\plugin_data\codex-worker\runs.json"
}

$pythonCmd = Get-Command python3 -ErrorAction SilentlyContinue
if (-not $pythonCmd) { $pythonCmd = Get-Command python -ErrorAction SilentlyContinue }
$pythonExe = if ($pythonCmd) { $pythonCmd.Source } else { $null }

# 1. Resolve Codex CLI executable
$codexExe = $null
$cmd = Get-Command codex -ErrorAction SilentlyContinue
if ($cmd) { $codexExe = $cmd.Source }
if (-not $codexExe) {
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA "Programs\OpenAI\Codex\bin\codex.exe"),
        (Join-Path $HOME ".codex\packages\standalone\current\bin\codex.exe"),
        (Join-Path $env:APPDATA "npm\codex.cmd")
    )
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path -LiteralPath $candidate)) {
            $codexExe = $candidate
            break
        }
    }
}
if (-not $codexExe) {
    Write-Error "[CODEX-WORKER] Could not locate codex executable. Ensure OpenAI Codex CLI is installed."
    exit 127
}

# 2. Validate paths and ensure output directory exists
$WorkDir     = [System.IO.Path]::GetFullPath($WorkDir)
$SpecFile    = [System.IO.Path]::GetFullPath($SpecFile)
$SummaryFile = [System.IO.Path]::GetFullPath($SummaryFile)
if (-not $EventsFile) {
    if ($SummaryFile.EndsWith("-summary.md")) {
        $EventsFile = $SummaryFile.Substring(0, $SummaryFile.Length - "-summary.md".Length) + "-events.jsonl"
    } elseif ($SummaryFile.EndsWith(".md")) {
        $EventsFile = $SummaryFile.Substring(0, $SummaryFile.Length - ".md".Length) + "-events.jsonl"
    } else {
        $EventsFile = "$SummaryFile-events.jsonl"
    }
} else {
    $EventsFile = [System.IO.Path]::GetFullPath($EventsFile)
}

if (-not (Test-Path -LiteralPath $WorkDir -PathType Container)) {
    Write-Error "[CODEX-WORKER] WorkDir does not exist: $WorkDir"
    exit 2
}
if (-not (Test-Path -LiteralPath $SpecFile -PathType Leaf)) {
    Write-Error "[CODEX-WORKER] SpecFile does not exist: $SpecFile"
    exit 2
}

$summaryDir = Split-Path -Parent $SummaryFile
if ($summaryDir -and -not (Test-Path -LiteralPath $summaryDir)) {
    New-Item -ItemType Directory -Path $summaryDir -Force | Out-Null
}
if (Test-Path -LiteralPath $SummaryFile) {
    Remove-Item -LiteralPath $SummaryFile -Force
}

# 3. Auto-register .codex-tasks/ in local .git/info/exclude so task files never dirty git status
$gitDir = Join-Path $WorkDir ".git"
if (Test-Path -LiteralPath $gitDir -PathType Container) {
    $excludeFile = Join-Path $gitDir "info\exclude"
    if (Test-Path -LiteralPath $excludeFile -PathType Leaf) {
        $existing = Get-Content -LiteralPath $excludeFile -Encoding UTF8 -ErrorAction SilentlyContinue
        if ($existing -notcontains ".codex-tasks/") {
            Add-Content -LiteralPath $excludeFile -Value "`n# Antigravity codex-worker task artifacts`n.codex-tasks/" -Encoding UTF8
        }
    }
}

$useFormatter = (-not $RawOutput) -and $pythonExe -and (Test-Path -LiteralPath $formatter -PathType Leaf)

# 4. Register live run for Codex Monitor plugin
$specBase = [System.IO.Path]::GetFileName($SpecFile)
$taskName = $specBase -replace "-spec\.md$", "" -replace "\.md$", ""
$runId = "{0}-{1}" -f (Get-Date -Format "yyyyMMdd-HHmmss"), $PID
$registered = $false

if ($pythonExe -and (Test-Path -LiteralPath $registryHelper -PathType Leaf)) {
    $regArgs = @(
        $registryHelper, "start",
        "--registry", $registryPath,
        "--run-id", $runId,
        "--task-name", $taskName,
        "--work-dir", $WorkDir,
        "--spec-file", $SpecFile,
        "--summary-file", $SummaryFile,
        "--events-file", $EventsFile,
        "--model", $(if ($Model) { $Model } else { "(default)" }),
        "--effort", $(if ($ReasoningEffort) { $ReasoningEffort } else { "(default)" }),
        "--tier", $(if ($ServiceTier) { $ServiceTier } else { "(default)" }),
        "--sandbox", $Sandbox,
        "--conversation-id", $(if ($env:ANTIGRAVITY_CONVERSATION_ID) { $env:ANTIGRAVITY_CONVERSATION_ID } else { "" }),
        "--pid", "$PID"
    )
    if ($ResumeLast) { $regArgs += "--resume-last" }
    elseif ($ResumeSession) { $regArgs += @("--resumed-from", $ResumeSession) }
    try {
        & $pythonExe @regArgs | Out-Null
        if ($LASTEXITCODE -eq 0) { $registered = $true }
    } catch {}
}

# 5. Build codex exec argument list
$codexArgs = @("exec", "--cd", $WorkDir, "--sandbox", $Sandbox, "--color", "never")
if ($ResumeLast) { $codexArgs += @("resume", "--last") }
elseif ($ResumeSession) { $codexArgs += "resume" }
if ($useFormatter) { $codexArgs += "--json" }
if ($SkipGitCheck) { $codexArgs += "--skip-git-repo-check" }
if ($Model -ne "") { $codexArgs += @("--model", $Model) }
if ($ReasoningEffort -ne "") { $codexArgs += @("-c", "model_reasoning_effort=`"$ReasoningEffort`"") }
if ($ReasoningSummary -ne "") { $codexArgs += @("-c", "model_reasoning_summary=`"$ReasoningSummary`"") }
if ($ServiceTier -ne "") { $codexArgs += @("-c", "service_tier=`"$ServiceTier`"") }
foreach ($img in $Image) {
    if ($img) { $codexArgs += @("--image", ([System.IO.Path]::GetFullPath($img))) }
}
$codexArgs += @("--output-last-message", $SummaryFile)
if ($ResumeSession) { $codexArgs += $ResumeSession }
$codexArgs += "-"

$resumeLabel = if ($ResumeLast) { "last" } elseif ($ResumeSession) { $ResumeSession } else { "fresh" }

$specContent = Get-Content -LiteralPath $SpecFile -Raw -Encoding UTF8
if ([string]::IsNullOrWhiteSpace($specContent)) {
    Write-Error "[CODEX-WORKER] SpecFile is empty: $SpecFile"
    exit 2
}

if ($Lang -and $Lang -notin @("none", "off")) {
    if ($Lang -in @("zh", "zh-CN", "zh-cn", "chinese")) {
        $specContent = "[语言要求] 请全程使用简体中文输出所有阶段播报、进度说明与最终总结（保留代码标识符、文件路径、符号名与命令/报错原文）。`n`n$specContent"
    } else {
        $specContent = "[Language Requirement] Respond in $Lang for all progress updates and final summary (keep code identifiers, file paths, and command outputs verbatim).`n`n$specContent"
    }
}

Write-Host "[CODEX-WORKER] Binary  : $codexExe"
Write-Host "[CODEX-WORKER] WorkDir : $WorkDir"
Write-Host "[CODEX-WORKER] Config  : sandbox=$Sandbox | resume=$resumeLabel | model=$(if ($Model) { $Model } else { '(default)' }) | effort=$(if ($ReasoningEffort) { $ReasoningEffort } else { '(default)' }) | tier=$(if ($ServiceTier) { $ServiceTier } else { '(default)' }) | summary=$(if ($ReasoningSummary) { $ReasoningSummary } else { '(default)' }) | lang=$(if ($Lang) { $Lang } else { 'auto' })"
Write-Host "[CODEX-WORKER] Spec    : $SpecFile"
Write-Host "[CODEX-WORKER] Summary : $SummaryFile"
if ($useFormatter) { Write-Host "[CODEX-WORKER] RawLog  : $EventsFile" }
Write-Host "------------------------------------------------------------"

$exitCode = 1
Push-Location -LiteralPath $WorkDir
try {
    if ($useFormatter) {
        $fmtArgs = @(
            "-u", $formatter,
            "--work-dir", $WorkDir,
            "--events-file", $EventsFile,
            "--summary-file", $SummaryFile,
            "--model", $(if ($Model) { $Model } else { "(default)" }),
            "--effort", $(if ($ReasoningEffort) { $ReasoningEffort } else { "(default)" }),
            "--tier", $(if ($ServiceTier) { $ServiceTier } else { "(default)" }),
            "--sandbox", $Sandbox
        )
        if ($ResumeLast) { $fmtArgs += "--resume-last" }
        elseif ($ResumeSession) { $fmtArgs += @("--resume-session", $ResumeSession) }
        $specContent | & $codexExe @codexArgs 2>&1 | & $pythonExe @fmtArgs
        $exitCode = $LASTEXITCODE
    } else {
        $specContent | & $codexExe @codexArgs
        $exitCode = $LASTEXITCODE
        Write-Host "------------------------------------------------------------"
    }
}
finally {
    Pop-Location
    if ($registered) {
        try {
            & $pythonExe $registryHelper finish --registry $registryPath --run-id $runId --events-file $EventsFile --exit-code "$exitCode" | Out-Null
        } catch {}
    }
}

if ($exitCode -ne 0) {
    Write-Error "[CODEX-WORKER] Codex exited with non-zero code: $exitCode"
    exit $exitCode
}
if (-not (Test-Path -LiteralPath $SummaryFile -PathType Leaf)) {
    Write-Warning "[CODEX-WORKER] Codex exited 0, but SummaryFile was not created at: $SummaryFile"
} else {
    Write-Host "[CODEX-WORKER] Completed successfully. Final summary saved to: $SummaryFile"
}
exit 0
