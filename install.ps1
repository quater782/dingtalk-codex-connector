param([string]$Base = (Join-Path $env:LOCALAPPDATA 'DigitalTwinConnectorPreview'))
$ErrorActionPreference='Stop'
if (Test-Path -LiteralPath $Base) { throw 'Choose a new, empty installation location.' }
$app=Join-Path $Base 'app'
$data=Join-Path $Base 'data'
New-Item -ItemType Directory -Path $data | Out-Null
Expand-Archive -LiteralPath (Join-Path $PSScriptRoot 'app.zip') -DestinationPath $app
$root=Join-Path $app 'digital-twin'
New-Item -ItemType Junction -Path (Join-Path $root 'listener/runtime') -Target $data | Out-Null
Write-Output $root
