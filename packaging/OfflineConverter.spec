# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for Offline Converter (Section 8.3 of docs/DESIGN.md).

One ``Analysis`` over the two entry points, two ``EXE``s that share its
``pure`` / ``binaries`` / ``datas``, and one ``COLLECT`` into
``dist/OfflineConverter/`` (onedir, ``upx=False``):

    dist/OfflineConverter/
        OfflineConverter.exe    windowed GUI, icon + version info + manifest
        offconv.exe             console CLI, same icon
        _internal/              Python, Qt, MuPDF, the offconv resources
        LICENSE                 AGPL-3.0

Build it through ``packaging/build.ps1``; a bare
``pyinstaller packaging/OfflineConverter.spec --noconfirm --clean`` also works
(the icon and the version resources are generated here when they are missing).

Environment switches read by this file (``build.ps1`` sets them):

    OFFCONV_BUILD_PDF2DOCX=1    keep numpy / cv2 (the pdf2docx extra)
    OFFCONV_BUILD_VERSION=x.y.z version stamped into the resources
"""
import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

# --------------------------------------------------------------------------- #
# Layout
# --------------------------------------------------------------------------- #

PACKAGING_DIR = Path(SPECPATH).resolve()            # noqa: F821 - injected by PyInstaller
REPO_ROOT = PACKAGING_DIR.parent
SRC_DIR = REPO_ROOT / "src"

GUI_ENTRY = SRC_DIR / "offconv" / "gui" / "app.py"
CLI_ENTRY = SRC_DIR / "offconv" / "cli" / "main.py"
GUI_SCRIPT_NAME = GUI_ENTRY.stem                    # "app"
CLI_SCRIPT_NAME = CLI_ENTRY.stem                    # "main"

ICON = PACKAGING_DIR / "app.ico"
MANIFEST = PACKAGING_DIR / "app.manifest"
VERSION_GUI = PACKAGING_DIR / "version_info.txt"
VERSION_CLI = PACKAGING_DIR / "version_info_cli.txt"
RUNTIME_HOOK = PACKAGING_DIR / "runtime_hook.py"

WITH_PDF2DOCX = os.environ.get("OFFCONV_BUILD_PDF2DOCX") == "1"
BUILD_VERSION = os.environ.get("OFFCONV_BUILD_VERSION") or None

for entry in (GUI_ENTRY, CLI_ENTRY, MANIFEST, RUNTIME_HOOK):
    if not entry.is_file():
        raise SystemExit(f"packaging input missing: {entry}")

# --------------------------------------------------------------------------- #
# Generated resources (icon + VERSIONINFO); build.ps1 refreshes them first
# --------------------------------------------------------------------------- #

sys.path.insert(0, str(PACKAGING_DIR))
import make_icon            # noqa: E402  - packaging/make_icon.py
import make_version_info    # noqa: E402  - packaging/make_version_info.py

if not ICON.is_file():
    make_icon.write_ico(make_icon.build_frames(make_icon.source_svg()), ICON)
if not VERSION_GUI.is_file():
    make_version_info.write(VERSION_GUI, BUILD_VERSION)
if not VERSION_CLI.is_file():
    VERSION_CLI.write_text(
        make_version_info.render(BUILD_VERSION or make_version_info.package_version(),
                                 internal_name="offconv", original_filename="offconv.exe"),
        encoding="utf-8",
    )

# --------------------------------------------------------------------------- #
# Analysis inputs
# --------------------------------------------------------------------------- #

# ``offconv.converters.*`` is imported through ``pkgutil.iter_modules`` +
# ``importlib.import_module`` (core/registry.py), and the GUI dialogs are
# imported by name; neither is visible to the static analyser.
hiddenimports = [
    "comtypes.client",
    "comtypes.gen",
    "pymupdf",
    "pillow_heif",
    "_pillow_heif",
    "psutil",
    "sqlite3",
    "PySide6.QtSvg",
    "PySide6.QtNetwork",
]
hiddenimports += collect_submodules("offconv.converters")
hiddenimports += collect_submodules("offconv.backends")
hiddenimports += collect_submodules("offconv.gui")

# hooks-contrib 2026.7 ships no hook for pymupdf or pillow_heif.  PyInstaller's
# binary scan usually finds mupdfcpp64.dll and libheif through the .pyd imports,
# but collecting them explicitly is mandatory - a missed DLL only shows up as a
# runtime ImportError in the shipped zip.
binaries = collect_dynamic_libs("pymupdf") + collect_dynamic_libs("pillow_heif")

datas = collect_data_files("offconv", includes=["resources/**/*"])
datas += [(str(REPO_ROOT / "LICENSE"), ".")]

excludes = [
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtSql",
    "PySide6.QtHelp",
    "PySide6.QtDesigner",
    "PySide6.QtTest",
    "PySide6.QtUiTools",
    "PySide6.QtDBus",
    "PySide6.QtConcurrent",
    "PySide6.QtXml",
    "PySide6.QtPrintSupport",
    "tkinter",
    "matplotlib",
    "IPython",
]
if not WITH_PDF2DOCX:
    # pdf2docx is the only dependency that pulls numpy and OpenCV (~110 MB).
    # ``pdf2docx`` itself has to go with them: its pure-Python modules are
    # imported lazily by offconv.converters.pdf_ops, so the analyser bundles them
    # into the PYZ, and the backend probe (importlib.util.find_spec) would then
    # report "pdf2docx: available" for a package that cannot import without numpy.
    excludes += ["pdf2docx", "numpy", "cv2"]

a = Analysis(
    [str(GUI_ENTRY), str(CLI_ENTRY)],
    pathex=[str(SRC_DIR)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(RUNTIME_HOOK)],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

# --------------------------------------------------------------------------- #
# Post-Analysis pruning
# --------------------------------------------------------------------------- #

#: Dropped outright: the software OpenGL fallback (~20 MB) and the shader
#: compiler are only used by QtQuick / QtOpenGL, which are excluded above.
DROP_FILES = {"opengl32sw.dll", "d3dcompiler_47.dll"}
#: Qt ships one .qm per language for every tool; the app only offers tr/en.
KEEP_TRANSLATIONS = {"qtbase_tr.qm", "qtbase_en.qm"}


def _prune(entries):
    """Drop the Qt payload the application can never reach (Section 8.3)."""
    kept = []
    for entry in entries:
        dest = str(entry[0]).replace("\\", "/")
        low = dest.lower()
        name = low.rsplit("/", 1)[-1]
        if name in DROP_FILES:
            continue
        if name.startswith("qt6pdf"):                       # QtPdf is unused; MuPDF renders PDFs
            continue
        if low.startswith("pyside6/qml/") or "/pyside6/qml/" in low:
            continue
        if low.endswith(".qm") and name not in KEEP_TRANSLATIONS:
            continue
        kept.append(entry)
    return kept


a.binaries = _prune(a.binaries)
a.datas = _prune(a.datas)


def _scripts_for(script_name):
    """``a.scripts`` with the *other* entry point removed.

    One Analysis over two scripts yields one ``a.scripts`` TOC holding the
    bootstrap, the runtime hooks and both entry points; each EXE must see only
    its own, or the frozen process would run the GUI and the CLI back to back.
    """
    others = {GUI_SCRIPT_NAME, CLI_SCRIPT_NAME} - {script_name}
    return [entry for entry in a.scripts if str(entry[0]) not in others]


pyz = PYZ(a.pure)                                   # noqa: F821 - injected by PyInstaller

gui_exe = EXE(                                      # noqa: F821
    pyz,
    _scripts_for(GUI_SCRIPT_NAME),
    [],
    exclude_binaries=True,
    name="OfflineConverter",
    icon=str(ICON),
    version=str(VERSION_GUI),
    manifest=str(MANIFEST),
    console=False,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

cli_exe = EXE(                                      # noqa: F821
    pyz,
    _scripts_for(CLI_SCRIPT_NAME),
    [],
    exclude_binaries=True,
    name="offconv",
    icon=str(ICON),
    version=str(VERSION_CLI),
    manifest=str(MANIFEST),
    console=True,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(                                     # noqa: F821
    gui_exe,
    cli_exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="OfflineConverter",
)
