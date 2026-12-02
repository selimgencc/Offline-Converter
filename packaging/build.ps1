<#
.SYNOPSIS
  Build dist\OfflineConverter\ and the release zips (Section 8.2 of docs\DESIGN.md).

.DESCRIPTION
  1) Create/refresh the throw-away .venv-build from -Python, upgrade pip and
     install the project editable with the [build] (and [dev]) extras.
  2) Run the fast test suite (skipped with -SkipTests).
  3) Generate packaging\app.ico and the two version_info files.
  4) Run PyInstaller over packaging\OfflineConverter.spec.
  5) Copy ffmpeg.exe / ffprobe.exe into dist\OfflineConverter\tools\ffmpeg\
     (skipped with -NoFfmpeg - that is how the GitHub release zip is built).
  6) Smoke-test the frozen app: offconv.exe doctor, offconv.exe self-test --quick
     and a windowed start/close of OfflineConverter.exe.
  7) Zip dist\OfflineConverter into OfflineConverter-<version>-win64.zip plus a
     -portable.zip variant that carries portable.txt.

  Windows PowerShell 5.1 compatible: no &&, no ternaries, $LASTEXITCODE checked
  after every external command.  Any failure exits non-zero.

.PARAMETER Python
  Interpreter used to create .venv-build. Default: .venv\Scripts\python.exe.

.PARAMETER NoVenv
  Do not create .venv-build; build with -Python as it is.  Required on a machine
  without network access, where the repo .venv already holds every dependency
  (pip would otherwise fail trying to reach PyPI).

.PARAMETER NoFfmpeg
  Do not copy ffmpeg/ffprobe next to the executable (~445 MB smaller).

.PARAMETER WithPdf2docx
  Install and bundle the pdf2docx extra (keeps numpy and cv2; ~110 MB larger).

.PARAMETER SkipTests
  Skip both the source test suite and nothing else; the frozen smoke tests of
  step 6 always run.

.PARAMETER Version
  Version stamped into the resources and the zip names. Default: offconv.__version__.

.PARAMETER SkipZip
  Stop after the smoke tests; do not produce the zips.

.PARAMETER SkipSmoke
  Do not run the frozen smoke tests of step 6.  Only for a machine whose
  Smart App Control / App Control policy refuses to start the freshly built,
  unsigned executables; a warning is printed and the zips are still built.

.EXAMPLE
  packaging\build.ps1 -NoVenv -SkipTests
.EXAMPLE
  packaging\build.ps1 -NoFfmpeg -Version 2.0.0
#>
[CmdletBinding()]
param(
    [string]$Python = "",
    [switch]$NoVenv,
    [switch]$NoFfmpeg,
    [switch]$WithPdf2docx,
    [switch]$SkipTests,
    [switch]$SkipZip,
    [switch]$SkipSmoke,
    [string]$Version = ""
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # Compress/Expand progress bars cost more than the work

$RepoRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$PackagingDir = Join-Path $RepoRoot "packaging"
$DistDir = Join-Path $RepoRoot "dist"
$WorkDir = Join-Path $RepoRoot "build"
$AppDir = Join-Path $DistDir "OfflineConverter"
$BuildVenv = Join-Path $RepoRoot ".venv-build"
$StartedAt = Get-Date

function Write-Step {
    param([string]$Text)
    Write-Host ""
    Write-Host "== $Text" -ForegroundColor Cyan
}

function Invoke-Step {
    param([string]$Label, [string]$Exe, [string[]]$Arguments)
    Write-Host ">> $Label" -ForegroundColor DarkCyan
    # Windows PowerShell 5.1 turns every stderr line of a native command into an
    # ErrorRecord as soon as the stream is redirected (a pipe, a CI log), and
    # $ErrorActionPreference = "Stop" then kills the script on PyInstaller's own
    # INFO output.  The exit code is the only thing that decides success here.
    $saved = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Exe @Arguments
    } finally {
        $ErrorActionPreference = $saved
    }
    if ($LASTEXITCODE -ne 0) {
        Write-Host "FAILED: $Label (exit $LASTEXITCODE)" -ForegroundColor Red
        exit $LASTEXITCODE
    }
}

