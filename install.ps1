# LocalVoice installer: per-user, needs no administrator rights.
# Installs to %LOCALAPPDATA%\Programs\LocalVoice with its own private Python environment.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$Src  = $PSScriptRoot
$Dest = Join-Path $env:LOCALAPPDATA 'Programs\LocalVoice'
$UninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\LocalVoice'

function Step($msg) { Write-Host ''; Write-Host "==> $msg" -ForegroundColor Cyan }
function Fail($msg) { Write-Host ''; Write-Host "ERROR: $msg" -ForegroundColor Red; exit 1 }

function Test-Python64($exe) {
    try {
        $bits = & $exe -c "import struct,sys; print(struct.calcsize('P')*8, '%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -ne 0) { return $false }
        return ($bits -match '^64 3\.1[23]$')
    } catch { return $false }
}

function Find-Python {
    foreach ($v in @('3.12', '3.13')) {
        if (Get-Command py.exe -ErrorAction SilentlyContinue) {
            try {
                $exe = & py.exe "-$v" -c "import sys; print(sys.executable)" 2>$null
                if ($LASTEXITCODE -eq 0 -and $exe -and (Test-Python64 $exe.Trim())) { return $exe.Trim() }
            } catch { }
        }
        $nodot = $v -replace '\.', ''
        foreach ($root in @("$env:LOCALAPPDATA\Programs\Python\Python$nodot", "$env:ProgramFiles\Python$nodot")) {
            $exe = Join-Path $root 'python.exe'
            if ((Test-Path $exe) -and (Test-Python64 $exe)) { return $exe }
        }
    }
    return $null
}

if (-not (Test-Path (Join-Path $Src 'app\run.pyw'))) {
    Fail 'Run install.bat from inside the extracted LocalVoice folder (the zip must be extracted first).'
}

# ---------------------------------------------------------------- 1. Python
Step 'Looking for Python 3.12 or 3.13 (64-bit)'
$Python = Find-Python
if (-not $Python) {
    Write-Host '  Python 3.12 was not found.'
    if (Get-Command winget.exe -ErrorAction SilentlyContinue) {
        $ans = Read-Host '  Install Python 3.12 now with winget (official python.org build, just for you)? [Y/n]'
        if ($ans -match '^[nN]') { Fail 'Install Python 3.12 (64-bit) from python.org, then run install.bat again.' }
        & winget.exe install --id Python.Python.3.12 --exact --scope user
        $Python = Find-Python
    }
    if (-not $Python) {
        Fail 'Python 3.12 is still missing. Install "Python 3.12 (64-bit)" from https://www.python.org/downloads/windows/ and run install.bat again.'
    }
}
Write-Host "  Using $Python"

# ---------------------------------------------------------------- 2. stop a running copy
Step 'Closing LocalVoice if it is running'
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and $_.CommandLine -like "*\Programs\LocalVoice\app\run.pyw*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 500

# ---------------------------------------------------------------- 3. copy files
Step "Copying files to $Dest"
New-Item -ItemType Directory -Force -Path $Dest | Out-Null
if (Test-Path "$Dest\app") { Remove-Item "$Dest\app" -Recurse -Force }
Copy-Item -Path (Join-Path $Src 'app') -Destination "$Dest\app" -Recurse
Get-ChildItem "$Dest\app" -Recurse -Directory -Filter '__pycache__' | Remove-Item -Recurse -Force
Copy-Item -Path (Join-Path $Src 'requirements.txt'), (Join-Path $Src 'uninstall.ps1') -Destination $Dest -Force

# ---------------------------------------------------------------- 4. private environment
$VenvPy = "$Dest\venv\Scripts\python.exe"
if ((Test-Path $VenvPy) -and -not (Test-Python64 $VenvPy)) { Remove-Item "$Dest\venv" -Recurse -Force }
if (-not (Test-Path $VenvPy)) {
    Step 'Creating a private Python environment'
    & $Python -m venv "$Dest\venv"
    if ($LASTEXITCODE -ne 0) { Fail 'Could not create the Python environment.' }
}

Step 'Installing components (about 300 MB, a few minutes on first install)'
Write-Host '  Every file is checked against the SHA-256 hash in requirements.txt.'
& $VenvPy -m pip install --disable-pip-version-check --no-input --require-hashes --only-binary=:all: -r "$Dest\requirements.txt"
if ($LASTEXITCODE -ne 0) { Fail 'Installing components failed. Check your internet connection and run install.bat again.' }

& $VenvPy -c "import faster_whisper, sounddevice, PySide6.QtWidgets, PySide6.QtNetwork; print('  Components OK')"
if ($LASTEXITCODE -ne 0) { Fail 'Components installed but failed to load. See the messages above.' }

# ---------------------------------------------------------------- 5. shortcuts + Apps entry
Step 'Creating shortcuts'
$Pythonw = "$Dest\venv\Scripts\pythonw.exe"
$RunScript = "$Dest\app\run.pyw"
$Icon = "$Dest\app\assets\icon.ico"
$Shell = New-Object -ComObject WScript.Shell
function New-AppShortcut($path) {
    $lnk = $Shell.CreateShortcut($path)
    $lnk.TargetPath = $Pythonw
    $lnk.Arguments = '"' + $RunScript + '"'
    $lnk.WorkingDirectory = "$Dest\app"
    $lnk.IconLocation = "$Icon,0"
    $lnk.Description = 'LocalVoice - private voice typing'
    $lnk.Save()
}
New-AppShortcut (Join-Path ([Environment]::GetFolderPath('Programs')) 'LocalVoice.lnk')
Write-Host '  Start menu shortcut created.'
$ans = Read-Host '  Also create a desktop shortcut? [Y/n]'
if ($ans -notmatch '^[nN]') {
    New-AppShortcut (Join-Path ([Environment]::GetFolderPath('Desktop')) 'LocalVoice.lnk')
    Write-Host '  Desktop shortcut created.'
}

New-Item -Path $UninstallKey -Force | Out-Null
$props = @{
    DisplayName     = 'LocalVoice'
    DisplayVersion  = '1.1.0'
    Publisher       = 'LocalVoice'
    DisplayIcon     = $Icon
    InstallLocation = $Dest
    UninstallString = 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "' + "$Dest\uninstall.ps1" + '"'
}
foreach ($k in $props.Keys) { Set-ItemProperty -Path $UninstallKey -Name $k -Value $props[$k] }
New-ItemProperty -Path $UninstallKey -Name NoModify -Value 1 -PropertyType DWord -Force | Out-Null
New-ItemProperty -Path $UninstallKey -Name NoRepair -Value 1 -PropertyType DWord -Force | Out-Null

# ---------------------------------------------------------------- 6. launch
Step 'Starting LocalVoice'
Start-Process -FilePath $Pythonw -ArgumentList ('"' + $RunScript + '"') -WorkingDirectory "$Dest\app"
Write-Host ''
Write-Host '  Done. LocalVoice is in your system tray (bottom-right, click ^ if hidden).' -ForegroundColor Green
Write-Host '  Speech models download inside the app (Downloads section), with progress, pause and cancel.'
Write-Host '  Then click into any text box, HOLD Ctrl + Alt + Space, speak, and let go.'
