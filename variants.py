from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Generic, Iterable, Mapping, TypeVar

from qualified_names import OS_VARIANTS, logical_module_path, module_variant


T = TypeVar("T")
U = TypeVar("U")
K = TypeVar("K")


class Variants(Generic[T]):

    def __init__(self, items: Iterable[tuple[Path, T | None]] = ()):
        self._items = tuple(items)

    def __bool__(self):
        return bool(self._items)

    def __len__(self):
        return len(self._items)

    @property
    def canonical(self) -> T:
        value = next((value for _, value in self._items if value is not None), None)
        if value is None: raise ValueError("Variant collection has no present value.")
        return value

    def present(self):
        return (value for _, value in self._items if value is not None)

    def first_missing(self) -> Path | None:
        return next((path for path, value in self._items if value is None), None)

    def first_path(self, predicate: Callable[[T | None], bool]) -> Path | None:
        return next((path for path, value in self._items if predicate(value)), None)

    def map(self, transform: Callable[[T], U | None]) -> "Variants[U]":
        return Variants((path, None if value is None else transform(value)) for path, value in self._items)

    def mismatch(self, contract: Callable[[T], object]) -> Path | None:
        expected = contract(self.canonical)
        return self.first_path(lambda value: value is None or contract(value) != expected)

    def align(self, members: Callable[[T], Mapping[K, U]]) -> dict[K, "Variants[U]"]:
        maps = self.map(members)
        keys = set().union(*(mapping.keys() for mapping in maps.present()))
        return {key: maps.map(lambda mapping: mapping.get(key)) for key in keys}

    def all_same(self):
        canonical = self.canonical
        return all(value is canonical for _, value in self._items)


@dataclass(frozen=True)
class ModuleSources:
    logical_path: Path
    paths: tuple[Path, ...]

    @classmethod
    def discover(cls, root: Path, name: str):
        logical_path = (root / f"{name}.ptalk").resolve()
        paths = []
        if logical_path.is_file(): paths.append(logical_path)
        for variant in OS_VARIANTS:
            path = root / f"{name}.{variant}.ptalk"
            if path.is_file(): paths.append(path.resolve())
        return cls(logical_path, tuple(paths))

    @classmethod
    def from_paths(cls, paths: Iterable[Path]):
        paths = tuple(paths)
        if not paths: raise ValueError("A module source group cannot be empty.")
        logical_path = logical_module_path(paths[0])
        logical_paths = {logical_module_path(path) for path in paths}
        if logical_paths != {logical_path}: raise ValueError("Module sources have different logical paths.")
        return cls(logical_path, paths)

    @classmethod
    def group(cls, paths: Iterable[Path]):
        groups = {}
        for path in paths: groups.setdefault(logical_module_path(path), []).append(path)
        return tuple(cls(logical_path, tuple(group)) for logical_path, group in groups.items())

    def __bool__(self):
        return bool(self.paths)

    def select(self, target) -> Path:
        matching = next((path for variant in target.source_variants for path in self.paths if module_variant(path) == variant), None)
        if matching: return matching
        fallback = next((path for path in self.paths if module_variant(path) is None), None)
        if fallback: return fallback
        names = ", ".join(path.name for path in self.paths)
        raise ValueError(f"Target {target.triple} has no matching source variant or generic fallback among {names}.")
