<#
.SYNOPSIS
    Safe process-level wrapper for automated CAMS Global ingestion (Milestone 7B.2).

.DESCRIPTION
    Resolves AeroDose paths, sets process-level CDSAPI_RC without reading or printing
    credentials, executes backend/scripts/ingest_cams.py --auto-latest, captures
    timestamped stdout/stderr to bounded daily logs, prunes old log files only, and
    propagates the exact Python exit code.
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [int]$LogRetentionDays = 14
)

$ErrorActionPreference = 'Stop'

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendDir = Split-Path -Parent $ScriptDir
$PythonExe = Join-Path $BackendDir '.venv\Scripts\python.exe'
$IngestScript = Join-Path $ScriptDir 'ingest_cams.py'
$LogDir = Join-Path $BackendDir 'app\data\cams\logs'

if (-not (Test-Path -LiteralPath $PythonExe)) {
    Write-Error "Backend Python executable not found: $PythonExe"
    exit 2
}
if (-not (Test-Path -LiteralPath $IngestScript)) {
    Write-Error "Ingestion script not found: $IngestScript"
    exit 2
}

# Resolve ADS credential file path without ever reading, printing, or modifying it.
if (-not $env:CDSAPI_RC) {
    $RcDefault = Join-Path $env:USERPROFILE '.cdsapirc'
    $RcTxt = Join-Path $env:USERPROFILE '.cdsapirc.txt'
    if (Test-Path -LiteralPath $RcDefault) {
        $env:CDSAPI_RC = $RcDefault
    } elseif (Test-Path -LiteralPath $RcTxt) {
        $env:CDSAPI_RC = $RcTxt
    }
}

New-Item -ItemType Directory -Path $LogDir -Force | Out-Null

# Prune only expired daily wrapper logs (never touches NetCDF files or SQLite DBs).
if ($LogRetentionDays -ge 1) {
    $Cutoff = (Get-Date).AddDays(-$LogRetentionDays)
    Get-ChildItem -LiteralPath $LogDir -Filter 'cams_ingest_*.log' -File -ErrorAction SilentlyContinue |
        Where-Object { $_.LastWriteTime -lt $Cutoff } |
        ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue }
}

$LogDate = (Get-Date).ToString('yyyyMMdd')
$LogFile = Join-Path $LogDir "cams_ingest_$LogDate.log"

$PythonArgs = @($IngestScript, '--auto-latest')
if ($DryRun) {
    $PythonArgs += '--dry-run'
}

$StartStamp = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
"[$StartStamp] START ingest_cams.py --auto-latest$(if ($DryRun) { ' --dry-run' })" | Out-File -FilePath $LogFile -Append -Encoding utf8

Push-Location -LiteralPath $BackendDir
$ExitCode = 1
try {
    # Merge stderr into stdout so both are captured in the timestamped daily log.
    $PreviousPref = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    & $PythonExe @PythonArgs 2>&1 | ForEach-Object {
        $Text = if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.Exception.Message } else { "$_" }
        $LineStamp = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
        "[$LineStamp] $Text" | Out-File -FilePath $LogFile -Append -Encoding utf8
        $Text
    }
    $ExitCode = $LASTEXITCODE
    $ErrorActionPreference = $PreviousPref
} finally {
    Pop-Location
}

$EndStamp = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
"[$EndStamp] END exit_code=$ExitCode" | Out-File -FilePath $LogFile -Append -Encoding utf8

exit $ExitCode
