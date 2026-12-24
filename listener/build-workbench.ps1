param([switch]$Force)
$ErrorActionPreference='Stop'
$targetDir=Join-Path $PSScriptRoot 'bin'
New-Item -ItemType Directory -Force -Path $targetDir | Out-Null
$target=Join-Path $targetDir 'TwinWorkbench.exe'
$source=Join-Path $PSScriptRoot 'workbench.cs'
$webSource=Join-Path $PSScriptRoot 'webview-host.cs'
$webCore=Join-Path $PSScriptRoot 'webview2\Microsoft.Web.WebView2.Core.dll'
$studioSource=Join-Path $PSScriptRoot 'workbench-studio.cs'
$settingsSource=Join-Path $PSScriptRoot 'allowlist-window.cs'
$controlSource=Join-Path $PSScriptRoot 'service-control.cs'
$windowSource=Join-Path $PSScriptRoot 'window-experience.cs'
$connectorSource=Join-Path $PSScriptRoot 'connector-window.cs'
$onboardingSource=Join-Path $PSScriptRoot 'onboarding-window.cs'
$executionSource=Join-Path $PSScriptRoot 'execution-window.cs'
$builderSource=Join-Path $PSScriptRoot 'builder-window.cs'
$icon=Join-Path $PSScriptRoot 'twin.ico'
$latestSource=(@($source,$webSource,$studioSource,$settingsSource,$controlSource,$windowSource,$connectorSource,$onboardingSource,$executionSource,$builderSource,$icon,$PSCommandPath) | ForEach-Object { (Get-Item -LiteralPath $_).LastWriteTimeUtc } | Sort-Object -Descending | Select-Object -First 1)
$entry=Join-Path (Split-Path $PSScriptRoot -Parent) '数字分身.exe'
if (-not $Force -and (Test-Path -LiteralPath $entry) -and (Test-Path -LiteralPath $target) -and (Get-Item -LiteralPath $target).LastWriteTimeUtc -ge $latestSource) { Write-Output $target; exit 0 }
$wpf=Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\WPF'
$references=@($webCore,'System','System.Core','System.Xml','System.Xaml','System.Windows.Forms','System.Drawing','System.Web.Extensions',(Join-Path $wpf 'PresentationFramework.dll'),(Join-Path $wpf 'PresentationCore.dll'),(Join-Path $wpf 'WindowsBase.dll'))
$temporary=Join-Path $targetDir ('build-'+[Guid]::NewGuid().ToString('N')+'.exe')
$combined=(@($source,$webSource,$studioSource,$settingsSource,$controlSource,$windowSource,$connectorSource,$onboardingSource,$executionSource,$builderSource) | ForEach-Object { [IO.File]::ReadAllText($_) }) -join [Environment]::NewLine
$compiler=New-Object Microsoft.CSharp.CSharpCodeProvider
$parameters=New-Object System.CodeDom.Compiler.CompilerParameters
$parameters.GenerateExecutable=$true
$parameters.OutputAssembly=$temporary
$parameters.CompilerOptions='/target:winexe /define:WEBVIEW /platform:x64 /optimize+ /win32icon:"'+$icon+'"'
foreach($reference in $references) { [void]$parameters.ReferencedAssemblies.Add($(if($reference.EndsWith('.dll')){$reference}else{$reference+'.dll'})) }
try {
 $result=$compiler.CompileAssemblyFromSource($parameters,$combined)
 if($result.Errors.HasErrors) { throw (($result.Errors | ForEach-Object {$_.ToString()}) -join [Environment]::NewLine) }
} finally { $compiler.Dispose() }
Add-Type -TypeDefinition @'
public static class TwinBuildMove {
 [System.Runtime.InteropServices.DllImport("kernel32.dll",CharSet=System.Runtime.InteropServices.CharSet.Unicode,SetLastError=true)]
 public static extern bool MoveFileEx(string existing,string destination,int flags);
}
'@
function Publish-Executable([string]$Source,[string]$Destination) {
 # Windows permits renaming a loaded image, but not overwriting it in place.
 # Keep the loaded file available until its existing process exits normally.
 $backup=$Destination+'.'+[Guid]::NewGuid().ToString('N')+'.previous'
 $moved=$false
 if(Test-Path -LiteralPath $Destination) {
  if(-not [TwinBuildMove]::MoveFileEx($Destination,$backup,8)) { throw (New-Object System.ComponentModel.Win32Exception([System.Runtime.InteropServices.Marshal]::GetLastWin32Error())) }
  $moved=$true
 }
 if(-not [TwinBuildMove]::MoveFileEx($Source,$Destination,8)) {
  $failure=New-Object System.ComponentModel.Win32Exception([System.Runtime.InteropServices.Marshal]::GetLastWin32Error())
  if($moved) { [void][TwinBuildMove]::MoveFileEx($backup,$Destination,8) }
  throw $failure
 }
}
Publish-Executable $temporary $target
$entryTemp=$entry+'.'+[Guid]::NewGuid().ToString('N')+'.tmp'
[IO.File]::Copy($target,$entryTemp,$true)
Publish-Executable $entryTemp $entry
Write-Output $target
