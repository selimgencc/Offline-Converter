"""Archive converters (DESIGN 5.9): create, extract and repack.

Creation uses ``zipfile`` / ``tarfile`` / ``py7zr``; extraction uses the same readers
plus the Windows ``bsdtar`` backend for the formats no bundled Python reader covers
(rar, cbr, iso, cab, tar.zst).  Every extracted entry goes through
:func:`safe_member_path` (the zip-slip guard) and, for legacy zip entries, through
:func:`repair_name` (cp437 -> utf-8 / cp857 / cp1254).
"""
from __future__ import annotations

import bz2
import fnmatch
import gzip
import logging
import lzma
import re
import shutil
import tarfile
import zipfile
from collections.abc import Iterable, Iterator
from pathlib import Path, PurePosixPath
from typing import Any

from offconv.backends import bsdtar
from offconv.converters.text_markup import data_spec, fs
from offconv.core import errors
from offconv.core import formats as F
from offconv.core.converter import (
    Arity,
    Capability,
    ConvertContext,
    Converter,
    ConvertResult,
    Fidelity,
)
from offconv.core.formats import FOLDER
from offconv.core.naming import OutputPlan, PlanContext
from offconv.core.options import OptionsSchema, make_spec

log = logging.getLogger("offconv.converters.archives")

#: Archives created by this converter.
CREATE_TARGETS: tuple[str, ...] = ("zip", "7z", "tar", "tar.gz", "tar.bz2", "tar.xz")
#: Repack targets (``cbz`` is the hub that makes ``cbr -> pdf`` work).
REPACK_TARGETS: tuple[str, ...] = (*CREATE_TARGETS, "cbz")

#: Archives read with the standard library.
PY_READ: tuple[str, ...] = ("zip", "jar", "apk", "cbz", "tar", "tar.gz", "tar.bz2", "tar.xz",
                            "gz", "bz2", "xz")
SEVENZ_READ: tuple[str, ...] = ("7z",)
#: Archives that need ``C:\\Windows\\System32\\tar.exe``.
BSDTAR_READ: tuple[str, ...] = ("rar", "cbr", "iso", "cab", "tar.zst", "zst")
ARCHIVE_FORMATS: frozenset[str] = frozenset(PY_READ + SEVENZ_READ + BSDTAR_READ)

#: Single-file compressors (no member list).
SINGLE_FILE: dict[str, Any] = {"gz": gzip.open, "bz2": bz2.open, "xz": lzma.open}

TAR_MODES: dict[str, str] = {"tar": "w", "tar.gz": "w:gz", "tar.bz2": "w:bz2", "tar.xz": "w:xz"}
TAR_READ_MODES: dict[str, str] = {"tar": "r:", "tar.gz": "r:gz", "tar.bz2": "r:bz2", "tar.xz": "r:xz"}

METHOD_CHOICES: tuple[tuple[Any, str], ...] = (
    ("store", "data.opt.method.store"),
    ("deflate", "data.opt.method.deflate"),
    ("bzip2", "data.opt.method.bzip2"),
    ("lzma", "data.opt.method.lzma"),
)
_ZIP_METHODS = {"store": zipfile.ZIP_STORED, "deflate": zipfile.ZIP_DEFLATED,
                "bzip2": zipfile.ZIP_BZIP2, "lzma": zipfile.ZIP_LZMA}

ROOT_MODE_CHOICES: tuple[tuple[Any, str], ...] = (
    ("common", "data.opt.root_mode.common"),
    ("each", "data.opt.root_mode.each"),
    ("none", "data.opt.root_mode.none"),
)

INTO_CHOICES: tuple[tuple[Any, str], ...] = (
    ("subfolder", "data.opt.into.subfolder"),
    ("here", "data.opt.into.here"),
)

_DRIVE_RE = re.compile(r"^[A-Za-z]:")


# --------------------------------------------------------------------------- #
# Entry names
# --------------------------------------------------------------------------- #

