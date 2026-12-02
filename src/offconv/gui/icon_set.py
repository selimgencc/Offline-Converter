"""The bundled line icon set (UI refresh v2.1, section 3).

Every entry is the *inner* markup of a 24x24 SVG drawn with a 2 px round-capped stroke and no fill.
The shapes are taken from `Lucide <https://lucide.dev>`_ (ISC licence, see README "Third-party
components"); ``app`` is our own mark.  :func:`svg` wraps an entry into a full document; the theme
tints the rendered pixmap, so the stroke colour here does not matter.

Names are kebab-case.  :data:`ALIASES` keeps the names of the v2.0 hand-drawn set working
(``"add"``, ``"start"``, ``"cancel"``, ``"remove"`` ...).

Lucide licence (ISC), which covers the path data below:

    Copyright (c) for portions of Lucide are held by Cole Bemis 2013-2022 as part of Feather (MIT).
    All other copyright (c) for Lucide are held by Lucide Contributors 2022.

    Permission to use, copy, modify, and/or distribute this software for any purpose with or
    without fee is hereby granted, provided that the above copyright notice and this permission
    notice appear in all copies.

    THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES WITH REGARD TO THIS
    SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL THE
    AUTHOR BE LIABLE FOR ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES
    WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN ACTION OF CONTRACT,
    NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF OR IN CONNECTION WITH THE USE OR
    PERFORMANCE OF THIS SOFTWARE.
"""
from __future__ import annotations

_FILE = ('<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/>'
         '<path d="M14 2v4a2 2 0 0 0 2 2h4"/>')
_FOLDER = ('<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 '
           '7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>')
_CIRCLE = '<circle cx="12" cy="12" r="10"/>'
_RAYS = ('<path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/>'
         '<path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/>'
         '<path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/>')

