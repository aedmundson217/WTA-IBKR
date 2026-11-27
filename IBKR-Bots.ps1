# IBKR-Bots.ps1 — start / stop / status the IBKR paper bots, HIDDEN and DETACHED (2026-11-17).
# Started through WMI (Win32_Process.Create), so they are not children of the shell or the Claude
# session that ran this: a session restart no longer kills them (it did on 11/16 ~17:45 and
# 11/17 ~18:40 ET, with nothing in the bots' logs). Same approach as WTA-Oanda\OANDA-Bots.ps1.
#
#   powershell -File IBKR-Bots.ps1 status
#   powershell -File IBKR-Bots.ps1 start [Name ...]     (default: all)
#   powershell -File IBKR-Bots.ps1 stop  [Name ...]
#
# A bot already running is never started twice. Console output goes to console_logs\<Name>.log;
# each bot also writes its own daily log.
param([Parameter(Position = 0)][ValidateSet('start', 'stop', 'status')][string]$Action = 'status',
      # all remaining args: "-File IBKR-Bots.ps1 stop A B" used to act on A only (2026-11-18)
      [Parameter(Position = 1, ValueFromRemainingArguments = $true)][string[]]$Names)
$Names = @($Names | ForEach-Object { $_ -split ',' } | Where-Object { $_ })

$Dir = $PSScriptRoot
$ConsoleLogs = Join-Path $Dir 'console_logs'
# Name = .bat (and .py) base name; never list a wrapper together with its original (same account + book)
$Bots = [ordered]@{
    'WTA-Bot2-IBKR'         = 'DUR342638 / Gateway 4002'
    'Supertrend-Bot2-IBKR'  = 'DUR344341 / Gateway 4004'
    'ORB-Bot2-IBKR'         = 'DUR347991 / Gateway 4006'
    'ORB-Botv3-IBKR'        = 'DUR348001 / Gateway 4008'
    'ORB-Botv4-IBKR'        = 'DUR367727 / Gateway 4010'
    'ICT-Silver-Bullet'     = 'DUR367727 / Gateway 4010 (shared with ORB-Botv4)'
    # USER 2026-11-23: five more bots, each on its own paper account (E-nano NNQ / NES except MES-H1)
    'WTA-Bot3-MES-H1'       = 'DUR374363 / Gateway 4016'
    'WTA-Bot3-NANO-M5'      = 'DUR374365 / Gateway 4018'
    'ORB-Bot2-Nano-IBKR'    = 'DUR374366 / Gateway 4020'
    'ORB-Botv3-Nano-IBKR'   = 'DUR385470 / Gateway 4022'
    'ICT-Silver-Bullet-Nano' = 'DUR386924 / Gateway 4024'
}
# Left out of a no-name start / stop / status (name them to act on them). USER 2026-11-23: ORB-Botv4 killed.
$NotDefault = @('ORB-Botv4-IBKR')
# Bots whose .py is shared by several configs: matched by their cfg instead of "\<name>.py"
$MatchBy = @{ 'WTA-Bot3-MES-H1' = 'WTA-Bot3-MES-H1.cfg'; 'WTA-Bot3-NANO-M5' = 'WTA-Bot3-NANO-M5.cfg' }
if (-not $Names) { $Names = @($Bots.Keys | Where-Object { $_ -notin $NotDefault }) }

function Get-BotProcs([string]$name) {
    $pat = if ($MatchBy.Contains($name)) { [regex]::Escape($MatchBy[$name]) } else { [regex]::Escape("\$name.py") }
    @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -match $pat })
}

function Start-Bot([string]$name) {
    $running = Get-BotProcs $name
    if ($running.Count) {
        "{0,-22} already running (since {1:MM-dd HH:mm}) - not started again" -f $name, $running[0].CreationDate
        return
    }
    $bat = Join-Path $Dir "$name.bat"
    if (-not (Test-Path $bat)) { "{0,-22} MISSING {1}" -f $name, $bat; return }
    New-Item -ItemType Directory -Force $ConsoleLogs | Out-Null
    $log = Join-Path $ConsoleLogs "$name.log"
    Add-Content -Path $log -Value ("`r`n===== started {0:yyyy-MM-dd HH:mm:ss} =====" -f (Get-Date))
    $cmd = "cmd.exe /c title $name paper && set PYTHONIOENCODING=utf-8 && `"$bat`" >> `"$log`" 2>&1"
    $startup = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ ShowWindow = [uint16]0 }
    $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
        CommandLine = $cmd; CurrentDirectory = $Dir; ProcessStartupInformation = $startup }
    if ($r.ReturnValue -eq 0) { "{0,-22} started hidden ({1}), pid {2}" -f $name, $Bots[$name], $r.ProcessId }
    else { "{0,-22} FAILED to start (WMI code {1})" -f $name, $r.ReturnValue }
}

function Stop-Bot([string]$name) {
    $procs = Get-BotProcs $name
    if (-not $procs.Count) { "{0,-22} not running" -f $name; return }
    foreach ($p in $procs) {
        $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$($p.ParentProcessId)"
        $root = if ($parent -and $parent.Name -eq 'cmd.exe') { $parent.ProcessId } else { $p.ProcessId }
        & taskkill /PID $root /T /F | Out-Null
        "{0,-22} stopped (pid {1})" -f $name, $root
    }
}

foreach ($n in $Names) {
    if (-not $Bots.Contains($n)) { "{0,-22} unknown bot (known: {1})" -f $n, ($Bots.Keys -join ', '); continue }
    switch ($Action) {
        'start'  { Start-Bot $n }
        'stop'   { Stop-Bot $n }
        'status' {
            $p = Get-BotProcs $n
            if ($p.Count) { "{0,-22} RUNNING since {1:MM-dd HH:mm} pid {2} ({3})" -f $n, $p[0].CreationDate, $p[0].ProcessId, $Bots[$n] }
            else { "{0,-22} stopped ({1})" -f $n, $Bots[$n] }
        }
    }
}