def safe_member_path(name: str) -> PurePosixPath:
    """The zip-slip guard: reject absolute, drive-qualified and ``..`` entry names."""
    clean = str(name).replace("\\", "/").strip()
    if not clean or clean in (".", "/"):
        raise errors.generic(detail=f"unsafe archive entry (empty name): {name!r}")
    if clean.startswith(("/", "//")) or _DRIVE_RE.match(clean):
        raise errors.generic(detail=f"unsafe archive entry (absolute path): {name!r}")
    parts = [part for part in clean.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise errors.generic(detail=f"unsafe archive entry (escapes the target folder): {name!r}")
    if not parts:
        raise errors.generic(detail=f"unsafe archive entry: {name!r}")
    return PurePosixPath(*parts)


def repair_name(name: str, *, utf8_flag: bool) -> str:
    """Repair a legacy (cp437) zip entry name: try utf-8, then cp857 / cp1254."""
    if utf8_flag:
        return name
    try:
        raw = name.encode("cp437")
    except UnicodeEncodeError:
        return name
    for codec in ("utf-8", "cp857", "cp1254"):
        try:
            repaired = raw.decode(codec)
        except UnicodeDecodeError:
            continue
        if codec == "utf-8" or any(ch.isalpha() and ord(ch) > 127 for ch in repaired):
            return repaired
    return name


def _repair_tar_name(name: str) -> str:
    """``tarfile`` decodes names with surrogateescape; map the raw bytes back to a real codec."""
    try:
        raw = name.encode("utf-8", errors="surrogateescape")
    except UnicodeEncodeError:
        return name
    if all(byte < 0x80 for byte in raw):
        return name
    for codec in ("utf-8", "cp437", "cp1254"):
        try:
            return raw.decode(codec)
        except UnicodeDecodeError:
            continue
    return name


def _matches(patterns: str, name: str) -> bool:
    for pattern in (p.strip() for p in str(patterns or "").split(",")):
        if not pattern:
            continue
        if fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(PurePosixPath(name).name, pattern):
            return True
    return False


def _filtered(name: str, opts: dict[str, Any]) -> bool:
    include = str(opts.get("include") or "")
    exclude = str(opts.get("exclude") or "")
    if include and not _matches(include, name):
        return False
    return not (exclude and _matches(exclude, name))


# --------------------------------------------------------------------------- #
# Collecting inputs
# --------------------------------------------------------------------------- #

def _walk(folder: Path) -> Iterator[Path]:
    for entry in sorted(fs(folder).rglob("*")):
        if entry.is_file():
            yield entry


def collect_members(inputs: list[Path], opts: dict[str, Any]) -> list[tuple[Path, str]]:
    """``[(file on disk, name inside the archive)]`` honouring ``root_mode`` and the globs."""
    mode = str(opts.get("root_mode") or "common")
    paths = [Path(p) for p in inputs]
    common: Path | None = None
    if mode == "common":
        parents = [p.parent for p in paths]
        try:
            common = Path(*Path(parents[0]).parts) if len(parents) == 1 else Path(
                *_common_parts([Path(p).resolve() for p in parents]))
        except (ValueError, OSError):
            common = None
    members: list[tuple[Path, str]] = []
    for item in paths:
        if fs(item).is_dir():
            for file in _walk(item):
                members.append((file, _arcname(file, item, common, mode, folder=item)))
        else:
            members.append((item, _arcname(item, item.parent, common, mode, folder=None)))
    seen: set[str] = set()
    result: list[tuple[Path, str]] = []
    for path, name in members:
        if not _filtered(name, opts):
            continue
        unique = name
        counter = 2
        while unique.lower() in seen:
            stem = PurePosixPath(name)
            unique = f"{stem.parent}/{stem.stem}_{counter}{stem.suffix}".lstrip("./")
            counter += 1
        seen.add(unique.lower())
        result.append((path, unique))
    return result


def _common_parts(paths: list[Path]) -> list[str]:
    parts = [list(p.parts) for p in paths]
    shared: list[str] = []
    for index in range(min(len(p) for p in parts)):
        current = parts[0][index]
        if all(p[index].lower() == current.lower() for p in parts):
            shared.append(current)
        else:
            break
    if not shared:
        raise ValueError("no common root")
    return shared


def _arcname(file: Path, base: Path, common: Path | None, mode: str, folder: Path | None) -> str:
    if mode == "none":
        return file.name
    root = common if (mode == "common" and common is not None) else (
        folder.parent if folder is not None else base)
    try:
        relative = Path(file).resolve().relative_to(Path(root).resolve())
    except (ValueError, OSError):
        relative = Path(file.name)
    return relative.as_posix()


# --------------------------------------------------------------------------- #
# Creation
# --------------------------------------------------------------------------- #

def create_archive(members: list[tuple[Path, str]], out: Path, target: str, opts: dict[str, Any],
                   ctx: ConvertContext | None = None) -> Path:
    """Write *members* into a new archive of format *target*."""
    if target in ("zip", "cbz"):
        return _create_zip(members, out, opts, ctx)
    if target == "7z":
        return _create_7z(members, out, opts, ctx)
    if target in TAR_MODES:
        return _create_tar(members, out, target, opts, ctx)
    raise errors.generic(detail=f"{target} archives cannot be created")


def _progress(ctx: ConvertContext | None, index: int, total: int, name: str = "") -> None:
    if ctx is not None:
        ctx.check_cancel()
        ctx.progress(min(0.99, index / max(total, 1)), name)


def _create_zip(members: list[tuple[Path, str]], out: Path, opts: dict[str, Any],
                ctx: ConvertContext | None) -> Path:
    level = int(opts.get("level", 6))
    method = str(opts.get("method") or "deflate")
    compression = _ZIP_METHODS.get(method, zipfile.ZIP_DEFLATED)
    if level == 0:
        compression = zipfile.ZIP_STORED
    preserve = bool(opts.get("preserve_mtime", True))
    kwargs: dict[str, Any] = {}
    if compression in (zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2) and level > 0:
        kwargs["compresslevel"] = level
    with zipfile.ZipFile(str(fs(out)), "w", compression, **kwargs) as archive:
        for index, (path, name) in enumerate(members, start=1):
            _progress(ctx, index, len(members), name)
            if preserve:
                info = zipfile.ZipInfo.from_file(str(fs(path)), name)
            else:
                info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = compression
            with fs(path).open("rb") as handle:
                archive.writestr(info, handle.read())
    return out


def _create_7z(members: list[tuple[Path, str]], out: Path, opts: dict[str, Any],
               ctx: ConvertContext | None) -> Path:
    py7zr = _require_py7zr()
    level = max(0, min(9, int(opts.get("level", 6))))
    password = str(opts.get("password") or "") or None
    filters: list[dict[str, int]] = [{"id": py7zr.FILTER_LZMA2, "preset": level}]
    if password:
        filters.append({"id": py7zr.FILTER_CRYPTO_AES256_SHA256})
    try:
        with py7zr.SevenZipFile(str(fs(out)), "w", filters=filters, password=password,
                                header_encryption=bool(password)) as archive:
            for index, (path, name) in enumerate(members, start=1):
                _progress(ctx, index, len(members), name)
                archive.write(str(fs(path)), arcname=name)
    except OSError as exc:
        raise errors.map_exception(exc) from exc
    return out


def _create_tar(members: list[tuple[Path, str]], out: Path, target: str, opts: dict[str, Any],
                ctx: ConvertContext | None) -> Path:
    level = max(0, min(9, int(opts.get("level", 6))))
    preserve = bool(opts.get("preserve_mtime", True))
    mode = TAR_MODES[target]
    kwargs: dict[str, Any] = {}
    if target in ("tar.gz", "tar.bz2"):
        kwargs["compresslevel"] = max(1, level)
    elif target == "tar.xz":
        kwargs["preset"] = level
    with tarfile.open(str(fs(out)), mode, **kwargs) as archive:  # type: ignore[call-overload]
        for index, (path, name) in enumerate(members, start=1):
            _progress(ctx, index, len(members), name)
            info = archive.gettarinfo(str(fs(path)), arcname=name)
            if not preserve:
                info.mtime = 0
            info.uname = info.gname = ""
            with fs(path).open("rb") as handle:
                archive.addfile(info, handle)
    return out


def _require_py7zr() -> Any:
    try:
        import py7zr
    except ImportError as exc:
        raise errors.backend_missing("py7zr") from exc
    return py7zr


# --------------------------------------------------------------------------- #
# Extraction
# --------------------------------------------------------------------------- #

def extract_archive(source: Path, fmt: str, dest: Path, opts: dict[str, Any],
                    ctx: ConvertContext | None = None) -> list[Path]:
    """Extract *source* into *dest*; returns the extracted files (folders are implicit)."""
    dest = fs(dest)
    dest.mkdir(parents=True, exist_ok=True)
    if fmt in ("zip", "jar", "apk", "cbz"):
        _extract_zip(source, dest, opts, ctx)
    elif fmt == "7z":
        _extract_7z(source, dest, opts, ctx)
    elif fmt in TAR_READ_MODES:
        _extract_tar(source, dest, fmt, opts, ctx)
    elif fmt in SINGLE_FILE:
        _extract_single(source, dest, fmt, opts, ctx)
    elif fmt in BSDTAR_READ:
        bsdtar.extract(fs(source), dest, cancel=ctx.cancel if ctx is not None else None)
    else:
        raise errors.generic(detail=f"{fmt} archives cannot be extracted")
    if opts.get("flatten_root", True):
        _flatten_single_root(dest)
    return sorted(p for p in dest.rglob("*") if p.is_file())


def _extract_zip(source: Path, dest: Path, opts: dict[str, Any], ctx: ConvertContext | None) -> None:
    password = str(opts.get("password") or "")
    try:
        with zipfile.ZipFile(str(fs(source))) as archive:
            if password:
                archive.setpassword(password.encode("utf-8"))
            infos = archive.infolist()
            for index, info in enumerate(infos, start=1):
                _progress(ctx, index, len(infos), info.filename)
                name = repair_name(info.filename, utf8_flag=bool(info.flag_bits & 0x800))
                if info.is_dir():
                    (dest / safe_member_path(name)).mkdir(parents=True, exist_ok=True)
                    continue
                target = dest / safe_member_path(name)
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as src, target.open("wb") as out:
                    shutil.copyfileobj(src, out)
    except RuntimeError as exc:                      # wrong or missing zip password
        if "password" in str(exc).lower():
            raise errors.archive_password(f"{source}: {exc}") from exc
        raise errors.generic(detail=f"{source}: {exc}") from exc
    except zipfile.BadZipFile as exc:
        raise errors.unknown_format(f"{source}: not a readable zip archive: {exc}") from exc


def _extract_7z(source: Path, dest: Path, opts: dict[str, Any], ctx: ConvertContext | None) -> None:
    py7zr = _require_py7zr()
    password = str(opts.get("password") or "") or None
    try:
        with py7zr.SevenZipFile(str(fs(source)), "r", password=password) as archive:
            for name in archive.getnames():
                safe_member_path(name)               # guard before anything is written
            if ctx is not None:
                ctx.check_cancel()
                ctx.progress(None, source.name)
            archive.extractall(path=str(dest))
    except py7zr.exceptions.PasswordRequired as exc:
        raise errors.archive_password(f"{source}: {exc}") from exc
    except py7zr.exceptions.Bad7zFile as exc:
        raise errors.unknown_format(f"{source}: not a readable 7z archive: {exc}") from exc
    except lzma.LZMAError as exc:                    # wrong password decrypts to garbage
        raise errors.archive_password(f"{source}: {exc}") from exc


def _extract_tar(source: Path, dest: Path, fmt: str, opts: dict[str, Any],
                 ctx: ConvertContext | None) -> None:
    try:
        with tarfile.open(str(fs(source)), TAR_READ_MODES[fmt]) as archive:
            members = archive.getmembers()
            for index, member in enumerate(members, start=1):
                _progress(ctx, index, len(members), member.name)
                name = _repair_tar_name(member.name)
                relative = safe_member_path(name)
                if member.isdir():
                    (dest / relative).mkdir(parents=True, exist_ok=True)
                    continue
                if not member.isfile():
                    continue                          # links and devices are skipped on Windows
                target = dest / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                extracted = archive.extractfile(member)
                if extracted is None:
                    continue
                with extracted, target.open("wb") as out:
                    shutil.copyfileobj(extracted, out)
    except tarfile.TarError as exc:
        raise errors.unknown_format(f"{source}: not a readable tar archive: {exc}") from exc


def _extract_single(source: Path, dest: Path, fmt: str, opts: dict[str, Any],
                    ctx: ConvertContext | None) -> None:
    """``.gz`` / ``.bz2`` / ``.xz``: one file (or a tar, which is unpacked in turn)."""
    opener = SINGLE_FILE[fmt]
    inner = F.strip_known_suffix(Path(source).name) or "data"
    staging = dest / inner
    staging.parent.mkdir(parents=True, exist_ok=True)
    if ctx is not None:
        ctx.check_cancel()
        ctx.progress(None, source.name)
    try:
        with opener(str(fs(source)), "rb") as src, staging.open("wb") as out:
            shutil.copyfileobj(src, out)
    except (OSError, EOFError, lzma.LZMAError) as exc:
        raise errors.unknown_format(f"{source}: cannot decompress: {exc}") from exc
    if tarfile.is_tarfile(str(staging)):
        with tarfile.open(str(staging)) as archive:
            for member in archive.getmembers():
                relative = safe_member_path(_repair_tar_name(member.name))
                if member.isdir():
                    (dest / relative).mkdir(parents=True, exist_ok=True)
                elif member.isfile():
                    target = dest / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    extracted = archive.extractfile(member)
                    if extracted is not None:
                        with extracted, target.open("wb") as out:
                            shutil.copyfileobj(extracted, out)
        staging.unlink(missing_ok=True)


def _flatten_single_root(dest: Path) -> None:
    """``archive/only-folder/*`` -> ``archive/*`` when the archive has exactly one top-level folder."""
    entries = list(dest.iterdir())
    if len(entries) != 1 or not entries[0].is_dir():
        return
    root = entries[0]
    for child in list(root.iterdir()):
        target = dest / child.name
        if target.exists():
            return
        shutil.move(str(child), str(target))
    try:
        root.rmdir()
    except OSError as exc:
        log.debug("cannot remove the flattened root %s: %s", root, exc)


def _collect_dir(root: Path) -> list[tuple[Path, str]]:
    return [(path, path.relative_to(root).as_posix()) for path in sorted(fs(root).rglob("*")) if path.is_file()]


# --------------------------------------------------------------------------- #
# Capabilities
# --------------------------------------------------------------------------- #

def _create_sources() -> frozenset[str]:
    """Every non-archive format plus the folder pseudo-format."""
    return frozenset({fid for fid in F.all_ids() if fid not in ARCHIVE_FORMATS} | {FOLDER})


def _requires(sources: Iterable[str], target: str) -> tuple[str, ...]:
    needs: set[str] = set()
    if any(src in BSDTAR_READ for src in sources):
        needs.add("bsdtar")
    if any(src in SEVENZ_READ for src in sources) or target == "7z":
        needs.add("py7zr")
    return tuple(sorted(needs))


def _capabilities() -> tuple[Capability, ...]:
    caps: list[Capability] = []
    create_sources = _create_sources()
    for target in CREATE_TARGETS:
        caps.append(Capability(create_sources, target, arity=Arity.MANY_TO_ONE,
                               requires=_requires((), target), fidelity=Fidelity.NATIVE, lane="io",
                               timeout_s=1800))
    for group in (PY_READ, SEVENZ_READ, BSDTAR_READ):
        caps.append(Capability(frozenset(group), FOLDER, op="extract", arity=Arity.ONE_TO_MANY,
                               requires=_requires(group, FOLDER), fidelity=Fidelity.NATIVE, lane="io",
                               timeout_s=1800))
        for target in REPACK_TARGETS:
            sources = frozenset(group) - {target}
            if not sources:
                continue
            caps.append(Capability(sources, target, requires=_requires(group, target),
                                   fidelity=Fidelity.NATIVE, hub=target == "cbz", lane="io",
                                   timeout_s=1800))
    return tuple(caps)


class ArchivesConverter(Converter):
    """Create, extract and repack archives."""

    id = "archives"
    name = "data.conv.archives"
    capabilities = _capabilities()

    options = OptionsSchema([
        make_spec("level", "int", 6, min=0, max=9),
        make_spec("password", "str", ""),
        data_spec("into", "choice", "subfolder", choices=INTO_CHOICES),
        data_spec("flatten_root", "bool", True),
        data_spec("method", "choice", "deflate", choices=METHOD_CHOICES, group="advanced"),
        data_spec("root_mode", "choice", "common", choices=ROOT_MODE_CHOICES, group="advanced"),
        data_spec("include", "str", "", group="advanced"),
        data_spec("exclude", "str", "", group="advanced"),
        data_spec("preserve_mtime", "bool", True, group="advanced"),
        data_spec("per_input", "bool", False, group="advanced"),
    ])

    # ------------------------------------------------------------- planning
    def output_plan(self, ctx_plan: PlanContext) -> OutputPlan:
        """``extract`` lands in ``{stem}/`` (or the destination folder itself); ``per_input`` fans out."""
        policy = ctx_plan.policy
        if ctx_plan.op == "extract":
            if str(ctx_plan.options.get("into") or "subfolder") == "here":
                from offconv.core import naming

                dest = naming.destination_dir(ctx_plan.inputs[0], policy,
                                              ctx_plan.roots[0] if ctx_plan.roots else None)
                fields = naming.template_fields(ctx_plan.inputs, ctx_plan.target,
                                                source_format=ctx_plan.source_format,
                                                preset=ctx_plan.preset_id, n=ctx_plan.job_index)
                return OutputPlan((dest,), Arity.ONE_TO_MANY, directory=dest,
                                  file_template="{stem}_{index:03d}", extension="", fields=fields)
            ctx_plan.policy = policy.with_overrides(multi_template="{stem}/{stem}_{index:03d}")
            return ctx_plan.default_plan()
        if ctx_plan.arity is Arity.MANY_TO_ONE and ctx_plan.options.get("per_input") \
                and len(ctx_plan.inputs) > 1:
            ctx_plan.arity = Arity.ONE_TO_MANY
            ctx_plan.policy = policy.with_overrides(multi_template="{stem}_{target}/{stem}")
        return ctx_plan.default_plan()

    # ------------------------------------------------------------------ api
    def convert(self, ctx: ConvertContext, inputs: list[Path], target: str, op: str | None,
                opts: dict[str, Any]) -> ConvertResult:
        if op == "extract":
            return self._extract(ctx, inputs, opts)
        source_fmt = source_format(Path(inputs[0]))
        if len(inputs) == 1 and source_fmt in ARCHIVE_FORMATS and target in REPACK_TARGETS:
            return self._repack(ctx, Path(inputs[0]), source_fmt, target, opts)
        return self._create(ctx, inputs, target, opts)

    # ------------------------------------------------------------- creation
    def _create(self, ctx: ConvertContext, inputs: list[Path], target: str,
                opts: dict[str, Any]) -> ConvertResult:
        plan = ctx.output_plan
        if plan is not None and plan.arity is Arity.ONE_TO_MANY:
            outputs: list[Path] = []
            for index, item in enumerate(inputs, start=1):
                ctx.check_cancel()
                out = Path(ctx.multi_output(index, stem=Path(item).stem))
                members = collect_members([Path(item)], opts)
                if not members:
                    raise errors.input_missing(item)
                outputs.append(create_archive(members, out, target, opts, ctx))
                ctx.progress(index / max(len(inputs), 1), Path(item).name)
            return ConvertResult(outputs, info={"archives": len(outputs)})
        members = collect_members([Path(p) for p in inputs], opts)
        if not members:
            raise errors.input_missing(inputs[0] if inputs else "")
        out = Path(ctx.temp_output(ctx.planned_outputs[0]))
        create_archive(members, out, target, opts, ctx)
        ctx.progress(1.0, "")
        return ConvertResult([out], info={"entries": len(members)})

    # ----------------------------------------------------------- extraction
    def _extract(self, ctx: ConvertContext, inputs: list[Path], opts: dict[str, Any]) -> ConvertResult:
        source = Path(inputs[0])
        fmt = source_format(source)
        plan = ctx.output_plan
        if plan is None or plan.directory is None:
            raise errors.generic(detail="extraction needs a folder output plan")
        dest = Path(ctx.temp_output(plan.directory))
        files = extract_archive(source, fmt, dest, opts, ctx)
        if not files:
            raise errors.unknown_format(f"{source}: the archive is empty")
        ctx.progress(1.0, "")
        return ConvertResult(list(files), info={"entries": len(files)})

    # -------------------------------------------------------------- repack
    def _repack(self, ctx: ConvertContext, source: Path, fmt: str, target: str,
                opts: dict[str, Any]) -> ConvertResult:
        work = ctx.scratch_dir("unpack")
        extract_opts = dict(opts)
        extract_opts["flatten_root"] = False
        extract_archive(source, fmt, work, extract_opts, ctx)
        ctx.check_cancel()
        members = _collect_dir(work)
        if not members:
            raise errors.unknown_format(f"{source}: the archive is empty")
        out = Path(ctx.temp_output(ctx.planned_outputs[0]))
        create_archive(members, out, target, opts, ctx)
        ctx.progress(1.0, "")
        return ConvertResult([out], info={"entries": len(members), "repacked_from": fmt})


def source_format(path: Path) -> str:
    """Format id of *path* (a directory is the folder pseudo-format)."""
    if fs(path).is_dir():
        return FOLDER
    fmt = F.by_extension(path)
    return fmt.id if fmt is not None else "zip"


CONVERTERS: list[type[Converter]] = [ArchivesConverter]