function Get-FolderSizeMB {
    param([string]$Path)
    $bytes = (Get-ChildItem -LiteralPath $Path -Recurse -File -Force | Measure-Object -Property Length -Sum).Sum
    if ($null -eq $bytes) { return 0 }
    return [math]::Round($bytes / 1MB, 1)
}

function New-ZipFromDirectory {
    param([string]$SourceDir, [string]$ZipPath)
    # [IO.Compression.ZipFile] instead of Compress-Archive: same .zip, but minutes
    # faster on the ~4000 files of a Qt bundle.
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    if (Test-Path -LiteralPath $ZipPath) { Remove-Item -LiteralPath $ZipPath -Force }
    [System.IO.Compression.ZipFile]::CreateFromDirectory(
        $SourceDir, $ZipPath, [System.IO.Compression.CompressionLevel]::Optimal, $true)
}

# --------------------------------------------------------------------------- #
# 0. Version and interpreter
# --------------------------------------------------------------------------- #

Write-Step "Offline Converter build"

if ($Version -eq "") {
    $initFile = Join-Path $RepoRoot "src\offconv\__init__.py"
    $match = Select-String -LiteralPath $initFile -Pattern '^__version__\s*=\s*"([^"]+)"'
    if ($null -eq $match) {
        Write-Host "FAILED: __version__ not found in $initFile" -ForegroundColor Red
        exit 1
    }
    $Version = $match.Matches[0].Groups[1].Value
}
Write-Host "   version      : $Version"

if ($Python -eq "") { $Python = Join-Path $RepoRoot ".venv\Scripts\python.exe" }
if (-not (Test-Path -LiteralPath $Python)) {
    $cmd = Get-Command $Python -ErrorAction SilentlyContinue
    if ($null -eq $cmd) {
        Write-Host "FAILED: interpreter not found: $Python" -ForegroundColor Red
        exit 1
    }
    $Python = $cmd.Source
}
Write-Host "   interpreter  : $Python"
Write-Host "   ffmpeg       : $(if ($NoFfmpeg) { 'not bundled' } else { 'bundled' })"
Write-Host "   pdf2docx     : $(if ($WithPdf2docx) { 'bundled' } else { 'excluded' })"

# --------------------------------------------------------------------------- #
# 1. Throw-away build venv
# --------------------------------------------------------------------------- #

if ($NoVenv) {
    Write-Step "1/7 Build environment (-NoVenv: using $Python as-is)"
    $BuildPython = $Python
} else {
    Write-Step "1/7 Build environment ($BuildVenv)"
    $BuildPython = Join-Path $BuildVenv "Scripts\python.exe"
    if (Test-Path -LiteralPath $BuildVenv) {
        Write-Host ">> Removing the previous .venv-build" -ForegroundColor DarkCyan
        Remove-Item -LiteralPath $BuildVenv -Recurse -Force
    }
    Invoke-Step "Creating .venv-build" $Python @("-m", "venv", $BuildVenv)
    Invoke-Step "Upgrading pip" $BuildPython @("-m", "pip", "install", "-U", "pip")

    $extras = "build"
    if (-not $SkipTests) { $extras = "dev,build" }
    if ($WithPdf2docx) { $extras = "$extras,pdf2docx" }
    Push-Location $RepoRoot
    try {
        Invoke-Step "pip install -e .[$extras]" $BuildPython @("-m", "pip", "install", "-e", ".[$extras]")
    } finally {
        Pop-Location
    }
}

if (-not (Test-Path -LiteralPath $BuildPython)) {
    Write-Host "FAILED: build interpreter not found: $BuildPython" -ForegroundColor Red
    exit 1
}
Invoke-Step "Checking PyInstaller" $BuildPython @("-c", "import PyInstaller, offconv; print('PyInstaller', PyInstaller.__version__, '/ offconv', offconv.__version__)")

# --------------------------------------------------------------------------- #
# 2. Source tests
# --------------------------------------------------------------------------- #

