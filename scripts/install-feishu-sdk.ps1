$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$ProjectPython = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $ProjectPython)) { throw 'Create the project .venv with Python 3.12 first; see INSTALL.md.' }
Push-Location $ProjectRoot
try {
    & $ProjectPython -c "import sys, platform; assert sys.platform == 'win32' and sys.version_info[:2] == (3,12) and platform.machine().lower() == 'amd64', 'This lock is for Windows x64 / CPython 3.12.'"
    if ($LASTEXITCODE -ne 0) { throw 'Lock platform mismatch. Resolve and validate a separate lock for this platform.' }
    & $ProjectPython -m pip --isolated install --index-url https://pypi.org/simple --disable-pip-version-check --only-binary=:all: --require-hashes -r requirements-feishu-win-py312.lock.txt
    if ($LASTEXITCODE -ne 0) { throw 'SDK installation failed.' }
    & $ProjectPython -m pip check
    if ($LASTEXITCODE -ne 0) { throw 'Dependency consistency check failed.' }
} finally { Pop-Location }
