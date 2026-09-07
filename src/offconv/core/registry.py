"""Converter registry: discovery, format graph, route resolution, target suggestions (Section 4.5)."""
from __future__ import annotations

import importlib
import logging
import pkgutil
import threading
from collections.abc import Iterable
from typing import TYPE_CHECKING

from offconv.core import formats as F
from offconv.core.converter import Arity, Capability, Converter, Fidelity
from offconv.core.formats import CATEGORY_ORDER, FOLDER, Category
from offconv.core.options import OptionError
from offconv.core.routes import HUBS, MatrixRow, Route, Step, TargetInfo, make_route
from offconv.i18n import t

if TYPE_CHECKING:
    from offconv.core.backends import BackendRegistry
    from offconv.core.history import History

log = logging.getLogger("offconv.registry")

CONVERTERS_PACKAGE = "offconv.converters"

# Category default targets (Section 4.5 table); per-format overrides below.
CATEGORY_DEFAULTS: dict[Category, tuple[str, str | None]] = {
    Category.DOCUMENT: ("pdf", None),
    Category.PRESENTATION: ("pdf", None),
    Category.SPREADSHEET: ("pdf", None),
    Category.PDF: ("pdf", "compress"),
    Category.EBOOK: ("pdf", None),
    Category.IMAGE: ("jpg", None),
    Category.AUDIO: ("mp3", None),
    Category.VIDEO: ("mp4", None),
    Category.SUBTITLE: ("srt", None),
    Category.DATA: ("json", None),
    Category.ARCHIVE: (FOLDER, "extract"),
    Category.FONT: ("woff2", None),
}

FORMAT_DEFAULTS: dict[str, tuple[str, str | None]] = {
    "jpg": ("png", None), "svg": ("png", None), "ico": ("png", None), "gif": ("png", None), "webp": ("png", None),
    "mp3": ("m4a", None),
    "mp4": ("mp4", "compress"),
    "srt": ("vtt", None),
    "csv": ("xlsx", None), "tsv": ("xlsx", None), "xlsx": ("csv", None), "xls": ("csv", None),
    "json": ("yaml", None), "yaml": ("json", None), "xml": ("json", None), "toml": ("json", None),
    "ini": ("json", None), "jsonl": ("csv", None), "sqlite": ("csv", None),
    "woff": ("ttf", None), "woff2": ("ttf", None),
}

# Extra suggestions per category after the default (Section 4.5).
CATEGORY_SUGGESTIONS: dict[Category, tuple[tuple[str, str | None], ...]] = {
    Category.PDF: (("png", None), ("docx", None), ("txt", None)),
    Category.ARCHIVE: (("zip", None),),
    Category.DOCUMENT: (("docx", None), ("txt", None), ("html", None)),
    Category.PRESENTATION: (("pptx", None), ("png", None)),
    Category.SPREADSHEET: (("xlsx", None), ("csv", None)),
    Category.EBOOK: (("txt", None), ("epub", None)),
    Category.IMAGE: (("png", None), ("webp", None), ("pdf", None)),
    Category.AUDIO: (("mp3", None), ("wav", None), ("m4a", None)),
    Category.VIDEO: (("mp4", None), ("mkv", None), ("gif", None), ("mp3", None)),
    Category.SUBTITLE: (("srt", None), ("vtt", None), ("ass", None)),
    Category.DATA: (("json", None), ("csv", None), ("xlsx", None)),
    Category.FONT: (("ttf", None), ("woff", None)),
}


def default_target(source: str) -> tuple[str, str | None]:
    """Category / format default target for *source* (Section 4.5 table)."""
    if source in FORMAT_DEFAULTS:
        return FORMAT_DEFAULTS[source]
    fmt = F.FORMATS.get(source)
    if fmt is None:
        return ("pdf", None)
    return CATEGORY_DEFAULTS[fmt.category]


class RegistryError(ValueError):
    """Bad converter definition (duplicate id, unknown format, invalid option defaults)."""


