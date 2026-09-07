"""Routes: steps, hubs, effective options schema (Section 4.5)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from offconv.core.converter import Arity, Capability, Fidelity
from offconv.core.options import OptionsSchema

if TYPE_CHECKING:
    from offconv.core.registry import ConverterRegistry

HUBS: tuple[str, ...] = ("pdf", "png", "html", "csv", "json", "wav", "cbz")


@dataclass(frozen=True)
class Step:
    converter_id: str
    capability: Capability
    source: str
    target: str

    @property
    def op(self) -> str | None:
        return self.capability.op

    @property
    def lane(self) -> str:
        return self.capability.lane


@dataclass(frozen=True)
class Route:
    steps: tuple[Step, ...]
    fidelity: Fidelity
    missing_backends: tuple[str, ...]

    @property
    def available(self) -> bool:
        return not self.missing_backends

    @property
    def source(self) -> str:
        return self.steps[0].source

    @property
    def target(self) -> str:
        return self.steps[-1].target

    @property
    def op(self) -> str | None:
        return self.steps[-1].op

    @property
    def last(self) -> Step:
        return self.steps[-1]

    @property
    def arity(self) -> Arity:
        return self.steps[-1].capability.arity

    @property
    def converter_ids(self) -> tuple[str, ...]:
        return tuple(s.converter_id for s in self.steps)

    @property
    def requires(self) -> tuple[str, ...]:
        seen: list[str] = []
        for step in self.steps:
            for r in step.capability.requires:
                if r not in seen:
                    seen.append(r)
        return tuple(seen)

    @property
    def is_chain(self) -> bool:
        return len(self.steps) > 1

    def options_schema(self, registry: ConverterRegistry) -> OptionsSchema:
        """Last step's schema merged with the ``chain_options`` of step 0."""
        last = registry.get(self.steps[-1].converter_id)
        schema = last.options
        if len(self.steps) > 1:
            first = registry.get(self.steps[0].converter_id)
            schema = schema.merge(first.chain_options)
        return schema

    def describe(self) -> str:
        """``DOCX -> PDF (office_word, native) -> PNG (pdf_render, native)``."""
        parts = [self.source.upper()]
        for step in self.steps:
            target = step.target.upper()
            if step.op:
                target += f" [{step.op}]"
            parts.append(f"{target} ({step.converter_id}, {step.capability.fidelity.name.lower()})")
        return " -> ".join(parts)

    def to_dict(self) -> dict:
        return {
            "steps": [
                {"converter": s.converter_id, "source": s.source, "target": s.target, "op": s.op,
                 "lane": s.lane, "fidelity": s.capability.fidelity.name.lower(),
                 "requires": list(s.capability.requires)}
                for s in self.steps
            ],
            "fidelity": self.fidelity.name.lower(),
            "missing_backends": list(self.missing_backends),
            "text": self.describe(),
        }


@dataclass(frozen=True)
class TargetInfo:
    """One entry of a target picker."""

    target: str
    op: str | None
    route: Route
    available: bool
    fidelity: Fidelity
    missing_backends: tuple[str, ...]
    label: str

    @property
    def key(self) -> tuple[str, str | None]:
        return (self.target, self.op)


@dataclass(frozen=True)
class MatrixRow:
    """One row of ``docs/FORMATS.md`` / the Formats dialog."""

    source: str
    target: str
    op: str | None
    converter_id: str
    fidelity: Fidelity
    requires: tuple[str, ...]
    available: bool
    chain: bool
    route_text: str


def make_route(steps: list[Step], missing: list[str]) -> Route:
    fidelity = min((s.capability.fidelity for s in steps), default=Fidelity.NATIVE)
    return Route(tuple(steps), Fidelity(fidelity), tuple(dict.fromkeys(missing)))
