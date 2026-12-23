$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$listenerRoot=[IO.Path]::GetFullPath($PSScriptRoot)
$runtimeRoot=Join-Path $listenerRoot 'runtime'
$reportRoot=Join-Path $listenerRoot 'verification\redesign-ui'
[IO.Directory]::CreateDirectory($reportRoot) | Out-Null
$hostScript=Join-Path $listenerRoot 'run-workbench.ps1'
$statusPath=Join-Path $runtimeRoot 'status.json'
$configPath=Join-Path $listenerRoot 'config.json'
$before=Get-Content -LiteralPath $statusPath -Raw -Encoding UTF8 | ConvertFrom-Json
function Read-Sha256([string]$Path) {
    $hash=[Security.Cryptography.SHA256]::Create()
    try { return [BitConverter]::ToString($hash.ComputeHash([IO.File]::ReadAllBytes($Path))) }
    finally { $hash.Dispose() }
}
$configHash=Read-Sha256 $configPath
# Auth alerts use the same script with -NoticePath, but own only a temporary
# notification window. They are not duplicate workbench hosts.
$nativePaths=@((Join-Path $listenerRoot 'bin\TwinWorkbench.exe'),(Join-Path (Split-Path $listenerRoot -Parent) '数字分身.exe'))
$oldUi=@(Get-CimInstance Win32_Process -OperationTimeoutSec 10 | Where-Object {
    ($_.ExecutablePath -in $nativePaths -and $_.CommandLine -notmatch '(?i)--(?:validate|render-preview|notice)(?:\s|$)') -or
    ($_.Name -eq 'powershell.exe' -and $_.CommandLine -and $_.CommandLine.Contains($hostScript) -and $_.CommandLine -notmatch '(?i)\s-(?:ValidateOnly|NoticePath)(?:\s|$)')
})
if ($oldUi.Count -gt 1) {throw 'Multiple workbench hosts found; no UI process was stopped.'}
if ($oldUi.Count -eq 1) {
    [IO.File]::WriteAllText((Join-Path $runtimeRoot 'exit-ui.request'),'reload workbench UI',[Text.UTF8Encoding]::new($false))
    try { Wait-Process -Id $oldUi[0].ProcessId -Timeout 12 -ErrorAction Stop }
    catch {
        # The UI may exit before Wait-Process acquires its handle.
        if (Get-Process -Id $oldUi[0].ProcessId -ErrorAction SilentlyContinue) {throw}
    }
}
$started=[DateTime]::UtcNow
$env:TWIN_RELOAD_NO_ACTIVATE='1'
$arguments='-NoProfile -NonInteractive -File "'+(Join-Path $listenerRoot 'open-workbench.ps1')+'"'
$opener=Start-Process -FilePath 'powershell.exe' -ArgumentList $arguments -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $reportRoot 'ui-open.stdout.log') -RedirectStandardError (Join-Path $reportRoot 'ui-open.stderr.log')
if (-not $opener.WaitForExit(40000)) {throw 'Workbench opener exceeded its 40 second deadline.'}
$opener.Refresh()
if ($null -ne $opener.ExitCode -and $opener.ExitCode -ne 0) {throw 'Updated workbench did not confirm opening.'}
$receiptFile=Get-ChildItem -LiteralPath $runtimeRoot -Filter 'workbench-start-*.json' | Where-Object {$_.LastWriteTimeUtc -ge $started.AddSeconds(-1)} | Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 1
if (-not $receiptFile) {throw 'New workbench receipt was not found.'}
$receipt=Get-Content -LiteralPath $receiptFile.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
if ($receipt.state -ne 'shown' -or -not $receipt.visible -or $receipt.ui_version -ne '2026-12-14') {throw 'The displayed workbench version did not match.'}
$after=Get-Content -LiteralPath $statusPath -Raw -Encoding UTF8 | ConvertFrom-Json
$result=@{ui_version=$receipt.ui_version;visible=$receipt.visible;ui_pid=$receipt.pid;listener_pid_before=$before.pid;listener_pid_after=$after.pid;listener_unchanged=($before.pid -eq $after.pid -and $before.started_at -eq $after.started_at);config_unchanged=($configHash -eq (Read-Sha256 $configPath));backend_restarted=$false;sent_test_message=$false}
$json=$result | ConvertTo-Json -Compress
[IO.File]::WriteAllText((Join-Path $reportRoot 'reload-result.json'),$json,[Text.UTF8Encoding]::new($false))
Write-Output $json
