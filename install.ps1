# Desktop Control for Windows. Everything lives in your user folder, no administrator needed.
#   .\install.cmd            install or update, with an icon on the desktop and in the Start menu, started at sign-in
#   .\install.cmd -Remove    take all of it away again
param([switch]$Remove)
$ErrorActionPreference = "Continue"      # programs may warn on their error stream; what matters is checked below
$place = Join-Path $env:LOCALAPPDATA "desktop-control\ink"
$python = Join-Path $place "Scripts\python.exe"
$icons = @((Join-Path ([Environment]::GetFolderPath("Desktop")) "Desktop Control.lnk"),
           (Join-Path ([Environment]::GetFolderPath("Programs")) "Desktop Control.lnk"),
           (Join-Path ([Environment]::GetFolderPath("Startup")) "Desktop Control.lnk"))

$source = Join-Path $env:TEMP ("desktop-control-" + [guid]::NewGuid())      # pip cannot build from a network path
New-Item -ItemType Directory $source | Out-Null
Copy-Item (Join-Path $PSScriptRoot "desktop_control") $source -Recurse
"pyproject.toml", "README.md", "LICENSE" | ForEach-Object { Copy-Item (Join-Path $PSScriptRoot $_) $source }
if (Test-Path (Join-Path $place "Lib\site-packages\desktop_control")) {
    $kept, $env:PYTHONPATH = $env:PYTHONPATH, $source      # the new code asks the running copy to go: older copies could not read the lock
    & $python -m desktop_control.app --quit
    $env:PYTHONPATH = $kept
}
if ($Remove) {
    Remove-Item $source -Recurse -Force
    $icons | Where-Object { Test-Path $_ } | Remove-Item -ErrorAction SilentlyContinue
    if (Test-Path (Join-Path $place "pyvenv.cfg")) { Remove-Item $place -Recurse -Force -ErrorAction SilentlyContinue }
    $left = @($icons + $place | Where-Object { Test-Path $_ })
    if ($left) {
        Write-Host "Could not remove all of it. Still there:"
        $left | ForEach-Object { Write-Host "  $_" }
        exit 1
    }
    Write-Host "Removed. Your settings are still in $HOME\.config\desktop-control."
    exit
}

if (-not (Test-Path $python)) {
    if (Get-Command uv -ErrorAction SilentlyContinue) { uv venv --quiet --seed --python 3.13 $place }
    elseif (Get-Command py -ErrorAction SilentlyContinue) { py -3 -m venv $place }
    else { Remove-Item $source -Recurse -Force; Write-Host "Please install Python 3.11 or newer first: https://www.python.org/downloads/"; exit 1 }
}
& $python -m pip --version 2>$null | Out-Null
if ($LASTEXITCODE) { & $python -m ensurepip | Out-Null }
& $python -m pip install --quiet --disable-pip-version-check --upgrade $source
$failed = $LASTEXITCODE
Remove-Item $source -Recurse -Force
if ($failed) { exit $failed }

if (-not (Test-Path (Join-Path $place "Lib\site-packages\desktop_control\app.py"))) { Write-Host "The installation did not complete."; exit 1 }

$shell = New-Object -ComObject WScript.Shell
foreach ($path in $icons) {
    $icon = $shell.CreateShortcut($path)
    $icon.TargetPath = Join-Path $place "Scripts\pythonw.exe"
    $icon.Arguments = "-m desktop_control.app"
    $icon.WorkingDirectory = $place
    $icon.IconLocation = (Join-Path $place "Lib\site-packages\desktop_control\ink\ink.ico") + ",0"
    $icon.Save()
}
Start-Process $icons[0]
Write-Host "Ready: press Ctrl+Space."