class ConverterRegistry:
    """All loaded converters and the format graph derived from their capabilities."""

    def __init__(self, backends: BackendRegistry) -> None:
        self.backends = backends
        self._converters: dict[str, Converter] = {}
        self._edges: dict[str, list[tuple[str, Capability]]] = {}   # source -> [(converter_id, cap)]
        self._lock = threading.RLock()
        self._loaded = False

    # ----------------------------------------------------------- discovery
    def load(self, package: str = CONVERTERS_PACKAGE) -> None:
        """Import every module of ``offconv.converters`` and register their ``CONVERTERS``."""
        pkg = importlib.import_module(package)
        for info in pkgutil.iter_modules(pkg.__path__):
            if info.name.startswith("_"):
                continue
            module = importlib.import_module(f"{package}.{info.name}")
            converters = getattr(module, "CONVERTERS", None)
            if not converters:
                continue
            for cls in converters:
                self.register(cls)
        self._loaded = True
        log.info("registry loaded: %d converters, %d edges", len(self._converters),
                 sum(len(v) for v in self._edges.values()))

    def register(self, converter: type[Converter] | Converter) -> Converter:
        """Register one converter class (or instance); validates ids, formats and option defaults."""
        instance = converter() if isinstance(converter, type) else converter
        cid = getattr(instance, "id", None)
        if not cid or not isinstance(cid, str):
            raise RegistryError(f"converter {converter!r} has no id")
        with self._lock:
            if cid in self._converters:
                raise RegistryError(f"duplicate converter id {cid!r}")
            for cap in instance.capabilities:
                for src in cap.sources:
                    if not F.is_known(src):
                        raise RegistryError(f"{cid}: unknown source format {src!r}")
                if not F.is_known(cap.target):
                    raise RegistryError(f"{cid}: unknown target format {cap.target!r}")
                if cap.arity is Arity.ONE_TO_MANY and cap.hub:
                    raise RegistryError(f"{cid}: a ONE_TO_MANY edge cannot be a hub edge")
            try:
                instance.options.validate(instance.options.defaults(), strict=True)
                instance.chain_options.validate(instance.chain_options.defaults(), strict=True)
            except OptionError as exc:
                raise RegistryError(f"{cid}: invalid option defaults: {exc}") from exc
            self._converters[cid] = instance
            for cap in instance.capabilities:
                for src in cap.sources:
                    self._edges.setdefault(src, []).append((cid, cap))
        return instance

    def unregister(self, converter_id: str) -> None:
        with self._lock:
            self._converters.pop(converter_id, None)
            for src in list(self._edges):
                self._edges[src] = [(cid, cap) for cid, cap in self._edges[src] if cid != converter_id]
                if not self._edges[src]:
                    del self._edges[src]

    def get(self, converter_id: str) -> Converter:
        return self._converters[converter_id]

    def has(self, converter_id: str) -> bool:
        return converter_id in self._converters

    def converters(self) -> list[Converter]:
        return list(self._converters.values())

    def ids(self) -> tuple[str, ...]:
        return tuple(self._converters)

    def edges_from(self, source: str) -> list[tuple[str, Capability]]:
        return list(self._edges.get(source, ()))

    def sources(self) -> tuple[str, ...]:
        return tuple(self._edges)

    # ---------------------------------------------------------- resolution
    def _is_available(self, cap: Capability) -> bool:
        return self.backends.available(cap.requires)

    def _missing(self, cap: Capability) -> list[str]:
        return self.backends.missing(cap.requires)

    def _direct(self, src: str, dst: str, op: str | None, *, ignore_availability: bool,
                hub_only: bool = False, one_to_one: bool = False) -> tuple[str, Capability] | None:
        best: tuple[tuple[int, int], str, Capability] | None = None
        for cid, cap in self._edges.get(src, ()):
            if cap.target != dst or cap.op != op:
                continue
            if hub_only and not cap.hub:
                continue
            if one_to_one and cap.arity is not Arity.ONE_TO_ONE:
                continue
            if not ignore_availability and not self._is_available(cap):
                continue
            key = (int(cap.fidelity), cap.priority)
            if best is None or key > best[0]:
                best = (key, cid, cap)
        return (best[1], best[2]) if best else None

    def _chain(self, src: str, dst: str, *, ignore_availability: bool) -> Route | None:
        best: tuple[tuple[int, int, int], Route] | None = None
        for rank, hub in enumerate(HUBS):
            if hub in (src, dst):
                continue
            first = self._direct(src, hub, None, ignore_availability=ignore_availability, hub_only=True,
                                 one_to_one=True)
            if first is None:
                continue
            second = self._direct(hub, dst, None, ignore_availability=ignore_availability)
            if second is None:
                continue
            steps = [Step(first[0], first[1], src, hub), Step(second[0], second[1], hub, dst)]
            missing = self._missing(first[1]) + self._missing(second[1])
            route = make_route(steps, missing)
            score = (int(route.fidelity), first[1].priority + second[1].priority, -rank)
            if best is None or score > best[0]:
                best = (score, route)
        return best[1] if best else None

    def resolve(self, src: str, dst: str, *, op: str | None = None,
                include_unavailable: bool = False) -> Route | None:
        """Deterministic route resolution (Section 4.5 algorithm)."""
        src = src.lower()
        dst = dst.lower()
        if src == dst and op is None:
            same = self.resolve(src, dst, op="reencode", include_unavailable=include_unavailable)
            if same is not None:
                return same
        for ignore in ((False, True) if include_unavailable else (False,)):
            if op is not None:
                edge = self._direct(src, dst, op, ignore_availability=ignore)
                if edge is not None:
                    return make_route([Step(edge[0], edge[1], src, dst)], self._missing(edge[1]))
                continue
            edge = self._direct(src, dst, None, ignore_availability=ignore)
            if edge is not None:
                return make_route([Step(edge[0], edge[1], src, dst)], self._missing(edge[1]))
            chain = self._chain(src, dst, ignore_availability=ignore)
            if chain is not None:
                return chain
        return None

    # ------------------------------------------------------------- targets
    def _label(self, target: str, op: str | None, cap: Capability | None) -> str:
        if cap is not None and cap.label:
            return t(cap.label)
        base = F.label_of(target) if target != FOLDER else t("target.folder")
        if op:
            return f"{base} · {t(f'op.{op}')}"
        return base

    def _target_info(self, target: str, op: str | None, route: Route) -> TargetInfo:
        return TargetInfo(target, op, route, route.available, route.fidelity, route.missing_backends,
                          self._label(target, op, route.last.capability))

    def targets_for(self, src: str) -> list[TargetInfo]:
        """Every ``(target, op)`` reachable from *src*, including unavailable routes (with their reasons)."""
        src = src.lower()
        keys: list[tuple[str, str | None]] = []
        for _cid, cap in self._edges.get(src, ()):
            key = (cap.target, cap.op)
            if key not in keys:
                keys.append(key)
        for _cid, cap in self._edges.get(src, ()):
            if not cap.hub or cap.arity is not Arity.ONE_TO_ONE or cap.op is not None or cap.target not in HUBS:
                continue
            for _cid2, cap2 in self._edges.get(cap.target, ()):
                if cap2.op is not None or cap2.target == src:
                    continue
                key = (cap2.target, None)
                if key not in keys:
                    keys.append(key)
        infos: list[TargetInfo] = []
        for target, op in keys:
            if target == src and op is None:
                continue
            route = self.resolve(src, target, op=op, include_unavailable=True)
            if route is None:
                continue
            infos.append(self._target_info(target, op, route))
        infos.sort(key=_target_sort_key)
        return infos

    def common_targets(self, srcs: Iterable[str]) -> list[TargetInfo]:
        """Targets reachable from every source in *srcs* (group target combos)."""
        sources = list(dict.fromkeys(s.lower() for s in srcs))
        if not sources:
            return []
        per_source = [{info.key: info for info in self.targets_for(s)} for s in sources]
        common = set(per_source[0])
        for table in per_source[1:]:
            common &= set(table)
        result: list[TargetInfo] = []
        for key in common:
            infos = [table[key] for table in per_source]
            missing: list[str] = []
            for info in infos:
                for m in info.missing_backends:
                    if m not in missing:
                        missing.append(m)
            first = infos[0]
            result.append(TargetInfo(first.target, first.op, first.route, all(i.available for i in infos),
                                     Fidelity(min(int(i.fidelity) for i in infos)), tuple(missing), first.label))
        result.sort(key=_target_sort_key)
        return result

    def suggest(self, src: str, history: History | None, *, count: int = 1) -> list[TargetInfo]:
        """Ordered suggestions: category default, then history favourites, then category commons (max 4)."""
        src = src.lower()
        available = {info.key: info for info in self.targets_for(src)}
        ordered: list[tuple[str, str | None]] = [default_target(src)]
        if count >= 2 and src == "pdf":
            ordered.append(("pdf", "merge"))
        if history is not None:
            try:
                for target, op, _n in history.top_targets(src, 4):
                    ordered.append((target, op))
            except Exception as exc:  # history problems never break suggestions
                log.debug("history unavailable for suggestions: %s", exc)
        fmt = F.FORMATS.get(src)
        if fmt is not None:
            ordered.extend(CATEGORY_SUGGESTIONS.get(fmt.category, ()))
        result: list[TargetInfo] = []
        seen: set[tuple[str, str | None]] = set()
        for key in ordered:
            if key in seen:
                continue
            seen.add(key)
            info = available.get(key)
            if info is not None and info.available:
                result.append(info)
            if len(result) >= 4:
                break
        return result

    # --------------------------------------------------------------- matrix
    def matrix(self) -> list[MatrixRow]:
        """One row per reachable (source, target, op) for docs and the Formats dialog."""
        rows: list[MatrixRow] = []
        for src in sorted(self._edges, key=_format_sort_key):
            for info in self.targets_for(src):
                route = info.route
                rows.append(MatrixRow(src, info.target, info.op, route.last.converter_id, route.fidelity,
                                      route.requires, route.available, route.is_chain, route.describe()))
        return rows

    def capabilities(self) -> list[tuple[str, Capability]]:
        return [(cid, cap) for cid, conv in self._converters.items() for cap in conv.capabilities]


def _format_sort_key(fid: str) -> tuple[int, str]:
    fmt = F.FORMATS.get(fid)
    order = CATEGORY_ORDER.index(fmt.category) if fmt else len(CATEGORY_ORDER)
    return (order, fid)


def _target_sort_key(info: TargetInfo) -> tuple[int, int, str, str]:
    order, fid = _format_sort_key(info.target)
    return (0 if info.available else 1, order, fid, info.op or "")
