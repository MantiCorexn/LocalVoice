# LocalVoice uninstaller (per-user).
$ErrorActionPreference = 'Stop'
$Dest = Join-Path $env:LOCALAPPDATA 'Programs\LocalVoice'
$Data = Join-Path $env:LOCALAPPDATA 'LocalVoice'

Write-Host ''
Write-Host 'This removes LocalVoice from this PC.'
$ans = Read-Host 'Continue? [y/N]'
if ($ans -notmatch '^[yY]') { Write-Host 'Nothing was changed.'; exit 0 }

Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and $_.CommandLine -like "*\Programs\LocalVoice\app\run.pyw*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 500

Remove-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'LocalVoice' -ErrorAction SilentlyContinue
Remove-Item -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\LocalVoice' -Recurse -ErrorAction SilentlyContinue
foreach ($dir in @([Environment]::GetFolderPath('Programs'), [Environment]::GetFolderPath('Desktop'))) {
    $lnk = Join-Path $dir 'LocalVoice.lnk'
    if (Test-Path $lnk) { Remove-Item $lnk -Force }
}

Set-Location $env:TEMP
if (Test-Path $Dest) { Remove-Item $Dest -Recurse -Force }
Write-Host 'LocalVoice was removed.'

# Where the big downloads live (the "Download folder" setting, if it was changed).
$Storage = $null
$SettingsFile = Join-Path $Data 'settings.json'
if (Test-Path $SettingsFile) {
    try { $Storage = (Get-Content $SettingsFile -Raw | ConvertFrom-Json).storage_dir } catch { $Storage = $null }
}

function Remove-Downloads($root) {
    # Only the two folders LocalVoice created; never the whole folder you picked.
    foreach ($sub in @('models', 'gpu')) {
        $p = Join-Path $root $sub
        if (-not (Test-Path $p)) { continue }
        $item = Get-Item $p -Force
        if ($item.LinkType -eq 'Junction' -or $item.LinkType -eq 'SymbolicLink') {
            foreach ($t in @($item.Target)) {
                if ($t -and (Test-Path $t)) { Remove-Item $t -Recurse -Force }
            }
            cmd /c rmdir "$p" | Out-Null   # removes only the link itself
        } else {
            Remove-Item $p -Recurse -Force
        }
    }
}

if (Test-Path $Data) {
    $where = $Data
    if ($Storage) { $where = "$Data and $Storage\models" }
    $ans = Read-Host "Also delete the downloaded speech models and your settings ($where)? [y/N]"
    if ($ans -match '^[yY]') {
        if ($Storage -and (Test-Path $Storage)) { Remove-Downloads $Storage }
        Remove-Downloads $Data
        Remove-Item $Data -Recurse -Force
        Write-Host 'Models and settings deleted.'
    }
}
Read-Host 'Press Enter to close'