if ($SkipTests) {
    Write-Step "2/7 Source tests (skipped: -SkipTests)"
} else {
    Write-Step "2/7 Source tests"
    $env:QT_QPA_PLATFORM = "offscreen"
    Push-Location $RepoRoot
    try {
        Invoke-Step "pytest -m 'not office and not slow'" $BuildPython @("-m", "pytest", "tests", "-q", "-m", "not office and not slow")
    } finally {
        Pop-Location
        Remove-Item Env:\QT_QPA_PLATFORM -ErrorAction SilentlyContinue
    }
}

# --------------------------------------------------------------------------- #
# 3. Icon and version resources
# --------------------------------------------------------------------------- #

Write-Step "3/7 Icon and version resources"
Invoke-Step "make_icon.py" $BuildPython @((Join-Path $PackagingDir "make_icon.py"))
Invoke-Step "make_version_info.py (GUI)" $BuildPython @(
    (Join-Path $PackagingDir "make_version_info.py"), "--version", $Version,
    "--out", (Join-Path $PackagingDir "version_info.txt"))
$cliVersionScript = @"
import sys
sys.path.insert(0, r'$PackagingDir')
import make_version_info as m
open(r'$PackagingDir\version_info_cli.txt', 'w', encoding='utf-8').write(
    m.render('$Version', internal_name='offconv', original_filename='offconv.exe'))
print('version_info_cli.txt')
"@
Invoke-Step "version_info_cli.txt" $BuildPython @("-c", $cliVersionScript)

# --------------------------------------------------------------------------- #
# 4. PyInstaller
# --------------------------------------------------------------------------- #

Write-Step "4/7 PyInstaller"
$env:OFFCONV_BUILD_VERSION = $Version
if ($WithPdf2docx) { $env:OFFCONV_BUILD_PDF2DOCX = "1" } else { $env:OFFCONV_BUILD_PDF2DOCX = "0" }
if (Test-Path -LiteralPath $AppDir) { Remove-Item -LiteralPath $AppDir -Recurse -Force }

Push-Location $RepoRoot
try {
    Invoke-Step "pyinstaller OfflineConverter.spec" $BuildPython @(
        "-m", "PyInstaller", (Join-Path $PackagingDir "OfflineConverter.spec"),
        "--noconfirm", "--clean", "--distpath", $DistDir, "--workpath", $WorkDir)
} finally {
    Pop-Location
}

$guiExe = Join-Path $AppDir "OfflineConverter.exe"
$cliExe = Join-Path $AppDir "offconv.exe"
foreach ($exe in @($guiExe, $cliExe)) {
    if (-not (Test-Path -LiteralPath $exe)) {
        Write-Host "FAILED: PyInstaller did not produce $exe" -ForegroundColor Red
        exit 1
    }
}

# --------------------------------------------------------------------------- #
# 5. ffmpeg
# --------------------------------------------------------------------------- #

if ($NoFfmpeg) {
    Write-Step "5/7 ffmpeg (skipped: -NoFfmpeg)"
} else {
    Write-Step "5/7 ffmpeg"
    $ffmpegSource = ""
    $onPath = Get-Command ffmpeg.exe -ErrorAction SilentlyContinue
    if ($null -ne $onPath) {
        $ffmpegSource = Split-Path -Parent $onPath.Source
    } else {
        $wingetRoot = Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages"
        if (Test-Path -LiteralPath $wingetRoot) {
            $candidate = Get-ChildItem -LiteralPath $wingetRoot -Recurse -Filter "ffmpeg.exe" -File -ErrorAction SilentlyContinue |
                Select-Object -First 1
            if ($null -ne $candidate) { $ffmpegSource = $candidate.DirectoryName }
        }
    }
    if ($ffmpegSource -eq "") {
        Write-Host "FAILED: ffmpeg.exe not found (PATH or winget). Use -NoFfmpeg to build without it." -ForegroundColor Red
        exit 1
    }
    $ffprobeSource = Join-Path $ffmpegSource "ffprobe.exe"
    if (-not (Test-Path -LiteralPath $ffprobeSource)) {
        Write-Host "FAILED: ffprobe.exe not found next to $ffmpegSource\ffmpeg.exe" -ForegroundColor Red
        exit 1
    }
    $toolsDir = Join-Path $AppDir "tools\ffmpeg"
    New-Item -ItemType Directory -Force -Path $toolsDir | Out-Null
    Copy-Item -LiteralPath (Join-Path $ffmpegSource "ffmpeg.exe") -Destination $toolsDir -Force
    Copy-Item -LiteralPath $ffprobeSource -Destination $toolsDir -Force
    Write-Host "   copied from  : $ffmpegSource"
    Write-Host "   size         : $(Get-FolderSizeMB $toolsDir) MB"
}

