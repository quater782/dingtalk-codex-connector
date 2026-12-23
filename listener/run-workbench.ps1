param([string]$NoticePath='',[string]$StartupReceipt='',[switch]$ValidateOnly)
$ErrorActionPreference='Stop'
try {
    if (-not $ValidateOnly) {
        # Compatibility entry; the UI always belongs to its native executable.
        if (-not $NoticePath) { & (Join-Path $PSScriptRoot 'open-workbench.ps1'); exit $LASTEXITCODE }
        $exe=Join-Path $PSScriptRoot 'bin\TwinWorkbench.exe'
        if (-not (Test-Path -LiteralPath $exe)) { & (Join-Path $PSScriptRoot 'build-workbench.ps1') }
        $info=[Diagnostics.ProcessStartInfo]::new($exe,('--notice "'+$NoticePath+'"'))
        $info.UseShellExecute=$false; $info.CreateNoWindow=$true
        [void][Diagnostics.Process]::Start($info)
        exit 0
    }
    if ([Threading.Thread]::CurrentThread.ApartmentState -ne 'STA') { throw 'Start this script with powershell.exe -STA.' }
    $wpf=Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\WPF'
    $references=@('System','System.Core','System.Xml','System.Xaml','System.Windows.Forms','System.Drawing','System.Web.Extensions',(Join-Path $wpf 'PresentationFramework.dll'),(Join-Path $wpf 'PresentationCore.dll'),(Join-Path $wpf 'WindowsBase.dll'))
    $source=(@('workbench.cs','allowlist-window.cs','connector-window.cs','onboarding-window.cs','execution-window.cs','builder-window.cs','service-control.cs','window-experience.cs') | ForEach-Object { [IO.File]::ReadAllText((Join-Path $PSScriptRoot $_)) }) -join [Environment]::NewLine
    # Offline controls validation only; never hosts a visible UI in PowerShell.
    Add-Type -TypeDefinition $source -Language CSharp -ReferencedAssemblies $references
    if ($ValidateOnly) { [TwinWorkbench]::ValidateScript($PSScriptRoot); Write-Output 'Script workbench compiled; headless controls verified (no windows shown).'; exit 0 }
    exit [TwinWorkbench]::RunScript($PSScriptRoot,$NoticePath,$StartupReceipt)
} catch {
    $runtime=Join-Path $PSScriptRoot 'runtime'
    [IO.Directory]::CreateDirectory($runtime) | Out-Null
    [IO.File]::WriteAllText((Join-Path $runtime 'workbench-script.error.log'),($_ | Out-String),[Text.UTF8Encoding]::new($false))
    if ($StartupReceipt) { [IO.File]::WriteAllText($StartupReceipt,(@{state='failed';detail=$_.Exception.Message;pid=$PID} | ConvertTo-Json -Compress),[Text.UTF8Encoding]::new($false)) }
    Write-Error $_ -ErrorAction Continue
    exit 1
}
