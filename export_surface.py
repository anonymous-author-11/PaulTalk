from __future__ import annotations
from dataclasses import dataclass, field
from itertools import chain
from pathlib import Path
from qualified_names import logical_module_path
from variants import Variants

@dataclass(frozen=True)
class ResolvedExport:
    path: Path
    partial: bool = field(default=False, compare=False, kw_only=True)

    def name(self) -> str:
        raise NotImplementedError

    def add_to(self, surface: "ExportSurface"):
        surface.add(self)

@dataclass(frozen=True)
class ResolvedClassExport(ResolvedExport):
    definition: object = field(compare=False)

    def name(self) -> str:
        return self.definition.name

@dataclass(frozen=True)
class ResolvedFunctionExport(ResolvedExport):
    definition: object = field(compare=False)
    binding: str | None = None

    def name(self) -> str:
        return self.binding or self.definition.name

@dataclass(frozen=True)
class ResolvedAliasExport(ResolvedExport):
    alias_name: str = field(compare=False)
    meaning: object = field(compare=False)

    def name(self) -> str:
        return self.alias_name

    def resolved_meaning(self, node_info):
        if isinstance(self.meaning, AliasDecl): return self.meaning.resolve(node_info)
        return self.meaning

class AliasDecl:

    def __init__(self, name, variants: Variants[ResolvedExport]):
        self.name = name
        self.variants = variants.map(lambda export: export.meaning if isinstance(export, ResolvedAliasExport) else None)
        canonical = self.variants.canonical
        self.definition = canonical.definition if isinstance(canonical, AliasDecl) else canonical
        self._conformant = False

    def resolve(self, node_info):
        if self._conformant: return self.definition
        missing = self.variants.first_missing()
        if missing: raise Exception(f"{node_info}: Alias {self.name} is missing or has a different kind in variant {missing.name}.")
        meanings = self.variants.map(lambda meaning: meaning.resolve(node_info) if isinstance(meaning, AliasDecl) else meaning)
        mismatch = meanings.mismatch(lambda meaning: meaning)
        if mismatch: raise Exception(f"{node_info}: Alias {self.name} has a different meaning in variant {mismatch.name}.")
        self._conformant = True
        return self.definition

class ExportSurface:
    items: dict[str, set[ResolvedExport]]

    def __init__(self):
        self.items = {}

    def add(self, item: ResolvedExport):
        entries = self.items.setdefault(item.name(), set())
        # A platform-specific re-export must not hide a portable route to
        # the same declaration. Qualified lookup still checks its own route.
        if not item.partial and item in entries:
            previous = next(entry for entry in entries if entry == item)
            if previous.partial: entries.remove(previous)
        entries.add(item)

    def add_class(self, cls):
        self.add(ResolvedClassExport(logical_module_path(cls.info.filepath), cls))

    def add_function(self, fn):
        self.add(ResolvedFunctionExport(logical_module_path(fn.info.filepath), fn))

    def add_alias(self, name: str, path: Path, meaning):
        self.add(ResolvedAliasExport(logical_module_path(path), name, meaning))

    def merge(self, other: "ExportSurface"):
        for item in other.values():
            self.add(item)

    def values(self):
        return chain.from_iterable(self.items.values())

    def class_values(self):
        return (item.definition for item in self.values() if isinstance(item, ResolvedClassExport))

    def function_values(self):
        return (item.definition for item in self.function_entries())

    def function_entries(self):
        return (item for item in self.values() if isinstance(item, ResolvedFunctionExport))

    def alias_entries(self):
        return (
            (item.alias_name, item.path, item.meaning)
            for item in self.values()
            if isinstance(item, ResolvedAliasExport)
        )

    def matches(self, name: str):
        return list(self.items.get(name, ()))

    def remove_name(self, name: str):
        self.items.pop(name, None)

    def remove(self, item: ResolvedExport):
        name = item.name()
        if name not in self.items:
            return
        self.items[name].discard(item)
        if len(self.items[name]) == 0:
            del self.items[name]

    def select(self, info, name: str) -> "ExportSurface":
        surface = ExportSurface()
        items = self.items.get(name, set())
        if len(items) == 0: raise Exception(f"{info}: Imported namespace has no exported entity named {name}.")
        if len(items) > 1: raise Exception(f"{info}: Imported namespace exposes multiple exported entities named {name}.")
        surface.items[name] = set(items)
        return surface

    def validate_kinds(self, info, owner):
        bad = next((name for name, items in self.items.items() if len({type(item) for item in items}) > 1), None)
        if bad: raise Exception(f"{info}: {bad} is ambiguous in {owner}.")