# --------------------------------------------------------------------------- #
# 6. Smoke tests on the frozen build
# --------------------------------------------------------------------------- #

if ($SkipSmoke) {
    Write-Step "6/7 Smoke tests (SKIPPED: -SkipSmoke)"
    Write-Host "   WARNING: the frozen executables were not started. Smoke-test them on" -ForegroundColor Yellow
    Write-Host "   another machine (or in CI) before publishing these zips." -ForegroundColor Yellow
} else {
Write-Step "6/7 Smoke tests"

Invoke-Step "offconv.exe doctor" $cliExe @("doctor")
Invoke-Step "offconv.exe self-test --quick" $cliExe @("self-test", "--quick")

# The windowed build gets a scratch %APPDATA% / %LOCALAPPDATA% so the first-run
# dialog (which would block WM_CLOSE) is already marked as done.
$smokeProfile = Join-Path ([System.IO.Path]::GetTempPath()) ("offconv-smoke-" + [System.Guid]::NewGuid().ToString("N"))
$smokeConfig = Join-Path $smokeProfile "Roaming\OfflineConverter"
$smokeSettings = Join-Path $smokeConfig "settings.json"
New-Item -ItemType Directory -Force -Path $smokeConfig | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $smokeProfile "Local") | Out-Null
# WriteAllText with an explicit BOM-less encoder: Set-Content -Encoding utf8 writes
# a UTF-8 BOM in Windows PowerShell 5.1, and the app rejects the file as corrupt -
# which would leave first_run_done at its default and pop the modal first-run
# dialog, so WM_CLOSE would never reach the main window.
[System.IO.File]::WriteAllText($smokeSettings,
    '{"schema_version": 2, "first_run_done": true, "language": "en"}',
    (New-Object System.Text.UTF8Encoding($false)))

if (-not ("Win32Close" -as [type])) {
    Add-Type -Namespace "" -Name "Win32Close" -MemberDefinition @"
[DllImport("user32.dll", SetLastError = true)]
public static extern bool PostMessage(IntPtr hWnd, uint Msg, IntPtr wParam, IntPtr lParam);
"@
}

$savedAppData = $env:APPDATA
$savedLocalAppData = $env:LOCALAPPDATA
$guiOk = $false
$guiDetail = ""
try {
    $env:APPDATA = Join-Path $smokeProfile "Roaming"
    $env:LOCALAPPDATA = Join-Path $smokeProfile "Local"
    Write-Host ">> OfflineConverter.exe (start, close, exit code)" -ForegroundColor DarkCyan
    $proc = Start-Process -FilePath $guiExe -ArgumentList "--no-single-instance" -PassThru
    $deadline = (Get-Date).AddSeconds(30)
    while (-not $proc.HasExited) {
        $proc.Refresh()
        if ($proc.MainWindowHandle -ne [System.IntPtr]::Zero) { break }
        if ((Get-Date) -gt $deadline) { break }
        Start-Sleep -Milliseconds 200
    }
    $proc.Refresh()
    if ($proc.HasExited) {
        $guiDetail = "the window process exited on its own with code $($proc.ExitCode)"
    } elseif ($proc.MainWindowHandle -eq [System.IntPtr]::Zero) {
        $guiDetail = "no main window appeared within 30 s"
        $proc.Kill()
    } else {
        # PostMessage(WM_CLOSE) rather than CloseMainWindow(): the same request,
        # but it also reaches a window that Windows does not consider "main".
        [void][Win32Close]::PostMessage($proc.MainWindowHandle, 0x0010, [IntPtr]::Zero, [IntPtr]::Zero)
        if (-not $proc.WaitForExit(30000)) {
            $guiDetail = "the window did not close within 30 s of WM_CLOSE (a modal dialog?)"
            $proc.Kill()
        } elseif ($proc.ExitCode -ne 0) {
            $guiDetail = "exit code $($proc.ExitCode)"
        } else {
            $guiOk = $true
        }
    }
} finally {
    $env:APPDATA = $savedAppData
    $env:LOCALAPPDATA = $savedLocalAppData
}

