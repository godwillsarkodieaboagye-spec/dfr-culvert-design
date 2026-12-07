<#
Builds the self-contained app folder "build\DFR Culvert Design":
  python\   official Windows embeddable Python + the tested packages (requirements.txt)
  app\, culvert\, data\, examples\, launcher.py, README.md, VERSION
Then runs the unit tests and the server self-test with that bundled Python.
Run on Windows with Python 3.12 (64-bit) on PATH:  .\installer\build_windows.ps1 -Version 1.0.0
#>
param(
  [string]$Version = "0.0.0-dev",
  [string]$PyVersion = "3.12.10"
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$root = Split-Path $PSScriptRoot -Parent
$build = Join-Path $root "build"
$out = Join-Path $build "DFR Culvert Design"
if (Test-Path $build) { Remove-Item -Recurse -Force $build }
New-Item -ItemType Directory -Force $out | Out-Null

Write-Host "== 1. Embeddable Python $PyVersion"
$zip = Join-Path $env:TEMP "python-$PyVersion-embed-amd64.zip"
Invoke-WebRequest "https://www.python.org/ftp/python/$PyVersion/python-$PyVersion-embed-amd64.zip" -OutFile $zip
Expand-Archive $zip -DestinationPath (Join-Path $out "python")
$pth = Get-ChildItem (Join-Path $out "python") -Filter "python3*._pth" | Select-Object -First 1
# Lib\site-packages for the packages, ".." for the app's own code, and enable site.
Set-Content -Path $pth.FullName -Encoding ascii -Value @("$($pth.BaseName).zip", ".", "Lib\site-packages", "..", "import site")

Write-Host "== 2. Packages (binary wheels only, versions from requirements.txt)"
$hostVer = (& python -c "import sys;print(f'{sys.version_info[0]}.{sys.version_info[1]}')")
if ($hostVer -ne "3.12") { throw "Build needs Python 3.12 on PATH (found $hostVer)" }
& python -m pip install --upgrade pip --disable-pip-version-check -q
& python -m pip install --only-binary=:all: --disable-pip-version-check --no-warn-script-location `
    --target (Join-Path $out "python\Lib\site-packages") -r (Join-Path $root "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

Write-Host "== 3. App files"
foreach ($d in @("app", "culvert", "data", "examples")) {
  Copy-Item -Recurse (Join-Path $root $d) (Join-Path $out $d)
}
foreach ($f in @("launcher.py", "README.md", "requirements.txt")) { Copy-Item (Join-Path $root $f) $out }
Set-Content -Path (Join-Path $out "VERSION") -Value $Version -Encoding ascii
$cache = Join-Path $out "data\dem\cache"
if (Test-Path $cache) { Remove-Item -Recurse -Force $cache }
Get-ChildItem $out -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force

Write-Host "== 4. Tests with the bundled Python"
$py = Join-Path $out "python\python.exe"
Copy-Item -Recurse (Join-Path $root "tests") (Join-Path $out "tests")
Push-Location $out
try {
  & $py -m pytest tests -q -p no:cacheprovider
  if ($LASTEXITCODE -ne 0) { throw "unit tests failed" }
  & $py launcher.py --selftest
  if ($LASTEXITCODE -ne 0) { throw "server self-test failed" }
} finally {
  Pop-Location
}
Remove-Item -Recurse -Force (Join-Path $out "tests")
Get-ChildItem $out -Recurse -Directory -Filter "__pycache__" | Where-Object { $_.FullName -notlike "*\python\*" } | Remove-Item -Recurse -Force
if (Test-Path $cache) { Remove-Item -Recurse -Force $cache }
Write-Host "== Built: $out"
