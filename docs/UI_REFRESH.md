# UI refresh (v2.1) — design spec

The v2.0 window is functional but visually flat: native grey controls, generic monochrome glyphs,
a tiny primary action, an empty options pane, invisible toolbar icons in dark mode. v2.1 makes the
app look finished. Direction chosen by the owner: **light, calm surfaces with every file type in its
own colour** — you can tell what a file is and what it becomes at a glance.

Screenshots of the v2.0 state: run `scripts/screenshots.py <out_dir>` (isolated profile, neutral
sample files). Every change below must be checked with it, in **light and dark**, TR and EN.

## 1. Principles

1. **One obvious next step.** The primary action (*Dönüştür / Convert*) is the largest, most
   saturated control in the window; it is always visible.
2. **Colour carries meaning, nothing else does.** File-type colour = what the file is; accent =
   what you can click; green/amber/red = state. No decorative colour.
3. **Calm surfaces.** White cards on a soft grey-blue background, 1 px soft borders, 8 px radius,
   generous spacing on an 4/8 px grid. No heavy borders, no dashed boxes except the drop target.
4. **Readable.** Segoe UI Variable (fallback Segoe UI) 10 pt body; 9 pt secondary; 13 pt section
   titles semibold; 20 pt page titles. Muted text never below 4.5:1 contrast.
5. **Both themes are first-class.** Light is the default look; dark must be equally finished.
6. **Nothing regresses.** Every feature, shortcut, objectName that tests rely on, and i18n key
   keeps working; TR and EN stay in parity.

## 2. Tokens (extend `gui/theme.py` `Tokens`)

| Token | Light | Dark |
|---|---|---|
| bg | `#F4F6FB` | `#12151C` |
| surface | `#FFFFFF` | `#1A1E27` |
| surface2 | `#F8F9FC` | `#20252F` |
| hover | `#F1F3F9` | `#262C38` |
| border | `#E3E7EF` | `#2B3140` |
| border_strong | `#CDD3DF` | `#3A4254` |
| text | `#18202E` | `#E8EBF2` |
| muted | `#5B6577` | `#A0A9BA` |
| faint | `#8A93A5` | `#717A8C` |
| accent | `#4C6EF5` | `#7B93FF` |
| accent_hover | `#3B5BDB` | `#91A7FF` |
| accent_soft | `#EDF2FF` | `#232B47` |
| accent_text | `#FFFFFF` | `#0E1222` |
| success / success_soft | `#2F9E44` / `#EBFBEE` | `#51CF66` / `#1C2E22` |
| warning / warning_soft | `#E67700` / `#FFF4E6` | `#FFA94D` / `#33291B` |
| danger / danger_soft | `#E03131` / `#FFF5F5` | `#FF6B6B` / `#341E22` |

Keep the existing token names working (widgets use them); add the new ones.

### File-type colours (one per `core.formats.Category`, same in both themes; soft variant = 12 % alpha on surface)

| Category | Colour | Category | Colour |
|---|---|---|---|
| PDF | `#E03131` red | AUDIO | `#7048E8` violet |
| DOCUMENT | `#1C7ED6` blue | VIDEO | `#AE3EC9` grape |
| PRESENTATION | `#F76707` orange | SUBTITLE | `#1098AD` cyan |
| SPREADSHEET | `#2F9E44` green | DATA | `#F59F00` amber |
| EBOOK | `#5C7CFA` indigo | ARCHIVE | `#9C6644` brown |
| IMAGE | `#D6336C` pink | FONT | `#0CA678` teal |

API: `theme.category_color(category_or_format_id) -> QColor`, and
`theme.file_badge(format_id, size) -> QPixmap/QIcon`: a rounded rectangle (radius ≈ size/5) filled
with the category colour, the upper-cased short extension (`PDF`, `DOCX`, `MP4`, max 4 chars) in
white semibold, auto-fitted. Cached per (id, size, dpr). This badge replaces the generic grey file
glyph everywhere a file or format is shown (queue rows, group headers, target picker, formats
dialog, history, drop-zone chips).

## 3. Icons

Replace the hand-drawn `BUILTIN_ICONS` with a consistent 24 px **line** icon set (1.75–2 px stroke,
round caps), e.g. paths from Lucide (ISC licence — record it in README *Third-party components*).
Needed at least: add-file, add-folder, play/convert, stop, pause, settings, sun/moon/auto (theme),
help, history, log/terminal, trash, retry, open-folder, external, check-circle, alert-triangle,
x-circle, clock, search, chevron-down/right, more, preset/star, pin, info, sparkles, arrow-right,
upload/drop, file, folder, copy. Icons must re-tint on every theme change (dark-mode toolbar icons
are currently black on black — fix that).

## 4. Style

