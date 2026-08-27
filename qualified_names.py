from __future__ import annotations

import re
from functools import cache
from hashlib import sha256
from pathlib import Path


NON_NAME_CHARS = re.compile(r"[^0-9A-Za-z_]+")
OS_VARIANTS = ("windows", "posix", "linux", "darwin")


def safe_name_part(text: str) -> str:
    cleaned = NON_NAME_CHARS.sub("_", text).strip("_")
    return cleaned or "root"


@cache
def hash_id(text: str) -> int:
    digest = sha256(text.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "little")


@cache
def path_hash(path: Path) -> int:
    resolved = path.resolve()
    return hash_id(str(resolved))


@cache
def module_variant(path: Path) -> str | None:
    stem = path.resolve().stem
    suffix = stem.rsplit(".", 1)[-1]
    return suffix if suffix in OS_VARIANTS else None


@cache
def logical_module_path(path: Path) -> Path:
    resolved = path.resolve()
    variant = module_variant(resolved)
    if not variant: return resolved
    return resolved.with_name(resolved.stem.removesuffix(f".{variant}") + resolved.suffix)


@cache
def module_hash(path: Path) -> int:
    return path_hash(logical_module_path(path))


@cache
def qualified_file_stem(path: Path) -> str:
    resolved = path.resolve()
    stem = safe_name_part(resolved.stem)
    return f"{stem}_{path_hash(resolved)}"


@cache
def main_symbol_name(path: Path) -> str:
    logical = logical_module_path(path)
    return f"_main_{safe_name_part(logical.stem)}_{path_hash(logical)}"


@cache
def type_symbol_name(path: Path, name: str) -> str:
    path = logical_module_path(path)
    if path.name == "builtins.mini" and name == "Object":
        return name
    return f"{safe_name_part(name)}_{path_hash(path)}"


@cache
def class_member_symbol_name(path: Path, class_name: str, *parts: str) -> str:
    class_symbol = type_symbol_name(path, class_name)
    suffix = "_".join(safe_name_part(part) for part in parts)
    return f"{class_symbol}_{suffix}"
