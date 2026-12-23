param([ValidateRange(5,60)][int]$TimeoutSeconds=30)
$ErrorActionPreference='Stop'
$runtime=Join-Path $PSScriptRoot 'runtime'
[IO.Directory]::CreateDirectory($runtime) | Out-Null
$receipt=Join-Path $runtime ('workbench-start-'+[Guid]::NewGuid().ToString('N')+'.json')
$executable=Join-Path $PSScriptRoot 'bin\TwinWorkbench.exe'
if (-not (Test-Path -LiteralPath $executable)) {
    & powershell.exe -NoProfile -NonInteractive -File (Join-Path $PSScriptRoot 'build-workbench.ps1')
    if ($LASTEXITCODE -ne 0) { throw 'Could not build the workbench executable.' }
}
$arguments='--startup-receipt "'+$receipt+'"'
$startInfo=[Diagnostics.ProcessStartInfo]::new($executable,$arguments)
$startInfo.WorkingDirectory=$PSScriptRoot
$startInfo.UseShellExecute=$false
$startInfo.CreateNoWindow=$true
$hostProcess=[Diagnostics.Process]::Start($startInfo)
$deadline=[DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
do {
    if (Test-Path -LiteralPath $receipt) {
        $state=Get-Content -LiteralPath $receipt -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($state.state -eq 'shown' -and $state.visible -eq $true -and $state.hwnd -gt 0) { Write-Output ('Workbench opened. UI PID: '+$state.pid); exit 0 }
        throw ('Workbench could not open: '+$state.detail)
    }
    if ($hostProcess.HasExited -and $hostProcess.ExitCode -ne 0) { throw 'Workbench exited before opening. See runtime\workbench-fatal.log, or check the security software alert.' }
    Start-Sleep -Milliseconds 200
} while ([DateTime]::UtcNow -lt $deadline)
throw 'Workbench did not open within the timeout. Check the security software alert; the launcher will not disable protection or retry automatically.'
