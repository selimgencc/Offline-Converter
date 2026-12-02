# Offline Converter

A file converter for Windows that never touches the network. Drop files in, pick a target
format, press Start. Documents, PDFs, images, audio, video, subtitles, data files, archives
and fonts — 17 converters, ~2,600 source/target routes, one window.

No upload, no account, no telemetry, no background service. Everything runs on your machine,
including the parts that need Microsoft Office or ffmpeg.

![Offline Converter: the queue grouped by file type, with targets and options on the right](docs/screenshot.png)

---

## What it converts

| Area | Sources (examples) | Targets (examples) | Needs |
|---|---|---|---|
| **Word** | docx, doc, docm, rtf, odt, html, txt | pdf, xps, docx, doc, rtf, odt, txt, html, md | Microsoft Word for native fidelity; docx→pdf also works without Office (basic) |
| **PowerPoint** | pptx, ppt, ppsx, potx, odp | pdf (slides / handouts 1-9 per page / notes / outline), pptx, ppt, odp, png, jpg | Microsoft PowerPoint for native fidelity |
| **Excel** | xlsx, xlsm, xlsb, xls, csv, ods | pdf, xlsx, xls, csv, ods, html, json, yaml, md, sqlite | Microsoft Excel for pdf/xls/ods; the data routes need nothing |
| **PDF** | pdf | png, jpg, webp, tiff, svg, txt, html, json, md, docx — plus merge, split, rotate, compress, protect, unlock, flatten, metadata | built in (PyMuPDF) |
| **To PDF** | png, jpg, heic, avif, tiff, svg, md, html, txt, epub, mobi, fb2, xps, cbz | pdf | built in |
| **Images** | jpg, png, gif, bmp, tiff, webp, avif, heic, ico, tga, psd, jp2, qoi … | png, jpg, webp, avif, heic, bmp, tiff, gif, ico, jp2, pdf | built in (Pillow + pillow-heif) |
| **Audio** | mp3, wav, flac, aac, m4a, ogg, opus, wma, aiff, amr, ape … | mp3, m4a, flac, wav, ogg, opus, wma, aiff, alac, ac3 | ffmpeg |
| **Video** | mp4, mkv, mov, avi, webm, wmv, flv, mpg, ts, 3gp … | mp4 (H.264/H.265/AV1), mkv, webm, mov, avi, wmv, gif, frames, audio-only | ffmpeg |
| **Subtitles** | srt, vtt, ass, ssa, sub, smi, ttml | srt, vtt, ass, ssa, ttml (+ extraction from mkv/mp4) | built in; ffmpeg for extraction |
| **Data** | csv, tsv, xlsx, xls, json, jsonl, yaml, toml, xml, ini, sqlite | csv, tsv, xlsx, json, jsonl, yaml, toml, xml, ini, md table, html table, sqlite | built in |
| **Text / markup** | md, html, txt, rtf, and any source file Pygments can highlight | html, md, txt, pdf, docx | built in |
| **Archives** | zip, 7z, tar.*, cbz, jar, apk, rar, cbr, iso, cab | zip, 7z, tar, tar.gz, tar.bz2, tar.xz, extracted folders | built in; `tar.exe` (ships with Windows) for rar/iso/cab |
| **Fonts** | ttf, otf, woff, woff2 | ttf, otf, woff, woff2 (with subsetting) | built in |

The complete machine-generated matrix — every source, every target, the converter that runs
and what it needs — is in **[docs/FORMATS.md](docs/FORMATS.md)**. You can regenerate it at any
time with `offconv formats --markdown`, and `offconv formats` prints the same list for the
backends you actually have.

---

## Install

