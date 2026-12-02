# Changelog

All notable changes to Offline Converter. Versions follow [Semantic Versioning](https://semver.org/).

## [2.0.0] — unreleased

A rewrite. Version 1 was a single script that turned Office files into PDFs; version 2 is a
general offline converter with a desktop window, a command line and Windows integration.
The v1 script is kept read-only in `legacy/`.

### Added

- **17 converters, 144 source and 90 target formats, ~2,600 routes**: Word, PowerPoint, Excel,
  PDF, images, audio, video, subtitles, tabular and tree data, archives, fonts, text and markup.
  When no direct route exists, the resolver chains converters (for example pptx → pdf → docx).
- **PDF toolbox**: merge, split, rotate, compress, protect, unlock, flatten, edit metadata,
  render to images, extract text.
- **Office through COM** with one dedicated thread per application, PowerPoint handouts
  (1–9 slides per page), notes pages and outlines. Office-free fallbacks for docx → pdf and
  for all data routes.
- **Desktop app (PySide6)**: drag and drop, a grouped queue, a searchable target picker,
  presets in the toolbar, per-format options, history, a backends dialog, a first-run dialog,
  Turkish and English, single-instance hand-off.
- **Command line (`offconv`)**: `convert`, `formats`, `resolve`, `doctor`, `presets`, `history`,
  `pdf …`, `shell`, `self-test`, `gui`, with a `--json` event stream.
- **Windows integration, per user and without admin rights**: Start Menu and Desktop shortcuts,
  Send To, an Explorer context menu and an App Paths entry; all removable with
  `offconv shell uninstall`.
- **Portable mode**: a `portable.txt` next to the executable keeps all data in `data\`.
- **Packaging**: a PyInstaller build with a windowed `OfflineConverter.exe`, a console
  `offconv.exe`, optional bundled ffmpeg, frozen smoke tests and release zips.

### Fixed (since the first v2 snapshot)

- `offconv shell install|uninstall` called an integration API that did not exist, and the
  first-run dialog and the Settings → Integration tab never applied their choices. Both the CLI
  and the GUI now install and remove shortcuts, Send To entries, the context menu and App Paths.
- Shortcuts and Explorer verbs installed from `offconv.exe` pointed at the console CLI instead of
  `OfflineConverter.exe`.
- Word and Excel HTML exports lost their `<name>_files` image folder; it now moves with the page
  and follows it when the page is renamed.
- JPEG → TIFF keeps the main EXIF tags instead of dropping all metadata.
- Redirected CLI output (`offconv doctor > file.txt`, pipes) is UTF-8, so Turkish text survives.
- Converters report specific error codes (bad page range, missing sheet, password-protected
  archive or Office file, missing stream, remux refused, disk full, locked output, out of memory)
  instead of a generic failure, so the window can point at the option to change. Encrypted
  docx/xlsx/pptx files are refused before Office starts instead of hanging on a password prompt.
- A file path containing "qsv", "amf" or "nvenc" no longer turns a "Permission denied" from ffmpeg
  into a "hardware encoder unavailable" error.

### Changed

- Settings, presets, history and logs moved from `~/.converter_settings.json` to
  `%APPDATA%\OfflineConverter\` and `%LOCALAPPDATA%\OfflineConverter\`.
- Licence: AGPL-3.0-only (PyMuPDF is AGPL).

## v1 (legacy) — 2025-11-08

- The original script (`legacy/converter.py`): batch conversion of Word, PowerPoint and Excel files to PDF through
  Microsoft Office, with a simple window and multi-threaded processing.
