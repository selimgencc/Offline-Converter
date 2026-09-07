"""Text and markup converters (DESIGN 5.8 plus the text-encoding row of 5.7).

Markdown <-> HTML (markdown-it-py + Pygments), Office text paths without COM
(python-docx / mammoth / markdownify / python-pptx), RTF (striprtf), source code
highlighting and the same-format ``reencode`` operation.

The module also owns the encoding helpers shared by the whole data group
(``detect_encoding`` / ``read_text`` / ``write_text``): every converter that reads
or writes text goes through them so that "auto" detection, the BOM and the
newline policy behave identically everywhere.
"""
from __future__ import annotations

import base64
import codecs
import html as html_lib
import logging
import mimetypes
import re
import unicodedata
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, ClassVar

from offconv import paths
from offconv.core import errors
from offconv.core.converter import (
    Arity,
    Capability,
    ConvertContext,
    Converter,
    ConvertResult,
    Fidelity,
)
from offconv.core.options import OptionSpec, OptionsSchema, make_spec

log = logging.getLogger("offconv.converters.text_markup")

# --------------------------------------------------------------------------- #
# Encodings (shared by data_tabular / data_tree / archives)
# --------------------------------------------------------------------------- #

#: Byte-order marks understood by :func:`detect_encoding`, longest first.
BOMS: tuple[tuple[bytes, str], ...] = (
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)

#: Legacy single-byte candidates tried when the content is not UTF-8.  ``cp1254``
#: comes first on purpose: this is a Turkish desktop application and cp1254 is a
#: superset of cp1252 for everything except six Western typographic letters.
LEGACY_CANDIDATES: tuple[str, ...] = ("cp1254", "cp1252", "iso8859-9", "cp1250", "cp1257", "latin-1")

TURKISH_LETTERS = set("şğüçöıŞĞÜÇÖİâîûÂÎÛ")

ENCODING_CHOICES: tuple[tuple[Any, str], ...] = (
    ("utf-8", "data.opt.output_encoding.utf8"),
    ("utf-8-sig", "data.opt.output_encoding.utf8_bom"),
    ("cp1254", "data.opt.output_encoding.cp1254"),
    ("iso8859-9", "data.opt.output_encoding.iso88599"),
    ("utf-16", "data.opt.output_encoding.utf16"),
)

NEWLINE_CHOICES: tuple[tuple[Any, str], ...] = (
    ("lf", "opt.newline.lf"),
    ("crlf", "opt.newline.crlf"),
)


def data_spec(key: str, type_: str, default: Any, **kw: Any) -> OptionSpec:
    """An option that only exists in the data group: its strings live in the ``data`` i18n fragment."""
    kw.setdefault("label", f"data.opt.{key}")
    kw.setdefault("help", f"data.opt.{key}.help")
    return make_spec(key, type_, default, **kw)


def encoding_spec() -> OptionSpec:
    """Input encoding (``auto`` detects)."""
    return make_spec("encoding", "encoding", "auto")


def output_encoding_spec(default: str = "utf-8") -> OptionSpec:
    """Output encoding; ``utf-8-sig`` writes the BOM Excel expects."""
    return data_spec("output_encoding", "choice", default, choices=ENCODING_CHOICES)


def newline_spec(default: str = "lf") -> OptionSpec:
    return make_spec("newline", "choice", default, choices=NEWLINE_CHOICES, group="advanced")


def fs(path: Path | str) -> Path:
    """The path in the form ``open()`` accepts even when it is longer than 260 characters."""
    return Path(paths.fs_path(path))


def _codec_name(name: str) -> str:
    """Canonical codec name (``utf-8-sig`` is kept because ``codecs.lookup`` folds it to utf-8)."""
    text = (name or "").strip().lower().replace("_", "-")
    if text in ("utf-8-sig", "utf8-sig", "utf-8-bom"):
        return "utf-8-sig"
    try:
        return codecs.lookup(text).name
    except LookupError:
        return text


