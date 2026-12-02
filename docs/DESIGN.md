# Offline Converter 2 — Build Specification

Status: final, implementation-ready. Date: 2026-09-06.
Scope of this document: the single authoritative design for the v2 rewrite. Implementation agents follow it verbatim; deviations must be recorded here first.

Conventions used below:

- `MUST` / `NEVER` are hard rules. Everything else is the default that is implemented unless a later section says otherwise.
- "This machine" = Selim's laptop: Windows 11 Home 10.0.26200, 20 CPUs, 1536x864 at 125 % scaling, dark mode on, Microsoft Store Python 3.11.9, Microsoft Office 16 (Word / PowerPoint / Excel COM servers registered as `Word.Application.16`, `PowerPoint.Application.16`, `Excel.Application.16`), ffmpeg/ffprobe 9.0 (Gyan full build, on PATH via winget), `C:\Windows\System32\tar.exe` = bsdtar 3.8.4 / libarchive 3.8.4, no LibreOffice, no Tesseract, no 7-Zip, no Inno Setup.
- Verified = exercised on this machine during design. Every backend/pattern in this document is verified unless marked "unverified".
- Package name `offconv` (import), distribution name `offline-converter`, GUI executable `OfflineConverter.exe`, CLI executable / console script `offconv`. Product name shown to the user: "Offline Converter".
- Repository license: **AGPL-3.0** (PyMuPDF is AGPL-3.0 and is bundled into the distributed exe; the bundle is AGPL-governed regardless of our source license). README states third-party licenses (PySide6 LGPL-3.0, pillow-heif wheel bundles libde265 + x265 (GPL), ffmpeg GPL build when bundled).


Confirmed decisions (Selim, 2026-09-06; see docs/PRODUCT_PLAN.md): PySide6 GUI; Turkish default UI with English; all four format families (documents+PDF, images, audio+video, data+archives+fonts+subtitles) in v2.0; AVI -> MP4 is a headline preset (pinned); distribution = onedir exe folder + Desktop/Start Menu/Send To shortcuts + Explorer context menu (per-user), no installer; three-tier Office backend (COM -> LibreOffice when present -> built-in basic); ffmpeg copied into the local build by default. Repository license AGPL-3.0 is proposed by this spec because PyMuPDF is bundled; Selim may still change it before the first release.

Verified after the panel (2026-09-06, from the repo `.venv` whose base is the Store interpreter):
- `winreg` writes to `HKCU\Software\Classes\...` are NOT virtualized: `reg.exe` in a separate process sees the key. File writes to `%APPDATA%` ARE virtualized (a file written from the venv is invisible to `cmd.exe`).
- Consequence (replaces the blanket refusal in 4.8): from a Store-Python process, registry-based integration (Explorer context menu, App Paths) and the Desktop shortcut (`%USERPROFILE%\Desktop`, not virtualized) are allowed; Start Menu and Send To shortcuts (both under `%APPDATA%`) are refused with the `integration.store_python_notice` message. The frozen exe has no restriction.
- `.venv` now contains PySide6-Essentials 6.11.2 only (PySide6 meta + Addons removed), plus comtypes, psutil, xlrd, striprtf, xmltodict, Pygments, pytest-timeout, ruff, pyinstaller-hooks-contrib. pdf2docx (+ opencv-python-headless, numpy) is still installed in `.venv` as the optional extra; the frozen build excludes it unless `-WithPdf2docx`.
- `resources/fonts/DejaVuSans.ttf` is only needed by the v2.1 `stamp` op; it is NOT added in v2.0 (no offline source on this machine). v2.0 text rendering uses PyMuPDF's built-in fonts, which were verified to render Turkish.

---

## 1. Goals and non-goals

### Goals

1. A serious, comfortable, fully offline Windows desktop converter that stays pinned on the taskbar. Rule: "drop anything, get the right thing in one or two clicks".
2. Broad format coverage: Office documents, PDF operations, text/markup, ebooks, images (incl. HEIC/AVIF/WebP/SVG), audio, video, subtitles, data files, archives, fonts.
3. Daily-use ergonomics: drag & drop and paste, batch queue grouped by type with smart default targets, per-file live progress and plain-language errors, cancel, retry, presets reachable from the window / Send To / Explorer context menu / CLI, remembered settings, sensible output naming, open output folder, history.
4. Graceful degradation: when Office or ffmpeg is absent the app says exactly what is unavailable and how to install it, and uses a lower-fidelity built-in route where one exists (labelled "basic").
5. Runnable from source (`python -m offconv`) and distributable as a PyInstaller onedir folder with shortcuts; a CLI shares the same core.
6. Offline tests with generated fixtures; Office / ffmpeg tests skip automatically when the tool is absent.
7. Turkish is the default UI language, English available, from v2.0. README in English.

### Non-goals

- No network access at runtime, ever (no update checks, no telemetry, no downloads from inside the app).
- No cloud/AI features, no OCR in v2.0 (Windows built-in OCR is a v2.2 extra).
- No installer in v2.0 (Inno Setup is v2.2 and optional); no code signing; no auto-update.
- No RAR/ISO creation; no EPUB -> MOBI; no camera RAW; no PDF/A validation.
- Not a media player or editor: trimming/cropping/rotating are conversion options, not a timeline UI.
- The legacy `legacy/converter.py` is kept for reference only; nothing is reused verbatim except the lessons in Section 4.10.

---

## 2. Stack and dependencies

### 2.1 Decisions

| Layer | Choice | Reason |
|---|---|---|
| Language | Python 3.11+ (`requires-python = ">=3.11"`) | Existing skills and dependencies; every wheel below has cp311 win_amd64 builds. Developed and built from the repo `.venv` (created by the Store 3.11.9; verified: PyInstaller 6.22.2 builds and the frozen exe runs from it). A python.org interpreter is optional (`build.ps1 -Python <path>`). |
| GUI | **PySide6-Essentials 6.11.2** (LGPL-3.0). NOT the full `PySide6` meta-package, NOT `PySide6-Addons`. | Native file drag & drop, model/view table with per-row progress delegates, queued cross-thread signals, `QLocalServer` single instance, `QSystemTrayIcon` toasts, automatic HiDPI, `windows11` style with native dark mode (both `windows11` and `Fusion` are available in this build). Cost: ~80 MB in the frozen folder. The existing `.venv` has the full `PySide6` + `PySide6_Addons` installed from the old `requirements.txt`; it MUST be rebuilt with Essentials only (Section 8.1). |
| PDF / ebooks / SVG / markup rendering / no-Office Office | **PyMuPDF 1.28.2** | Render, text extraction, merge/split/rotate/compress (`rewrite_images` + `subset_fonts` + `ez_save`), AES-256 encryption, images -> PDF, opens EPUB/MOBI/FB2/XPS/CBZ/SVG/TXT and (verified here) DOCX/XLSX/PPTX/MD natively via `convert_to_pdf()`, HTML -> paginated PDF via `pymupdf.Story`. |
| Images | **Pillow 12.3.0** + **pillow-heif 1.7.0** | Pillow 12.3 has AVIF, WebP, JPEG 2000, libtiff built in (verified `features.check` all True). pillow-heif adds HEIC/HEIF read + write. `pillow-avif-plugin` is NOT used (redundant, double-registers AVIF). |
| Audio / video / subtitles | external **ffmpeg + ffprobe** (any >= 6; 9.0 here) via `subprocess` | `-progress pipe:1` gives real per-file progress; `-f lavfi` generates test fixtures. Discovered at runtime (Section 4.11), optionally copied into `tools\ffmpeg\` by the build. |
| Office documents | **comtypes 1.4.16** (dynamic dispatch, numeric constants) | Proven by the legacy app and verified here for Word/PowerPoint/Excel export paths. `CreateObject(progid, dynamic=True)` needs no typelib wrapper generation in the frozen app. pywin32 312 is kept only for shell links (`IShellLink`, `IPropertyStore`), `SHFileOperation` and `winsound` is stdlib. |
| Process control | **psutil 7.2.2** | PID diff around `CreateObject` (kill only Office processes we started), process-tree kill for subprocesses. |
| Text / documents without Office | python-docx 1.2.0, python-pptx 1.0.2, openpyxl 3.1.5, xlrd 2.0.2, mammoth 1.12.1, markdownify 1.2.3, markdown-it-py 4.2.0, Pygments 2.21.0, striprtf 0.0.33, charset-normalizer 3.5.1 | Pure Python. |
| Data | stdlib `csv`/`json`/`sqlite3`/`tomllib`/`configparser`, PyYAML 6.0.3, tomli-w 1.2.0, xmltodict 1.0.4, openpyxl | Pure Python. |
| Archives | stdlib `zipfile`/`tarfile`, py7zr 1.1.3, external bsdtar (`C:\Windows\System32\tar.exe`, ships with Windows 11) | bsdtar reads RAR/RAR5/CBR/ISO/CAB and tar.zst. It MUST be invoked by absolute path: `tar` on PATH here resolves to Git's GNU tar. |
| Fonts | fonttools 4.64.0 + brotli 1.2.0 | ttf/otf/woff/woff2. |
| Subtitles | pysubs2 1.8.1 (latest on PyPI; there is no 1.9) | srt/vtt/ass/ssa/sub/sami/ttml conversion; ffmpeg for extraction from containers. |
| CLI | stdlib `argparse` | Zero extra dependencies; the options schema projects to `add_argument` calls in a loop. |
| Settings / history | JSON + stdlib sqlite3 under `%APPDATA%\OfflineConverter\` | No platformdirs; the app is Windows-only and reads `APPDATA` / `LOCALAPPDATA` directly. |
| Tests | pytest 9.1.1, pytest-qt 4.5.0 (`QT_QPA_PLATFORM=offscreen`), pytest-timeout | Existing `tests/fixtures/make_fixtures.py` generates 51 fixtures offline (Section 9). |
| Packaging | PyInstaller 6.22.2 onedir, two EXEs from one `COLLECT` | Section 8. |

### 2.2 pip requirement lines

`requirements.txt` (runtime, base) — replaces the current file:

```
# GUI (Essentials only; never the full PySide6 / PySide6-Addons)
PySide6-Essentials==6.11.2
# PDF, ebooks, SVG, HTML->PDF, built-in Office rendering (AGPL-3.0)
pymupdf==1.28.2
# Images (AVIF/WebP/JPEG2000/TIFF built in) + HEIC/HEIF
pillow==12.3.0
pillow-heif==1.7.0
# Office COM automation, shell integration, process control
comtypes==1.4.16
pywin32==312
psutil==7.2.2
# Office-free document paths
python-docx==1.2.0
python-pptx==1.0.2
openpyxl==3.1.5
xlrd==2.0.2
mammoth==1.12.1
striprtf==0.0.33
# Markdown / HTML
markdown-it-py==4.2.0
markdownify==1.2.3
Pygments==2.21.0
# Data formats
PyYAML==6.0.3
tomli-w==1.2.0
xmltodict==1.0.4
charset-normalizer==3.5.1
# Archives
py7zr==1.1.3
# Fonts
fonttools==4.64.0
brotli==1.2.0
# Subtitles
pysubs2==1.8.1
```

`requirements-dev.txt`:

```
-r requirements.txt
pytest==9.1.1
pytest-qt==4.5.0
pytest-timeout>=2.3,<3
ruff>=0.12
pyinstaller==6.22.2
pyinstaller-hooks-contrib==2026.7
```

Optional extras (declared in `pyproject.toml`, never in the default frozen build unless the build flag says so):

```
[pdf2docx]  pdf2docx==0.5.13          # PDF -> DOCX without Word; pulls opencv-python-headless + numpy (~110 MB). build.ps1 -WithPdf2docx
[pdfmd]     pymupdf4llm==1.28.2       # high-quality PDF -> Markdown (AGPL)
[jxl]       pillow-jxl-plugin==1.3.8  # JPEG XL in Pillow
```

External, probed at runtime (never pip): ffmpeg + ffprobe (>= 6), Microsoft Office 2016+ (Word / PowerPoint / Excel), bsdtar (`C:\Windows\System32\tar.exe`), LibreOffice (`soffice.exe`, optional tier-2 Office backend, not installed here).

Versions above are exactly what is installed in the repo `.venv` or the Store interpreter today, except comtypes / psutil / xlrd / striprtf / xmltodict / Pygments / pytest-timeout which must be added to the venv, and PySide6 which must be replaced by PySide6-Essentials. pdf2docx is currently installed in `.venv` and moves to the extra.

### 2.3 `pyproject.toml` (authoritative shape)

```toml
[build-system]
requires = ["setuptools>=69", "wheel"]
build-backend = "setuptools.build_meta"

[project]
name = "offline-converter"
version = "2.0.0"
description = "Offline desktop file converter for Windows"
requires-python = ">=3.11"
license = {text = "AGPL-3.0-only"}
dependencies = [ ...exact lines of requirements.txt... ]

[project.optional-dependencies]
pdf2docx = ["pdf2docx==0.5.13"]
pdfmd = ["pymupdf4llm==1.28.2"]
jxl = ["pillow-jxl-plugin==1.3.8"]
dev = ["pytest==9.1.1", "pytest-qt==4.5.0", "pytest-timeout>=2.3,<3", "ruff>=0.12"]
build = ["pyinstaller==6.22.2", "pyinstaller-hooks-contrib==2026.7"]

[project.scripts]
offconv = "offconv.cli.main:main"

[project.gui-scripts]
offconv-gui = "offconv.gui.app:main"

[tool.setuptools.packages.find]
where = ["src"]

[tool.setuptools.package-data]
offconv = ["resources/**/*"]

[tool.pytest.ini_options]
testpaths = ["tests"]
timeout = 120
markers = [
  "office: needs Microsoft Office COM (skipped when absent or OFFCONV_TEST_OFFICE!=1)",
  "ffmpeg: needs ffmpeg/ffprobe (skipped when absent)",
  "bsdtar: needs C:/Windows/System32/tar.exe",
  "gui: pytest-qt offscreen tests",
  "slow: > 10 s",
]