if ($guiOk) {
    $settingsWritten = Test-Path -LiteralPath (Join-Path $smokeConfig "settings.json")
    Write-Host "   GUI start/close OK (settings.json present: $settingsWritten)" -ForegroundColor Green
    Remove-Item -LiteralPath $smokeProfile -Recurse -Force -ErrorAction SilentlyContinue
} else {
    Write-Host "FAILED: OfflineConverter.exe smoke test - $guiDetail" -ForegroundColor Red
    Write-Host "        profile kept for inspection: $smokeProfile" -ForegroundColor Red
    $smokeLog = Join-Path $smokeProfile "Local\OfflineConverter\logs\offconv.log"
    if (Test-Path -LiteralPath $smokeLog) {
        Write-Host "        --- last 40 log lines ---" -ForegroundColor Red
        Get-Content -LiteralPath $smokeLog -Tail 40 | ForEach-Object { Write-Host "        $_" }
    }
    exit 1
}

# The pytest-level frozen smoke test, when the build environment has pytest.
$frozenTest = Join-Path $RepoRoot "tests\packaging\test_frozen_smoke.py"
if ((-not $SkipTests) -and (Test-Path -LiteralPath $frozenTest)) {
    $env:OFFCONV_FROZEN_DIST = $AppDir
    Push-Location $RepoRoot
    try {
        Invoke-Step "pytest tests/packaging" $BuildPython @("-m", "pytest", $frozenTest, "-q", "-p", "no:cacheprovider")
    } finally {
        Pop-Location
        Remove-Item Env:\OFFCONV_FROZEN_DIST -ErrorAction SilentlyContinue
    }
}

}   # end of: if (-not $SkipSmoke)

# --------------------------------------------------------------------------- #
# 7. Zips
# --------------------------------------------------------------------------- #

$folderMB = Get-FolderSizeMB $AppDir

if ($SkipZip) {
    Write-Step "7/7 Zips (skipped: -SkipZip)"
} else {
    Write-Step "7/7 Zips"
    $suffix = ""
    if ($NoFfmpeg) { $suffix = "-noffmpeg" }
    $zipPath = Join-Path $DistDir "OfflineConverter-$Version-win64$suffix.zip"
    $portableZipPath = Join-Path $DistDir "OfflineConverter-$Version-win64$suffix-portable.zip"

    Write-Host ">> $([System.IO.Path]::GetFileName($zipPath))" -ForegroundColor DarkCyan
    New-ZipFromDirectory $AppDir $zipPath

    $portableMarker = Join-Path $AppDir "portable.txt"
    Set-Content -LiteralPath $portableMarker -Encoding utf8 -Value @"
Offline Converter - portable mode.

While this file sits next to OfflineConverter.exe, settings, presets, history,
logs, the cache and every temporary file live in the data\ folder next to the
executable instead of %APPDATA% / %LOCALAPPDATA%.  Delete the file to switch
back to the per-user locations.
"@
    try {
        Write-Host ">> $([System.IO.Path]::GetFileName($portableZipPath))" -ForegroundColor DarkCyan
        New-ZipFromDirectory $AppDir $portableZipPath
    } finally {
        Remove-Item -LiteralPath $portableMarker -Force -ErrorAction SilentlyContinue
    }
}

# --------------------------------------------------------------------------- #
# Summary
# --------------------------------------------------------------------------- #

$elapsed = (Get-Date) - $StartedAt
Write-Step "Done in $([math]::Round($elapsed.TotalSeconds, 1)) s"
Write-Host "   folder : $AppDir  ($folderMB MB)"
if (-not $SkipZip) {
    Get-ChildItem -LiteralPath $DistDir -Filter "OfflineConverter-$Version-*.zip" | ForEach-Object {
        Write-Host "   zip    : $($_.Name)  ($([math]::Round($_.Length / 1MB, 1)) MB)"
    }
}
Write-Host ""
exit 0
