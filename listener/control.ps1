param(
    [ValidateSet('start','auto-start','stop','status','demo','notify-test','open','pause-ai','resume-ai')][string]$Action='start',
    [ValidateRange(0,86400)][int]$Duration=0,
    [ValidatePattern('^(absent|[a-f0-9]{64})$')][string]$ExpectedStop,
    [switch]$NoDashboard
)
$ErrorActionPreference='Stop'
$runtime=Join-Path $PSScriptRoot 'runtime'
New-Item -ItemType Directory -Force -Path $runtime | Out-Null
$scriptPath=Join-Path $PSScriptRoot 'twin_listener.py'
$statusPath=Join-Path $runtime 'status.json'
$automatic=$Action -eq 'auto-start'
if ($automatic) { $NoDashboard=$true }
function Show-Workbench {
    if (-not $NoDashboard) {
        & powershell.exe -NoProfile -NonInteractive -File (Join-Path $PSScriptRoot 'open-workbench.ps1')
        if ($LASTEXITCODE -ne 0) { throw 'Could not open workbench. See the script host log or security software alert.' }
    }
}
if ($Action -eq 'open') {
    Show-Workbench
    exit 0
}
if ($Action -in @('start','auto-start') -and -not (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'config.json'))) {
    Show-Workbench
    Write-Output 'Complete first-run setup in the workbench before starting.'
    exit 0
}
$bundledPython=Join-Path ([Environment]::GetFolderPath('UserProfile')) '.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe'
$python=if (Test-Path -LiteralPath $bundledPython) { $bundledPython } else { (Get-Command python.exe -ErrorAction Stop).Source }
if ($Action -notin @('start','auto-start')) {
    & $python $scriptPath $Action
    exit $LASTEXITCODE
}
$rootHash=[BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($PSScriptRoot.ToLowerInvariant()))).Replace('-','')
$controlMutex=New-Object System.Threading.Mutex($false,('Local\OwnerTwinControlStart_'+$rootHash))
$controlOwned=$false
try {
try { $controlOwned=$controlMutex.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $controlOwned=$true }
if (-not $controlOwned) { throw 'A listener start is already in progress. Please wait for its status.' }
$stopPath=Join-Path $runtime 'stop.request'
if ($automatic -and (Test-Path -LiteralPath $stopPath)) { Write-Output 'Listener remains stopped by the existing stop request.'; exit 0 }
$stopToken=if (Test-Path -LiteralPath $stopPath) {
    $stopHasher=[Security.Cryptography.SHA256]::Create()
    try { [BitConverter]::ToString($stopHasher.ComputeHash([IO.File]::ReadAllBytes($stopPath))).Replace('-','').ToLowerInvariant() }
    finally { $stopHasher.Dispose() }
} else { 'absent' }
if ($ExpectedStop -and $ExpectedStop -ne $stopToken) { Write-Output 'A newer stop request takes precedence.'; exit 0 }
if (Test-Path -LiteralPath $statusPath) {
    $old=Get-Content -LiteralPath $statusPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($old.pid -and (Get-Process -Id $old.pid -ErrorAction SilentlyContinue)) {
        $owner=Get-CimInstance Win32_Process -Filter "ProcessId=$($old.pid)" -OperationTimeoutSec 10
        if ($owner.CommandLine -and $owner.CommandLine.Contains($scriptPath)) {
            if ((Test-Path -LiteralPath (Join-Path $runtime 'stop.request')) -or $old.state -eq '已停止') {
                throw 'Listener is still stopping. Wait until the original process exits before starting again.'
            }
            Write-Output 'Listener is already running.'
            Show-Workbench
            exit 0
        }
    }
}
$instance=[Guid]::NewGuid().ToString('N')
$argsLine='"'+$scriptPath+'" run --duration '+$Duration+' --instance '+$instance+' --start-stop-token '+$stopToken
if ($automatic) { $argsLine+=' --automatic-start' }
$worker=Start-Process -FilePath $python -ArgumentList $argsLine -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $runtime 'supervisor.stdout.log') -RedirectStandardError (Join-Path $runtime 'supervisor.stderr.log')
$deadline=[DateTime]::UtcNow.AddSeconds(35)
do {
    Start-Sleep -Milliseconds 500
    if ($worker.HasExited) { throw "Listener exited. See $runtime\supervisor.stderr.log" }
    if (Test-Path -LiteralPath $statusPath) {
        $current=Get-Content -LiteralPath $statusPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($current.instance -eq $instance -and $current.state -ne '正在连接') {
            $current | ConvertTo-Json -Depth 5
            Show-Workbench
            if ($current.state -eq '启动失败') { exit 1 }
            exit 0
        }
    }
} while ([DateTime]::UtcNow -lt $deadline)
Write-Output "Listener process $($worker.Id) started; connection is still being checked. See the dashboard."
Show-Workbench
exit 0
} finally {
    if ($controlOwned) { $controlMutex.ReleaseMutex() }
    $controlMutex.Dispose()
}
