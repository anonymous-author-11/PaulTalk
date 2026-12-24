"""Comparable interface records for platform variants."""

from dataclasses import dataclass

from xdsl.ir import TypeAttribute
from type_bounds import Bound


@dataclass(frozen=True)
class ClassContract:
    parameters: tuple[tuple[str, int], ...]
    bounds: tuple[Bound, ...]


@dataclass(frozen=True)
class RegionFacts:
    facts: frozenset
    all_alias: bool
    no_alias: bool
    groups: frozenset
    merges: tuple
    guards: frozenset


@dataclass(frozen=True)
class MethodContract:
    definition: type
    type_params: tuple[str, ...]
    params: tuple[TypeAttribute, ...]
    result: TypeAttribute
    yields: TypeAttribute
    constraints: RegionFacts
    handlers: tuple[tuple[str, TypeAttribute], ...]
    bounds: tuple[Bound, ...]


@dataclass(frozen=True)
class FunctionContract:
    params: tuple[TypeAttribute, ...]
    result: TypeAttribute | None
    yields: TypeAttribute
    constraints: RegionFacts
    provides_output_regions: bool
    handlers: tuple[tuple[str, TypeAttribute], ...]


@dataclass(frozen=True)
class FieldSlot:
    name: str
    offset: int
    typ: TypeAttribute | None = None


@dataclass(frozen=True)
class RegionSlot:
    name: str
    binding: str | None
    offset: int


@dataclass(frozen=True)
class BehaviorSlot:
    name: str
    arity: int
    offset: int


@dataclass(frozen=True)
class MethodSlot:
    key: tuple[type, tuple[TypeAttribute, ...]]
    offset: int