[tool.ruff]
line-length = 110
target-version = "py311"
```

---

## 3. Package layout

```
Offline-Converter/
├─ pyproject.toml
├─ requirements.txt                 # base runtime pins (Section 2.2)
├─ requirements-dev.txt
├─ README.md                        # EN; run-from-source, build, ffmpeg/Office notes, pin-to-taskbar, SmartScreen note
├─ LICENSE                          # AGPL-3.0
├─ CHANGELOG.md
├─ .gitignore                       # add: tests/fixtures/generated/, *.spec.bak, .venv-build/
├─ legacy/converter.py              # untouched (tag v1.0-legacy)
├─ docs/
│  ├─ PRODUCT_PLAN.md               # existing decisions (kept)
│  ├─ DESIGN.md                     # this document
│  └─ FORMATS.md                    # generated by `offconv formats --markdown`
├─ scripts/
│  ├─ dev_setup.ps1                 # rebuild .venv with Essentials only, pip install -e .[dev,build]
│  └─ run_tests.ps1                 # pytest wrappers: quick / full / office
├─ packaging/
│  ├─ OfflineConverter.spec         # PyInstaller spec (Section 8.3)
│  ├─ build.ps1                     # venv -> build -> smoke test -> zip (Section 8.2)
│  ├─ runtime_hook.py               # frozen-only startup env (Section 8.3)
│  ├─ app.manifest                  # longPathAware + PerMonitorV2 DPI awareness
│  ├─ version_info.txt              # generated from __version__ by build.ps1
│  ├─ make_icon.py                  # resources/icons/app.svg -> app.ico (16..256) via PyMuPDF + Pillow
│  └─ app.ico
├─ src/offconv/
│  ├─ __init__.py                   # __version__ = "2.0.0", APP_NAME = "Offline Converter"
│  ├─ __main__.py                   # `python -m offconv [files] [--preset X]` -> GUI
│  ├─ paths.py                      # data/config/log/temp dirs, portable mode, Store-Python detection
│  ├─ i18n.py                       # t(key, **kw); loads resources/i18n/{tr,en}.json; default tr
│  ├─ log.py                        # rotating file log + in-memory ring buffer handler
│  ├─ resources/
│  │  ├─ icons/*.svg                # monochrome, tinted per theme; app.svg
│  │  ├─ i18n/tr.json  en.json
│  │  ├─ presets/builtin.json
│  │  ├─ fonts/DejaVuSans.ttf       # for insert_text/insert_textbox stamping (base-14 fonts lack Turkish glyphs)
│  │  └─ styles/app.qss             # small token-driven stylesheet for custom widgets only
│  ├─ core/                         # UI-agnostic. MUST NOT import PySide6 (enforced by a test)
│  │  ├─ formats.py                 # Category enum, Format table, lookup by id/extension
│  │  ├─ sniff.py                   # magic bytes / zip container / OLE detection, extension mismatch flag
│  │  ├─ options.py                 # OptionSpec, OptionsSchema (validate, defaults, CLI + form projections)
│  │  ├─ backends.py                # Backend, ProbeResult, BackendRegistry (probe, cache, reasons, install hints)
│  │  ├─ converter.py               # Converter ABC, Capability, Arity, Fidelity, ConvertContext, ConvertResult
│  │  ├─ registry.py                # ConverterRegistry: discovery, format graph, resolve(), targets_for(), suggest()
│  │  ├─ routes.py                  # Route, Step, HUBS, effective options schema for a route
│  │  ├─ jobs.py                    # Job, JobState, JobSnapshot, JobEvent, CancelToken
│  │  ├─ lanes.py                   # Lane, PoolLane (ThreadPoolExecutor), StaLane (single COM thread)
│  │  ├─ engine.py                  # ConversionEngine: submit/cancel/pause/retry/remove, scheduler, watchdog, commit
│  │  ├─ naming.py                  # OutputPolicy, template expansion, collision handling, temp sibling paths
│  │  ├─ verify.py                  # post-conversion output verification
│  │  ├─ procs.py                   # cancel-aware subprocess runner, process-tree kill, progress line hook
│  │  ├─ errors.py                  # ConversionError + HRESULT / ffmpeg-stderr -> user message map
│  │  ├─ settings.py                # AppSettings dataclass <-> settings.json, migrations incl. legacy import
│  │  ├─ presets.py                 # Preset model, builtin + user presets, import/export, validation
│  │  ├─ history.py                 # sqlite history + target counts for suggestions
│  │  └─ session.py                 # Session facade: settings + backends + registry + engine + presets + history
│  ├─ backends/                     # thin engine wrappers, no format logic
│  │  ├─ office.py                  # OfficeApp base + WordApp / PowerPointApp / ExcelApp, constants, lifecycle
│  │  ├─ ffmpeg.py                  # locate, probe (version, encoders), ffprobe JSON, command builder, progress parser
│  │  ├─ mupdf.py                   # import guard, page-range parser, Story renderer, DPI helpers, font resolution
│  │  ├─ pillow.py                  # opener registration (heif, optional jxl), EXIF transpose, save-kwargs builders
│  │  ├─ bsdtar.py                  # System32\tar.exe wrapper (list / extract)
│  │  └─ libreoffice.py             # soffice probe (v2.0) + headless convert (v2.1)
│  ├─ converters/                   # each module exports CONVERTERS: list[type[Converter]]
│  │  ├─ office_word.py             # Word family -> pdf/xps/docx/doc/rtf/odt/txt/html; pdf -> docx (Word engine, opt-in)
│  │  ├─ office_powerpoint.py       # PowerPoint family -> pdf (slides/handouts/notes/outline)/xps/pptx/ppt/ppsx/odp/png/jpg/mp4
│  │  ├─ office_excel.py            # Excel family -> pdf/xps/xlsx/xls/csv(utf-8)/ods/html
│  │  ├─ office_mupdf.py            # tier-3: docx/xlsx/pptx -> pdf (basic) via PyMuPDF native open
│  │  ├─ pdf_ops.py                 # same-format PDF ops: merge, split, extract/delete/reorder pages, rotate, compress, protect, unlock, metadata, flatten
│  │  ├─ pdf_render.py              # pdf -> png/jpg/webp/tiff/bmp/svg (per page)
│  │  ├─ pdf_text.py                # pdf -> txt/html/xhtml/json/md; pdf -> docx (basic + pdf2docx extra)
│  │  ├─ pdf_from.py                # images -> pdf, ebooks/xps/cbz -> pdf, html/md/txt -> pdf (Story), svg -> pdf
│  │  ├─ images.py                  # raster conversions, resize/quality/metadata, ICO, animated gif/webp/apng, svg -> raster
│  │  ├─ media_video.py             # transcode, remux, video -> gif/webp/apng, frames/thumbnail, extract audio
│  │  ├─ media_audio.py             # audio transcode + trim/fade/normalize
│  │  ├─ media_subtitles.py         # pysubs2 conversions + ffmpeg extraction
│  │  ├─ text_markup.py             # md <-> html, docx/pptx -> txt/md/html, rtf -> txt, re-encode, code -> html
│  │  ├─ data_tabular.py            # csv/tsv/xlsx/xls/json/jsonl/yaml/xml/md/html/sqlite tabular conversions
│  │  ├─ data_tree.py               # json/yaml/toml/xml/ini structured conversions + reformat op
│  │  ├─ archives.py                # create / extract / repack (zip, 7z, tar.*, rar/iso/cab via bsdtar)
│  │  └─ fonts.py                   # ttf/otf/woff/woff2
│  ├─ cli/
│  │  ├─ __init__.py
│  │  ├─ main.py                    # argparse parser, subcommands, exit codes
│  │  └─ render.py                  # text progress renderer and --json event stream
│  └─ gui/
│     ├─ app.py                     # QApplication bootstrap: HiDPI policy, style, theme, i18n, single instance, argv
│     ├─ main_window.py             # layout, actions, shortcuts, drop/paste, batch lifecycle, notifications
│     ├─ bridge.py                  # EngineBridge(QObject): drains engine events on a QTimer, emits Qt signals
│     ├─ theme.py                   # tokens, palettes, system follow, forced scheme, icon tinting
│     ├─ integration.py             # Start Menu / Desktop / Send To shortcuts, HKCU context menu, App Paths, taskbar progress
│     ├─ single_instance.py         # QLocalServer / QLocalSocket argv forwarding
│     ├─ models/queue_model.py      # QAbstractItemModel: groups (category, target, op) -> jobs
│     ├─ widgets/
│     │  ├─ drop_zone.py            # empty-state drop zone + preset tiles + quick tools
│     │  ├─ queue_view.py           # QTreeView + delegates (status chip, progress bar, output link)
│     │  ├─ group_header.py         # group row widget: icon, label, target combo, route badge
│     │  ├─ target_picker.py        # searchable combo: Suggested / All / Unavailable (with reason)
│     │  ├─ options_form.py         # OptionsSchema -> widgets (Basic / More options)
│     │  ├─ output_panel.py         # output mode, folder, template with live preview, collision policy
│     │  ├─ preset_bar.py           # preset combo + pinned chips + save-as
│     │  ├─ status_bar.py           # global progress, counts, ETA, backend badges, log toggle
│     │  └─ log_panel.py            # ring-buffer viewer
│     └─ dialogs/
│        ├─ settings_dialog.py      # tabs: General, Output, Performance, Tools, Integration, Advanced
│        ├─ backends_dialog.py      # tool status, paths, re-probe, install hints
│        ├─ formats_dialog.py       # F1: targets/backends/fidelity/why-unavailable for a format
│        ├─ history_dialog.py
│        ├─ job_details_dialog.py   # user message, hint, technical detail, log tail, copy / retry
│        ├─ preset_editor_dialog.py
│        ├─ first_run_dialog.py     # language, integration checkboxes, pin-to-taskbar hint
│        └─ about_dialog.py
└─ tests/
   ├─ conftest.py                   # existing (fixture(name) helper); add markers/skip logic and engine fakes
   ├─ fixtures/make_fixtures.py     # existing offline fixture generator (51 files)
   ├─ core/                         # test_formats.py test_sniff.py test_options.py test_registry.py test_routes.py
   │                                # test_engine.py test_lanes.py test_naming.py test_verify.py test_settings.py
   │                                # test_presets.py test_history.py test_errors.py test_no_qt_in_core.py
   ├─ converters/                   # test_images.py test_pdf_ops.py test_pdf_render.py test_pdf_text.py test_pdf_from.py
   │                                # test_text_markup.py test_data.py test_archives.py test_fonts.py test_subtitles.py
   │                                # test_media.py (ffmpeg) test_office.py (office) test_office_mupdf.py
   ├─ cli/test_cli.py
   ├─ gui/                          # test_queue_model.py test_options_form.py test_main_window.py test_single_instance.py
   └─ packaging/test_frozen_smoke.py  # only runs when OFFCONV_FROZEN_DIST is set (used by build.ps1)
```

Import rules (enforced by `tests/core/test_no_qt_in_core.py`, which walks the AST of `offconv.core`, `offconv.backends`, `offconv.converters`, `offconv.cli`): none of them may import `PySide6` or `shiboken6`. `offconv.gui` talks to the core only through `offconv.core.session.Session`.

---

## 4. Core abstractions

All snippets are the contract (names, fields, semantics). Bodies are indicative.

### 4.1 Formats and sniffing (`core/formats.py`, `core/sniff.py`)

```python
class Category(str, Enum):
    DOCUMENT = "document"        # docx doc rtf odt txt md html ...
    PRESENTATION = "presentation"
    SPREADSHEET = "spreadsheet"
    PDF = "pdf"
    EBOOK = "ebook"
    IMAGE = "image"              # raster + svg
    AUDIO = "audio"
    VIDEO = "video"
    SUBTITLE = "subtitle"
    DATA = "data"                # csv json yaml xml toml ini sqlite ...
    ARCHIVE = "archive"
    FONT = "font"

@dataclass(frozen=True)
class Format:
    id: str                          # canonical lowercase id: "pdf", "docx", "jpg", "mp4", "heic", "tar.gz"
    category: Category
    extensions: tuple[str, ...]      # (".jpg", ".jpeg", ".jfif"); first is the output extension
    label: str                       # "JPEG image"
    magic: tuple[bytes, ...] = ()    # leading byte prefixes
    zip_marker: str | None = None    # entry name proving a zip container: "word/document.xml"
    ole: bool = False                # OLE2 container (doc/xls/ppt) - decide by extension
    text: bool = False               # text format: sniff by decoding
    hub: bool = False                # may be a chain intermediate (Section 4.5)

FORMATS: dict[str, Format]            # id -> Format
def by_extension(path: Path) -> Format | None
def output_extension(format_id: str) -> str
```

Format ids are the vocabulary used by capabilities, presets, CLI `--to`, settings, and history. Multi-extension formats (`tar.gz`, `tar.xz`, `tar.bz2`, `tar.zst`) are matched longest-suffix-first.

```python
@dataclass(frozen=True)
class Detection:
    format_id: str | None
    confidence: float           # 1.0 magic/container, 0.6 extension only,
                                # 0.5 decoded as text with no (or a non-textual) extension, 0.0 unknown
    extension_format: str | None
    mismatch: bool              # extension says X, content says Y

def detect(path: Path) -> Detection
```

Rules: magic / container wins over extension; OLE2 files (`D0 CF 11 E0`) resolve by extension among doc/xls/ppt (default doc); zip containers resolve by `zip_marker` (`word/document.xml` docx, `ppt/presentation.xml` pptx, `xl/workbook.xml` xlsx, `mimetype`=`application/epub+zip` epub, ODF mimetypes odt/ods/odp, else `.cbz` by extension, else zip); ISO-BMFF `ftyp` brands: `heic heix mif1 msf1` -> heic, `avif avis` -> avif, `M4A` -> m4a, `qt` -> mov, other -> mp4; EBML -> mkv or webm by DocType; RIFF -> wav/avi/webp by form type; `OggS` -> opus if `OpusHead` in first 1 KB else ogg. Media containers are NOT ffprobed during sniffing (ffprobe runs lazily in the `io` lane for the inspect panel and duration). Text formats (txt, md, html, csv, json, yaml, xml, toml, srt, vtt, ass, svg) are sniffed by a UTF-8/UTF-16/BOM decode of the first 4 KB plus cheap markers (`<svg`, `{`/`[`, `WEBVTT`, `[Script Info]`, `<?xml`). A mismatch is surfaced as a warning chip; routing uses the detected format.

### 4.2 Options schema (`core/options.py`)

Single source of truth for GUI forms, CLI flags, preset validation and docs.

```python
OptionType = Literal["int", "float", "bool", "str", "choice", "multichoice",
                     "path", "dir", "color", "pages", "size", "encoding"]

@dataclass(frozen=True)
class OptionSpec:
    key: str                      # snake_case; shared vocabulary across converters (see list below)
    type: OptionType
    default: Any
    label: str                    # i18n key, e.g. "opt.quality"
    help: str = ""                # i18n key
    group: str = "basic"          # "basic" | "advanced"
    min: float | None = None
    max: float | None = None
    step: float | None = None
    unit: str = ""                # "%", "px", "kbps", "dpi"
    choices: tuple[tuple[Any, str], ...] = ()      # (value, i18n label key)
    visible_if: dict[str, Any] | None = None        # {"mode": "crf"} -> shown only when another option equals
    cli: str | None = None        # explicit long flag; default "--" + key.replace("_", "-")

class OptionsSchema:
    specs: tuple[OptionSpec, ...]
    def validate(self, values: Mapping[str, Any], *, strict: bool = False) -> dict[str, Any]
        # coerce types, apply defaults, check min/max/choices; unknown keys dropped with a warning (raise if strict)
    def defaults(self) -> dict[str, Any]
    def diff_from_defaults(self, values) -> dict[str, Any]   # what presets persist
    def add_to_argparse(self, parser: argparse.ArgumentParser, prefix: str = "") -> None
    def to_form_model(self) -> list[FormGroup]              # consumed by gui.widgets.options_form
    def merge(self, other: "OptionsSchema") -> "OptionsSchema"
```

Shared option keys (use these names whenever the meaning matches so presets and `-o key=value` are uniform): `quality`, `lossless`, `dpi`, `pages` (page-range string `"1-3,7,10-"`), `resize_mode` (`none|fit|percent|exact|long_edge`), `width`, `height`, `percent`, `keep_metadata`, `grayscale`, `background`, `page_size` (`auto|a4|letter|a5`), `orientation` (`auto|portrait|landscape`), `margin_mm`, `codec`, `mode` (`crf|bitrate|size`), `crf`, `bitrate_kbps`, `target_size_mb`, `preset` (encoder speed), `resolution` (`keep|2160|1080|720|480|custom`), `fps`, `trim_start`, `trim_end`, `audio_codec`, `audio_bitrate_kbps`, `sample_rate`, `channels`, `normalize`, `encoding`, `newline`, `delimiter`, `header`, `sheet`, `indent`, `sort_keys`, `password`, `level` (compression 0-9 or preset name), `engine`.

`pages` parsing lives in `backends/mupdf.py: parse_pages(spec, page_count) -> list[int]` (0-based, validated, `10-` = to end).

### 4.3 Backends and probes (`core/backends.py`)

```python
@dataclass(frozen=True)
class ProbeResult:
    available: bool
    version: str = ""
    path: str = ""
    reason: str = ""              # i18n key when unavailable: "backend.missing.ffmpeg"
    extra: Mapping[str, Any] = field(default_factory=dict)   # {"encoders": [...], "hw": [...]}

@dataclass(frozen=True)
class Backend:
    id: str                        # "pymupdf" "pillow" "pillow_heif" "ffmpeg" "office.word" "office.powerpoint"
                                   # "office.excel" "libreoffice" "bsdtar" "py7zr" "pdf2docx" "pymupdf4llm" "pillow_jxl"
    probe: Callable[[AppSettings], ProbeResult]
    install_hint: str              # i18n key: "backend.hint.ffmpeg" -> "winget install Gyan.FFmpeg"
    label: str

class BackendRegistry:
    def status(self, backend_id: str, *, refresh: bool = False) -> ProbeResult   # cached per session
    def available(self, ids: Iterable[str]) -> bool
    def missing(self, ids: Iterable[str]) -> list[str]
    def refresh_all(self) -> dict[str, ProbeResult]
```

Probe rules (all cheap, lazy, cached for the session; `Settings > Tools > Re-detect` clears the cache):

- `pymupdf`, `pillow`, `py7zr`: `importlib.util.find_spec`; `pillow_heif`: import + `register_heif_opener()`; `pdf2docx`, `pymupdf4llm`, `pillow_jxl`: find_spec (extras).
- `ffmpeg`: Section 4.11 discovery; `ffmpeg -version` (5 s timeout) and `ffmpeg -hide_banner -encoders` parsed once into `extra["encoders"]`. Hardware encoders are listed but not offered until a 1-second `lavfi` test encode passes (v2.1, cached in settings with ffmpeg path + version).
- `office.word|powerpoint|excel`: registry `HKCR\<Word|PowerPoint|Excel>.Application\CurVer` exists (winreg) and the exe path resolves via `HKCR\CLSID\{clsid}\LocalServer32`. No COM object is created by the probe. A `Test` button in the Backends dialog performs a real `CreateObject` + `Quit` on the STA lane.
- `bsdtar`: `C:\Windows\System32\tar.exe --version` contains `bsdtar`.
- `libreoffice`: `soffice.exe` in settings path, PATH, `%ProgramFiles%\LibreOffice\program`, `%ProgramFiles(x86)%\LibreOffice\program`.

### 4.4 Converter contract (`core/converter.py`)

```python
class Arity(str, Enum):
    ONE_TO_ONE = "1:1"
    MANY_TO_ONE = "n:1"     # merge / combine / archive create
    ONE_TO_MANY = "1:n"     # pdf -> images, split, extract, per-sheet csv

class Fidelity(IntEnum):
    BASIC = 1               # lossy layout (mammoth/Story, PyMuPDF native Office)
    GOOD = 2
    NATIVE = 3              # Office COM, ffmpeg, Pillow, PyMuPDF for PDF

@dataclass(frozen=True)
class Capability:
    sources: frozenset[str]           # format ids
    target: str                       # format id
    op: str | None = None             # same-format operation: "merge" "split" "rotate" "compress" "protect" "unlock"
                                      # "pages" "flatten" "metadata" "resize" "reencode" "remux" "extract" "reformat"
    requires: tuple[str, ...] = ()    # backend ids
    arity: Arity = Arity.ONE_TO_ONE
    fidelity: Fidelity = Fidelity.NATIVE
    priority: int = 0                 # tie-break among same fidelity (higher wins)
    lane: str = "cpu"                 # "cpu" | "media" | "io" | "office.word" | "office.powerpoint" | "office.excel"
    hub: bool = False                 # this edge may be the first step of a chain
    timeout_s: int | None = 600       # per-step watchdog; Office edges use 300; ffmpeg edges None
    label: str = ""                   # i18n key for the target picker ("PDF - handouts")

class Converter(ABC):
    id: ClassVar[str]                 # "office_powerpoint", "pdf_render", ...
    name: ClassVar[str]               # i18n key
    capabilities: ClassVar[tuple[Capability, ...]]
    options: ClassVar[OptionsSchema]

    @abstractmethod
    def convert(self, ctx: "ConvertContext", inputs: list[Path], target: str,
                op: str | None, opts: dict[str, Any]) -> "ConvertResult": ...

    def preflight(self, inputs: list[Path], target: str, op: str | None, opts: dict) -> list[str]:
        return []                     # i18n warning keys shown before Start (e.g. encrypted PDF -> password needed)

    def estimate(self, inputs: list[Path]) -> float:
        return float(sum(p.stat().st_size for p in inputs))   # progress weighting for the batch bar

    def output_plan(self, ctx_plan: "PlanContext") -> "OutputPlan":
        return ctx_plan.default_plan()   # override for ONE_TO_MANY naming (see 4.7)

@dataclass
class ConvertResult:
    outputs: list[Path]               # produced files (temp locations allowed); engine commits them
    warnings: list[str] = field(default_factory=list)
    info: dict[str, Any] = field(default_factory=dict)   # {"pages": 12, "duration": 3.2, "route_note": "..."}
    companions: list[Path] = field(default_factory=list)  # folders that travel with the single output (HTML `<page>_files`)

class ConvertContext:
    job_id: str
    step_index: int; step_count: int
    cancel: CancelToken
    log: logging.LoggerAdapter        # tagged with job id, lines also captured per job
    tmpdir: Path                      # per-job scratch under the session temp dir; deleted on finish
    settings: AppSettings
    backends: BackendRegistry
    planned_outputs: list[Path]       # final paths decided by naming (for 1:1 exactly one)
    def progress(self, fraction: float | None, message: str = "") -> None   # None = indeterminate
    def check_cancel(self) -> None    # raises Cancelled
    def run(self, args: list[str], *, progress: ProgressParser | None = None,
            timeout: float | None = None, cwd: Path | None = None) -> CompletedProcess   # cancel-aware, kills tree
    def scratch(self, suffix: str) -> Path      # ASCII-safe temp file path in tmpdir
    def temp_output(self, final: Path) -> Path  # sibling temp path next to final (see 4.7)
    def office(self, app_id: str) -> "OfficeApp"   # only valid on the matching STA lane
```

Discovery: `registry.load()` imports every module in `offconv.converters` and collects `CONVERTERS`. Duplicate ids raise. No entry-point plugins in v2.

### 4.5 Registry and route resolution (`core/registry.py`, `core/routes.py`)

```python
HUBS: tuple[str, ...] = ("pdf", "png", "html", "csv", "json", "wav", "cbz")

@dataclass(frozen=True)
class Step:
    converter_id: str; capability: Capability; source: str; target: str

@dataclass(frozen=True)
class Route:
    steps: tuple[Step, ...]
    fidelity: Fidelity                 # min over steps
    missing_backends: tuple[str, ...]  # non-empty => not runnable
    @property
    def available(self) -> bool: return not self.missing_backends
    def options_schema(self, registry) -> OptionsSchema   # last step schema merged with chain_options of step 0
    def describe(self) -> str          # "PowerPoint -> PDF (native) -> PNG (PyMuPDF)" for logs / badges

class ConverterRegistry:
    def load(self) -> None
    def get(self, converter_id: str) -> Converter
    def resolve(self, src: str, dst: str, *, op: str | None = None,
                include_unavailable: bool = False) -> Route | None
    def targets_for(self, src: str) -> list[TargetInfo]         # every (target, op) reachable incl. unavailable
    def common_targets(self, srcs: Iterable[str]) -> list[TargetInfo]   # intersection, used for group target combos
    def suggest(self, src: str, history: History | None) -> list[TargetInfo]   # ordered, 3-4 entries
    def matrix(self) -> list[MatrixRow]                          # for docs/FORMATS.md and the Formats dialog
```

`resolve` algorithm (deterministic, no weights):

1. If `op` is given: only direct edges with `cap.op == op` qualify; never chain ops.
2. Direct edges `src -> dst` (op None): pick the best available by key `(fidelity, priority)` descending. If found, return it.
3. Otherwise chains with exactly one intermediate: for each hub `h` in `HUBS` order, take the best available `src -> h` edge with `hub=True` and arity `ONE_TO_ONE`, and the best available `h -> dst` edge (any arity). Candidate score `(min fidelity, priority sum)`; ties broken by `HUBS` order. Return the best.
4. If nothing is available and `include_unavailable`, repeat steps 2-3 ignoring availability and return the best route with its `missing_backends` so the UI can say why.
5. Same-category self-conversions with no op (jpg -> jpg) resolve to the `reencode` op converter.

The chosen route is logged for every job (`route=...`) and shown as a badge on the group header, which answers "why this route" from the log panel. Examples the tests assert: `docx->png` = office_word(docx->pdf, hub) + pdf_render; `md->pdf` = text_markup(md->html, hub) + pdf_from(html->pdf); `cbr->pdf` = archives(cbr->cbz via bsdtar, hub) + pdf_from(cbz->pdf); `heic->pdf` direct (pdf_from); `mkv->mp3` direct (media_video extract); `docx->pdf` without Office = office_mupdf (BASIC) and the row shows the "basic" badge.

`TargetInfo(target, op, route, available, fidelity, missing_backends, label)`.

`suggest(src)` = category default (table below) first, then the top targets the user actually chose for this source format (history `target_counts`), then the rest of the category's common targets; de-duplicated, max 4.

| Source | Default target |
|---|---|
| DOCUMENT (docx doc rtf odt txt md html) | pdf |
| PRESENTATION | pdf (layout slides) |
| SPREADSHEET | pdf |
| PDF | pdf op `compress`; suggestions: png, docx, txt, `merge` when 2+ PDFs are in the group |
| EBOOK | pdf |
| IMAGE heic/heif/avif/tiff/bmp/tga/jp2/pcx/ppm/psd/dds/png | jpg |
| IMAGE jpg/svg/ico/gif/webp | png |
| AUDIO mp3 | m4a; every other audio | mp3 |
| VIDEO mp4 | mp4 op `compress`; every other video | mp4 (H.264 + AAC) |
| SUBTITLE srt | vtt; others | srt |
| DATA csv/tsv | xlsx; xlsx/xls | csv; json | yaml; yaml/xml/toml/ini | json; jsonl | csv; sqlite | csv |
| ARCHIVE | op `extract`; suggestion zip for 7z/rar/tar.* |
| FONT ttf/otf | woff2; woff/woff2 | ttf |

### 4.6 Jobs, lanes, engine (`core/jobs.py`, `core/lanes.py`, `core/engine.py`)

```python
class JobState(str, Enum):
    QUEUED = "queued"; WAITING = "waiting"; PREPARING = "preparing"; RUNNING = "running"
    VERIFYING = "verifying"; DONE = "done"; FAILED = "failed"; CANCELLED = "cancelled"; SKIPPED = "skipped"

@dataclass
class Job:                         # engine-owned; GUI/CLI only see JobSnapshot copies
    id: str                        # 8-char base32
    inputs: list[Path]
    source_format: str
    category: Category
    target: str; op: str | None
    route: Route
    options: dict[str, dict[str, Any]]      # per converter id: {"office_powerpoint": {...}, "pdf_render": {...}}
    output_policy: OutputPolicy
    preset_id: str | None
    planned_outputs: list[Path]
    state: JobState = JobState.QUEUED
    progress: float | None = 0.0
    step_index: int = 0
    message: str = ""
    outputs: list[Path] = field(default_factory=list)
    error: ConversionError | None = None
    attempts: int = 0
    warnings: list[str] = field(default_factory=list)
    size_in: int = 0; size_out: int = 0
    queued_at: float = 0; started_at: float | None = None; finished_at: float | None = None
    log_lines: deque[str] = field(default_factory=lambda: deque(maxlen=400))
    def snapshot(self) -> JobSnapshot          # frozen copy incl. route.describe()

class JobEvent(NamedTuple):
    kind: Literal["added", "state", "progress", "log", "removed", "batch_started", "batch_done"]
    job_id: str | None
    snapshot: JobSnapshot | None
    payload: dict                               # batch_done: {"done": n, "failed": n, "cancelled": n, "outputs": [...]}

class CancelToken:
    def trip(self, reason: str = "cancel") -> None
    def is_set(self) -> bool
    reason: str | None
    def on_trip(self, cb: Callable[[], None]) -> None    # engine registers subprocess/COM kill hooks
```

Lanes:

| Lane | Implementation | Width (default, Settings > Performance) | Users |
|---|---|---|---|
| `cpu` | `ThreadPoolExecutor` | `min(8, max(2, os.cpu_count() // 2))` -> 8 here | images, pdf, text, data, fonts, subtitles |
| `media` | `ThreadPoolExecutor` | 2 (each runs a multi-threaded ffmpeg) | media_* converters |
| `io` | `ThreadPoolExecutor` | 2 | archives, sniff/probe tasks, history writes |
| `office.word`, `office.powerpoint`, `office.excel` | `StaLane`: one dedicated thread each, `comtypes.CoInitializeEx(COINIT_APARTMENTTHREADED)` at thread start, FIFO | 1 each; the three run concurrently with each other | office_* converters |

```python
class ConversionEngine:
    def __init__(self, registry, backends, settings, sink: Callable[[JobEvent], None]): ...
    def submit(self, inputs: list[Path], target: str, *, op: str | None = None,
               options: dict | None = None, output_policy: OutputPolicy | None = None,
               preset: Preset | None = None, recurse: bool = True, combine: bool = False) -> list[JobSnapshot]
        # expands folders (recurse), sniffs, resolves a route per file, groups all inputs into ONE job when the
        # capability is MANY_TO_ONE (combine), returns SKIPPED snapshots (with reason) for unroutable inputs
    def start(self) -> None                    # begins dispatching queued jobs (GUI queues first, starts on Convert)
    def cancel(self, job_id: str | None = None, *, force: bool = False) -> None
        # None = all queued+running; force=True also kills Office processes we own (Section 4.10)
    def pause(self) / resume(self)
    def retry(self, job_id: str) -> None       # re-queues a FAILED/CANCELLED job with the same options
    def remove(self, job_id: str) / clear_finished(self)
    def set_target(self, job_ids: list[str], target: str, op: str | None) -> None   # re-resolves route (queued jobs only)
    def set_options(self, job_ids: list[str], options: dict) -> None
    def shutdown(self, wait: bool = True) -> None   # cancel, quit owned Office instances, delete session temp
```

Scheduler thread: pops jobs in submit order (a per-job `priority` field allows "Retry" to jump the queue), routes step k to `lanes[cap.lane]`; while a lane is at capacity the job shows `WAITING` with message "Waiting for PowerPoint…". A job's steps run sequentially: step k writes to `ctx.tmpdir` unless it is the last step; the last step writes to the sibling temp path and the engine commits (4.7) then verifies (4.7) before `DONE`. Progress = `(k + step_fraction) / n_steps`. The batch bar weights jobs by `estimate()`; ETA = remaining weight / moving-average throughput over the last 10 finished jobs of the same lane.

Watchdog: one `threading.Timer` per running step with `cap.timeout_s` (settings can scale it). On expiry: `job.cancel.trip("timeout")`, running subprocess tree is killed, an owned Office process is killed (4.10), the job fails with `errors.timeout(...)` and a hint.

Retry policy: `ConversionError.retryable and job.attempts < 2` -> the lane resets its backend (Office: quit + fresh instance; ffmpeg: nothing) and re-runs the step once automatically; the row shows "Retrying…". Everything else surfaces immediately with a manual Retry.

Cancellation semantics: queued jobs -> `CANCELLED` immediately; Python converters check `ctx.check_cancel()` between pages/frames/files (<= 1 s latency); subprocesses are killed via the token hook; a COM call in progress cannot be interrupted, so the row shows "Finishing current file…" and the job completes or fails, then the rest are cancelled. `cancel(force=True)` ("Force stop" button, shown only when an Office lane is running) kills owned Office PIDs. No partial output is ever left under a final name (4.7).

### 4.7 Naming, atomic commit, verification (`core/naming.py`, `core/verify.py`)

```python
class OutputMode(str, Enum): SAME_DIR = "same_dir"; FIXED_DIR = "fixed_dir"; SUBDIR = "subdir"
class Collision(str, Enum): RENAME = "rename"; OVERWRITE = "overwrite"; SKIP = "skip"

@dataclass(frozen=True)
class OutputPolicy:
    mode: OutputMode = OutputMode.SAME_DIR
    base_dir: Path | None = None            # FIXED_DIR
    subdir_name: str = "converted"          # SUBDIR
    template: str = "{stem}"                # file name without extension
    multi_template: str = "{stem}_{target}/{stem}_{index:03d}"   # ONE_TO_MANY default (folder/file)
    combine_template: str = "{first_stem}_merged"                # MANY_TO_ONE default
    collision: Collision = Collision.RENAME
    mirror_tree: bool = True                # folder drops keep relative structure under base_dir/subdir
```

Template fields: `{stem} {ext} {src_ext} {target} {parent} {date} {time} {n} {index} {page} {preset} {first_stem} {count}`; `{index:03d}` style formatting allowed. Illegal characters are replaced by `_`; result is trimmed to 200 chars.

Planning happens in `engine.submit()` BEFORE any work: every job gets `planned_outputs` with the collision policy applied against the file system and against other planned outputs in the same batch (RENAME appends ` (1)`, ` (2)` like the legacy app; SKIP marks the job `SKIPPED` with message "Output exists"). The queue shows the final name in the row and F2 edits it (re-validated).

Commit: converters may write anywhere under `ctx.tmpdir` (Office converters MUST — short ASCII paths) or directly to `ctx.temp_output(final)` = `<dest_dir>/<stem>.offconv-tmp-<jobid>.<ext>` (same volume, correct extension). ONE_TO_MANY uses a temp directory `<dest_dir>/<name>.offconv-tmp-<jobid>/`. The engine moves each produced file to its temp sibling if it is not already there (`shutil.move`, cross-volume safe), then `os.replace(temp, final)`. A ONE_TO_ONE result may name `companions` (the `<page>_files` / `<page>.files` folder of a Word / Excel HTML export): each is staged as `<dest_dir>/<final stem><suffix>.offconv-tmp-<jobid>/`, the scratch names inside the page and inside the folder's text files are rewritten to the final names (percent-encoded), and the folder is committed just before the page - so a page renamed for a conflict (`report (1).html`) gets `report (1)_files`. A companion name already taken on disk is overwritten only under the `overwrite` policy; otherwise it gets the next free ` (n)` name and the page points at that. On failure/cancel every `*.offconv-tmp-*` of that job is deleted; a startup sweep deletes stale ones older than 1 day in the last 50 output folders recorded in history.

Verification (`verify.verify_output(path, format_id, expect: dict) -> list[str]`), run in state `VERIFYING` before commit: exists; size > 0; `sniff.detect` matches the target format when the format has magic; PDF: `page_count >= 1` (and `== expect["pages"]` when known); images: `Image.open().verify()`; audio/video: `ffprobe` duration > 0 when ffprobe is available (skipped otherwise); zip/7z/tar: open and list; text/data: decode/parse back (json/yaml/toml/xml/csv first row). Problems -> `FAILED` with `errors.verify_failed(...)`.

### 4.8 Paths, settings, presets, history (`paths.py`, `core/settings.py`, `core/presets.py`, `core/history.py`)

Directories (`paths.py`):

| Purpose | Path |
|---|---|
| config (settings.json, presets/*.json, history.db, integration.json) | `%APPDATA%\OfflineConverter\` |
| logs, cache (probe cache, comtypes gen) | `%LOCALAPPDATA%\OfflineConverter\{logs,cache}\` |
| temp (session scratch) | `%LOCALAPPDATA%\OfflineConverter	mp\`, but `%TEMP%\OfflineConverter	mp\` whenever `paths.writes_are_redirected()` - see below |
| portable mode | if `portable.txt` exists next to the executable (frozen) or next to `pyproject.toml` when `OFFCONV_PORTABLE=1`: everything under `<exe dir>\data\{config,logs,cache,tmp}` |
| session temp | `<tmp>\session-<pid>-<rand>\`; deleted on shutdown; stale sessions swept at startup |

Store-Python redirection (verified on this machine, also through the repo `.venv`): file writes to `%APPDATA%` / `%LOCALAPPDATA%` from the Store interpreter are virtualized into `%LOCALAPPDATA%\Packages\PythonSoftwareFoundation.Python.3.11_...\LocalCache\{Roaming,Local}`; registry writes under HKCU are NOT virtualized (verified with `reg.exe`). Consequences and handling:

- `paths.is_store_python()` = `WindowsApps` in `sys.executable` or in the venv's `pyvenv.cfg` `home`.
- **The session temp folder MUST NOT be redirected.** Verified on this machine: a file written by the Store interpreter to `%LOCALAPPDATA%\OfflineConverter\...` or `%APPDATA%\OfflineConverter\...` is invisible to every other process (it lands in `...\Packages\PythonSoftwareFoundation.Python.3.11_...\LocalCache\{Local,Roaming}\`), while `%TEMP%` and `%USERPROFILE%\Desktop` are not redirected. ffmpeg and bsdtar are our own children and inherit the virtualised view, but the Office COM servers are started by the COM service outside our process tree: handing them a scratch path under the app's AppData folder makes every export fail with *"Sorry, we couldn't find ..."*. `paths.temp_dir()` therefore returns `%TEMP%\OfflineConverter	mp` when `writes_are_redirected()` (Store interpreter and not frozen); an explicit override root and portable mode still win, and logs/cache stay put because only this process reads them.
- Source runs under Store Python keep working (their settings simply live in the LocalCache copy and are separate from the frozen exe's).
- `Settings > Integration` and `offconv shell install` from a Store-Python process: registry-based items (context menu, App Paths) and the Desktop shortcut work normally (verified: HKCU and `%USERPROFILE%\Desktop` are not virtualized); Start Menu and Send To shortcuts (under `%APPDATA%`) are refused with: "Run the packaged OfflineConverter.exe (or a python.org interpreter) to install these shortcuts" (i18n key `integration.store_python_notice`). `offconv doctor` prints the same notice.

```python
@dataclass
class AppSettings:
    schema_version: int = 2
    language: str = "tr"                      # "tr" | "en"; first run: "tr" if Windows UI language starts with "tr" else "en"
    theme: str = "system"                     # system | light | dark
    output: OutputPolicy = OutputPolicy()
    open_folder_when_done: bool = False
    sound_when_done: bool = True
    toast_when_done: bool = True
    taskbar_progress: bool = True
    confirm_close_while_running: bool = True
    recurse_folders: bool = True
    clear_done_on_start: bool = False
    remembered_targets: dict[str, str] = {}   # source format id -> "target[:op]"
    pinned_presets: list[str] = [...]         # preset ids shown as chips
    cpu_workers: int = 0                      # 0 = auto
    media_workers: int = 2
    office_timeout_s: int = 300
    office_idle_quit_s: int = 60
    minimize_office_windows: bool = True      # ShowWindow(SW_MINIMIZE) on PowerPoint windows we own
    ffmpeg_path: str = ""                     # override
    soffice_path: str = ""
    hw_encoding: str = "auto"                 # auto | off  (v2.1)
    log_level: str = "INFO"
    keep_temp: bool = False
    window_geometry: str = ""                 # base64 of QMainWindow.saveGeometry()
    window_state: str = ""
    splitter_sizes: list[int] = []
    first_run_done: bool = False
    probe_cache: dict[str, Any] = {}          # hw encoder test results keyed by ffmpeg path+version
```

`settings.load()` reads `settings.json` (atomic write via temp + `os.replace`), applies migrations by `schema_version`, and on first run imports the legacy `~/.converter_settings.json` if present: `theme` (`flatly|cosmo|litera|minty|...` -> `light`; `darkly|superhero|cyborg|solar|vapor` -> `dark`), `last_output_dir` -> `output.base_dir` (mode stays `same_dir`), `max_workers` -> `cpu_workers`. A corrupt settings file is renamed `settings.json.bad-<ts>` and defaults are used.

Presets (`presets.py`):

```json
{
  "id": "lecture-pdf",
  "name": {"tr": "Ders slaytları → PDF", "en": "Lecture slides → PDF"},
  "icon": "presentation",
  "categories": ["presentation"],
  "target": "pdf", "op": null,
  "options": {"office_powerpoint": {"layout": "slides", "intent": "print", "hidden_slides": false}},
  "output": null,
  "combine": false,
  "builtin": true, "pinned": true, "hotkey": 1
}
```

Built-ins ship in `resources/presets/builtin.json`; user presets in `%APPDATA%\OfflineConverter\presets\<id>.json`; a user file with a builtin id overrides it. Loading validates `options` against the route's schema (unknown keys dropped with a warning so old presets survive). Import/export = plain JSON files. Applying a preset to a group sets target/op/options (+ output policy if present). Built-in list is in Section 6.7.

History (`history.py`, sqlite `history.db`, WAL):

```sql
CREATE TABLE jobs (
  id TEXT PRIMARY KEY, queued_at REAL, started_at REAL, finished_at REAL, status TEXT,
  inputs TEXT, source_format TEXT, target TEXT, op TEXT, route TEXT, preset TEXT,
  options TEXT, outputs TEXT, size_in INTEGER, size_out INTEGER, duration REAL, error TEXT);
CREATE INDEX jobs_finished ON jobs(finished_at DESC);
CREATE TABLE target_counts (source_format TEXT, target TEXT, op TEXT, count INTEGER,
  PRIMARY KEY (source_format, target, op));
CREATE TABLE output_dirs (path TEXT PRIMARY KEY, last_used REAL);
```

API: `add(snapshot)`, `recent(limit, query)`, `rerun_payload(id)`, `top_targets(source_format, n)`, `prune(keep=5000)`, `clear()`.

### 4.9 Logging and errors (`log.py`, `core/errors.py`)

Logging: `RotatingFileHandler(logs/offconv.log, 2 MB x 5)` + `RingBufferHandler(2000)` for the GUI log panel; per-job `LoggerAdapter(extra={"job": id})`; a per-job capture handler feeds `Job.log_lines`. Windowed exe: `sys.excepthook` and Qt message handler log to the file; an "unexpected error" dialog offers "Open log folder" and "Copy".

```python
@dataclass
class ConversionError(Exception):
    message: str            # user-facing, already translated
    hint: str = ""
    detail: str = ""        # technical: HRESULT, stderr tail, traceback
    retryable: bool = False
    kind: str = "generic"   # generic | backend_missing | timeout | cancelled | input | output | verify
    code: str = "generic"   # stable name of the exact mapped case (see errors.CODES)
    extra: dict[str, Any] = field(default_factory=dict)   # e.g. {"encoder": "libsvtav1"}
```

`kind` is the coarse bucket the ENGINE branches on (retry / cancel handling); `code` names the exact
case and is what converters, GUI chips, history rows and the `--json` stream match on. `errors.CODES`
lists every valid code and a test asserts that the set produced by the error factories, `HRESULT_MAP`
and `STDERR_PATTERNS` equals it exactly, so a new mapped case must be registered there.
`errors.com_hresult(exc)` extracts the HRESULT from a comtypes or pywin32 COM error by shape, so no
module outside `backends/office.py` needs to import comtypes.

Message map (`errors.map_exception(exc, backend) -> ConversionError`), i18n keys in `err.*`:

| Source | Match | User message (EN) | Hint | retryable |
|---|---|---|---|---|
| COM | HRESULT -2147023170 (RPC call failed) | "PowerPoint/Word/Excel stopped responding during export." | "Retrying with a fresh instance." | yes |
| COM | -2147023174 (RPC server unavailable), -2147417848 (disconnected) | "The Office application closed unexpectedly." | same | yes |
| COM | -2147418111 (call rejected / busy) | "Office is busy (a dialog may be open)." | "Close any dialog in Word/PowerPoint/Excel, then retry." | yes (5 x 1 s backoff inside the backend first) |
| COM | -2147188160 (PowerPoint invalid request) | "PowerPoint rejected the request." | detail shown | no |
| COM | -2146827284 (0x800A03EC Excel) | "Excel could not save the file." | "Path too long, file protected, or sheet empty." | no |
| COM | description contains "password" | "The document is password protected." | "Enter the password in the options and retry." | no |
| COM | timeout | "<App> did not respond within N s (a hidden dialog is likely)." | "Open <App> once, close any dialog, then Retry." | no |
| ffmpeg | `Invalid data found when processing input`, `moov atom not found` | "Not a valid media file or unsupported codec." | | no |
| ffmpeg | `Unknown encoder`, `Encoder ... not found` | "This ffmpeg build lacks the encoder <x>." | "Install the full build: winget install Gyan.FFmpeg" | no |
| ffmpeg | `Cannot load nvcuda`, `No capable devices`, `Failed to initialise`, hw encoder stderr | "Hardware encoder unavailable." | falls back to software automatically | yes (with codec swap) |
| ffmpeg | `Permission denied` | "The output file is open in another program or the folder is read-only." | | no |
| any | `PermissionError` on output | same as above | | no |
| any | `FileNotFoundError` on input | "The input file no longer exists." | | no |
| any | `OSError` `ENOSPC` / WinError 112 | "Not enough disk space." | | no |
| backend | missing | "Needs <backend>." | install hint | no |
| PDF | `pymupdf` needs password | "The PDF is encrypted." | "Enter the password in the options." | no |
| verify | mismatch | "The output failed verification (<reason>)." | "Copy diagnostics and retry." | no |

### 4.10 Office COM backend (`backends/office.py`)

Lessons from the legacy app and its log: PowerPoint is a singleton COM server (parallel workers collided -> "RPC call failed"); `Application.Visible = 0` is rejected ("Hiding the application window is not allowed"); creating an application per file cost ~25 s each. Design:

```python
class OfficeApp:
    progid: ClassVar[str]         # "Word.Application" | "PowerPoint.Application" | "Excel.Application"
    exe_name: ClassVar[str]       # "WINWORD.EXE" | "POWERPNT.EXE" | "EXCEL.EXE"
    app: Any                      # comtypes dynamic dispatch object
    owned_pid: int | None         # PID we created; None => attached to a pre-existing instance
    def start(self) -> None
    def configure(self) -> None
    def restore(self) -> None     # undo configure on an attached instance
    def quit(self) -> None        # only when owned; release refs; wait <= 5 s; kill PID if still alive
    def kill(self) -> None        # owned only
    def call(self, fn: Callable[[], T], *, timeout: float) -> T   # runs fn under the watchdog on this STA thread
```

Rules (MUST):

1. Only the lane's STA thread touches COM objects. `comtypes.CoInitializeEx(COINIT_APARTMENTTHREADED)` on thread start, `CoUninitialize` on thread exit.
2. Create with `comtypes.client.CreateObject(progid, dynamic=True)`. NEVER `GetActiveObject`. Before creating, snapshot PIDs of `exe_name`; after, `owned_pid = (after - before)` single element, or `None` if the set did not grow (PowerPoint returned the running user instance; Word/Excel always spawn a new one).
3. `configure()`: Word: `Visible=False`, `DisplayAlerts=0` (wdAlertsNone), `AutomationSecurity=3` (msoAutomationSecurityForceDisable), `Options.SaveNormalPrompt=False`. Excel: `Visible=False`, `DisplayAlerts=False`, `AutomationSecurity=3`, `ScreenUpdating=False`, `AskToUpdateLinks=False`. PowerPoint: NEVER assign `Visible`; `DisplayAlerts=1` (ppAlertsNone), `AutomationSecurity=3`; if owned and `settings.minimize_office_windows`, minimize its main window (`win32gui.EnumWindows` by PID -> `ShowWindow(SW_MINIMIZE)`). On an attached instance, remember previous `DisplayAlerts`/`AutomationSecurity` and `restore()` after the batch.
4. Instance lifetime: created on first use in a batch, reused for every job in the batch, quit `office_idle_quit_s` after the last job (or at shutdown). Attached instances are never quit; only our presentations/documents/workbooks are closed.
5. Inputs: copy to `ctx.scratch(ext)` (ASCII name, short path) when the path is non-ASCII, longer than 200 chars, on a network drive, or carries a `Zone.Identifier` stream; delete `<copy>:Zone.Identifier` after copying (`os.remove` on the stream path, ignore errors) so Protected View never blocks automation. Outputs are written to `ctx.scratch(target_ext)` and committed by the engine.
6. Open documents read-only and without a window: Word `Documents.Open(FileName=p, ConfirmConversions=False, ReadOnly=True, AddToRecentFiles=False, Visible=False)`; PowerPoint `Presentations.Open(FileName=p, ReadOnly=True, Untitled=False, WithWindow=False)`; Excel `Workbooks.Open(Filename=p, UpdateLinks=0, ReadOnly=True)`. Close with `Close(SaveChanges=0)` / `Close()` / `Close(SaveChanges=False)` in `finally`.
7. Every COM call runs inside `call(fn, timeout=cap.timeout_s)`: a `threading.Timer` fires `kill()` when owned (the blocked call then raises RPC unavailable and is mapped to the timeout error); when attached, the timer only trips the token and the job fails with the "close any dialog" hint.
8. `-2147418111` (RPC_E_CALL_REJECTED) inside a call: retry the same call up to 5 times with 1 s backoff before raising.
9. After `Quit()`: `del` every COM reference, `gc.collect()`, wait up to 5 s for the PID to exit, then `psutil.Process(pid).kill()` if still alive (verified: POWERPNT survives `Quit()` while references are held).
10. `Force stop` and shutdown kill only `owned_pid`s. PIDs are also recorded in `cache/office_pids.json` so a crashed session's orphans are killed at next startup if their create time matches.

Constants (numeric, `backends/office.py: WD, PP, XL, MSO` namespaces):

Word: `wdFormatDocument97=0`, `wdFormatRTF=6`, `wdFormatUnicodeText=7`, `wdFormatFilteredHTML=10`, `wdFormatDocumentDefault=16`, `wdFormatPDF=17`, `wdFormatXPS=18`, `wdFormatOpenDocumentText=23`; `wdExportFormatPDF=17`, `wdExportFormatXPS=18`; `wdExportOptimizeForPrint=0`, `wdExportOptimizeForOnScreen=1`; `wdExportAllDocument=0`, `wdExportFromTo=3`; `wdExportDocumentContent=0`, `wdExportDocumentWithMarkup=7`; `wdExportCreateNoBookmarks=0`, `wdExportCreateHeadingBookmarks=1`; `wdAlertsNone=0`; `msoEncodingUTF8=65001`.

Word calls: PDF/XPS: `doc.ExportAsFixedFormat(OutputFileName, ExportFormat, OpenAfterExport=False, OptimizeFor, Range, From, To, Item, IncludeDocProps, KeepIRM=True, CreateBookmarks, DocStructureTags=True, BitmapMissingFonts=True, UseISO19005_1)`. Other formats: `doc.SaveAs2(FileName, FileFormat, ..., Encoding=65001 for wdFormatUnicodeText)` (without `Encoding` Word writes UTF-16). PDF -> DOCX (engine `word`, opt-in): `Documents.Open(pdf, ConfirmConversions=False, ReadOnly=False)` then `SaveAs2(docx, 16)`, timeout 180 s.

PowerPoint: `ppSaveAsPresentation=1` (ppt), `ppSaveAsJPG=17`, `ppSaveAsPNG=18`, `ppSaveAsOpenXMLPresentation=24`, `ppSaveAsOpenXMLShow=28` (ppsx), `ppSaveAsPDF=32`, `ppSaveAsXPS=33`, `ppSaveAsOpenDocumentPresentation=35`, `ppSaveAsWMV=37`, `ppSaveAsMP4=39`; `ppFixedFormatTypeXPS=1`, `ppFixedFormatTypePDF=2`; `ppFixedFormatIntentScreen=1`, `ppFixedFormatIntentPrint=2`; `ppPrintHandoutVerticalFirst=1`, `ppPrintHandoutHorizontalFirst=2`; OutputType `ppPrintOutputSlides=1`, `TwoSlideHandouts=2`, `ThreeSlideHandouts=3`, `SixSlideHandouts=4`, `NotesPages=5`, `Outline=6`, `FourSlideHandouts=8`, `NineSlideHandouts=9`, `OneSlideHandouts=10`; RangeType `ppPrintAll=1`, `ppPrintSlideRange=4`; PrintColorType `ppPrintColor=1`, `ppPrintBlackAndWhite=2`, `ppPrintPureBlackAndWhite=3`; `ppAlertsNone=1`; `ppMediaTaskStatusDone=3`, `Failed=4`; `msoTrue=-1`, `msoFalse=0`.

PowerPoint calls: slides layout with default intent/no range: `pres.SaveAs(path, 32)` (verified; fastest). Any other layout/intent/frame/hidden/range option: `pres.ExportAsFixedFormat(path, 2, Intent, FrameSlides, HandoutOrder, OutputType, PrintHiddenSlides, PrintRange, RangeType, "", IncludeDocProperties, True, True, True, UseISO19005_1)` with all fifteen arguments passed positionally and explicitly, and **always** a real `Ranges` object in the `PrintRange` slot: `pres.PrintOptions.Ranges.ClearAll()`, `rng = pres.PrintOptions.Ranges.Add(first, last)` - the whole deck (`1`, `Slides.Count`) when no range was asked for - `PrintRange=rng`, and `RangeType=4` (`ppPrintSlideRange`) only when a range was requested, `1` (`ppPrintAll`) otherwise (verified here: 7 slides -> 2-page 6-up handout and notes pages, Turkish text intact, WithWindow=False). Color: `pres.PrintOptions.PrintColorType`. Slide images: `pres.Export(folder, "PNG"|"JPG", width, height)` (files `Slide1.PNG` ... renamed to the template) or `pres.Slides(i).Export(path, "PNG", w, h)`. Video (v2.1): `pres.CreateVideo(path, UseTimingsAndNarrations, DefaultSlideDuration, VertResolution(480|720|1080), FramesPerSecond, Quality)` then poll `pres.CreateVideoStatus` every 1 s until 3 (done) or 4 (failed); indeterminate progress with elapsed time.

Excel: `xlTypePDF=0`, `xlTypeXPS=1`; `xlQualityStandard=0`, `xlQualityMinimum=1`; `xlOpenXMLWorkbook=51`, `xlOpenXMLWorkbookMacroEnabled=52`, `xlExcel8=56`, `xlOpenDocumentSpreadsheet=60`, `xlCSVUTF8=62` (NEVER 6 = ANSI), `xlHtml=44`, `xlUnicodeText=42`; `xlPortrait=1`, `xlLandscape=2`.

Excel calls: `wb.ExportAsFixedFormat(Type=0, Filename, Quality, IncludeDocProperties=True, IgnorePrintAreas, OpenAfterPublish=False)` for all sheets, `ws.ExportAsFixedFormat(...)` per selected sheet; before export apply per sheet `ws.PageSetup.Zoom=False; FitToPagesWide=1; FitToPagesTall=False; Orientation=...; PrintGridlines=...` when requested. Other formats: `wb.SaveAs(Filename, FileFormat)`; CSV exports the active sheet, so per-sheet CSV activates each sheet in turn (ONE_TO_MANY).

Measured on this machine (Office 16 / comtypes dynamic dispatch) while building the converters; the code follows these, not the general documentation:

* **`PrintRange` never accepts `None`.** Under dynamic dispatch PowerPoint rejects `PrintRange=None` in `ExportAsFixedFormat` with `DISP_E_TYPEMISMATCH` (`-2147352571`), and an empty string with the same HRESULT. The working call therefore always passes a real `PrintOptions.Ranges` object - the whole deck when the user asked for no range - and lets `RangeType` (`ppPrintAll=1` vs `ppPrintSlideRange=4`) decide whether PowerPoint honours it.
* **`PrintHiddenSlides` does nothing.** Neither `ExportAsFixedFormat` nor `SaveAs` publishes a hidden slide on Office 16, whatever that argument is set to. The only way to include one is to clear `Slides(i).SlideShowTransition.Hidden` in memory before the export and restore it afterwards; the presentation is never saved. The slide-image route filters on the same flag instead.
* **Word will not paginate a window-less document.** `Document.ComputeStatistics(wdStatisticPages)` answers `1` for *every* document opened with `Visible=False` / `WithWindow=False` (measured: `1` for a four-page report). `Document.Content.Information(wdNumberOfPagesInDocument)` answers `4` for the same document, so that is what validates a user-supplied page range; `ComputeStatistics` stays only as a fallback, and a `0` answer means "Word will not say" (the range is then bounded by `MAX_PAGES`).
* **Filtered HTML ignores the `SaveAs2` `Encoding` argument.** Word and Excel both write `charset=Windows-1254` on this (Turkish) machine no matter what the twelfth positional argument of `SaveAs2` says; `Document.WebOptions.Encoding = msoEncodingUTF8` (resp. `Workbook.WebOptions.Encoding`) is what actually changes it, and it must be set before the save. The `Encoding` argument *does* work for `wdFormatUnicodeText`, where it is the only thing that stops Word from writing UTF-16.

### 4.11 ffmpeg backend (`backends/ffmpeg.py`, `core/procs.py`)

Discovery order (first hit wins, cached): `settings.ffmpeg_path` -> `<exe dir>\tools\ffmpeg\ffmpeg.exe` (frozen) or `<repo>\tools\ffmpeg\ffmpeg.exe` (source) -> `shutil.which("ffmpeg")` -> glob `%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg*\**\bin\ffmpeg.exe`. `ffprobe.exe` must sit next to `ffmpeg.exe`.

`probe_media(path) -> MediaInfo` = `ffprobe -v error -print_format json -show_format -show_streams` (duration, streams, codecs, width/height, fps, channels, sample rate, subtitle streams, cover art). Cached per path+mtime.

Command builder: `Cmd().input(path, ss=, to=).video(codec, crf|bitrate, preset, filters=[scale, fps, rotate, crop]).audio(codec, bitrate, ar, ac, filters=[loudnorm, atempo, afade]).map(...).out(path, movflags=faststart)` producing `["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-progress", "pipe:1", "-nostats", ...]`. Scale always uses `scale=-2:H` (even dimensions). Two-pass target size (v2.1): bitrate = `(target_MB*8192 - audio_kbps*duration) / duration` kbps, `-pass 1 -f null NUL` then `-pass 2` with `-passlogfile` in `ctx.tmpdir`.

Progress: `FfmpegProgress(duration_s)` parses `out_time_us=<n>` (fallback `out_time_ms`) -> `min(1.0, n / 1e6 / duration)`; `progress=end` -> 1.0. Without a known duration (images sequence, live filters) progress is indeterminate.

`procs.run(args, *, cancel, progress, timeout, stderr_tail=200)`: `subprocess.Popen(creationflags=CREATE_NO_WINDOW, stdout=PIPE, stderr=PIPE, text=True, encoding="utf-8", errors="replace")`; stdout read line by line on the worker thread; stderr drained by a helper thread into a bounded deque; cancel hook kills the process tree via psutil; non-zero exit -> `errors.map_exception` on the stderr tail.

### 4.12 Session facade (`core/session.py`) and how GUI/CLI share the core

```python
class Session:
    settings: AppSettings; backends: BackendRegistry; registry: ConverterRegistry
    presets: PresetStore; history: History; engine: ConversionEngine
    @classmethod
    def build(cls, sink: Callable[[JobEvent], None], *, settings_path: Path | None = None) -> "Session"
    def close(self) -> None
```

CLI: `Session.build(sink=render.TextSink() or JsonSink())`, calls `engine.submit()` + `start()`, waits for `batch_done`. GUI: `Session.build(sink=bridge.enqueue)`; `EngineBridge` (QObject on the main thread) drains the `queue.Queue` every 50 ms, coalesces `progress` events per job, and emits `jobChanged(JobSnapshot)`, `jobAdded`, `jobRemoved`, `batchDone(dict)`, `logLine(str)`. No widget is touched from worker threads.

---

## 5. Format matrix (v2.0 unless a phase is given)

Legend for "Requires": blank = pure Python wheels, always available; `Office:Word|PowerPoint|Excel` = Microsoft Office COM; `ffmpeg`; `bsdtar`; `extra:x` = optional pip extra. Fidelity: N = native, G = good, B = basic (badge shown). When two routes exist, the resolver picks by (fidelity, priority): Office routes have priority 10, PyMuPDF native Office 0.

### 5.1 Office documents

| Category | Sources | Targets | Backend / converter | Options | Requires |
|---|---|---|---|---|---|
| Word family | docx docm dotx dot doc rtf odt txt html htm wps xml(Word) mht | pdf, xps, docx, doc, rtf, odt, txt (UTF-8), html (filtered), md (chain via html) | `office_word` (N): ExportAsFixedFormat / SaveAs2 | pages (from/to), optimize `print|screen`, heading bookmarks, include doc properties, markup, PDF/A, open password | Office:Word |
| Word family without Office | docx | pdf (B), png/jpg (chain via pdf) | `office_mupdf` (B): `pymupdf.open(docx).convert_to_pdf()` (verified) | page size, font size | |
| Word text paths | docx | txt, md, html, epub (v2.1) | `text_markup`: python-docx (txt), mammoth (html), mammoth + markdownify (md) | keep tables, image handling (embed/skip) | |
| PowerPoint family | pptx pptm ppsx ppsm potx pot ppt pps odp | pdf (layout: slides / handouts 1,2,3,4,6,9 per page / notes / outline), xps, pptx, ppt, ppsx, odp, png / jpg (one per slide, 1:n), mp4 / wmv (v2.1) | `office_powerpoint` (N): SaveAs(…,32) for plain slides, ExportAsFixedFormat otherwise, Export for images, CreateVideo | layout, intent `print|screen`, frame slides, handout order `horizontal|vertical`, hidden slides, slide range, color `color|grayscale|bw`, PDF/A, image width/height, video: resolution 480/720/1080, fps, seconds per slide, use timings | Office:PowerPoint |
| PowerPoint without Office | pptx | txt, md (slide titles, body, notes); pdf (B, outline-style render) | `text_markup` (python-pptx); `office_mupdf` | include notes | |
| Excel family | xlsx xlsm xlsb xls csv tsv ods | pdf (all / selected sheets, fit to width, landscape), xps, xlsx, xls, csv (UTF-8, per sheet 1:n), ods, html | `office_excel` (N): ExportAsFixedFormat / SaveAs | sheets `all|active|names`, fit to 1 page wide, orientation, gridlines, quality `standard|minimum`, ignore print areas | Office:Excel |
| Excel without Office | xlsx xlsm; xls (xlrd) | csv/tsv (per sheet), json, jsonl, yaml, md table, html table, sqlite; pdf (B) | `data_tabular` (openpyxl / xlrd); `office_mupdf` | sheet, header row, date format, encoding, BOM | |
| Any Office / ODF | odt ods odp docx xlsx pptx doc xls ppt rtf | pdf, docx, odt, xlsx, pptx, html (tier 2, v2.1) | `libreoffice`: `soffice --headless --convert-to <filter> --outdir` | filter | LibreOffice (probed, not installed here) |

### 5.2 PDF (PyMuPDF; always available)

| Category | Sources | Targets | Converter | Options | Requires |
|---|---|---|---|---|---|
| Render | pdf | png, jpg, webp, tiff, bmp (1:n, one file per page), svg (per page), multipage tiff (1:1) | `pdf_render`: `page.get_pixmap(dpi, alpha, colorspace)` streamed page by page; `page.get_svg_image()` | dpi 72–600 (default 150), pages, grayscale, alpha (png), quality (jpg/webp), naming `{stem}_{index:03d}` | |
| Text | pdf | txt (plain / layout-sorted), html, xhtml, json (blocks), md (B; `extra:pdfmd` for tables) | `pdf_text`: `get_text("text"|"html"|"xhtml"|"json"|"dict")` | pages, sort by layout, join pages, dehyphenate | (extra:pdfmd optional) |
| PDF -> DOCX | pdf | docx | `pdf_text`: engine `basic` (python-docx from `get_text("dict")`: paragraphs, headings by font size, images) / `pdf2docx` / `word` (Word PDF Reflow, opt-in only, 180 s watchdog). `engine=auto` picks pdf2docx if installed else basic; never Word. | engine, pages | extra:pdf2docx or Office:Word for the non-basic engines |
| Merge | 2+ pdf, plus any image / document routable to pdf in the same group | one pdf (n:1) | `pdf_ops` op `merge`: `insert_pdf` (+ `insert_file` for images); bookmark per source | order = queue order (drag), bookmarks per file, output name | |
| Split / pages | pdf | pdf(s) (1:n) or pdf | `pdf_ops` ops `split` (every page / every N / ranges / by top-level bookmarks), `pages` (extract / delete / reorder / reverse) | mode, N, pages, naming `{stem}_p{first}-{last}` | |
| Rotate | pdf | pdf | `pdf_ops` op `rotate`: `page.set_rotation` | angle 90/180/270, pages, only landscape/portrait | |
| Compress | pdf | pdf | `pdf_ops` op `compress`: `rewrite_images(dpi_threshold, dpi_target, quality, lossy, set_to_gray)` + `subset_fonts()` + `ez_save(garbage=4, deflate=True, clean=True)` (verified 193 KB -> 64 KB) | level `email(96 dpi,q60)|screen(120,q70)|ebook(150,q75)|print(300,q85)|lossless`, grayscale, strip metadata, linearize | |
| Protect / unlock | pdf | pdf | `pdf_ops` ops `protect` (AES-256 user/owner passwords, permissions), `unlock` (`authenticate`) | passwords, permissions print/copy/modify/annotate | |
| Metadata / flatten / stamp | pdf | pdf | `pdf_ops` ops `metadata` (set/strip title/author/subject/keywords), `flatten` (`bake()` annotations + forms; or render pages to images at dpi), `stamp` (v2.1: watermark text/image, page numbers; uses `resources/fonts/DejaVuSans.ttf`) | fields, dpi, text, opacity, position | |
| Images -> PDF | png jpg webp heic avif tiff bmp gif tga jp2 svg | pdf (1:1) or one pdf (n:1, "Images -> one PDF") | `pdf_from`: Pillow-normalize (EXIF transpose, alpha flatten, non-MuPDF formats -> PNG temp) -> `pymupdf.open(img).convert_to_pdf()` -> `insert_pdf`; page-size mode uses `new_page` + `insert_image` | page_size `auto|a4|letter|a5`, orientation, margin_mm, fit `contain|cover`, quality (jpeg recompress), order `name|date|queue` | |
| Ebooks / fixed layouts | epub mobi fb2 xps oxps cbz txt (paginated) | pdf, txt, html, png (pages, chain) | `pdf_from`: `pymupdf.open` (+ `layout(width, height, fontsize)` for reflowable) -> `convert_to_pdf`; `set_toc` copies the TOC (verified: epub -> paginated PDF) | page_size `a5|a4|6in`, font size, margins, pages | |
| Markup -> PDF | html htm md txt | pdf | `pdf_from`: markdown-it-py (md -> html with tables, strikethrough, Pygments code CSS) -> `pymupdf.Story` + `DocumentWriter` (verified: Turkish text renders correctly with the default fonts) | page_size, margin_mm, base font size, css theme `plain|github|print`, title from first heading, monospace for txt | |
| Vector | svg | png, jpg, webp, pdf | `images` (`pymupdf.open(svg).get_pixmap`) / `pdf_from` (`convert_to_pdf`) | width / height / dpi / scale, background, alpha | |

### 5.3 Images (Pillow 12.3 + pillow-heif)

| Category | Sources | Targets | Converter | Options | Requires |
|---|---|---|---|---|---|
| Raster | jpg jpeg jfif png gif bmp dib tif tiff webp avif heic heif ico icns tga pcx ppm pgm pbm pnm psd(read) dds jp2 j2k qoi xbm xpm sgi mpo (+ jxl with extra:jxl) | png, jpg, webp, avif, heic, bmp, tiff, gif, ico (multi-size), jp2, tga, pcx, ppm, qoi, pdf (via 5.2) (+ jxl) | `images`: `Image.open` -> `ImageOps.exif_transpose` -> resize (Lanczos) -> mode fix -> `save(**kwargs)` | quality 1–100, lossless (webp/avif/heic), resize_mode `none|fit|percent|exact|long_edge` + width/height/percent, no upscale, rotate 90/180/270 + flip, keep_metadata (EXIF+ICC) or strip, background (alpha flatten for jpg/bmp), grayscale, dpi, png compress level / optimize, jpeg progressive + chroma subsampling, ico sizes 16–256, tiff compression `lzw|deflate|jpeg` | |
| Same-format ops | any raster | same format | `images` ops `resize`, `reencode` (batch shrink), `strip` (metadata) | as above | |
| Animated | gif, webp (animated), apng | gif, webp, apng (frames kept, `save_all=True`); png frames (1:n); mp4 / webm (via 5.5) | `images` (Pillow) / `media_video` | fps, loop, resize, frame range | (ffmpeg for video targets) |
| Multi-page TIFF | tiff | png/jpg per page (1:n), pdf | `images` / `pdf_from` | | |
| Vector | svg | png, jpg, webp, pdf | see 5.2 | | |
| Slides -> images | pptx ppt | png / jpg per slide | `office_powerpoint` | width, height | Office:PowerPoint |

### 5.4 Audio (ffmpeg)

| Category | Sources | Targets | Converter | Options | Requires |
|---|---|---|---|---|---|
| Transcode | mp3 wav flac aac m4a ogg oga opus wma aiff aif amr wv ape mka ac3 dts caf + audio track of any video | mp3 (libmp3lame), m4a/aac, flac, wav (16/24-bit), ogg (vorbis), opus, wma (wmav2), aiff, alac (.m4a), ac3 | `media_audio`: `-vn -c:a <enc>`; progress from `out_time_us` vs ffprobe duration | mode `bitrate|vbr`, bitrate_kbps 64–320, vbr quality, sample_rate keep/44.1k/48k/96k, channels keep/mono/stereo, trim_start/trim_end, fade in/out, volume dB, normalize (loudnorm), speed (atempo), keep_metadata + cover art (`-map_metadata 0`, `-c:v copy` for mp3 cover) | ffmpeg |

### 5.5 Video (ffmpeg)

| Category | Sources | Targets | Converter | Options | Requires |
|---|---|---|---|---|---|
| Transcode | mp4 m4v mkv mov avi webm wmv asf flv mpg mpeg ts m2ts mts 3gp ogv vob gif + image sequences | mp4 (H.264 libx264 default / H.265 libx265 / AV1 libsvtav1), mkv, webm (VP9 libvpx-vp9 + opus / AV1), mov, avi (mpeg4), wmv (wmv2 + wmav2), mpegts; hardware h264_nvenc / hevc_nvenc / h264_qsv / hevc_qsv / h264_mf / hevc_mf (v2.1, only after the lavfi test encode passes; on this laptop nvenc/qsv/mf pass, amf fails) | `media_video` | codec, mode `crf|bitrate|size`, crf 0–51 (default 23), preset ultrafast…veryslow (default medium), bitrate_kbps, target_size_mb (two-pass, v2.1), resolution keep/2160/1080/720/480/custom (`scale=-2:H`), fps keep/24/30/60, rotate/flip, crop, trim (`-ss/-to`; stream-copy trim when no re-encode), audio_codec `aac|mp3|opus|copy|none`, audio_bitrate_kbps, `+faststart`, burn subtitles from file or stream (libass, v2.1), hw_encoding auto/off | ffmpeg |
| Same-format op | mp4 mkv mov webm | same | op `compress` (H.264 CRF 26, <= 1080p, AAC 128k) | as transcode | ffmpeg |
| Remux | same | mp4, mkv, mov, webm, ts | op `remux` (`-c copy`), auto-suggested with a "fast, no re-encode" badge when the target container accepts the source codecs (h264/hevc/av1/aac/mp3/opus compatibility table in `media_video.py`) | | ffmpeg |
| Extract audio | any video | mp3, m4a, wav, flac, opus, ogg | `media_video` op `extract` (`-vn`; `-c:a copy` when compatible) | as 5.4 | ffmpeg |
| Video -> animation | any video | gif (palettegen/paletteuse), webp (libwebp_anim), apng | `media_video` | fps (default 12), width (default 480), dither `bayer|floyd_steinberg|none`, loop, start/duration, max colors | ffmpeg |
| Frames / thumbnail | any video | png/jpg frames (1:n, every N s or fps), single thumbnail at time t | `media_video` | interval, timestamp, count, size, quality | ffmpeg |
| Slides -> video | pptx | mp4, wmv (v2.1) | `office_powerpoint` CreateVideo | see 5.1 | Office:PowerPoint |

### 5.6 Subtitles

| Category | Sources | Targets | Converter | Options | Requires |
|---|---|---|---|---|---|
| Convert | srt vtt ass ssa sub(microdvd) smi ttml | srt, vtt, ass, ssa, ttml | `media_subtitles` (pysubs2) | encoding in (auto/cp1254/utf-8), shift ms, fps (microdvd), strip styling | |
| Extract | mkv mp4 mov (embedded text streams) | srt, vtt, ass (1:n per stream) | `media_subtitles` (`ffmpeg -map 0:s:N -c:s <fmt>`) | stream index / all, encoding | ffmpeg |

### 5.7 Data files (stdlib + openpyxl + xlrd + PyYAML + xmltodict + tomli-w)

| Category | Sources | Targets | Converter | Options | Requires |
|---|---|---|---|---|---|
| Tabular | csv tsv txt(delimited) xlsx xlsm xls json(array of objects) jsonl/ndjson sqlite(.db/.sqlite/.sqlite3) | csv, tsv, xlsx (sheet per input when combining n:1; bold header, freeze panes, approximate autofit), json (records / columns), jsonl, yaml, xml, md table, html table, sqlite (table per input) | `data_tabular`: `TableData(header, rows)` model; `csv.Sniffer` + charset-normalizer | delimiter auto/explicit, quoting, header, encoding in/out (`utf-8`, `utf-8-sig` BOM for Excel, `cp1254`, `utf-16`), decimal comma -> dot, date parsing, sheet select / all (1:n), flatten nested (`a.b`), indent / minify | (ods / xlsb only via Excel, 5.1) |
| Structured | json jsonl yaml yml toml xml ini | json, jsonl, yaml, toml (map-shaped only), xml, ini (flat maps only), csv (records); same-format op `reformat` (pretty / minify / sort keys) | `data_tree`: dict model; PyYAML `safe_load/safe_dump`, `tomllib`/tomli-w, xmltodict `parse/unparse`, configparser | indent, sort_keys, ensure_ascii off, xml root/item names, attribute prefix, yaml flow style | |
| Text encodings | txt csv md html log any text | same format, re-encoded | `text_markup` op `reencode` | encoding in (auto) / out (`utf-8`, `utf-8-sig`, `cp1254`, `iso-8859-9`, `utf-16`), newline `crlf|lf`, strip BOM | |

### 5.8 Text and markup

| Category | Sources | Targets | Converter | Options | Requires |
|---|---|---|---|---|---|
| Markdown | md markdown | html (standalone, css theme, Pygments code), pdf (chain via html), docx (B, python-docx: headings, paragraphs, lists, code, tables, images), txt, epub (v2.1, in-house EPUB3 writer) | `text_markup` (markdown-it-py `commonmark` + `table` + `strikethrough`), `pdf_from` | css theme `plain|github|print`, toc, title, embed images as data URIs, page options | |
| HTML | html htm | md (markdownify), txt, pdf (Story), docx (Word only) | `text_markup`, `pdf_from`, `office_word` | strip images/links, heading style, page options | (Office:Word for docx) |
| Plain text | txt log | pdf (monospace or proportional), html, md, docx (B) | `pdf_from`, `text_markup` | font, font size, wrap width, encoding in | |
| RTF | rtf | txt (striprtf); pdf/docx/odt/html via Word | `text_markup`, `office_word` | | (Office:Word) |
| Source code | py js ts json xml yaml sql c cpp java cs go rs sh ps1 md html css … (any Pygments lexer) | html, pdf (chain) | `text_markup` (Pygments HtmlFormatter) | line numbers, style, wrap | |

### 5.9 Archives

| Category | Sources | Targets | Converter | Options | Requires |
|---|---|---|---|---|---|
| Create | files / folders (n:1) | zip (store/deflate/bzip2/lzma), 7z (LZMA2, AES-256 password, solid), tar, tar.gz, tar.bz2, tar.xz | `archives` (zipfile / tarfile / py7zr) | level, password (7z only; zip password not supported by stdlib -> option hidden), relative root, include/exclude globs, preserve mtimes, one archive per input vs all-in-one | |
| Extract | zip 7z tar tar.gz tgz tar.bz2 tar.xz tar.zst gz/bz2/xz (single file) cbz jar apk rar cbr iso cab | folder (1:n) | `archives` op `extract`; zip-slip guard; name-encoding repair (cp437 -> utf-8 / cp857 / cp1254); rar/cbr/iso/cab/tar.zst via `bsdtar -xf` (absolute `C:\Windows\System32\tar.exe`) | into `{stem}/` or here, flatten single root, overwrite policy, password | bsdtar for rar/cbr/iso/cab/zst |
| Repack | any readable archive | zip / 7z / tar.* ; cbr -> cbz (hub for cbr -> pdf) | `archives`: extract to `ctx.tmpdir` + create | as create | bsdtar for rar/cbr/iso/cab |

### 5.10 Fonts

| Category | Sources | Targets | Converter | Options | Requires |
|---|---|---|---|---|---|
| Fonts | ttf otf woff woff2 | ttf, otf, woff, woff2 | `fonts` (fonttools + brotli) | subset by text / unicode ranges, drop hinting | |

### 5.11 Explicitly out (with reason)

OCR (Tesseract not installed; Windows OCR via winrt is v2.2), RAW camera formats (rawpy, no need), PDF/A validation, EPUB -> MOBI (needs kindlegen/calibre), RAR/ISO creation (proprietary / no writer), EPS/PS/AI (needs Ghostscript), xcf/cdr, DOCX/PPTX -> PDF at native fidelity without Office (only LibreOffice can; probed if installed later).

---

## 6. GUI specification (PySide6)

### 6.1 Window and layout

`QMainWindow`, default 1180x720, minimum 940x600, geometry/state/splitter remembered; fits 1536x864 at 125 % with the taskbar visible.

```
┌ Offline Converter ─────────────────────────────────────────────────────────────────────────────────┐
│ [+ Dosya] [+ Klasör]  Ön ayarlar: [▾]  [★ Ders → PDF] [★ Özet 6/sayfa] [★ AVI → MP4] [★ HEIC → JPG]   ⚙  ◐  ?  │
├────────────────────────────────────────────────┬───────────────────────────────────────────────────┤
│ KUYRUK  (dosya/klasör bırak · Ctrl+V yapıştır) │ HEDEF VE SEÇENEKLER      Grup: Sunumlar (2) → PDF  │
│ ┌ ▣ Sunumlar (2)  →  [PDF ▾]  PowerPoint · native ┐ │ Düzen   (•) Slaytlar  ( ) Özet [6 ▾]/sayfa    │
│ │  lecture1.pptx   4,2 MB  lecture1.pdf   ✔ Bitti ↗ │ │         ( ) Not sayfaları ( ) Anahat        │
│ │  lecture2.ppt    9,8 MB  lecture2.pdf   ▓▓▓▓░ 62 % │ │ Kalite  (•) Baskı ( ) Ekran  [x] Çerçeve   │
│ ├ ▣ Belgeler (1)  →  [PDF ▾]  Word · native ────────┤ │ [ ] Gizli slaytlar   Slaytlar: [tümü     ]  │
│ │  notes.docx      120 KB  notes.pdf      ⏳ Sırada  │ │ ▸ Daha fazla seçenek (PDF/A, özellikler…)   │
│ ├ ▣ Görseller (3) →  [JPG ▾]  Pillow ───────────────┤ ├─────────────────────────────────────────────┤
│ │  IMG_0123.heic   3,1 MB  IMG_0123.jpg   ⏳ Sırada  │ │ ÇIKTI  (•) Kaynakla aynı klasör            │
│ │  scan.png ⚠PNG   0,9 MB  scan.jpg       ✖ Hata ⓘ  │ │        ( ) Klasör [C:\…        ] [📁]        │
│ │  diagram.svg      14 KB  diagram.jpg    ⏳ Sırada  │ │        ( ) Alt klasör [converted]           │
│ └────────────────────────────────────────────────┘ │ Ad [{stem}        ▾]  → notes.pdf            │
│ [Kaldır] [Temizle] [Sırala ▾] [Hepsini PDF yap]     │ Varsa: [Yeniden adlandır (1) ▾]              │
│ 6 dosya · 3 grup · 18,1 MB                          │ [x] Bitince klasörü aç [x] Ses  [Ön ayar kaydet…]│
├────────────────────────────────────────────────┴───────────────────────────────────────────────────┤
│ ▓▓▓▓▓▓▓▓░░░░░░░░ 2/6 bitti · 1 çalışıyor · 1 hata · kalan 00:41  Office ● ffmpeg ●  [▶ Dönüştür Ctrl+Enter] [■ İptal] [Günlük ▴] │
└────────────────────────────────────────────────────────────────────────────────────────────────────┘
```

- Left/right in a `QSplitter` (default 62/38). `Ctrl+Shift+P` collapses the options pane (queue-only view). A bottom `QDockWidget` "Log" (Ctrl+`) shows the ring buffer with level filter and "Open log file".
- Top toolbar: Add files (Ctrl+O), Add folder (Ctrl+Shift+O), preset combo, pinned preset chips (star), Settings (Ctrl+,), theme toggle (system/light/dark cycle), Help (F1 formats dialog). Menus: File (Add files, Add folder, Paste Ctrl+V, Recent output folders, Exit), Edit (Remove Del, Clear finished Ctrl+Shift+Del, Clear all, Select all Ctrl+A, Retry failed Ctrl+R), Convert (Start Ctrl+Enter, Cancel Esc, Force stop, Pause), Tools (PDF tools (v2.1), Backends, Presets, Formats F1, Open output folder Ctrl+Shift+E, Open config folder), View (Options pane, Log, Theme, Language), Help (Shortcuts, About).

### 6.2 Queue (`QueueModel` + `QueueView`)

- `QueueModel(QAbstractItemModel)`, two levels: group rows keyed by `(category, target, op)`; job rows beneath. Groups are derived from jobs: changing a group's target re-targets all its jobs (`engine.set_target`); "Change target for this file" re-targets one job, which moves it to the matching group. Groups sort by category order (Presentations, Documents, Spreadsheets, PDF, Ebooks, Images, Audio, Video, Subtitles, Data, Archives, Fonts).
- Group row (`setFirstColumnSpanned` + `setIndexWidget(GroupHeader)`): category icon, label + count, `→`, target combo (`TargetPicker` restricted to `common_targets` of the group), route badge ("PowerPoint · native", "PyMuPDF · basic" in amber, "needs Microsoft Word" in red with tooltip + click opens Backends). For n:1 targets the group becomes an ordered list (drag rows to reorder; Sort by name/date/natural) with a single editable output name.
- Job columns: Name (type icon, tooltip full path; `⚠PNG` chip when `Detection.mismatch`), Size, Output (planned final name; F2 inline edit; after DONE a link: click opens file, Shift-click shows in Explorer), Status (delegate: chip Queued / Waiting for PowerPoint / Preparing / Running + progress bar with % or indeterminate pulse + stage text such as "PowerPoint exporting… 0:12" / Verifying / Done ↗ / Failed ⓘ / Cancelled / Skipped), Time (elapsed).
- Context menu on job rows: Open output, Show in Explorer (`explorer /select,`), Retry, Remove, Change target for this file…, Copy error, Copy output path, Inspect (v2.1). Multi-select + Delete removes. Finished rows can be dragged out (`QDrag` with `text/uri-list`) into Explorer/Outlook.
- Empty state (`DropZone`, shown when the model is empty): large dashed drop area "Dosya veya klasör bırakın · Ctrl+V ile yapıştırın", preset tiles below (dropping files onto a tile submits with that preset), quick tools row: Merge PDFs, Images -> one PDF, Compress PDF, Compress video, Extract audio, Extract archive, Zip files (each opens a file dialog pre-set to the right target/op).
- Whole window accepts drops at any time (`dragEnterEvent` for `text/uri-list`); a translucent overlay "Bırakın: eklenecek" appears during drag. Folders expand according to `settings.recurse_folders` (a one-line toggle appears in the status bar after a folder drop). Ctrl+V pastes file URLs from Explorer or a clipboard image (saved as `clipboard-YYYYMMDD-HHMMSS.png` in the session temp, treated as a PNG input).
- Sniffing, ffprobe and page counts run in the `io` lane; rows appear instantly with extension-based type and update when detection finishes.

### 6.3 Target picker and options pane

- `TargetPicker` (editable `QComboBox` with a completer): sections "Önerilen" (from `registry.suggest`: default + history), "Tümü" grouped by category, then "Kullanılamaz" greyed with the reason (tooltip and click open the Backends dialog). Same-format ops read as "PDF · sıkıştır", "PDF · birleştir (tek dosya)", "MP4 · yeniden paketle (hızlı)". Choosing a target for a group re-resolves routes; jobs that cannot reach it are marked Skipped with the reason instead of silently dropped.
- "Hepsini PDF yap" sets `pdf` on every group that can reach it.
- `OptionsForm` is generated from `Route.options_schema()` for the *selected* group (click a group header or any of its jobs): `int/float` -> `QSpinBox`/`QDoubleSpinBox` (+ slider when min/max exist), `bool` -> `QCheckBox`, `choice` -> `QComboBox` or radio row when <= 4 choices, `multichoice` -> checkable list, `path/dir` -> line edit + browse, `color` -> color button, `pages` -> validated line edit with red border on invalid, `size` -> two spin boxes, `encoding` -> editable combo. Groups: "Temel" visible, "Daha fazla seçenek" collapsed. `visible_if` hides rows live. Buttons: Reset, Save as preset…. Options are per group; changes apply to all queued jobs in the group (`engine.set_options`).
- Output panel (`OutputPanel`): mode radios, folder browse, subdir name, template combo with history + live preview of the first job's final name, collision policy, open-folder / sound toggles. Bound to `settings.output` (defaults) and the current batch.

### 6.4 Run, progress, completion

- Convert (Ctrl+Enter) -> `engine.start()`; the button turns into Cancel (Esc; confirmation if something is running); Force stop appears while an Office lane is busy; Pause toggles dispatching.
- Status bar: global progress bar, "2/6 bitti · 1 çalışıyor · 1 hata · kalan 00:41", backend badges (Office: Word/PowerPoint/Excel, ffmpeg with version, LibreOffice, bsdtar; grey = missing, click = Backends dialog), Open output folder button, Log toggle. The window title shows "43 % — Offline Converter" while running.
- Taskbar: `ITaskbarList3` progress (comtypes, CLSID `{56FDF344-FD6D-11d0-958A-006097C9A090}`) normal / error state; `QApplication.alert()` on completion.
- Completion: optional sound (`winsound.MessageBeep`), toast via `QSystemTrayIcon.showMessage` when the window is not active ("6 dosya dönüştürüldü, 1 hata — klasörü açmak için tıklayın"; the tray icon is created when a batch starts and removed after the toast unless "keep in tray" is on), non-modal banner inside the window "[Klasörü aç] [Hatalıları yeniden dene] [Hataları göster]", optional auto-open of the output folder, history rows written.
- New drops during a running batch are queued and start automatically.

### 6.5 Errors

Row turns red with the one-line `message`; ⓘ / double-click opens `JobDetailsDialog`: message, hint, route, converter, backend versions, technical detail (HRESULT / last 40 stderr lines / traceback), per-job log tail, buttons Copy diagnostics, Open log folder, Retry, Retry with basic route (when an alternative route exists), Install… (opens Backends with the winget command ready to copy). Before Start, `preflight()` warnings (encrypted PDF, LOSSY route the first time, hw fallback) show in a yellow banner with "Continue anyway".

### 6.6 Dialogs

- Settings (Ctrl+,): General (language TR/EN — applies live, theme, sound, toast, taskbar progress, confirm on close, recurse folders, clear finished on start); Output (defaults of the output panel + template help); Performance (cpu / media workers, Office timeout, idle quit, minimize Office windows, hw encoding auto/off (v2.1), temp dir); Tools (= Backends dialog embedded: paths, versions, Re-detect, Test, install hints, ffmpeg/soffice path override); Integration (checkboxes Start Menu shortcut, Desktop shortcut, Send To entry, per-preset Send To entries, Explorer context menu, App Paths; "Remove all"; Store-Python notice; "How to pin to taskbar"); Advanced (log level, keep temp files, open config/log folders, reset settings, export/import presets, portable mode indicator).
- Backends (Tools > Backends): table backend / status / version / path / hint; Re-detect; Test (real CreateObject + Quit on the STA lane, ffmpeg lavfi 1 s encode).
- Formats (F1): pick a source format or drop a file -> table of targets with route, backends, fidelity, availability reason; "Copy as Markdown".
- History (Ctrl+H): searchable table (date, source, target/preset, size before -> after with % saved, duration, status, output); actions Open, Show in Explorer, Re-run with same settings, Copy path, Clear.
- Preset editor: name TR/EN, icon, categories, target/op, options form for that route, output policy override, pinned, hotkey Ctrl+1..9, export/import JSON.
- First run: language, integration checkboxes (executed only when not Store Python), pin-to-taskbar hint with the Start Menu entry name.
- About: version, licenses (AGPL note), open GitHub releases page in the browser (a link, never fetched).
- PDF tools (v2.1): guided merge (drag order, thumbnails), split with page thumbnails, compress with size preview, rotate, protect/unlock — thin fronts over `pdf_ops`.

### 6.7 Built-in presets (`resources/presets/builtin.json`)

Order = display order; first nine get Ctrl+1..9; `pinned` = chips by default.

1. `lecture-pdf` Ders slaytları → PDF (slides, print, hidden off) — pinned
2. `handout-6` Özet 6 slayt/sayfa → PDF (handouts 6, framed, horizontal) — pinned
3. `notes-pdf` Not sayfaları → PDF
4. `avi-mp4` AVI → MP4 (H.264 CRF 23 + AAC 160k, keep resolution, faststart) — pinned, listed first among video presets
5. `heic-jpg` HEIC/AVIF → JPG (q90, keep EXIF, auto-orient) — pinned
6. `word-pdf` Word → PDF (heading bookmarks)
7. `excel-pdf` Excel → PDF (fit to width, landscape, all sheets)
8. `pdf-email` PDF'i küçült (e-posta) (compress level email)
9. `images-one-pdf` Görseller → tek PDF (A4, fit, order by name)
10. `pdf-png-200` PDF → PNG 200 DPI
11. `web-image` Web görseli (WebP q80, long edge 1920, strip metadata)
12. `whatsapp-video` WhatsApp video (H.264 CRF 28, <= 720p, AAC 96k, faststart)
13. `telegram-video` Telegram video (H.264 CRF 24, <= 1080p, AAC 128k)
14. `web-video` Web video (H.264 CRF 23, 1080p, AAC 128k, faststart)
15. `archive-video` Arşiv (H.265 CRF 18, keep resolution, audio copy)
16. `remux-mp4` MKV → MP4 (yeniden kodlamadan)
17. `gif-from-video` Videodan GIF (480 px, 12 fps)
18. `extract-mp3` Ses çıkar → MP3 192k
19. `voice-memo` Sesli not → MP3 64k mono
20. `csv-xlsx` CSV → XLSX
21. `json-yaml` JSON ↔ YAML
22. `md-pdf` Markdown → PDF (github theme)
23. `zip-it` ZIP'le
24. `extract-here` Buraya çıkar
25. `epub-pdf` EPUB → PDF (A5)
26. `srt-vtt` SRT → VTT
27. (v2.1) `video-size-25` Video → 25 MB (two-pass)

### 6.8 Keyboard

Ctrl+O add files · Ctrl+Shift+O add folder · Ctrl+V paste · Del remove · Ctrl+A select all · F2 rename output · Ctrl+Enter convert · Esc cancel · Ctrl+R retry failed · Ctrl+Shift+E open output folder · Ctrl+H history · Ctrl+, settings · Ctrl+1..9 presets · Ctrl+` log · Ctrl+Shift+P options pane · Ctrl+Shift+C copy error · Ctrl+Shift+Del clear finished · F1 formats · Alt+P everything -> PDF.

### 6.9 Theming, HiDPI, i18n

- Style: `QApplication.setStyle("windows11")` when available (Qt 6.11 here; follows Windows dark mode including the title bar), else `Fusion`. Forced light/dark: `QGuiApplication.styleHints().setColorScheme(Qt.ColorScheme.Light|Dark)` (Qt >= 6.8); system: `Qt.ColorScheme.Unknown` + `colorSchemeChanged` re-applies tokens live. Fusion fallback gets explicit light/dark `QPalette`s and `DwmSetWindowAttribute(hwnd, 20, 1)` for the dark title bar.
- `theme.py` tokens: `bg, surface, surface2, border, text, muted, accent (QPalette.accent()), success, warning, danger`; a small QSS (`resources/styles/app.qss` with `{token}` placeholders) styles only custom widgets (chips, drop zone, group headers, banners) by `objectName`. Monochrome SVG icons are tinted with the text color via `QSvgRenderer` + `QPainter.CompositionMode_SourceIn` and cached per theme.
- HiDPI: `QGuiApplication.setHighDpiScaleFactorRoundingPolicy(PassThrough)` before `QApplication`; SVG icons only; spacing in `em`-derived values (`fontMetrics().height()` multiples), no fixed pixel widths except minimum sizes; tested at 100/125/150 %.
- i18n: every user-visible string goes through `offconv.i18n.t("key", **kw)`; catalogs `resources/i18n/tr.json` and `en.json` (flat keys, `{name}` placeholders, missing key falls back to `en` then to the key itself); language switch re-translates open windows via a `retranslate()` method on each widget; a test asserts both catalogs have identical key sets.

### 6.10 Desktop integration (`gui/integration.py`, all per-user, no admin)

- AppUserModelID `SelimGencc.OfflineConverter` set via `SetCurrentProcessExplicitAppUserModelID` at startup and written into the Start Menu `.lnk` (`IPropertyStore`, `System.AppUserModel.ID`) so taskbar grouping and pinning work.
- Shortcuts (`IShellLink` via pywin32): `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Offline Converter.lnk`, `%USERPROFILE%\Desktop\Offline Converter.lnk`, `%APPDATA%\Microsoft\Windows\SendTo\Offline Converter.lnk` and per pinned preset `Offline Converter - <preset name>.lnk` with arguments `--preset <id> --start`.
- Explorer context menu: `HKCU\Software\Classes\*\shell\OfflineConverter` (`MUIVerb`, `Icon`, `MultiSelectModel=Player`, `SubCommands=""`) with `shell\` subkeys `010open` "Offline Converter ile aç", `020pdf` "PDF'e dönüştür" (`--to pdf --start`), and one per pinned preset; `Directory\shell\OfflineConverter` likewise. On Windows 11 these appear under "Show more options" (documented; a top-level entry would need a packaged app and is out of scope).
- App Paths: `HKCU\Software\Microsoft\Windows\CurrentVersion\App Paths\OfflineConverter.exe` so Win+R `OfflineConverter` works; optional user PATH entry for `offconv`.
- Single instance: `QLocalServer` named `OfflineConverter-<username>`; a second launch sends `{"files": [...], "to": ..., "preset": ..., "start": bool}` as JSON over `QLocalSocket` and exits; the running window raises itself (`SetForegroundWindow` via `AllowSetForegroundWindow` handshake), appends the files, applies the target/preset, and starts if requested.
- All registrations are recorded in `%APPDATA%\OfflineConverter\integration.json`; "Remove all" and `offconv shell uninstall` undo exactly those.
- Pinning to the taskbar is manual (Windows blocks programmatic pinning); the first-run dialog explains it.

---

## 7. CLI specification (`offconv`, argparse)

```
offconv convert <input>... --to <format> [--op <op>] [--preset <id>] [-o key=value]... [--out-dir DIR | --same-dir | --subdir NAME]
                [--template "{stem}"] [--on-exists rename|overwrite|skip] [--recursive/--no-recursive] [--combine]
                [--dry-run] [--json] [--quiet] [--workers N] [--force-basic]
offconv formats [--from <format>] [--to <format>] [--all] [--markdown]
offconv resolve <src> <dst> [--op <op>]
offconv doctor [--json]              # backends, paths, Store-Python notice, settings/log locations, ffmpeg encoders
offconv presets list|show <id>|export <id> <file>|import <file>|delete <id>
offconv history [--limit N] [--query TEXT] [--json] | offconv history clear
offconv pdf merge <pdf>... -o out.pdf | split <pdf> [--every N | --pages RANGES] | rotate <pdf> --angle 90 [--pages]
            | compress <pdf> [--level email|screen|ebook|print] | protect <pdf> --user PW [--owner PW]
            | unlock <pdf> --password PW | to-images <pdf> [--dpi 150] [--format png] | to-text <pdf>
offconv shell install [--start-menu] [--desktop] [--sendto] [--context-menu] [--app-paths] [--all] | uninstall
offconv self-test [--quick] [--out DIR]   # generates fixtures via tests/fixtures logic embedded in offconv.core.selftest and runs one conversion per native library
offconv gui [files...] [--preset ID] [--to FMT] [--start]   # launches the GUI (frozen: OfflineConverter.exe)
offconv watch <dir> --preset <id> [--out-dir DIR]          # v2.1 hot folder
```

- `-o key=value` is validated against the route's schema; converter-scoped keys use `converter_id.key=value` when ambiguous. `--preset` applies first, `-o` overrides.
- Text output (default): one line per job with a `\r`-updated percentage while running, then `✔ name -> output (1.2 s)` or `✖ name: message (hint)`; summary line; no colors when not a TTY.
- `--json`: one JSON object per line mirroring `JobEvent` (`{"event":"progress","job":"ab12cd34","fraction":0.42,"message":"..."}`), final `{"event":"batch_done","done":n,"failed":n,"cancelled":n}`.
- Exit codes: 0 all done, 1 at least one job failed/skipped, 2 usage error, 3 required backend missing (nothing could run), 130 on Ctrl+C (jobs cancelled cleanly, temp files removed).
- `python -m offconv.cli` is equivalent to `offconv`. `python -m offconv` is the GUI.

---

## 8. Packaging and install

### 8.1 Run from source

```
scripts\dev_setup.ps1
  # 1) if .venv exists and has PySide6_Addons: pip uninstall -y PySide6 PySide6_Addons PySide6_Essentials shiboken6
  # 2) py -3.11 -m venv .venv  (Store 3.11.9 is fine; -Python <path> for another interpreter)
  # 3) .venv\Scripts\python -m pip install -U pip
  # 4) .venv\Scripts\pip install -e .[dev,build]
.venv\Scripts\python -m offconv            # GUI
.venv\Scripts\offconv convert ders.pptx --to pdf
```

Store-Python behaviour (Section 4.8) is documented in README: source runs keep their own settings copy; install shortcuts from the frozen exe.

### 8.2 `packaging/build.ps1` (Windows PowerShell 5.1 compatible: no `&&`, no `--quiet`, exit-code checks after every step)

1. Parameters: `-Python <path>` (default: `.venv\Scripts\python.exe`, created from the Store interpreter if missing), `-NoFfmpeg`, `-WithPdf2docx`, `-SkipTests`, `-Version` (defaults to `offconv.__version__`).
2. Create/refresh `.venv-build` from `-Python`; `python -m pip install -U pip`; `pip install -e .[build]` (+ `.[pdf2docx]` with `-WithPdf2docx`). Fail on non-zero exit.
3. `pytest -m "not office and not slow"` unless `-SkipTests`.
4. `python packaging\make_icon.py`; write `version_info.txt` from `-Version`.
5. `pyinstaller packaging\OfflineConverter.spec --noconfirm --clean`.
6. Unless `-NoFfmpeg`: copy `ffmpeg.exe` and `ffprobe.exe` from the discovered ffmpeg (PATH / winget dir) into `dist\OfflineConverter\tools\ffmpeg\` (this is the default for Selim's own build per the product plan; each full-build binary is 222 MB, so the GitHub release zip is produced with `-NoFfmpeg` and the README says `winget install Gyan.FFmpeg`).
7. Smoke test: `dist\OfflineConverter\offconv.exe doctor`, `offconv.exe self-test --quick` (exercises PyMuPDF, Pillow, pillow-heif AVIF/HEIC, py7zr, fonttools, pysubs2, data, markup->pdf; ffmpeg and Office checks when detected), `OfflineConverter.exe --selftest` (opens the window for 0.5 s, exits 0). Any failure fails the build.
8. `Compress-Archive dist\OfflineConverter -> OfflineConverter-<version>-win64.zip` (+ `-portable.zip` containing `portable.txt`).

### 8.3 `packaging/OfflineConverter.spec`

- One `Analysis` over `src/offconv/gui/app.py` and `src/offconv/cli/main.py` (`scripts=[gui_entry, cli_entry]` handled as two `EXE`s sharing `a.pure/a.binaries/a.datas`), one `COLLECT` -> `dist/OfflineConverter/` (onedir, `upx=False`).
- `OfflineConverter.exe`: `console=False`, `icon=packaging/app.ico`, `version=packaging/version_info.txt`, `manifest=packaging/app.manifest` (longPathAware + PerMonitorV2). `offconv.exe`: `console=True`, same icon.
- `hiddenimports=["comtypes.client", "comtypes.gen", "pymupdf", "pillow_heif", "psutil", "sqlite3", "PySide6.QtSvg", "PySide6.QtNetwork"]`; `binaries += collect_dynamic_libs("pymupdf") + collect_dynamic_libs("pillow_heif")` (hooks-contrib 2026.7 has no hook for either; PyInstaller's binary scan usually finds `mupdfcpp64.dll` and libheif, but collecting explicitly is mandatory); `datas += collect_data_files("offconv", includes=["resources/**/*"])`.
- `excludes=["PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtQuickWidgets", "PySide6.QtOpenGL", "PySide6.QtOpenGLWidgets", "PySide6.QtSql", "PySide6.QtHelp", "PySide6.QtDesigner", "PySide6.QtTest", "PySide6.QtUiTools", "PySide6.QtDBus", "PySide6.QtConcurrent", "PySide6.QtXml", "PySide6.QtPrintSupport", "tkinter", "matplotlib", "IPython", "numpy", "cv2"]` (numpy/cv2 stay when `-WithPdf2docx`), plus a post-`Analysis` filter that drops `opengl32sw.dll`, `d3dcompiler_47.dll`, `Qt6Pdf*`, `qml/`, and Qt translations other than `qtbase_tr.qm` / `qtbase_en.qm`.
- `runtime_hooks=["packaging/runtime_hook.py"]`: sets `OFFCONV_FROZEN=1`, `comtypes.client.gen_dir = %LOCALAPPDATA%\OfflineConverter\cache\comtypes_gen` (harmless with `dynamic=True`; prevents any write attempt into the read-only `_internal`), `QT_ENABLE_HIGHDPI_SCALING=1`.
- Expected size: ~150 MB without ffmpeg (Qt ~80, MuPDF ~40, Pillow + heif ~25, Python + rest ~15); +445 MB with the full-build ffmpeg pair; ~+110 MB with pdf2docx. Cold start target < 1.5 s.

