<#
.SYNOPSIS
  Rebuild the repo .venv with PySide6-Essentials only and install the project editable (Section 8.1).

.DESCRIPTION
  1) If .venv exists and still carries the full PySide6 / PySide6_Addons, uninstall them.
  2) Create .venv when missing (Microsoft Store Python 3.11 is fine; -Python <path> for another interpreter).
  3) Upgrade pip.
  4) pip install -e .[dev,build]

  Windows PowerShell 5.1 compatible (no &&, no ternaries).

.PARAMETER Python
  Interpreter used to create the venv. Default: "py -3.11" when available, else "python".

.PARAMETER Recreate
  Delete an existing .venv first.
#>
[CmdletBinding()]
param(
    [string]$Python = "",
    [switch]$Recreate
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$VenvDir = Join-Path $RepoRoot ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"

function Invoke-Step {
    param([string]$Label, [string]$Exe, [string[]]$Arguments)
    Write-Host ">> $Label" -ForegroundColor Cyan
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) {
        Write-Error "$Label failed with exit code $LASTEXITCODE"
        exit $LASTEXITCODE
    }
}

if ($Recreate -and (Test-Path $VenvDir)) {
    Write-Host ">> Removing existing .venv" -ForegroundColor Yellow
    Remove-Item -Recurse -Force $VenvDir
}

if (Test-Path $VenvPython) {
    # Step 1: drop the full PySide6 stack if present (Essentials only is the rule).
    $frozen = & $VenvPython -m pip list --format=freeze 2>$null
    $hasFull = $false
    foreach ($line in $frozen) {
        if ($line -match "^(PySide6|PySide6_Addons|PySide6-Addons)==") { $hasFull = $true }
    }
    if ($hasFull) {
        Write-Host ">> Removing full PySide6 / Addons (Essentials only)" -ForegroundColor Yellow
        & $VenvPython -m pip uninstall -y PySide6 PySide6_Addons PySide6_Essentials shiboken6
    }
} else {
    # Step 2: create the venv.
    if ($Python -eq "") {
        $py = Get-Command py -ErrorAction SilentlyContinue
        if ($null -ne $py) {
            Invoke-Step "Creating .venv (py -3.11)" "py" @("-3.11", "-m", "venv", $VenvDir)
        } else {
            Invoke-Step "Creating .venv (python)" "python" @("-m", "venv", $VenvDir)
        }
    } else {
        Invoke-Step "Creating .venv ($Python)" $Python @("-m", "venv", $VenvDir)
    }
}

if (-not (Test-Path $VenvPython)) {
    Write-Error "venv python not found at $VenvPython"
    exit 1
}

# Step 3: pip itself.
Invoke-Step "Upgrading pip" $VenvPython @("-m", "pip", "install", "-U", "pip")

# Step 4: editable install with dev + build extras.
Push-Location $RepoRoot
try {
    Invoke-Step "Installing offline-converter[dev,build] (editable)" $VenvPython @("-m", "pip", "install", "-e", ".[dev,build]")
} finally {
    Pop-Location
}

Write-Host ""
Write-Host "Done. Run the GUI with:  .venv\Scripts\python -m offconv" -ForegroundColor Green
Write-Host "CLI:                     .venv\Scripts\offconv convert file.pptx --to pdf" -ForegroundColor Green
Write-Host "Tests:                   scripts\run_tests.ps1 [-Mode quick|full|office]" -ForegroundColor Green
