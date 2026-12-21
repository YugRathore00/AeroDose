<#
.SYNOPSIS
    Preview, register, inspect, or remove the AeroDose CAMS Windows Scheduled Task.

.DESCRIPTION
    Schedules backend/scripts/run_cams_ingest.ps1 four times daily in local time (IST):
      06:00  - 12Z forecast attempt
      09:00  - 12Z retry
      18:00  - 00Z forecast attempt
      21:00  - 00Z retry

    Defaults to -Action Preview so tasks are never silently registered.
    Never embeds passwords, tokens, or credential contents.
#>
[CmdletBinding()]
param(
    [ValidateSet('Preview', 'Register', 'Status', 'Unregister')]
    [string]$Action = 'Preview',
    [string]$TaskName = 'AeroDose-CAMS-AutoIngest'
)

$ErrorActionPreference = 'Stop'

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendDir = Split-Path -Parent $ScriptDir
$PythonExe = Join-Path $BackendDir '.venv\Scripts\python.exe'
$WrapperScript = Join-Path $ScriptDir 'run_cams_ingest.ps1'
$IngestScript = Join-Path $ScriptDir 'ingest_cams.py'
$LogDir = Join-Path $BackendDir 'app\data\cams\logs'

$TriggerTimes = @('06:00', '09:00', '18:00', '21:00')
$TaskDescription = 'AeroDose automated Copernicus CAMS Global PM2.5 ingestion (00Z/12Z cycles with retries, IST local triggers).'

# Check credential file presence without reading or displaying contents.
$RcCandidate = $null
if ($env:CDSAPI_RC -and (Test-Path -LiteralPath $env:CDSAPI_RC)) {
    $RcCandidate = $env:CDSAPI_RC
} elseif (Test-Path -LiteralPath (Join-Path $env:USERPROFILE '.cdsapirc')) {
    $RcCandidate = Join-Path $env:USERPROFILE '.cdsapirc'
} elseif (Test-Path -LiteralPath (Join-Path $env:USERPROFILE '.cdsapirc.txt')) {
    $RcCandidate = Join-Path $env:USERPROFILE '.cdsapirc.txt'
}

$TaskArgs = "-NoProfile -ExecutionPolicy Bypass -File `"$WrapperScript`""

if ($Action -eq 'Preview') {
    Write-Output "=== AeroDose CAMS Scheduled Task Preview (NOT registered) ==="
    Write-Output "Task Name         : $TaskName"
    Write-Output "Description       : $TaskDescription"
    Write-Output "Python Executable : $PythonExe (exists=$(Test-Path -LiteralPath $PythonExe))"
    Write-Output "Working Directory : $BackendDir (exists=$(Test-Path -LiteralPath $BackendDir))"
    Write-Output "Wrapper Script    : $WrapperScript (exists=$(Test-Path -LiteralPath $WrapperScript))"
    Write-Output "Ingestion Script  : $IngestScript (exists=$(Test-Path -LiteralPath $IngestScript))"
    Write-Output "Log Directory     : $LogDir"
    Write-Output "Credential File   : $(if ($RcCandidate) { "$RcCandidate (exists=True, contents not read)" } else { 'NOT FOUND' })"
    Write-Output "Local Triggers    : $($TriggerTimes -join ', ') (IST daily)"
    Write-Output "Settings          : StartWhenAvailable=True, MultipleInstances=IgnoreNew, ExecutionTimeLimit=30m, RunLevel=Limited"
    Write-Output "PowerShell Action : powershell.exe $TaskArgs"
    Write-Output ""
    Write-Output "Commands (for after review/approval):"
    Write-Output "  Register   : powershell -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Action Register"
    Write-Output "  Inspect    : powershell -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Action Status"
    Write-Output "  Unregister : powershell -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Action Unregister"
    exit 0
}

if ($Action -eq 'Status') {
    $Task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not $Task) {
        Write-Output "Task '$TaskName' is NOT currently registered."
        exit 0
    }
    $Info = Get-ScheduledTaskInfo -TaskName $TaskName
    Write-Output "Task Name           : $($Task.TaskName)"
    Write-Output "State               : $($Task.State)"
    Write-Output "MultipleInstances   : $($Task.Settings.MultipleInstances)"
    Write-Output "StartWhenAvailable  : $($Task.Settings.StartWhenAvailable)"
    Write-Output "ExecutionTimeLimit  : $($Task.Settings.ExecutionTimeLimit)"
    Write-Output "LastRunTime         : $($Info.LastRunTime)"
    Write-Output "LastTaskResult      : $($Info.LastTaskResult)"
    Write-Output "NextRunTime         : $($Info.NextRunTime)"
    Write-Output "Triggers            :"
    $Task.Triggers | ForEach-Object { Write-Output "  - StartBoundary=$($_.StartBoundary)" }
    exit 0
}

if ($Action -eq 'Unregister') {
    $Task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not $Task) {
        Write-Output "Task '$TaskName' is not registered; nothing to remove."
        exit 0
    }
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Output "Unregistered scheduled task '$TaskName'."
    exit 0
}

if ($Action -eq 'Register') {
    foreach ($ReqPath in @($PythonExe, $WrapperScript, $IngestScript)) {
        if (-not (Test-Path -LiteralPath $ReqPath)) {
            throw "Required path does not exist: $ReqPath"
        }
    }
    if (-not $RcCandidate) {
        throw "ADS credential file not found (~/.cdsapirc or ~/.cdsapirc.txt or CDSAPI_RC)."
    }

    $Triggers = $TriggerTimes | ForEach-Object {
        New-ScheduledTaskTrigger -Daily -At $_
    }
    $TaskAction = New-ScheduledTaskAction `
        -Execute 'powershell.exe' `
        -Argument $TaskArgs `
        -WorkingDirectory $BackendDir
    $TaskSettings = New-ScheduledTaskSettingsSet `
        -StartWhenAvailable `
        -MultipleInstances IgnoreNew `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 30) `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries
    $Principal = New-ScheduledTaskPrincipal `
        -UserId "$env:USERDOMAIN\$env:USERNAME" `
        -LogonType Interactive `
        -RunLevel Limited

    Register-ScheduledTask `
        -TaskName $TaskName `
        -Description $TaskDescription `
        -Action $TaskAction `
        -Trigger $Triggers `
        -Settings $TaskSettings `
        -Principal $Principal `
        -Force | Out-Null

    Write-Output "Registered scheduled task '$TaskName' with daily local triggers: $($TriggerTimes -join ', ')."
    Write-Output "Inspect with: Get-ScheduledTask -TaskName '$TaskName' | Get-ScheduledTaskInfo"
    exit 0
}
