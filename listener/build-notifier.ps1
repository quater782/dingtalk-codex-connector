$ErrorActionPreference = 'Stop'
$targetDir = Join-Path $PSScriptRoot 'bin'
New-Item -ItemType Directory -Force -Path $targetDir | Out-Null
$target = Join-Path $targetDir 'TwinNotice.exe'
if (Test-Path -LiteralPath $target) {
    if ((Get-Item -LiteralPath $target).LastWriteTimeUtc -ge (Get-Item -LiteralPath (Join-Path $PSScriptRoot 'notify.cs')).LastWriteTimeUtc) {
        Write-Output $target
        exit 0
    }
    Remove-Item -LiteralPath $target
}
Add-Type -TypeDefinition ([IO.File]::ReadAllText((Join-Path $PSScriptRoot 'notify.cs'))) -Language CSharp -ReferencedAssemblies 'System.Windows.Forms','System.Drawing','System.Web.Extensions' -OutputAssembly $target -OutputType WindowsApplication
Write-Output $target
