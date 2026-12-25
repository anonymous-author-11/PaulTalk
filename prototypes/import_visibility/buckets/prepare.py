"""Stage one directory and row representation with the same resolver and replay."""

import argparse
from pathlib import Path
import shutil

HERE = Path(__file__).resolve().parent
PROTOTYPE = HERE.parent
VARIANTS = ["dense", "lazy", "compact", "chains", "registered", "hash_records", "multimap"]


def replace(source: str, before: str, after: str) -> str:
    if source.count(before) != 1:
        raise ValueError(before)
    return source.replace(before, after)


def prepare(variant: str, directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=False)
    for path in PROTOTYPE.glob("*.ptalk"):
        shutil.copyfile(path, directory / path.name)
    shutil.copyfile(PROTOTYPE / "walks/measure.ptalk", directory / "measure.ptalk")
    if variant == "registered":
        shutil.copyfile(HERE / "registered.ptalk", directory / "bindings.ptalk")
        return
    if variant == "hash_records":
        source = (PROTOTYPE / "factoring/records.ptalk").read_text()
        source = replace(source, "import array;", "import array;\nimport swiss;")
        source = replace(source, "@heads : Array[i32]", "@heads : SwissMap[i32, i32]")
        source = replace(source, "@heads = Array{256};", "@heads = SwissMap{};")
        number = "        id = @names.intern(name);\n        if id == @heads.size() { @heads.append(-1); }\n        return id;"
        source = replace(source, number, "        return @names.intern(name);")
        if source.count("@heads.get_unchecked(id)") != 2:
            raise ValueError("Expected both head lookups")
        source = source.replace("@heads.get_unchecked(id)", "@heads.get_or(id, -1)")
        source = replace(source, "@heads.put_unchecked(id, index);", "@heads.[id] = index;")
    else:
        source = (PROTOTYPE / "factoring/bindings.ptalk").read_text()
        module = "swiss.multimap"
        alias = "MultiMap[i32, Tuple[i32, u8]]"
        if variant != "multimap":
            types = {"dense":"Buckets", "lazy":"LazyBuckets", "compact":"CompactBuckets", "chains":"BucketChains"}
            typ = types[variant]
            module = "buckets" if variant == "dense" else variant
            alias = f"{typ}[Tuple[i32, u8]]"
            source = replace(source, "import swiss.multimap;", f"import {module};")
            source = replace(source, "MultiMap[i32, Tuple[i32, u8]]", alias)
            source = replace(source, "MultiMap{}", typ + "{}")
            shutil.copyfile(HERE / (module + ".ptalk"), directory / (module + ".ptalk"))
        shutil.copyfile(HERE / "density.ptalk", directory / "density.ptalk")
        (directory / "bucket_type.ptalk").write_text(f"import {module};\n\nalias Groups = {alias};\n")
    (directory / "bindings.ptalk").write_text(source)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("variant", choices=VARIANTS)
    parser.add_argument("output", type=Path)
    options = parser.parse_args()
    prepare(options.variant, options.output)