Use **Fusion + a full token-driven QSS** (`resources/styles/app.qss`) instead of relying on the
native `windows11` style, so every standard control matches: push buttons (primary = accent fill
via `[variant="primary"]`, secondary = surface + border, ghost/subtle), tool buttons, line edits,
spin boxes, combo boxes + their popups, check boxes and radio buttons (accent when checked),
tabs, group boxes (as cards with a title), sliders, progress bars (rounded, accent; success/danger
variants), scroll bars (thin, rounded, appear on hover), tables/tree views (no grid, 36–40 px rows,
soft hover, accent_soft selection, sticky header in muted 9 pt caps), menus and menu bar, tool tips,
splitter handles, status bar, dialog button boxes. Keep the dark title bar call. Remove the native
style fallback only if Fusion+QSS covers everything; keep `windows11` selectable via an env var for
debugging.

## 5. Screens

### 5.1 Main window
- **Header bar** (replaces the cluttered toolbar): app mark + "Offline Converter" on the left;
  *Dosya ekle*, *Klasör ekle* (secondary); preset chips (pinned presets as rounded chips with a star);
  on the right: history, settings, theme cycle, help as ghost icon buttons; and the big **primary
  Dönüştür** button (with count: "12 dosyayı dönüştür"), turning into **Durdur** while running.
  The menu bar stays (keyboard users) but can be visually lighter.
- **Empty state / drop zone:** a friendly hero — large upload illustration (drawn with QPainter or an
  SVG), "Dosyaları buraya bırakın", secondary line "veya *dosya seçin* · Ctrl+V", then a row of
  coloured category chips (PDF, Word, PowerPoint, Excel, Görsel, Video, Ses …) as a hint of what it
  handles, then *Ön ayarlar* tiles and *Hızlı araçlar* tiles as cards with icon + title + one-line
  description. While dragging over: accent border + accent_soft fill + "Bırakın" overlay.
- **Queue:** grouped list where each group header is a card row: category-coloured badge, group
  name + count, "→", target combo styled as a pill, backend chip ("PowerPoint · yerel"), and a
  per-group progress summary. File rows: file badge, name (+ muted folder path on hover/tooltip),
  size, arrow, output name, **status pill** (Sırada grey, Çalışıyor accent with inline progress
  bar + %, Bitti green with check, Hata red with message tooltip, İptal grey), duration. Double-click
  / context menu as today. Finished rows offer "Klasörü aç".
- **Summary/status bar:** left: "12 dosya · 8 grup · 541 KB"; centre: overall progress bar with
  "5/12 bitti · 1 hata"; right: backend dots (Word ● PowerPoint ● …) compact, coloured, tooltips;
  log toggle.

### 5.2 Right pane — "Hedef ve seçenekler"
- **Target picker:** clearly titled "Neye dönüştürülsün?"; the suggested targets as a grid of
  selectable tiles (file badge + name, e.g. PDF / DOCX / PNG), plus "Tüm biçimler…" opening the
  searchable list. The current choice is obvious (accent border + check).
- **Options:** section card "Seçenekler" with labelled rows, help text under each option in muted
  9 pt, sensible widgets (segmented buttons for 2–4 choices, sliders with value for quality/CRF,
  spin boxes with units). Empty state: "Bu dönüşümün ayarı yok — doğrudan dönüştürebilirsiniz." with
  an icon, not a blank void.
- **Output:** section card "Nereye kaydedilsin?" with a 3-way segmented control (Aynı klasör /
  Klasör seç / Alt klasör), the path field + browse button only when relevant, the name template
  with a **live example** ("örnek: Rapor (1).pdf"), the conflict policy as a combo with plain-
  language labels, and checkboxes for *klasör yapısını koru*, *bitince klasörü aç*, *ses*.
- Reset / save-as-preset as secondary buttons at the bottom of the options card.

### 5.3 Dialogs
- **Settings:** left navigation list (icon + label) instead of top tabs; each page has a title,
  short description and option rows with help text; Integration page shows each item as a row with
  a toggle switch and live status ("Kurulu" / "Kurulu değil").
- **First run:** a welcome screen — app mark, "Offline Converter'a hoş geldiniz", one line on
  offline privacy, language choice as two big buttons (Türkçe / English), integration as toggle
  rows with one-line explanations, primary "Başla".
- **Formats:** source chooser with file badges; targets as a clean table: target badge + human name,
  quality chip (Yerel / İyi / Temel coloured), what it needs (chips), route shown in plain words
  ("PowerPoint ile PDF'e, ardından PDF'ten Word'e") with the technical route in a tooltip.
- **History:** table with file badges, status pills, relative times, filters (status, type) and
  "Klasörü aç" / "Yeniden dönüştür" actions.
- **Backends:** one card per engine: name, status pill, version, path (muted, copyable), and
  install hint/button text when missing.
- **About / preset editor / job details:** same card language, consistent paddings and buttons.

## 6. Acceptance

- `scripts/screenshots.py` before/after for light+dark; no clipped text, no overlap at 1280×800
  and at the window's minimum size; TR strings (longer) fit.
- Full test suite and ruff pass; GUI tests updated where structure changed (keep objectNames that
  tests use, or update the tests deliberately).
- No new runtime dependency; icons/illustrations are bundled SVG/QPainter (offline).