### 8.4 Install story

- Unzip to `%LOCALAPPDATA%\Programs\OfflineConverter\`, run `OfflineConverter.exe`. First-run dialog installs the Start Menu / Desktop / Send To shortcuts and the context menu (all reversible, per user), then shows "Pin to taskbar: right-click the Start Menu entry".
- Upgrade = replace the folder (settings/history live under `%APPDATA%`). Uninstall = Settings > Integration > Remove all, delete the folder.
- SmartScreen shows "unknown publisher" (unsigned); README documents "More info -> Run anyway". No auto-update.
- Portable: the `-portable.zip` variant stores everything next to the exe.
- Inno Setup per-user installer (`PrivilegesRequired=lowest`, tasks for the same integrations) is v2.2 and optional.

---

## 9. Test plan (pytest, fully offline)

### 9.1 Fixtures

`tests/fixtures/make_fixtures.py` already exists and generates 51 deterministic files into `tests/fixtures/generated/` (manifest with hashes): text (`sample.txt`, `sample_cp1254.txt`, md, html, rtf, csv, json, yaml, toml, xml, svg), documents (docx, xlsx, pptx, epub), PDFs (`sample.pdf` 5 pages with image + bookmarks, `sample_encrypted.pdf`, `sample_scanned.pdf`), images (png, jpg, `sample_large.jpg`, webp, bmp, gif, tiff, ico, heic, avif, tga), media via ffmpeg lavfi (wav, `sample_stereo.wav`, mp3, flac, m4a, ogg, opus, mp4, `sample_silent.mp4`, avi, mkv, mov, webm, `sample_video.gif`), subtitles (srt, vtt, ass), archives (zip, 7z, tar.gz), fonts (ttf, woff2). `tests/conftest.py` exposes `fixture("sample.pptx")` and skips when a file could not be generated (media files skip without ffmpeg). Additions: a `paths_unicode` fixture that copies inputs into `tmp_path / "İnsan-Bilgisayar Etkileşimi" / "ders 1 (kopya).ext"` and a > 260-char path; `fake_converters` (controllable sleep/progress/failure) and `fake_backends` (force available/unavailable) fixtures; `engine` fixture with an in-memory sink; `settings_path` fixture pointing `paths` at `tmp_path`.

Markers (registered in `pyproject.toml`): `office` (skipped unless all three ProgIDs are registered and `OFFCONV_TEST_OFFICE=1`; each test under `pytest.mark.timeout(300)`), `ffmpeg` (skipped when discovery fails), `bsdtar`, `gui` (pytest-qt, `QT_QPA_PLATFORM=offscreen` set in `conftest.py`), `slow`. Default `timeout = 120`.

### 9.2 Core unit tests (always run)

- formats/sniff: extension mapping incl. `tar.gz`; magic detection for every generated fixture; zip-container disambiguation (docx/pptx/xlsx/epub/zip); OLE by extension; mismatch flag for a PNG renamed `.jpg`.
- options: coercion, min/max, choices, `visible_if`, unknown key drop vs strict, argparse projection round-trip, `diff_from_defaults`.
- registry/routes: every converter id unique; every capability source/target is a known format; option defaults validate; direct beats chain; chain uses hub-only first step and max 2 steps; MANY_TO_ONE only terminal; unavailable backend excluded and explained with `include_unavailable`; `common_targets` for mixed groups; `suggest` ordering with seeded history; the example routes of Section 4.5.
- engine/lanes: with fake converters — lane widths honored (STA lane strictly serial, cpu parallel), per-job cancel, cancel-all kills a running `python -c "time.sleep(30)"` child within 2 s, pause/resume, retry-once on retryable error resets the backend once, watchdog timeout -> FAILED with kind `timeout`, atomic commit (no `*.offconv-tmp-*` left after cancel/failure), progress monotonic within [0, 1], event order per job, folder expansion (recursive / not), MANY_TO_ONE grouping, SKIPPED for unroutable inputs, verify failure -> FAILED.
- naming: templates and formatting, RENAME `(1)`/`(2)` against disk and against the batch, OVERWRITE, SKIP, SUBDIR, mirror tree, unicode/long paths, illegal characters.
- verify: each format check on fixtures; a truncated PDF fails.
- settings: defaults, atomic write, corrupt file recovery, migration from a legacy `~/.converter_settings.json` sample (`{"theme": "flatly", "last_output_dir": "%USERPROFILE%/Desktop", "max_workers": 8}`), Store-Python detection with a monkeypatched `sys.executable`.
- presets: builtin file loads and validates against real schemas; user override; obsolete key dropped with warning; export/import.
- history: insert/query/prune/top_targets.
- errors: HRESULT and stderr pattern map, retryable flags.
- i18n: `tr.json` and `en.json` have identical key sets; every `t("...")` literal in the source exists in `en.json` (AST scan).
- `test_no_qt_in_core.py`: AST import scan.

### 9.3 Converter tests (no external tools)

- images: every source -> target pair in the matrix re-opens with the expected format and size; resize modes; EXIF auto-orient (JPEG with orientation 6 fixture generated in-test); alpha flatten color; ICO size list; animated frame count for gif/webp; HEIC and AVIF round trips; SVG -> PNG size.
- pdf_ops / pdf_render / pdf_text / pdf_from: page counts after merge/split/rotate/pages; render dpi -> pixel dimensions; text extraction contains `sample.txt` strings incl. Turkish; compress shrinks `sample.pdf`; protect then unlock, wrong password fails cleanly; images -> pdf page size for A4/auto; epub/cbz/txt/md/html/svg/docx/xlsx/pptx -> pdf produce >= 1 page; basic pdf -> docx opens with python-docx and contains text.
- text_markup: md -> html has `<table>` and Pygments spans; html -> md headings; docx -> md/txt/html; rtf -> txt; reencode cp1254 -> utf-8-sig with BOM and CRLF/LF.
- data: csv <-> xlsx <-> json <-> yaml <-> xml <-> toml round trips preserve values and Turkish text; delimiter/encoding sniffing (`;` + decimal comma); per-sheet 1:n; sqlite export/import; reformat pretty/minify/sort.
- archives: create/extract/repack for zip/7z/tar.*; 7z password; zip-slip entry rejected; cp437 name repair; extract into folder vs here; `bsdtar` marker: extract a `.tar.zst` generated in-test (rar cannot be generated offline; the rar reader is exercised manually).
- fonts: ttf -> woff2 -> ttf glyph count equal. subtitles: srt <-> vtt <-> ass round trips, shift.

### 9.4 ffmpeg tests (`@pytest.mark.ffmpeg`)

mp4 -> mkv/webm/mov/gif/webp; remux keeps codec (ffprobe); video -> mp3/m4a/wav/flac/opus; audio transcodes with bitrate/sample rate/channels asserted via ffprobe; trim duration within 0.1 s; scale -> even dimensions; frames count for `interval=1`; thumbnail exists; subtitle extraction from an mkv muxed in-test with `sample.srt`; progress events reach >= 0.9 before `DONE`; cancel mid-encode kills ffmpeg within 2 s and leaves no output.

### 9.5 Office tests (`@pytest.mark.office`, local only)

docx/rtf/txt/html -> pdf page counts via PyMuPDF; pptx -> pdf slides vs handouts-6 (`ceil(slides/6)` pages) vs notes; hidden slide excluded/included; slide range; pptx -> png count = slides; xlsx -> pdf fit-to-width (page count) and csv UTF-8 with Turkish text; SaveAs matrix (docx -> rtf/odt/html/txt, pptx -> ppsx/odp, xlsx -> ods); instance reuse across a batch (one PID for N files); our PIDs are gone after the batch; a PowerPoint started before the test is not quit; MOTW temp copy has no `Zone.Identifier`; simulated RPC failure (monkeypatched call raising `COMError(-2147023170)`) triggers one retry; watchdog kills a hung stub within the timeout.

### 9.6 CLI and GUI

- CLI (call `main(argv)` with `capsys`): `formats`, `formats --markdown` (regenerates `docs/FORMATS.md` in a check mode), `resolve pptx png`, `doctor --json`, `convert` with `--to/--preset/-o/--out-dir/--dry-run/--json`, exit codes 0/1/2/3, `pdf merge/split` shortcuts, `shell install --dry-run`, `self-test --quick`.
- GUI (pytest-qt): `QueueModel` reflects engine events (fake converters) and groups by (category, target, op); delegates paint; `OptionsForm` builds every widget type from a synthetic schema and writes values back; drop event with `QMimeData` file + folder URLs creates groups with default targets; target intersection for mixed groups; "everything -> PDF"; theme switch; language switch retranslates; settings dialog persists; single-instance forwarding over `QLocalSocket`; window minimum size fits 1536x864 at 125 %.
- Packaging: `tests/packaging/test_frozen_smoke.py` runs only when `OFFCONV_FROZEN_DIST` points at a build (invoked by `build.ps1`).

### 9.7 Manual checklist (README, before each release)

Send To with 10 mixed files opens one instance; context menu multi-select; drop from Outlook; paste screenshot; dark/light switch while running; 125 % and 150 % scaling; rename ffmpeg away -> audio/video greyed with hint; PowerPoint already open by the user; Downloads file (MOTW); long/Turkish/emoji paths; network drive; read-only output folder; 200-file batch stays responsive; frozen exe on a clean Windows Sandbox.

---

## 10. Delivery phases

### Phase 0 — Foundation (first; no GUI yet)

`pyproject.toml`, `src/offconv` skeleton, `scripts/dev_setup.ps1` (rebuild `.venv` with Essentials), ruff, `tests/conftest.py` extensions. `core/*` complete (formats, sniff, options, backends + probes, converter, registry/routes, jobs, lanes incl. `StaLane`, engine with watchdog/retry/commit/verify, naming, settings + legacy import, presets, history, errors, procs, log, paths, i18n, session). `backends/office.py`, `backends/ffmpeg.py`, `backends/mupdf.py`, `backends/pillow.py`, `backends/bsdtar.py`, `backends/libreoffice.py` (probe only). CLI `doctor`, `formats`, `resolve`, `convert`, `self-test`. Core unit tests green. Exit criterion: `offconv convert ders.pptx --to pdf` works from source with per-file progress, and `offconv doctor` reports every backend correctly on this machine.

### Phase 1 — v2.0 "pinned on the taskbar" (must-have, ships as `OfflineConverter-2.0.0-win64.zip`)

Converters: `office_word`, `office_powerpoint` (slides / handouts / notes / outline PDF, XPS, SaveAs matrix, slide PNG/JPG), `office_excel` (PDF fit-to-width / sheets, SaveAs matrix, CSV UTF-8 per sheet), `office_mupdf`, `pdf_ops` (merge, split, pages, rotate, compress, protect, unlock, metadata, flatten), `pdf_render`, `pdf_text` (txt/html/xhtml/json/md basic, docx basic + pdf2docx extra + Word opt-in), `pdf_from` (images, ebooks, markup, svg), `images` (all raster incl. HEIC/AVIF/WebP/ICO, animated gif/webp/apng, svg raster), `media_video` (H.264/H.265/VP9/AV1 software, compress op, remux, extract audio, gif/webp/apng, frames/thumbnail, trim/scale/fps/rotate/crop), `media_audio`, `media_subtitles` (pysubs2 + extraction), `text_markup`, `data_tabular`, `data_tree`, `archives` (incl. bsdtar rar/iso/cab extract + repack), `fonts`.

GUI: everything in Section 6 except the items marked v2.1 (PDF tools dialog, Inspect, hot folder, hw encoding, target-size two-pass, pptx -> mp4, stamp, epub writer, LibreOffice converter, tray "keep").

CLI: all commands except `watch`. Packaging: spec, `build.ps1` with ffmpeg copy and smoke tests, icon, version info, portable variant, `docs/FORMATS.md` generated. Tests: Sections 9.2–9.6. README (EN) with TR quick-start section. Push to GitHub with a `v2.0.0` tag.

Acceptance (his real workflow): drop a folder of ppt/pptx, Ctrl+Enter, PDFs land next to the sources with live per-file progress; "Özet 6/sayfa" preset; HEIC -> JPG batch; AVI -> MP4 preset; MKV -> MP4 remux; merge PDFs; a WhatsApp video; all cancellable with clear errors; Send To and context menu entries feed the running window; dark mode, 125 % scaling correct; exe pinned to the taskbar.

### Phase 2 — v2.1 "breadth and comfort"

Hardware encoders (lavfi test-encode probe, auto fallback), target-size two-pass, subtitle burn-in, loudness normalize two-pass, pptx -> mp4/wmv, PDF stamp (watermark / page numbers) and n-up, in-house EPUB3 writer (md/html/docx -> epub), LibreOffice converter tier (when installed), PDF tools and Media tools guided dialogs with thumbnails, Inspect panel (ffprobe / PyMuPDF / Pillow metadata), per-row target override polish, tray icon "close to tray", `offconv watch <dir>` hot folder (`QFileSystemWatcher` in the GUI, polling in the CLI), clipboard image paste refinements, "move source to Recycle Bin after success" (`SHFileOperation` with `FOF_ALLOWUNDO`).

### Phase 3 — v2.2 "optional engines and installer"

Windows built-in OCR (winrt `Windows.Media.Ocr`) as an extra for image/PDF -> searchable PDF/txt, `pymupdf4llm` PDF -> Markdown extra, JPEG XL extra, Inno Setup per-user installer with the same integration tasks, batch rename tool, command palette (Ctrl+K), Jump List recent/tasks, optional code signing.

---

## 11. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Office COM instability: PowerPoint singleton, `Visible=0` rejected, RPC failures (-2147023170 / -2147023174 seen in the legacy log), hidden modal dialogs, Protected View | One STA lane per app, instance reused per batch and idle-quit; `CreateObject` only (never `GetActiveObject`), PID diff to know what we own; never assign PowerPoint `Visible`; `Open(ReadOnly, WithWindow=False)`; `DisplayAlerts` off, `AutomationSecurity=3`; MOTW stripped from ASCII temp copies; per-call watchdog killing only owned PIDs; RPC busy backoff; one automatic retry with a fresh instance; explicit reference release + PID check after `Quit`; orphan cleanup at next start; plain-language hints. |
| Word may hang when opening a PDF (PDF Reflow) | PDF -> DOCX `engine=auto` never selects Word; the Word engine is opt-in with a 180 s watchdog and the "hidden dialog" hint. |
| PowerPoint handout/notes export via `ExportAsFixedFormat` is sensitive to argument passing | All fifteen arguments positional and explicit, and always a real `PrintOptions.Ranges` object in the `PrintRange` slot - `None` and `""` are rejected with `DISP_E_TYPEMISMATCH` (measured on this machine, see 4.10); plain slides keep the `SaveAs(…, 32)` path. |
| Cancel cannot interrupt a COM call | Cooperative cancel between jobs, "Finishing current file…" state, Force stop kills owned Office processes only, temp-sibling outputs guarantee no half-written final files. |
| Store Python virtualizes `%APPDATA%`/`%LOCALAPPDATA%` writes (verified, also through the venv) | Detection + notice; integration actions refused from Store-Python processes; frozen exe unaffected; portable mode available. Building from the Store-derived venv works (verified with PyInstaller 6.22.2). |
| PyInstaller misses native DLLs (PyMuPDF, pillow-heif) or bundles unneeded Qt (the old venv has PySide6-Addons) | `collect_dynamic_libs` for both; Essentials-only venv; explicit Qt excludes and DLL pruning; `self-test --quick` on the frozen build fails the build on any missing library. |
| Size (~150 MB app, +445 MB when the full ffmpeg is copied) | onedir, no UPX, excludes; ffmpeg copy is a build flag (default on for the local build, off for the release zip with a winget hint); pdf2docx only with `-WithPdf2docx`. |
| Lossy fallbacks surprise the user (PyMuPDF Office render, Story CSS subset) | Fidelity badge "basic" on the group header, first-time confirmation banner, Word route preferred automatically when available, `offconv resolve` explains the route. |
| Multi-hop routes | Deterministic resolver: direct first, then exactly one hub, fixed hub order; route logged and shown. |
| Hardware encoders listed by ffmpeg but unusable (h264_amf fails on this laptop) | Offered only after a 1 s lavfi test encode passes; runtime failure falls back to libx264 with a note (v2.1). |
| Turkish/Unicode/long paths with COM, ffmpeg, temp names | ASCII temp copies for Office; `\\?\` prefix helper for > 260 chars in Python file ops; `longPathAware` manifest; tests use the exact folder names from the legacy log. |
| Memory/disk pressure (600-page PDFs to images, 4K video, 20 CPUs) | Page-by-page streaming, 1:n outputs written incrementally, lane caps (cpu 8, media 2), disk-space check before start with a warning. |
| Data conversions are lossy for shape mismatches (nested JSON -> CSV, XML attributes) | Explicit flatten/root options, typed table/tree models, clear error listing what cannot be represented, round-trip tests. |
| Licensing of the distributed bundle (PyMuPDF AGPL, x265 in pillow-heif, ffmpeg GPL build) | Repository licensed AGPL-3.0, README lists third-party licenses, ffmpeg bundling is a build flag. |
| Antivirus / SmartScreen on an unsigned PyInstaller exe | onedir, no UPX, stable product metadata, README guidance; optional signing later. |
| Scope creep across 12 categories | Converter modules are isolated and discovered by the registry; v2.0 list is closed; every converter lands with generated-fixture tests; later phases are additive. |
