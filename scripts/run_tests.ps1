<#
.SYNOPSIS
  pytest wrappers: quick / full / office (Section 8.1).

.DESCRIPTION
  quick  - everything except office and slow tests (default; what build.ps1 runs)
  full   - everything except office tests
  office - only the Office COM tests (sets OFFCONV_TEST_OFFICE=1; needs Word/PowerPoint/Excel)
  core   - tests/core only
  Extra arguments after the mode are passed straight to pytest (e.g. -k naming -x).

  Windows PowerShell 5.1 compatible (no &&).
#>
[CmdletBinding()]
param(
    [ValidateSet("quick", "full", "office", "core")]
    [string]$Mode = "quick",
    [switch]$Ruff,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$PytestArgs
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    Write-Error "venv not found; run scripts\dev_setup.ps1 first"
    exit 1
}

$env:QT_QPA_PLATFORM = "offscreen"
$args = @("-m", "pytest", "-q")
switch ($Mode) {
    "quick"  { $args += @("tests", "-m", "not office and not slow") }
    "full"   { $args += @("tests", "-m", "not office") }
    "office" { $env:OFFCONV_TEST_OFFICE = "1"; $args += @("tests", "-m", "office") }
    "core"   { $args += @("tests/core") }
}
if ($null -ne $PytestArgs) { $args += $PytestArgs }

Push-Location $RepoRoot
try {
    if ($Ruff) {
        Write-Host ">> ruff check src tests" -ForegroundColor Cyan
        & $VenvPython -m ruff check src tests
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
    Write-Host ">> python $($args -join ' ')" -ForegroundColor Cyan
    & $VenvPython @args
    $code = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $code