ICONS: dict[str, str] = {
    # ---- files and folders ------------------------------------------------
    "file": _FILE,
    "file-text": _FILE + '<path d="M10 9H8"/><path d="M16 13H8"/><path d="M16 17H8"/>',
    "add-file": _FILE + '<path d="M9 15h6"/><path d="M12 18v-6"/>',
    "files": ('<path d="M20 7h-3a2 2 0 0 1-2-2V2"/>'
              '<path d="M9 18a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h7l4 4v10a2 2 0 0 1-2 2Z"/>'
              '<path d="M3 7.6v12.8A1.6 1.6 0 0 0 4.6 22h9.8"/>'),
    "folder": _FOLDER,
    "add-folder": _FOLDER + '<path d="M12 10v6"/><path d="M9 13h6"/>',
    "open-folder": ('<path d="m6 14 1.5-2.9A2 2 0 0 1 9.24 10H20a2 2 0 0 1 1.94 2.5l-1.54 6a2 2 0 0 1'
                    '-1.95 1.5H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h3.9a2 2 0 0 1 1.69.9l.81 1.2a2 2 0 0 0'
                    ' 1.67.9H18a2 2 0 0 1 2 2v2"/>'),
    "archive": ('<rect width="20" height="5" x="2" y="3" rx="1"/>'
                '<path d="M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8"/><path d="M10 12h4"/>'),
    "image": ('<rect width="18" height="18" x="3" y="3" rx="2"/><circle cx="9" cy="9" r="2"/>'
              '<path d="m21 15-3.09-3.09a2 2 0 0 0-2.82 0L6 21"/>'),
    "music": '<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>',
    "video": ('<path d="m16 13 5.22 3.48a.5.5 0 0 0 .78-.42V7.87a.5.5 0 0 0-.75-.43L16 10.5"/>'
              '<rect x="2" y="6" width="14" height="12" rx="2"/>'),
    "presentation": ('<path d="M2 3h20"/><path d="M21 3v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V3"/>'
                     '<path d="m7 21 5-5 5 5"/>'),
    "sheet": ('<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M3 9h18"/><path d="M3 15h18"/>'
              '<path d="M9 9v12"/><path d="M15 9v12"/>'),
    "book": ('<path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H19a1 1 0 0 1 1 1v18a1 1 0 0 1-1 1H6.5a1 1 0 0 1'
             ' 0-5H20"/>'),
    "captions": ('<rect width="18" height="14" x="3" y="5" rx="2"/>'
                 '<path d="M7 15h4"/><path d="M15 15h2"/><path d="M7 11h2"/><path d="M13 11h4"/>'),
    "braces": ('<path d="M8 3H7a2 2 0 0 0-2 2v5a2 2 0 0 1-2 2 2 2 0 0 1 2 2v5c0 1.1.9 2 2 2h1"/>'
               '<path d="M16 21h1a2 2 0 0 0 2-2v-5c0-1.1.9-2 2-2a2 2 0 0 1-2-2V5a2 2 0 0 0-2-2h-1"/>'),
    "type": '<path d="M4 7V4h16v3"/><path d="M9 20h6"/><path d="M12 4v16"/>',
    # ---- actions -----------------------------------------------------------
    "play": '<path d="M6 4.5v15a1 1 0 0 0 1.5.86l12-7.5a1 1 0 0 0 0-1.72l-12-7.5A1 1 0 0 0 6 4.5Z"/>',
    "stop": '<rect x="5" y="5" width="14" height="14" rx="2"/>',
    "pause": '<rect x="14" y="4" width="4" height="16" rx="1"/><rect x="6" y="4" width="4" height="16" rx="1"/>',
    "convert": ('<path d="m16 3 4 4-4 4"/><path d="M20 7H4"/><path d="m8 21-4-4 4-4"/>'
                '<path d="M4 17h16"/>'),
    "retry": ('<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/>'
              '<path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/>'),
    "trash": ('<path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/>'
              '<path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/><path d="M10 11v6"/><path d="M14 11v6"/>'),
    "copy": ('<rect width="14" height="14" x="8" y="8" rx="2"/>'
             '<path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>'),
    "save": ('<path d="M15.2 3a2 2 0 0 1 1.4.6l3.8 3.8a2 2 0 0 1 .6 1.4V19a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5'
             'a2 2 0 0 1 2-2z"/><path d="M17 21v-7a1 1 0 0 0-1-1H8a1 1 0 0 0-1 1v7"/>'
             '<path d="M7 3v4a1 1 0 0 0 1 1h7"/>'),
    "pencil": ('<path d="M21.17 6.81a1 1 0 0 0-3.99-3.99L3.84 16.17a2 2 0 0 0-.5.83l-1.32 4.35a.5.5 0 0 0'
               ' .62.62l4.35-1.32a2 2 0 0 0 .83-.5z"/><path d="m15 5 4 4"/>'),
    "upload": ('<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m17 8-5-5-5 5"/>'
               '<path d="M12 3v12"/>'),
    "download": ('<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m7 10 5 5 5-5"/>'
                 '<path d="M12 15V3"/>'),
    "external": ('<path d="M15 3h6v6"/><path d="M10 14 21 3"/>'
                 '<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>'),
    "search": '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
    "filter": '<path d="M22 3H2l8 9.46V19l4 2v-8.54z"/>',
    "plus": '<path d="M5 12h14"/><path d="M12 5v14"/>',
    "minus": '<path d="M5 12h14"/>',
    "x": '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
    "check": '<path d="M20 6 9 17l-5-5"/>',
    "shrink": ('<path d="m15 15 6 6"/><path d="M15 19.8V15h4.8"/><path d="m9 9-6-6"/><path d="M9 4.2V9H4.2"/>'
               '<path d="m15 9 6-6"/><path d="M15 4.2V9h4.8"/><path d="m9 15-6 6"/><path d="M9 19.8V15H4.2"/>'),
    # ---- navigation ----------------------------------------------------------
    "chevron-down": '<path d="m6 9 6 6 6-6"/>',
    "chevron-up": '<path d="m18 15-6-6-6 6"/>',
    "chevron-right": '<path d="m9 18 6-6-6-6"/>',
    "chevron-left": '<path d="m15 18-6-6 6-6"/>',
    "arrow-right": '<path d="M5 12h14"/><path d="m12 5 7 7-7 7"/>',
    "more": '<circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/><circle cx="5" cy="12" r="1"/>',
    # ---- app chrome ----------------------------------------------------------
    "settings": ('<path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08'
                 'a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74'
                 'l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0'
                 ' 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0'
                 'l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2'
                 ' 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1'
                 '-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z"/><circle cx="12" cy="12" r="3"/>'),
    "sliders": ('<path d="M21 4h-7"/><path d="M10 4H3"/><path d="M21 12h-9"/><path d="M8 12H3"/>'
                '<path d="M21 20h-5"/><path d="M12 20H3"/><path d="M14 2v4"/><path d="M8 10v4"/>'
                '<path d="M16 18v4"/>'),
    "sun": '<circle cx="12" cy="12" r="4"/>' + _RAYS,
    "moon": '<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/>',
    "auto": '<path d="M12 8a2.83 2.83 0 0 0 4 4 4 4 0 1 1-4-4"/>' + _RAYS,
    "monitor": ('<rect width="20" height="14" x="2" y="3" rx="2"/><path d="M8 21h8"/>'
                '<path d="M12 17v4"/>'),
    "help": _CIRCLE + '<path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/><path d="M12 17h.01"/>',
    "info": _CIRCLE + '<path d="M12 16v-4"/><path d="M12 8h.01"/>',
    "history": ('<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/>'
                '<path d="M12 7v5l4 2"/>'),
    "log": '<path d="m7 11 2-2-2-2"/><path d="M11 13h4"/><rect width="18" height="18" x="3" y="3" rx="2"/>',
    "terminal": '<path d="m4 17 6-6-6-6"/><path d="M12 19h8"/>',
    "package": ('<path d="M11 21.73a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0'
                'l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73z"/><path d="M12 22V12"/>'
                '<path d="m3.3 7 7.7 4.73a2 2 0 0 0 2 0L20.7 7"/><path d="m7.5 4.27 9 5.15"/>'),
    "layers": ('<path d="M12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0'
               'l8.58-3.9a1 1 0 0 0 0-1.83Z"/><path d="m22 17.65-9.17 4.16a2 2 0 0 1-1.66 0L2 17.65"/>'
               '<path d="m22 12.65-9.17 4.16a2 2 0 0 1-1.66 0L2 12.65"/>'),
    "globe": _CIRCLE + '<path d="M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20"/><path d="M2 12h20"/>',
    "star": ('<path d="M11.53 2.3a.53.53 0 0 1 .95 0l2.31 4.68a2.12 2.12 0 0 0 1.6 1.16l5.16.76a.53.53 0 0'
             ' 1 .3.9l-3.74 3.64a2.12 2.12 0 0 0-.61 1.88l.88 5.14a.53.53 0 0 1-.77.56l-4.62-2.43a2.12'
             ' 2.12 0 0 0-1.97 0L6.4 21.01a.53.53 0 0 1-.77-.56l.88-5.14a2.12 2.12 0 0 0-.61-1.88L2.16'
             ' 9.8a.53.53 0 0 1 .29-.9l5.17-.76a2.12 2.12 0 0 0 1.6-1.16z"/>'),
    "pin": ('<path d="M12 17v5"/><path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0'
            ' 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1'
            ' 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/>'),
    "sparkles": ('<path d="M9.94 15.5A2 2 0 0 0 8.5 14.06l-6.14-1.58a.5.5 0 0 1 0-.96L8.5 9.94A2 2 0 0 0'
                 ' 9.94 8.5l1.58-6.14a.5.5 0 0 1 .96 0L14.06 8.5A2 2 0 0 0 15.5 9.94l6.14 1.58a.5.5 0 0 1'
                 ' 0 .96L15.5 14.06a2 2 0 0 0-1.44 1.44l-1.58 6.14a.5.5 0 0 1-.96 0z"/>'
                 '<path d="M20 3v4"/><path d="M22 5h-4"/><path d="M4 17v2"/><path d="M5 18H3"/>'),
    "keyboard": ('<path d="M10 8h.01"/><path d="M12 12h.01"/><path d="M14 8h.01"/><path d="M16 12h.01"/>'
                 '<path d="M18 8h.01"/><path d="M6 8h.01"/><path d="M7 16h10"/><path d="M8 12h.01"/>'
                 '<rect width="20" height="16" x="2" y="4" rx="2"/>'),
    # ---- states ----------------------------------------------------------------
    "check-circle": _CIRCLE + '<path d="m9 12 2 2 4-4"/>',
    "x-circle": _CIRCLE + '<path d="m15 9-6 6"/><path d="m9 9 6 6"/>',
    "alert-triangle": ('<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/>'
                       '<path d="M12 9v4"/><path d="M12 17h.01"/>'),
    "clock": _CIRCLE + '<path d="M12 6v6l4 2"/>',
    "ban": _CIRCLE + '<path d="m4.9 4.9 14.2 14.2"/>',
    "loader": ('<path d="M12 2v4"/><path d="m16.2 7.8 2.9-2.9"/><path d="M18 12h4"/>'
               '<path d="m16.2 16.2 2.9 2.9"/><path d="M12 18v4"/><path d="m4.9 19.1 2.9-2.9"/>'
               '<path d="M2 12h4"/><path d="m4.9 4.9 2.9 2.9"/>'),
    # ---- the app mark (our own) ------------------------------------------------
    "app": ('<rect x="2.5" y="2.5" width="19" height="19" rx="5"/><path d="M7.5 10h9l-3-3"/>'
            '<path d="M16.5 14h-9l3 3"/>'),
}