def _score_text(text: str) -> int:
    """Heuristic quality of a decoded string: Turkish letters help, control characters hurt."""
    score = 0
    for ch in text:
        if ch in TURKISH_LETTERS:
            score += 2
        elif ch in "\r\n\t":
            continue
        elif unicodedata.category(ch) in ("Cc", "Cf", "Co", "Cn"):
            score -= 4
        elif ord(ch) > 0x2000 and unicodedata.category(ch).startswith("L"):
            # letters far outside Latin-1 in a legacy single-byte decode mean the codepage is wrong
            score -= 1
    return score


def detect_encoding(data: bytes, declared: str = "auto") -> str:
    """The encoding of *data*: an explicit *declared* value wins, otherwise BOM -> UTF-8 -> legacy.

    charset-normalizer only ranks the legacy candidates; the final choice is made by
    :func:`_score_text` so that a Turkish cp1254 file is never read as cp1257.
    """
    if declared and declared.lower() != "auto":
        return _codec_name(declared)
    for bom, name in BOMS:
        if data.startswith(bom):
            return name
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    else:
        return "utf-8"
    candidates: list[str] = list(LEGACY_CANDIDATES)
    try:
        from charset_normalizer import from_bytes

        best = from_bytes(bytes(data[:65536])).best()
    except Exception:  # detection is best effort; the candidate list still applies
        best = None
    if best is not None and best.encoding:
        guess = _codec_name(best.encoding)
        if guess not in candidates:
            candidates.insert(0, guess)
    scored: list[tuple[int, int, str]] = []
    for index, name in enumerate(candidates):
        try:
            text = data.decode(name)
        except (UnicodeDecodeError, LookupError):
            continue
        scored.append((_score_text(text), -index, name))
    if not scored:
        return "latin-1"
    scored.sort(reverse=True)
    return scored[0][2]


def read_text(path: Path | str, encoding: str = "auto") -> tuple[str, str]:
    """Read *path* as text; returns ``(text, encoding_used)`` with newlines normalised to ``\\n``."""
    try:
        data = fs(path).read_bytes()
    except OSError as exc:
        raise errors.map_exception(exc) from exc
    name = detect_encoding(data, encoding)
    try:
        text = data.decode(name)
    except (UnicodeDecodeError, LookupError) as exc:
        raise errors.unknown_format(f"{path}: cannot decode as {name}: {exc}") from exc
    if name in ("utf-8", "utf-8-sig") and text.startswith("﻿"):
        text = text[1:]
    return normalize_newlines(text), name


def normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def write_text(path: Path | str, text: str, encoding: str = "utf-8", newline: str = "lf") -> Path:
    """Write *text* with the requested encoding and line ending; returns the path."""
    body = normalize_newlines(text)
    if str(newline).lower() == "crlf":
        body = body.replace("\n", "\r\n")
    target = fs(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        target.write_bytes(body.encode(_codec_name(encoding), errors="replace"))
    except OSError as exc:
        raise errors.map_exception(exc) from exc
    return Path(path)


# --------------------------------------------------------------------------- #
# HTML document shell
# --------------------------------------------------------------------------- #

CSS_THEMES: dict[str, str] = {
    "plain": """
body { font-family: sans-serif; line-height: 1.5; margin: 2em auto; max-width: 46em; padding: 0 1em; }
pre { background: #f5f5f5; padding: .75em; overflow-x: auto; }
code { font-family: Consolas, "Courier New", monospace; }
table { border-collapse: collapse; }
th, td { border: 1px solid #999; padding: .3em .6em; }
img { max-width: 100%; }
""",
    "github": """
body { font-family: -apple-system, "Segoe UI", Helvetica, Arial, sans-serif; line-height: 1.6;
       color: #24292f; margin: 2em auto; max-width: 50em; padding: 0 1.5em; }
h1, h2 { border-bottom: 1px solid #d0d7de; padding-bottom: .3em; }
a { color: #0969da; }
blockquote { border-left: .25em solid #d0d7de; color: #57606a; margin: 0; padding: 0 1em; }
pre { background: #f6f8fa; border-radius: 6px; padding: 1em; overflow-x: auto; }
code { font-family: ui-monospace, Consolas, monospace; font-size: 90%; }
table { border-collapse: collapse; }
th, td { border: 1px solid #d0d7de; padding: .4em .8em; }
tr:nth-child(2n) { background: #f6f8fa; }
img { max-width: 100%; }
""",
    "print": """
@page { size: A4; margin: 20mm; }
body { font-family: "Times New Roman", Georgia, serif; font-size: 11pt; line-height: 1.45; color: #000; }
h1, h2, h3 { page-break-after: avoid; font-family: Arial, sans-serif; }
pre, blockquote, table { page-break-inside: avoid; }
pre { background: #f2f2f2; padding: .6em; }
table { border-collapse: collapse; width: 100%; }
th, td { border: 1px solid #444; padding: .25em .5em; }
img { max-width: 100%; }
""",
}

CSS_THEME_CHOICES: tuple[tuple[Any, str], ...] = (
    ("plain", "data.opt.css_theme.plain"),
    ("github", "data.opt.css_theme.github"),
    ("print", "data.opt.css_theme.print"),
)

_HEADING_RE = re.compile(r"<h([1-6])>(.*?)</h\1>", re.DOTALL | re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")


def html_document(body: str, *, title: str = "", css: str = "", lang: str = "tr") -> str:
    """Wrap an HTML fragment in a standalone UTF-8 document."""
    style = f"<style>{css}</style>\n" if css else ""
    return (
        "<!DOCTYPE html>\n"
        f'<html lang="{html_lib.escape(lang, quote=True)}">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{html_lib.escape(title or 'document')}</title>\n{style}</head>\n<body>\n"
        f"{body}\n</body>\n</html>\n"
    )


def _slug(text: str) -> str:
    plain = _TAG_RE.sub("", text)
    plain = unicodedata.normalize("NFKD", plain)
    slug = re.sub(r"[^\w]+", "-", plain, flags=re.UNICODE).strip("-").lower()
    return slug or "bolum"


def add_heading_ids(body: str) -> tuple[str, list[tuple[int, str, str]]]:
    """Give every heading a unique ``id`` and return ``(html, [(level, id, text)])``."""
    headings: list[tuple[int, str, str]] = []
    used: dict[str, int] = {}

    def repl(match: re.Match[str]) -> str:
        level = int(match.group(1))
        inner = match.group(2)
        base = _slug(inner)
        used[base] = used.get(base, 0) + 1
        anchor = base if used[base] == 1 else f"{base}-{used[base]}"
        headings.append((level, anchor, _TAG_RE.sub("", inner).strip()))
        return f'<h{level} id="{anchor}">{inner}</h{level}>'

    return _HEADING_RE.sub(repl, body), headings


def toc_html(headings: list[tuple[int, str, str]]) -> str:
    """A nested-looking table of contents (flat ``<ul>`` with an indentation class)."""
    if not headings:
        return ""
    items = "\n".join(
        f'<li class="toc-l{level}"><a href="#{anchor}">{html_lib.escape(text)}</a></li>'
        for level, anchor, text in headings
    )
    styles = "".join(f".toc-l{n}{{margin-left:{(n - 1) * 1.2:.1f}em}}" for n in range(1, 7))
    return f'<nav class="toc"><style>{styles}</style>\n<ul>\n{items}\n</ul>\n</nav>\n'


# --------------------------------------------------------------------------- #
# Markdown
# --------------------------------------------------------------------------- #

def _pygments_css(style: str) -> str:
    from pygments.formatters import HtmlFormatter

    return HtmlFormatter(style=style).get_style_defs(".highlight")


def _highlight(code: str, lang: str, _attrs: str = "") -> str:
    from pygments import highlight
    from pygments.formatters import HtmlFormatter
    from pygments.lexers import get_lexer_by_name
    from pygments.util import ClassNotFound

    if not lang:
        return ""
    try:
        lexer = get_lexer_by_name(lang, stripall=False)
    except ClassNotFound:
        return ""
    return highlight(code, lexer, HtmlFormatter(cssclass="highlight"))


def markdown_to_html_body(text: str) -> str:
    """Render CommonMark + tables + strikethrough to an HTML fragment."""
    from markdown_it import MarkdownIt

    md = MarkdownIt("commonmark", {"highlight": _highlight, "typographer": False})
    md.enable(["table", "strikethrough"])
    return md.render(text)


def _embed_images(body: str, base_dir: Path) -> str:
    """Replace ``<img src="relative">`` with data URIs (files that cannot be read are left alone)."""
    def repl(match: re.Match[str]) -> str:
        src = match.group(2)
        if src.startswith(("data:", "http:", "https:", "//")):
            return match.group(0)
        candidate = (base_dir / src).resolve() if not Path(src).is_absolute() else Path(src)
        try:
            data = fs(candidate).read_bytes()
        except OSError:
            return match.group(0)
        mime = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        uri = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
        return f'{match.group(1)}{uri}{match.group(3)}'

    return re.sub(r'(<img\b[^>]*?\bsrc=")([^"]*)(")', repl, body, flags=re.IGNORECASE)


# --------------------------------------------------------------------------- #
# HTML -> text / markdown
# --------------------------------------------------------------------------- #

class _TextExtractor(HTMLParser):
    """Very small HTML -> plain text renderer (block elements become blank lines)."""

    BLOCKS: ClassVar[set[str]] = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "pre",
                                 "blockquote", "table"}
    #: containers whose content is not text (void tags inside them need no entry of their own)
    SKIP: ClassVar[set[str]] = {"script", "style", "head"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self._skip += 1
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)

    def text(self) -> str:
        raw = "".join(self.parts)
        raw = re.sub(r"[ \t]+", " ", raw)
        raw = re.sub(r" *\n *", "\n", raw)
        return re.sub(r"\n{3,}", "\n\n", raw).strip() + "\n"


_BODY_RE = re.compile(r"<body[^>]*>(.*?)</body>", re.DOTALL | re.IGNORECASE)
_DROP_RE = re.compile(r"<(script|style)[^>]*>.*?</>", re.DOTALL | re.IGNORECASE)


def body_fragment(html: str) -> str:
    """The ``<body>`` content without scripts and styles (the whole input when there is no body)."""
    match = _BODY_RE.search(html)
    return _DROP_RE.sub("", match.group(1) if match else html)


def html_to_text(html: str) -> str:
    parser = _TextExtractor()
    parser.feed(body_fragment(html))
    parser.close()
    return parser.text()


def html_to_markdown(html: str, *, strip_images: bool = False, strip_links: bool = False) -> str:
    from markdownify import markdownify

    strip = [tag for tag, drop in (("img", strip_images), ("a", strip_links)) if drop]
    text = markdownify(body_fragment(html), heading_style="ATX", strip=strip or None)
    return re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"


# --------------------------------------------------------------------------- #
# Office text paths (no COM)
# --------------------------------------------------------------------------- #

def docx_to_text(path: Path, *, keep_tables: bool = True) -> str:
    import docx

    document = docx.Document(str(fs(path)))
    lines: list[str] = [p.text for p in document.paragraphs]
    if keep_tables:
        for table in document.tables:
            for row in table.rows:
                lines.append("\t".join(cell.text.replace("\n", " ") for cell in row.cells))
    text = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"


def docx_to_html_body(path: Path) -> tuple[str, list[str]]:
    import mammoth

    with fs(path).open("rb") as handle:
        result = mammoth.convert_to_html(handle)
    return result.value, [str(m) for m in result.messages]


def pptx_to_blocks(path: Path, *, include_notes: bool = True) -> list[dict[str, Any]]:
    """One record per slide: ``{"index", "title", "body": [...], "notes": str}``."""
    from pptx import Presentation

    presentation = Presentation(str(fs(path)))
    slides: list[dict[str, Any]] = []
    for index, slide in enumerate(presentation.slides, start=1):
        title = ""
        body: list[str] = []
        for shape in slide.shapes:
            if not getattr(shape, "has_text_frame", False):
                continue
            text = "\n".join(p.text for p in shape.text_frame.paragraphs).strip()
            if not text:
                continue
            if not title and shape == getattr(slide.shapes, "title", None):
                title = text
            else:
                body.extend(line for line in text.splitlines() if line.strip())
        notes = ""
        if include_notes and slide.has_notes_slide:
            notes = (slide.notes_slide.notes_text_frame.text or "").strip()
        slides.append({"index": index, "title": title, "body": body, "notes": notes})
    return slides


# --------------------------------------------------------------------------- #
# Capabilities
# --------------------------------------------------------------------------- #

CODE_FORMATS: tuple[str, ...] = ("py", "js", "css", "sql", "c", "cpp", "java", "cs", "go", "rs", "sh", "ps1")
TEXT_FORMATS: tuple[str, ...] = (
    "txt", "log", "md", "html", "csv", "tsv", "json", "jsonl", "yaml", "xml", "toml", "ini", *CODE_FORMATS,
)


def _reencode_caps() -> tuple[Capability, ...]:
    return tuple(
        Capability(frozenset({fid}), fid, op="reencode", arity=Arity.ONE_TO_ONE, fidelity=Fidelity.NATIVE,
                   lane="io", timeout_s=120)
        for fid in TEXT_FORMATS
    )


class TextMarkupConverter(Converter):
    """Markdown/HTML/plain-text conversions and the text re-encoding operation."""

    id = "text_markup"
    name = "data.conv.markup"

    capabilities = (
        # markdown / html / plain text ------------------------------------
        Capability(frozenset({"md"}), "html", hub=True, fidelity=Fidelity.NATIVE, priority=10, timeout_s=120),
        Capability(frozenset({"txt", "log"}), "html", hub=True, fidelity=Fidelity.GOOD, timeout_s=120),
        Capability(frozenset(CODE_FORMATS), "html", hub=True, fidelity=Fidelity.GOOD, timeout_s=120),
        Capability(frozenset({"html"}), "md", fidelity=Fidelity.GOOD, timeout_s=120),
        Capability(frozenset({"html", "md"}), "txt", fidelity=Fidelity.GOOD, timeout_s=120),
        # office text paths without COM -----------------------------------
        Capability(frozenset({"docx", "docm", "dotx"}), "txt", fidelity=Fidelity.GOOD, timeout_s=180),
        Capability(frozenset({"docx", "docm", "dotx"}), "html", hub=True, fidelity=Fidelity.GOOD, timeout_s=180),
        Capability(frozenset({"docx", "docm", "dotx"}), "md", fidelity=Fidelity.GOOD, timeout_s=180),
        Capability(frozenset({"pptx", "pptm", "ppsx", "potx"}), "txt", fidelity=Fidelity.GOOD, timeout_s=180),
        Capability(frozenset({"pptx", "pptm", "ppsx", "potx"}), "md", fidelity=Fidelity.GOOD, timeout_s=180),
        Capability(frozenset({"rtf"}), "txt", fidelity=Fidelity.GOOD, timeout_s=120),
        # same-format re-encoding -----------------------------------------
        *_reencode_caps(),
    )

    options = OptionsSchema([
        data_spec("css_theme", "choice", "plain", choices=CSS_THEME_CHOICES),
        data_spec("title", "str", ""),
        data_spec("toc", "bool", False),
        data_spec("embed_images", "bool", False),
        data_spec("strip_images", "bool", False, group="advanced"),
        data_spec("strip_links", "bool", False, group="advanced"),
        data_spec("keep_tables", "bool", True, group="advanced"),
        data_spec("include_notes", "bool", True),
        data_spec("linenos", "bool", False, group="advanced"),
        data_spec("pygments_style", "str", "default", group="advanced"),
        encoding_spec(),
        output_encoding_spec(),
        newline_spec(),
    ])

    chain_options = OptionsSchema([
        data_spec("css_theme", "choice", "plain", choices=CSS_THEME_CHOICES),
        data_spec("toc", "bool", False),
        data_spec("embed_images", "bool", False),
    ])

    # ------------------------------------------------------------------ api
    def convert(self, ctx: ConvertContext, inputs: list[Path], target: str, op: str | None,
                opts: dict[str, Any]) -> ConvertResult:
        source = Path(inputs[0])
        out = Path(ctx.temp_output(ctx.planned_outputs[0]))
        ctx.check_cancel()
        ctx.progress(0.05, "")
        if op == "reencode":
            return self._reencode(ctx, source, out, opts)
        fmt = self._source_format(source)
        if target == "html":
            return self._to_html(ctx, source, out, fmt, opts)
        if target == "md":
            return self._to_markdown(ctx, source, out, fmt, opts)
        if target == "txt":
            return self._to_text(ctx, source, out, fmt, opts)
        raise errors.no_route(fmt, target, op)

    # -------------------------------------------------------------- helpers
    @staticmethod
    def _source_format(path: Path) -> str:
        from offconv.core import formats as F

        fmt = F.by_extension(path)
        return fmt.id if fmt is not None else "txt"

    def _css(self, opts: dict[str, Any], *, with_code: bool = False) -> str:
        css = CSS_THEMES.get(str(opts.get("css_theme") or "plain"), CSS_THEMES["plain"])
        if with_code:
            try:
                css += "\n" + _pygments_css(str(opts.get("pygments_style") or "default"))
            except Exception as exc:  # an unknown Pygments style must not fail the conversion
                log.debug("pygments style unavailable: %s", exc)
        return css

    @staticmethod
    def _title_from(body: str, opts: dict[str, Any], fallback: Path) -> str:
        title = str(opts.get("title") or "").strip()
        if title:
            return title
        match = re.search(r"<h1[^>]*>(.*?)</h1>", body, re.DOTALL | re.IGNORECASE)
        if match:
            return _TAG_RE.sub("", match.group(1)).strip()
        return fallback.stem

    # ------------------------------------------------------------ reencode
    def _reencode(self, ctx: ConvertContext, source: Path, out: Path, opts: dict[str, Any]) -> ConvertResult:
        text, used = read_text(source, str(opts.get("encoding") or "auto"))
        ctx.progress(0.6, "")
        encoding = str(opts.get("output_encoding") or "utf-8")
        write_text(out, text, encoding, str(opts.get("newline") or "lf"))
        ctx.progress(1.0, "")
        return ConvertResult([out], info={"encoding_in": used, "encoding": encoding,
                                          "characters": len(text)})

    # ---------------------------------------------------------------- html
    def _to_html(self, ctx: ConvertContext, source: Path, out: Path, fmt: str,
                 opts: dict[str, Any]) -> ConvertResult:
        warnings: list[str] = []
        code_css = False
        if fmt == "md":
            text, _ = read_text(source, str(opts.get("encoding") or "auto"))
            body = markdown_to_html_body(text)
            code_css = True
        elif fmt in ("docx", "docm", "dotx"):
            body, messages = docx_to_html_body(source)
            warnings.extend(messages[:3])
        elif fmt in CODE_FORMATS or fmt in ("txt", "log"):
            body = self._code_html(source, fmt, opts)
            code_css = True
        else:
            text, _ = read_text(source, str(opts.get("encoding") or "auto"))
            body = f"<pre>{html_lib.escape(text)}</pre>"
        ctx.check_cancel()
        ctx.progress(0.6, "")
        body, headings = add_heading_ids(body)
        if opts.get("toc"):
            body = toc_html(headings) + body
        if opts.get("embed_images"):
            body = _embed_images(body, source.parent)
        document = html_document(body, title=self._title_from(body, opts, source),
                                 css=self._css(opts, with_code=code_css))
        write_text(out, document, "utf-8", str(opts.get("newline") or "lf"))
        ctx.progress(1.0, "")
        return ConvertResult([out], warnings=warnings,
                             info={"headings": len(headings), "encoding": "utf-8"})

    def _code_html(self, source: Path, fmt: str, opts: dict[str, Any]) -> str:
        from pygments import highlight
        from pygments.formatters import HtmlFormatter
        from pygments.lexers import TextLexer, get_lexer_for_filename
        from pygments.util import ClassNotFound

        text, _ = read_text(source, str(opts.get("encoding") or "auto"))
        if fmt in ("txt", "log"):
            lexer = TextLexer()
        else:
            try:
                lexer = get_lexer_for_filename(source.name, text)
            except ClassNotFound:
                lexer = TextLexer()
        formatter = HtmlFormatter(cssclass="highlight", linenos="table" if opts.get("linenos") else False)
        return highlight(text, lexer, formatter)

    # ------------------------------------------------------------ markdown
    def _to_markdown(self, ctx: ConvertContext, source: Path, out: Path, fmt: str,
                     opts: dict[str, Any]) -> ConvertResult:
        warnings: list[str] = []
        if fmt == "html":
            text, _ = read_text(source, str(opts.get("encoding") or "auto"))
            body = html_to_markdown(text, strip_images=bool(opts.get("strip_images")),
                                    strip_links=bool(opts.get("strip_links")))
        elif fmt in ("docx", "docm", "dotx"):
            html_body, messages = docx_to_html_body(source)
            warnings.extend(messages[:3])
            body = html_to_markdown(html_body, strip_images=bool(opts.get("strip_images")),
                                    strip_links=bool(opts.get("strip_links")))
        elif fmt in ("pptx", "pptm", "ppsx", "potx"):
            body = self._pptx_markdown(source, opts)
        else:
            raise errors.no_route(fmt, "md")
        ctx.progress(0.8, "")
        encoding = str(opts.get("output_encoding") or "utf-8")
        write_text(out, body, encoding, str(opts.get("newline") or "lf"))
        ctx.progress(1.0, "")
        return ConvertResult([out], warnings=warnings,
                             info={"characters": len(body), "encoding": encoding})

    @staticmethod
    def _pptx_markdown(source: Path, opts: dict[str, Any]) -> str:
        slides = pptx_to_blocks(source, include_notes=bool(opts.get("include_notes", True)))
        parts: list[str] = []
        for slide in slides:
            title = slide["title"] or f"Slayt {slide['index']}"
            parts.append(f"## {title}")
            parts.extend(f"- {line}" for line in slide["body"])
            if slide["notes"]:
                parts.append("")
                parts.append("> " + slide["notes"].replace("\n", "\n> "))
            parts.append("")
        return "\n".join(parts).strip() + "\n"

    # ---------------------------------------------------------------- text
    def _to_text(self, ctx: ConvertContext, source: Path, out: Path, fmt: str,
                 opts: dict[str, Any]) -> ConvertResult:
        if fmt == "html":
            raw, _ = read_text(source, str(opts.get("encoding") or "auto"))
            body = html_to_text(raw)
        elif fmt == "md":
            raw, _ = read_text(source, str(opts.get("encoding") or "auto"))
            body = html_to_text(markdown_to_html_body(raw))
        elif fmt in ("docx", "docm", "dotx"):
            body = docx_to_text(source, keep_tables=bool(opts.get("keep_tables", True)))
        elif fmt in ("pptx", "pptm", "ppsx", "potx"):
            body = self._pptx_text(source, opts)
        elif fmt == "rtf":
            body = self._rtf_text(source, opts)
        else:
            body, _ = read_text(source, str(opts.get("encoding") or "auto"))
        ctx.progress(0.8, "")
        encoding = str(opts.get("output_encoding") or "utf-8")
        write_text(out, body, encoding, str(opts.get("newline") or "lf"))
        ctx.progress(1.0, "")
        return ConvertResult([out], info={"characters": len(body), "encoding": encoding})

    @staticmethod
    def _pptx_text(source: Path, opts: dict[str, Any]) -> str:
        slides = pptx_to_blocks(source, include_notes=bool(opts.get("include_notes", True)))
        parts: list[str] = []
        for slide in slides:
            if slide["title"]:
                parts.append(slide["title"])
            parts.extend(slide["body"])
            if slide["notes"]:
                parts.append(slide["notes"])
            parts.append("")
        return "\n".join(parts).strip() + "\n"

    @staticmethod
    def _rtf_text(source: Path, opts: dict[str, Any]) -> str:
        from striprtf.striprtf import rtf_to_text

        raw, _ = read_text(source, str(opts.get("encoding") or "auto"))
        text = rtf_to_text(raw, errors="ignore")
        return re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"


CONVERTERS: list[type[Converter]] = [TextMarkupConverter]
