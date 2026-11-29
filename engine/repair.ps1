# Repairs a 3MF with the Windows 3D Print service, the same one Orca's "Fix model" uses.
# Usage: powershell -MTA -File (STA fails on SaveAsync with 0x8000FFFF) repair.ps1 in.3mf out.3mf
param([string]$In, [string]$Out)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Printing3D.Printing3D3MFPackage, Windows.Graphics, ContentType = WindowsRuntime]

$ext = [System.WindowsRuntimeSystemExtensions].GetMethods()
$asOp = $ext | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1
$asAct = $ext | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' } | Select-Object -First 1
function Wait-Op($op, [type]$t) { $task = $asOp.MakeGenericMethod($t).Invoke($null, @($op)); $null = $task.Wait(120000); $task.Result }
function Wait-Act($act) { $task = $asAct.Invoke($null, @($act)); $null = $task.Wait(120000) }

$file = Wait-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($In)) ([Windows.Storage.StorageFile])
$stream = Wait-Op ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$package = Wait-Op ([Windows.Graphics.Printing3D.Printing3D3MFPackage]::LoadAsync($stream)) ([Windows.Graphics.Printing3D.Printing3D3MFPackage])
$model = Wait-Op ($package.LoadModelFromPackageAsync($stream)) ([Windows.Graphics.Printing3D.Printing3DModel])
Wait-Act ($model.RepairAsync())
Wait-Act ($package.SaveModelToPackageAsync($model))
$saved = Wait-Op ($package.SaveAsync()) ([Windows.Storage.Streams.IRandomAccessStream])
$src = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($saved.GetInputStreamAt(0))
$dst = [System.IO.File]::Create($Out)
$src.CopyTo($dst)
$dst.Close(); $src.Close()
$stream.Dispose()