# v2.0 names (and a few convenient synonyms) -> icon names.
ALIASES: dict[str, str] = {
    "add": "add-file",
    "start": "play",
    "cancel": "stop",
    "remove": "trash",
    "open": "open-folder",
    "error": "x-circle",
    "warning": "alert-triangle",
    "done": "check-circle",
    "theme": "auto",
    "theme-system": "auto",
    "theme-light": "sun",
    "theme-dark": "moon",
    "preset": "star",
    "drop": "upload",
    "close": "x",
    "backends": "package",
    "presets": "layers",
    "options": "sliders",
    "language": "globe",
    "merge": "files",
    "compress": "shrink",
    "queued": "clock",
    "running": "loader",
    "cancelled": "ban",
}


def resolve(name: str) -> str:
    """The canonical icon name for *name* (aliases followed; unknown names returned unchanged)."""
    return ALIASES.get(name, name)


def names() -> tuple[str, ...]:
    """Every canonical icon name."""
    return tuple(ICONS)


def svg(name: str, color: str = "#000000", stroke_width: float = 2.0) -> bytes | None:
    """A complete SVG document for *name* (``None`` when the set has no such icon)."""
    body = ICONS.get(resolve(name))
    if body is None:
        return None
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none"'
        f' stroke="{color}" stroke-width="{stroke_width:g}" stroke-linecap="round"'
        f' stroke-linejoin="round">{body}</svg>'
    ).encode()
