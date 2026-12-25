from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from qualified_names import logical_module_path
from variants import ModuleSources


@dataclass(frozen=True)
class ModuleId:
    parts: tuple[str, ...]

    def __post_init__(self):
        if not self.parts or any(not part for part in self.parts): raise ValueError("A module ID must contain non-empty parts.")

    def __str__(self):
        return ".".join(self.parts)

    def append(self, *parts: str):
        return ModuleId((*self.parts, *parts))


class ModuleIdentityResolver:

    def __init__(self, declaration: Callable[[Path], tuple[str, ...] | None]):
        self.declaration = declaration
        self.identities = {}

    def resolve(self, path: Path) -> ModuleId:
        logical_path = logical_module_path(path)
        if logical_path not in self.identities: self.identities[logical_path] = self.resolve_uncached(logical_path)
        return self.identities[logical_path]

    def resolve_uncached(self, logical_path: Path) -> ModuleId:
        if logical_path.stem == "index": return self.index_identity(logical_path.parent)
        index_dir = self.nearest_index(logical_path.parent)
        if not index_dir: return ModuleId((logical_path.parent.name or "root", logical_path.stem))
        relative_parts = logical_path.parent.relative_to(index_dir).parts
        return self.index_identity(index_dir).append(*relative_parts, logical_path.stem)

    def index_identity(self, directory: Path) -> ModuleId:
        logical_path = (directory / "index.ptalk").resolve()
        if logical_path in self.identities: return self.identities[logical_path]
        sources = ModuleSources.discover(directory, "index")
        declared = self.declared_identity(sources)
        if declared:
            self.identities[logical_path] = declared
            return declared
        parent = self.nearest_index(directory.parent)
        if parent:
            identity = self.index_identity(parent).append(*directory.relative_to(parent).parts)
        else:
            identity = ModuleId((directory.name or "root",))
        self.identities[logical_path] = identity
        return identity

    def declared_identity(self, sources: ModuleSources) -> ModuleId | None:
        declarations = [(path, self.declaration(path)) for path in sources.paths]
        present = [(path, parts) for path, parts in declarations if parts]
        if not present: return None
        expected_path, expected = present[0]
        mismatch = next(((path, parts) for path, parts in present[1:] if parts != expected), None)
        if mismatch:
            mismatch_path, mismatch_parts = mismatch
            ids = f"{ModuleId(expected)} and {ModuleId(mismatch_parts)}"
            raise Exception(f"Module variants {expected_path} and {mismatch_path} declare different module IDs {ids}.")
        return ModuleId(expected)

    def nearest_index(self, directory: Path) -> Path | None:
        for candidate in (directory, *directory.parents):
            if ModuleSources.discover(candidate, "index"): return candidate
        return None