1. Download `OfflineConverter-2.0.0-win64.zip` from the
   [Releases](https://github.com/selimgencc/Offline-Converter/releases) page.
2. Unzip it anywhere you can write — `%LOCALAPPDATA%\Programs\OfflineConverter\` is the
   recommended spot. Keep the folder together; `OfflineConverter.exe` needs the `_internal`
   folder next to it.
3. Run `OfflineConverter.exe`.

**SmartScreen.** The executables are not code-signed, so the first launch shows
*"Windows protected your PC"*. Click **More info → Run anyway**. That prompt appears once per
downloaded copy. (If you would rather not trust a stranger's binary — reasonable — build it
yourself from source; see [Building it yourself](#building-it-yourself).)

**Smart App Control.** On Windows 11 with Smart App Control turned on, unsigned executables are
blocked outright — there is no *Run anyway*. Until the release is code-signed, run it from source
instead (see [Run from source](#run-from-source)); `offconv shell install --desktop` from a
source checkout creates a Desktop shortcut that starts it.

**Upgrading** is replacing the folder: settings, presets and history live under `%APPDATA%`,
not inside it. **Uninstalling** is *Settings → Integration → Remove all* (or
`offconv shell uninstall`) followed by deleting the folder.

**Portable mode.** The `-portable.zip` variant carries a `portable.txt` file next to the
executable. While that file is there, settings, presets, history, logs and temporary files
live in `data\` inside the application folder — nothing is written to `%APPDATA%`. Delete
`portable.txt` to switch back.

### Where your data lives

| What | Where |
|---|---|
| settings.json, presets, history.db, integration.json | `%APPDATA%\OfflineConverter\` |
| logs, probe cache, temporary work folders | `%LOCALAPPDATA%\OfflineConverter\` |
| everything, in portable mode | `<app folder>\data\` |

`offconv doctor` prints the exact paths for your machine.

---

## Run from source

Requires Python 3.11+ on Windows. The Microsoft Store build of Python 3.11 works.

```powershell
git clone https://github.com/selimgencc/Offline-Converter.git
cd Offline-Converter
scripts\dev_setup.ps1                       # creates .venv, installs the project editable

.venv\Scripts\python -m offconv             # the GUI
.venv\Scripts\offconv convert lecture.pptx --to pdf
```

`scripts\dev_setup.ps1` installs **PySide6-Essentials** only. Do not add the `PySide6`
meta-package or `PySide6-Addons`: they pull in QtWebEngine and roughly 400 MB the application
never uses, and `dev_setup.ps1` will uninstall them again if it finds them.

> **Microsoft Store Python.** Under the Store interpreter, Windows redirects every write below
> `%APPDATA%` and `%LOCALAPPDATA%` into a package-private `LocalCache` folder that other
> processes — including the Office COM servers this app drives — cannot see. A source run
> therefore keeps its own copy of the settings, and scratch files move to `%TEMP%`. The frozen
> `OfflineConverter.exe` carries its own Python and is never redirected, so install the
> shortcuts from the frozen build rather than from a source checkout.

---

## Command line

`offconv.exe` sits next to `OfflineConverter.exe`; from a source checkout it is
`.venv\Scripts\offconv`.

```powershell
# One lecture deck to PDF, next to the original
offconv convert "2. hafta.pptx" --to pdf --same-dir

# A whole folder, recursively, into one output directory
offconv convert C:\Slides --to pdf --recursive --out-dir C:\Slides\pdf

# Handouts, six slides per page, grayscale
offconv convert lecture.pptx --to pdf -o layout=handout6 -o color=grayscale

# HEIC photos from a phone to JPEG, long edge 2048 px, metadata stripped
offconv convert C:\Photos --to jpg -o resize_mode=long_edge -o width=2048 -o keep_metadata=false

# Video to a smaller H.264 mp4, audio re-encoded to AAC
offconv convert clip.mkv --to mp4 -o crf=26 -o resolution=1080 -o audio_codec=aac

# PDF toolbox
offconv pdf merge a.pdf b.pdf c.pdf -o merged.pdf
offconv pdf split report.pdf --every 10
offconv pdf compress scan.pdf --level email
offconv pdf to-images poster.pdf --dpi 300 --format png

# What can this machine actually do?
offconv doctor                 # backends, versions, paths, ffmpeg encoders
offconv formats --from pptx    # every target reachable from .pptx
offconv resolve pptx pdf       # which converter would run, and why
offconv self-test --quick      # convert one file per bundled library

# Windows integration (per user, no admin)
offconv shell install --all
offconv shell uninstall
```

Useful flags: `--preset <id>`, `-o key=value` (repeatable, validated against the route's option
schema), `--out-dir / --same-dir / --subdir`, `--on-exists rename|overwrite|skip`, `--combine`,
`--dry-run`, `--json`, `--workers N`, `--lang tr|en`.

Exit codes: `0` all done · `1` at least one job failed or was skipped · `2` usage error ·
`3` a required backend is missing · `130` Ctrl+C.

---

## Optional engines

Everything in the table above marked "built in" works with nothing installed. Two engines are
optional, and the app degrades gracefully without them — the routes that need them are shown
as unavailable instead of failing halfway through a batch.

### Microsoft Office (Word, PowerPoint, Excel)

Needed for **native-fidelity** conversion of Office documents: `pptx → pdf` with real slide
layout, handouts and speaker notes; `docx → pdf` with the document's own pagination;
`xlsx → pdf` with print areas and page setup; and the Office-only targets (`doc`, `xls`,
`ppt`, `odp`, `ods`, `xps`).

Offline Converter drives an already-installed Office through COM. It does not ship, install or
activate anything, and any Office process it starts is closed again when the batch ends.
Office 2016 or newer, 32- or 64-bit, is fine.

Without Office you still get: `docx → pdf` and `pptx → pdf` at basic fidelity through PyMuPDF,
`docx/pptx/xlsx → txt/md/html`, and every spreadsheet route through openpyxl/xlrd.

### ffmpeg

Needed for **all** audio and video work, and for pulling subtitle streams out of a container.

```powershell
winget install Gyan.FFmpeg
```

Then restart the app. Offline Converter looks for ffmpeg in this order:

1. the explicit path in *Settings → Engines → ffmpeg*;
2. `tools\ffmpeg\ffmpeg.exe` next to `OfflineConverter.exe` (or next to `pyproject.toml` in a
   source checkout);
3. `ffmpeg` on `PATH`;
4. the winget package directory.

So a second way to install it is to drop `ffmpeg.exe` and `ffprobe.exe` into
`OfflineConverter\tools\ffmpeg\`. That is also what `packaging\build.ps1` does when it builds
a bundle for local use; the published release zip is built with `-NoFfmpeg` to stay small and
to keep this project's licence separate from ffmpeg's (see [Licence](#licence)).

`offconv doctor` tells you which of the two it found, where, and which encoders that build has.

---

## Windows integration

All of it is per-user. Nothing needs administrator rights, nothing is written to
`HKEY_LOCAL_MACHINE`, and every item is reversible.

The first run offers to install:

- a **Start Menu** entry (`Offline Converter`) — right-click it to pin to the taskbar, which
  Windows only allows a human to do;
- a **Desktop** shortcut;
- a **Send To** entry, so you can right-click files → *Send to* → *Offline Converter*;
- an **Explorer context menu** entry with sub-items ("Open with Offline Converter",
  "Convert to PDF", plus one per pinned preset). On Windows 11 these live under
  **Show more options**;
- an **App Paths** registration, so <kbd>Win</kbd>+<kbd>R</kbd> → `OfflineConverter` works.

Everything that gets registered is recorded in `%APPDATA%\OfflineConverter\integration.json`,
and removal undoes exactly what is in that file:

```powershell
offconv shell uninstall          # or: Settings -> Integration -> Remove all
```

A second launch does not start a second process: it hands its file list to the running window
and exits.

---

## Building it yourself

```powershell
git clone https://github.com/selimgencc/Offline-Converter.git
cd Offline-Converter
packaging\build.ps1 -NoFfmpeg -Version 2.0.0
```

That produces `dist\OfflineConverter\` plus `dist\OfflineConverter-2.0.0-win64-noffmpeg.zip`
and a `-portable.zip` variant. The script builds in a throw-away `.venv-build`, runs the fast
test suite, renders the icon, stamps the version resources, runs PyInstaller, smoke-tests the
frozen executables (`doctor`, `self-test --quick`, and a real windowed start/close of
`OfflineConverter.exe`), and only then zips anything. Any failing step exits non-zero.

| Switch | Effect |
|---|---|
| `-Python <path>` | interpreter the build venv is created from (default `.venv\Scripts\python.exe`) |
| `-NoVenv` | skip `.venv-build` and build with `-Python` as it is (offline machines) |
| `-NoFfmpeg` | do not copy `ffmpeg.exe` / `ffprobe.exe` into `tools\ffmpeg\` (~445 MB smaller) |
| `-WithPdf2docx` | bundle the pdf2docx extra for higher-fidelity `pdf → docx` (~110 MB larger, pulls numpy and OpenCV) |
| `-SkipTests` | skip the source test suite (the frozen smoke tests still run) |
| `-SkipZip` | stop after the smoke tests |
| `-Version <x.y.z>` | version stamped into the resources and the zip names |

Real numbers from a build on Windows 11, Python 3.11.9, PyInstaller 6.22.2:

| | without ffmpeg | with ffmpeg |
|---|---|---|
| `dist\OfflineConverter\` | 184 MB, 226 files | 630 MB |
| release zip | ~76 MB | ~250 MB |
| PyInstaller step | ~40 s | ~40 s |
| cold start to window | ~0.8 s | ~0.8 s |

The layout is one PyInstaller `Analysis` over both entry points, two `EXE`s that share it, and
one `COLLECT` — so `OfflineConverter.exe` (windowed) and `offconv.exe` (console) sit next to a
single `_internal` folder instead of duplicating Qt and MuPDF. QtQuick/QML, QtWebEngine,
QtSql, the software OpenGL fallback and every Qt translation except Turkish and English are
pruned out; see `packaging\OfflineConverter.spec`.

---

## Tests

```powershell
scripts\run_tests.ps1                    # everything except Office and slow tests
scripts\run_tests.ps1 -Mode full         # + the slow ones
scripts\run_tests.ps1 -Mode office       # only the Microsoft Office COM tests
scripts\run_tests.ps1 -Ruff              # lint first
```

The suite is fully offline. `tests/fixtures/make_fixtures.py` generates 51 deterministic
sample files (hash-pinned in a manifest) on first run, so nothing is downloaded and nothing
personal is committed. Tests that need an engine skip themselves when it is absent:
`@pytest.mark.office` needs Word, PowerPoint and Excel plus `OFFCONV_TEST_OFFICE=1`,
`@pytest.mark.ffmpeg` needs ffmpeg, `@pytest.mark.gui` runs pytest-qt on the offscreen
platform.

There is one more suite that only runs against a build:

```powershell
$env:OFFCONV_FROZEN_DIST = "$PWD\dist\OfflineConverter"
.venv\Scripts\python -m pytest tests/packaging -q
```

It checks that the frozen `offconv.exe` passes `doctor` and `self-test --quick`, that the
frozen app reads and writes the real `%APPDATA%\OfflineConverter` (no Store-Python
redirection), and that `OfflineConverter.exe` opens its window and exits 0 when the window is
closed. Without `OFFCONV_FROZEN_DIST` the whole module skips, so `pytest tests` stays green on
a plain checkout.

---

## Licence

**Offline Converter is licensed under the GNU Affero General Public License v3.0 only
(AGPL-3.0-only).** See [LICENSE](LICENSE).

The AGPL is not a preference, it is arithmetic: the application bundles **PyMuPDF**, which is
AGPL-3.0, and a distributed binary that links it must be AGPL-3.0 as well.

### Third-party components

| Component | Licence | How it is used |
|---|---|---|
| [PyMuPDF](https://github.com/pymupdf/PyMuPDF) / MuPDF | AGPL-3.0 | PDF rendering, text extraction, PDF operations, SVG and ebook input — bundled, and the reason this project is AGPL-3.0 |
| [PySide6-Essentials](https://doc.qt.io/qtforpython/) / Qt 6 | LGPL-3.0 | the GUI — bundled unmodified as separate DLLs, so it can be replaced by the user (LGPL §4) |
| [Pillow](https://python-pillow.org/) | MIT-CMU | image decoding and encoding |
| [pillow-heif](https://github.com/bigcat88/pillow_heif) | BSD-3-Clause, bundling **libheif** (LGPL-3.0), **libde265** (LGPL-3.0) and **x265** (GPL-2.0-or-later) | HEIC/HEIF and AVIF support. The bundled `libheif`, `libde265` and `libx265` DLLs keep their own licences; the x265 encoder makes the HEIC *writing* path GPL-covered, which the AGPL of the whole is compatible with |
| [ffmpeg](https://ffmpeg.org/) | GPL-2.0-or-later (the Gyan "full" builds; some builds are LGPL) | audio and video. **Not bundled in the published release zip** — you install it yourself, and it stays a separate program invoked as a subprocess. If you build with `packaging\build.ps1` *without* `-NoFfmpeg`, the resulting folder contains a GPL binary and redistributing it means shipping ffmpeg's source offer as well |
| [comtypes](https://github.com/enthought/comtypes), [pywin32](https://github.com/mhammond/pywin32) | MIT, PSF-2.0 | Microsoft Office COM automation and the shell integration |
| [python-docx](https://github.com/python-openxml/python-docx), [python-pptx](https://github.com/scanny/python-pptx), [openpyxl](https://openpyxl.readthedocs.io/), [xlrd](https://github.com/python-excel/xlrd) | MIT / MIT / MIT / BSD-3-Clause | Office file formats without Office |
| [mammoth](https://github.com/mwilliamson/python-mammoth), [striprtf](https://github.com/joshy/striprtf), [markdown-it-py](https://github.com/executablebooks/markdown-it-py), [markdownify](https://github.com/matthewwithanm/python-markdownify), [Pygments](https://pygments.org/) | BSD-2 / BSD-3 / MIT / MIT / BSD-2-Clause | document and markup conversion |
| [PyYAML](https://pyyaml.org/), [tomli-w](https://github.com/hukkin/tomli-w), [xmltodict](https://github.com/martinblech/xmltodict), [charset-normalizer](https://github.com/jawah/charset_normalizer) | MIT | data formats and encoding detection |
| [py7zr](https://github.com/miurahr/py7zr) | LGPL-2.1-or-later | 7z archives |
| [fontTools](https://github.com/fonttools/fonttools) + [Brotli](https://github.com/google/brotli) | MIT | font conversion and subsetting |
| [pysubs2](https://github.com/tkarabela/pysubs2) | MIT | subtitle formats |
| [psutil](https://github.com/giampaolo/psutil) | BSD-3-Clause | process supervision (Office watchdogs, orphan cleanup) |
| [Lucide](https://lucide.dev) icons | ISC | the line icons of the interface — the path data is embedded in `src/offconv/gui/icon_set.py` (Copyright (c) for portions of Lucide are held by Cole Bemis 2013-2022 as part of Feather (MIT); all other copyright (c) for Lucide are held by Lucide Contributors 2022) |
| [PyInstaller](https://pyinstaller.org/) | GPL-2.0-or-later with a bootloader exception | the build; the exception is what lets the produced executables carry this project's own licence |
| Microsoft Office | commercial, **not** bundled | driven through COM when you already have it |

Microsoft, Windows, Office, Word, Excel and PowerPoint are trademarks of Microsoft
Corporation. This project is not affiliated with, endorsed by or supported by Microsoft.

---

## Hızlı başlangıç (Türkçe)

**Offline Converter**, Windows için tamamen çevrimdışı çalışan bir dosya dönüştürücüsüdür.
Hiçbir dosya internete gönderilmez; her şey kendi bilgisayarınızda olur. Arayüz dili
varsayılan olarak Türkçedir (*Ayarlar → Dil* ile değiştirilebilir).

**Kurulum.** [Releases](https://github.com/selimgencc/Offline-Converter/releases) sayfasından
`OfflineConverter-2.0.0-win64.zip` dosyasını indirin, yazma izniniz olan bir klasöre — örneğin
`%LOCALAPPDATA%\Programs\OfflineConverter\` — açın ve `OfflineConverter.exe` dosyasını
çalıştırın. Uygulama imzalı olmadığı için Windows ilk açılışta *"Windows bilgisayarınızı
korudu"* uyarısı gösterir: **Ek bilgi → Yine de çalıştır** deyin.

**Kullanım.** Dosyaları pencereye sürükleyin, hedef biçimi seçin, **Başlat**'a basın.
İlk açılışta Başlat Menüsü, Masaüstü, *Gönder* ve sağ tık menüsü kısayolları teklif edilir;
hepsi yalnızca sizin kullanıcı hesabınıza yazılır ve *Ayarlar → Tümleştirme → Tümünü kaldır*
ile geri alınır. Görev çubuğuna sabitlemek için Başlat Menüsü'ndeki kısayola sağ tıklayın.

**Ne neye ihtiyaç duyar?** PDF, resim, metin, veri, altyazı, arşiv ve font dönüşümleri için
hiçbir ek program gerekmez. Office belgelerinin (pptx, docx, xlsx) tam kalitede PDF'e
dönüşmesi için bilgisayarınızda **Microsoft Office** kurulu olmalıdır; Office yoksa temel
kalitede dönüşüm yine de çalışır. Ses ve video için **ffmpeg** gerekir:

```powershell
winget install Gyan.FFmpeg
```

**Komut satırı.** `OfflineConverter.exe` ile aynı klasördeki `offconv.exe`:

```powershell
offconv convert "2. hafta.pptx" --to pdf --same-dir
offconv convert C:\Fotograflar --to jpg -o resize_mode=long_edge -o width=2048
offconv doctor
```

Ayarlarınız `%APPDATA%\OfflineConverter\` klasöründe tutulur; uygulamayı güncellemek için
klasörün üzerine yeni sürümü açmanız yeterlidir.
